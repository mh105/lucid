"""Recognize narrowly supported early-termination patterns without hiding loss."""
from collections import defaultdict
from datetime import datetime
import re

import numpy as np


def _integer(value):
    try:
        number = int(value)
        return number if number > 0 and number == float(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _seconds(value):
    text = str(value or '').strip()
    if not re.fullmatch(r'\d{6}(?:\.\d+)?', text):
        return None
    hour, minute, second = int(text[:2]), int(text[2:4]), float(text[4:])
    return hour * 3600 + minute * 60 + second if hour < 24 and minute < 60 and second < 60 else None


def _volume_index(label):
    if isinstance(label, tuple):
        if len(label) != 2 or label[1] != '':
            return None
        label = label[0]
    return _integer(label)


def _note(summary, code, message, **details):
    summary.setdefault('informational_notes', []).append(
        {'code': code, 'message': message, 'details': details})


def _original_mr(records):
    images = [record for record in records if record.get('is_image')]
    for record in images:
        kind = record.get('ImageType') or ()
        kind = kind.split('\\') if isinstance(kind, str) else kind
        kind = {str(value).strip().upper() for value in kind}
        if str(record.get('Modality', '')).upper() != 'MR' or 'ORIGINAL' not in kind or 'DERIVED' in kind:
            return False
    return bool(images)


def _interleaved_terminal_candidate(records, numbers, context, summary, *, first_volume_reference=None):
    """Describe an interleaved terminal partial volume; do not suppress it yet."""
    if (not numbers or context is None or not _original_mr(records)
            or not summary.get('missing_number_count')
            or any(not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                   or str(record.get('MRAcquisitionType', '')).upper() != '2D' for record in records)):
        return None
    labels, locations, spatial = context
    expected = summary.get('expected_volumes')
    if (not spatial or not expected or len(set(numbers)) != len(numbers)
            or first_volume_reference is None and min(numbers) != 1):
        return None
    groups = defaultdict(list)
    for number, label, location in zip(numbers, labels, locations):
        volume = _volume_index(label)
        if volume is None:
            return None
        groups[volume].append((number, location))
    last = max(groups)
    if (last < (2 if first_volume_reference is None else 1)
            or last >= expected or set(groups) != set(range(1, last + 1))):
        return None
    for volume, group in groups.items():
        planes = [location for _, location in group]
        if len(set(planes)) != len(planes) or volume < last and len(planes) != spatial:
            return None
    retained = {location for _, location in groups[last]}
    if not 2 <= len(retained) < spatial:
        return None
    reference = ({location: (_integer(record.get('InstanceNumber')) - 1) % spatial
                  for location, record in first_volume_reference.items()}
                 if first_volume_reference is not None else
                 {location: (number - 1) % spatial for number, location in groups[1]})
    if set(reference) != set(range(spatial)) or set(reference.values()) != set(range(spatial)):
        return None
    if any(location not in reference or (number - 1) // spatial + 1 != volume
           or (number - 1) % spatial != reference[location]
           for volume, group in groups.items() for number, location in group):
        return None
    order_size, retained_units, packet_evidence = spatial, retained, {}
    if summary.get('count_model') == 'ge_prescribed_diffusion_dimensions':
        declarations = [[record[key] for key in ('GE_multiband_factor', 'ParallelReductionFactorOutOfPlane')
                         if record.get(key) is not None] for record in records]
        if any(declarations):
            factors = [[_integer(value) if not isinstance(value, bool) else None for value in values]
                       for values in declarations]
            if (any(not values or None in values or len(set(values)) != 1 for values in factors)
                    or len({values[0] for values in factors}) != 1):
                return None
            factor = factors[0][0]
            if factor > 1:
                uids = [record.get('SOPInstanceUID') for record in records]
                if (spatial % factor or len(records) != len(numbers)
                        or len(numbers) != len(labels) or len(numbers) != len(locations)
                        or not all(uids) or len(set(uids)) != len(uids)
                        or any(_integer(record.get('ImagesInAcquisition')) not in
                               {None, summary.get('expected_count')} for record in records)):
                    return None
                record_groups = defaultdict(list)
                for record, number in zip(records, numbers):
                    record_groups[(number - 1) // spatial + 1].append(record)
                for group in record_groups.values():
                    try:
                        bvalue = float(_single(group, 'GE_bvalue'))
                        gradient = np.asarray(_single(group, 'GE_gradient'), dtype=float)
                        if (not np.isfinite(bvalue) or bvalue < 0 or gradient.shape != (3,)
                                or not np.isfinite(gradient).all()):
                            return None
                    except (TypeError, ValueError):
                        return None
                packets = spatial // factor
                retained_packets = {location % packets for location in retained}
                if retained != {packet + band * packets
                                for packet in retained_packets for band in range(factor)}:
                    return None
                times = {location: _seconds(record.get('AcquisitionTime'))
                         for record, number, location in zip(records, numbers, locations)
                         if (number - 1) // spatial == 0}
                if (first_volume_reference is None and all(value is not None for value in times.values())
                        and len(set(times.values())) > 1):
                    if any(len({times[packet + band * packets] for band in range(factor)}) != 1
                           for packet in range(packets)):
                        return None
                    if max(times[location] for location in retained) >= min(
                            times[location] for location in set(reference) - retained):
                        return None
                    packet_clocks = defaultdict(list)
                    for record, number, location in zip(records, numbers, locations):
                        acquired = _seconds(record.get('AcquisitionTime'))
                        if acquired is not None:
                            packet_clocks[((number - 1) // spatial, location % packets)].append(acquired)
                    if any(max(clocks) - min(clocks) > 1e-4 for clocks in packet_clocks.values()):
                        return None
                order_size, retained_units = packets, retained_packets
                packet_evidence = {'multiband_factor': factor,
                                   'retained_acquisition_packets': len(retained_packets),
                                   'total_acquisition_packets': packets,
                                   'packet_order_model': 'odd_even_separated_bands'}
    for descending in (False, True):
        planes = list(range(order_size))[::(-1 if descending else 1)]
        for first_parity in (0, 1):
            order = planes[first_parity::2] + planes[1 - first_parity::2]
            if retained_units == set(order[:len(retained_units)]):
                return {'last_observed_volume': last, 'complete_prior_volumes': last - 1,
                        'observed_last_volume_locations': len(retained), 'expected_spatial_locations': spatial,
                        'retained_physical_location_ids': sorted(retained),
                        'candidate_slice_order': 'descending' if descending else 'ascending',
                        'first_parity': first_parity,
                        **packet_evidence,
                        'evidence_scope': (
                            'Separated-band odd/even packet prefix with a consistent declared multiband factor; '
                            'actual acquisition chronology and cause are not established.' if packet_evidence else
                            'Odd/even physical-plane prefix; a complete later matching acquisition is required. '
                            'Multiband factor and acquisition cause are not established.')}
    return None


def suppress_incomplete_multiband_interleaving(records, numbers, context, findings, summary):
    """Record diffusion-prefix candidates and accept timed partial MB volumes.

    A missing terminal image or a multiband factor by itself is insufficient.
    The first complete volume supplies the actual slice acquisition ordering;
    this timed route does not guess a vendor-specific odd/even slice order.
    """
    candidate = _interleaved_terminal_candidate(records, numbers, context, summary)
    if candidate:
        summary['interleaved_terminal_volume_candidate'] = candidate
    if (not numbers or context is None or not _original_mr(records) or summary.get('mode') != 'multi_volume_mr'
            or not any(item.code == 'image_number_gaps' for item in findings)):
        return
    factors = []
    for record in records:
        if str(record.get('MRAcquisitionType', '')).upper() != '2D':
            return
        declared = [_integer(record[key]) for key in
                    ('GE_multiband_factor', 'ParallelReductionFactorOutOfPlane') if record.get(key) is not None]
        if not declared or None in declared or len(set(declared)) != 1:
            return
        factors.append(declared[0])
    if len(set(factors)) != 1 or factors[0] < 2:
        return
    factor = factors[0]
    labels, locations, spatial = context
    if not spatial or spatial % factor or len(records) != len(numbers) or len(records) != len(labels):
        return
    if len(set(numbers)) != len(numbers) or min(numbers) != 1:
        return
    groups = defaultdict(list)
    for record, number, label, location in zip(records, numbers, labels, locations):
        volume = _volume_index(label)
        if volume is None:
            return
        groups[volume].append((record, number, location))
    last = max(groups)
    expected = summary.get('expected_volumes')
    if (last < 2 or expected is None or last > expected
            or set(groups) != set(range(1, last + 1))):
        return
    for volume, group in groups.items():
        planes = [location for _, _, location in group]
        if len(set(planes)) != len(planes) or (volume < last and len(group) != spatial):
            return
    partial = groups[last]
    retained = {location for _, _, location in partial}
    if not 0 < len(retained) < spatial or len(retained) % factor:
        return
    reference = {location: (number, _seconds(record.get('AcquisitionTime')))
                 for record, number, location in groups[1]}
    if set(reference) != set(range(spatial)) or any(value[1] is None for value in reference.values()):
        return
    offsets = {location: (number - 1) % spatial for location, (number, _) in reference.items()}
    if set(offsets.values()) != set(range(spatial)):
        return
    for volume, group in groups.items():
        if any(location not in offsets or (number - 1) // spatial + 1 != volume
               or (number - 1) % spatial != offsets[location] for _, number, location in group):
            return
    packets = spatial // factor
    packet_times, retained_packets = {}, []
    for packet in range(packets):
        planes = {packet + band * packets for band in range(factor)}
        if retained & planes and not planes <= retained:
            return
        times = [reference[plane][1] for plane in planes]
        if max(times) - min(times) > 1e-4:
            return
        packet_times[packet] = times[0]
        if planes <= retained:
            retained_packets.append(packet)
    missing_packets = set(range(packets)) - set(retained_packets)
    if max(packet_times[p] for p in retained_packets) >= min(packet_times[p] for p in missing_packets):
        return
    # Confirm that the received partial volume uses the same timed ordering.
    deltas = []
    for record, _, location in partial:
        acquired = _seconds(record.get('AcquisitionTime'))
        if acquired is None:
            return
        deltas.append((acquired - reference[location][1]) % 86400)
    if max(deltas) - min(deltas) > 1e-4:
        return
    removed = [item for item in findings if item.code in
               {'image_number_gaps', 'spatial_coverage_incomplete', 'missing_images_at_end'}]
    findings[:] = [item for item in findings if item not in removed]
    _note(summary, 'incomplete_multiband_interleaving',
          'The last partial volume is a complete multiband acquisition-time prefix; interleaved image gaps are not treated as data-loss errors.',
          multiband_factor=factor, last_observed_volume=last, expected_volumes=expected,
          expected_spatial_locations=spatial, observed_last_volume_locations=len(retained),
          retained_acquisition_packets=len(retained_packets), total_acquisition_packets=packets,
          suppressed_findings=[{'code': item.code, 'details': item.details} for item in removed])


def suppress_interleaved_diffusion_early_stop(findings, summary):
    """Accept the validated terminal GE diffusion slice prefix without a repeat."""
    candidate = summary.get('interleaved_terminal_volume_candidate')
    if summary.get('count_model') != 'ge_prescribed_diffusion_dimensions' or not candidate:
        return
    codes = {'image_number_gaps', 'spatial_coverage_incomplete',
             'temporal_coverage_incomplete', 'missing_images_at_end'}
    removed = [item for item in findings if item.code in codes]
    if not removed:
        return
    findings[:] = [item for item in findings if item not in removed]
    scope = ('Geometry-verified terminal prefix of complete separated-band packets with a consistent declared multiband factor, '
             'classified as early stopping under the lab policy. Actual acquisition chronology and cause are not established.'
             if candidate.get('multiband_factor') else
             'Geometry-verified odd/even terminal slice prefix, classified as early stopping under the lab policy. '
             'Multiband factor and acquisition cause are not established.')
    evidence = {**candidate, 'evidence_scope': scope}
    summary['interleaved_terminal_volume_candidate'] = evidence
    _note(summary, 'early_termination_interleaved',
          'A terminal interleaved partial volume after complete preceding GE diffusion volumes is treated as an early acquisition stop.',
          **evidence, expected_volumes=summary['expected_volumes'],
          expected_count=summary['expected_count'], observed_volumes=summary['observed_volumes'],
          unique_dicom_objects=summary['unique_dicom_objects'],
          suppressed_findings=[item.to_dict() for item in removed])
    _update_status(findings, summary)


def _single(records, field):
    values = [record.get(field) for record in records]
    if not values or any(value is None or value == '' for value in values):
        return None
    return values[0] if all(str(value) == str(values[0]) for value in values) else None


def _orientation_groups(records):
    groups = []
    for record in records:
        orientation = np.asarray(record['ImageOrientationPatient'], dtype=float)
        if orientation.shape != (6,) or not np.isfinite(orientation).all():
            raise ValueError('Invalid localizer orientation')
        group = next((group for direction, group in groups
                      if np.allclose(direction, orientation, atol=1e-4, rtol=0)), None)
        if group is None:
            group = []
            groups.append((orientation, group))
        group.append(record)
    return groups


def _matching_protocol(left, right, *, localizer=False, positions_subset=False):
    if localizer:
        return True  # The later localizer is validated independently below.
    if not _original_mr(left) or not _original_mr(right):
        return False
    for field in ('SeriesDescription', 'ProtocolName', 'MRAcquisitionType'):
        a, b = _single(left, field), _single(right, field)
        if a is None or b is None:
            return False
        a, b = ' '.join(str(a).casefold().split()), ' '.join(str(b).casefold().split())
        if field == 'SeriesDescription':
            a, b = re.sub(r'\s+rpt$', '', a), re.sub(r'\s+rpt$', '', b)
        if a != b:
            return False
    for field in ('Rows', 'Columns', 'PixelSpacing', 'SliceThickness', 'ImageOrientationPatient',
                  'RepetitionTime', 'EchoTime', 'SpacingBetweenSlices', 'FlipAngle'):
        a, b = _single(left, field), _single(right, field)
        if (field in {'SpacingBetweenSlices', 'FlipAngle'} and a is None and b is None
                and not any(record.get(field) is not None and record.get(field) != ''
                            for group in (left, right) for record in group)):
            continue
        if a is None or b is None:
            return False
        try:
            a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
            if a.shape != b.shape or not np.allclose(a, b, atol=1e-4, rtol=1e-5):
                return False
        except (TypeError, ValueError):
            return False
    for field in ('RectilinearPhaseEncodeReordering', 'InPlanePhaseEncodingDirection'):
        a, b = _single(left, field), _single(right, field)
        if a != b or a is None and any(record.get(field) is not None and record.get(field) != ''
                                      for group in (left, right) for record in group):
            return False
    try:
        orientation = np.asarray(_single(left, 'ImageOrientationPatient'), dtype=float)
        if orientation.shape != (6,):
            return False
        normal = np.cross(orientation[:3], orientation[3:])
        positions = [np.asarray(sorted({tuple(record['ImagePositionPatient']) for record in group}),
                                dtype=float) for group in (left, right)]
        positions = [values[np.argsort(values @ normal)] for values in positions]
        a, b = positions
        if (a.ndim != 2 or a.shape[1] != 3 or b.ndim != 2 or b.shape[1] != 3
                or not np.isfinite(a).all() or not np.isfinite(b).all()):
            return False
        if positions_subset:
            if any(not np.any(np.all(np.isclose(plane, b, atol=1e-3, rtol=0), axis=1)) for plane in a):
                return False
        elif a.shape != b.shape or not np.allclose(a, b, atol=1e-3, rtol=0):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    return True


def _series_time(records):
    day, time = _single(records, 'SeriesDate'), _single(records, 'SeriesTime')
    if day is None or _seconds(time) is None:
        return None
    try:
        return datetime.strptime(str(day), '%Y%m%d').toordinal(), _seconds(time)
    except ValueError:
        return None


def _later(left, right):
    earlier_time, later_time = _series_time(left), _series_time(right)
    if earlier_time is not None and later_time is not None:
        return later_time > earlier_time
    earlier, later = _integer(_single(left, 'SeriesNumber')), _integer(_single(right, 'SeriesNumber'))
    return earlier is not None and later is not None and later > earlier


def _early_tail(records, summary):
    expected, observed = summary.get('expected_volumes'), summary.get('observed_volumes')
    if (summary.get('mode') != 'multi_volume_mr' or not expected or not observed
            or observed >= expected or not summary.get('expected_spatial_locations')):
        return False
    multiband_stop = any(note.get('code') == 'incomplete_multiband_interleaving'
                         for note in summary.get('informational_notes', []))
    if summary.get('incomplete_volumes') and not multiband_stop:
        return False
    numbers = [_integer(record.get('InstanceNumber')) for record in records if record.get('is_image')]
    if None in numbers or len(set(numbers)) != len(numbers):
        return False
    if not multiband_stop and (len(numbers) != observed * summary['expected_spatial_locations']
                               or set(numbers) != set(range(1, len(numbers) + 1))):
        return False
    temporal = [record.get('TemporalPositionIdentifier') for record in records if record.get('is_image')]
    if any(value is not None for value in temporal):
        ids = {_integer(value) for value in temporal}
        if ids != set(range(1, observed + 1)):
            return False
    return True


def _complete_repeat(records, summary, findings=()):
    images = [record for record in records if record.get('is_image')]
    total = summary.get('expected_count')
    numbers = [_integer(record.get('InstanceNumber')) for record in images]
    uids = [record.get('SOPInstanceUID') for record in images]
    dimensions_complete = (
        summary.get('observed_spatial_locations') == total if summary.get('mode') == 'localizer_mr' else
        summary.get('expected_volumes') is not None
        and summary.get('observed_volumes') == summary['expected_volumes'])
    return (summary.get('status') == 'passed' and not findings
            and total is not None and len(images) == total and None not in numbers
            and all(uids) and len(set(uids)) == total
            and len(set(numbers)) == total and min(numbers, default=0) == 1 and max(numbers, default=0) == total
            and dimensions_complete
            and not summary.get('incomplete_volumes') and not summary.get('missing_number_count'))


def _first_volume_diffusion_fragment(records, summary, later_records, later_summary):
    """Validate a first-volume packet prefix against a clean matching later series."""
    if any(item.get('count_model') != 'ge_prescribed_diffusion_dimensions'
           for item in (summary, later_summary)):
        return None
    images = [record for record in records if record.get('is_image')]
    later_images = [record for record in later_records if record.get('is_image')]
    spatial, total = summary['expected_spatial_locations'], summary['expected_count']
    frame = _single(images, 'FrameOfReferenceUID')
    if (not isinstance(frame, str) or not frame.strip()
            or frame != _single(later_images, 'FrameOfReferenceUID')
            or _series_time(images) is None or _series_time(later_images) is None):
        return None
    for field in ('GE_diffusion_type', 'GE_diffusion_directions', 'GE_diffusion_b0_volumes'):
        value = _integer(_single(images, field))
        if value is None or value != _integer(_single(later_images, field)):
            return None
    declarations = [[_integer(record[key]) if not isinstance(record[key], bool) else None
                     for key in ('GE_multiband_factor', 'ParallelReductionFactorOutOfPlane')
                     if record.get(key) is not None] for record in [*images, *later_images]]
    if (any(not values or None in values or len(set(values)) != 1 for values in declarations)
            or len({values[0] for values in declarations}) != 1 or declarations[0][0] < 2
            or any(_integer(record.get(field)) not in {None, total}
                   for record in [*images, *later_images]
                   for field in ('ImagesInAcquisition', 'GE_images_in_series'))):
        return None
    uids = [record.get('SOPInstanceUID') for record in images]
    if (not all(uids) or len(set(uids)) != len(images)
            or set(uids).intersection(record.get('SOPInstanceUID') for record in later_images)):
        return None
    numbers = [_integer(record.get('InstanceNumber')) for record in images]
    if None in numbers or any(number > spatial for number in numbers):
        return None
    reference_records = [record for record in later_images if _integer(record.get('InstanceNumber')) <= spatial]
    try:
        orientation = np.asarray(_single(later_images, 'ImageOrientationPatient'), dtype=float)
        normal = np.cross(orientation[:3], orientation[3:])
        reference_records.sort(key=lambda record: np.asarray(record['ImagePositionPatient']) @ normal)
        reference = dict(enumerate(reference_records))
        by_number = {_integer(record['InstanceNumber']): (location, record)
                     for location, record in reference.items()}
        locations = []
        for record, number in zip(images, numbers):
            location, matching = by_number[number]
            if not np.allclose(record['ImagePositionPatient'], matching['ImagePositionPatient'], atol=1e-3, rtol=0):
                return None
            locations.append(location)
        for field, shape in (('GE_bvalue', ()), ('GE_gradient', (3,))):
            a, b = (np.asarray(_single(group, field), dtype=float) for group in (images, reference_records))
            if (a.shape != shape or b.shape != shape or not np.isfinite(a).all()
                    or not np.isfinite(b).all() or not np.allclose(a, b, atol=1e-6, rtol=0)):
                return None
    except (KeyError, TypeError, ValueError):
        return None
    candidate = _interleaved_terminal_candidate(
        images, numbers, ([1] * len(images), locations, spatial), summary,
        first_volume_reference=reference)
    if candidate and candidate.get('multiband_factor'):
        return {**candidate, 'first_volume_fragment': True,
                'evidence_scope': 'Complete separated-band packet prefix in the first diffusion volume, verified against the ordinal and physical grid of a complete matching later series. The later series slice clocks are not evidence of the earlier fragment acquisition order. Acquisition and transfer causes remain unresolved.'}
    return None


def _localizer_repeat(records, summary, later_records, later_summary):
    """Validate the later localizer without matching the failed attempt's parameters."""
    images = [record for record in records if record.get('is_image')]
    later_images = [record for record in later_records if record.get('is_image')]
    total = summary.get('expected_count')
    if (not total or not _original_mr(later_images)
            or len(images) != summary.get('unique_dicom_objects')
            or len(images) != summary.get('observed_spatial_locations')
            or not 0 < len(images) < total
            or any(not record.get('SOPInstanceUID') for record in images)
            or len({record.get('SOPInstanceUID') for record in images}) != len(images)):
        return None
    try:
        groups = _orientation_groups(later_images)
        normals = np.asarray([np.cross(direction[:3], direction[3:]) for direction, _ in groups])
        if len(groups) != 3 or not np.allclose(normals @ normals.T, np.eye(3), atol=1e-4, rtol=0):
            return None
        for direction, _ in groups:
            axes = np.asarray([direction[:3], direction[3:], np.cross(direction[:3], direction[3:])])
            if not np.allclose(axes @ axes.T, np.eye(3), atol=1e-4, rtol=0):
                return None
        for record in later_images:
            for field in ('RepetitionTime', 'EchoTime'):
                value = record.get(field)
                if (isinstance(value, bool) or not np.isscalar(value)
                        or not np.isfinite(float(value)) or float(value) <= 0):
                    return None
    except (KeyError, TypeError, ValueError):
        return None
    retained = {_integer(record.get('InstanceNumber')) for record in images}
    return {'expected_locations': total, 'observed_locations': len(images),
            'replacement_expected_locations': later_summary.get('expected_count'),
            'coverage_pattern': ('contiguous_image_number_prefix'
                                 if retained == set(range(1, len(images) + 1)) else 'arbitrary_partial_images'),
            'physical_position_matching_required': False,
            'acquisition_parameter_matching_required': False,
            'retained_orientation_groups': summary.get('orientation_group_count'),
            'expected_orientation_groups': len(groups)}


def _related_findings(records, findings):
    folders = {str(record['unit_path']) for record in records if record.get('unit_path')}
    result = []
    for item in findings:
        paths = item.details.get('files') or item.details.get('folders') or [item.path]
        if any(str(path) == folder or str(path).startswith(folder + '/')
               or str(path).startswith(folder + '!') or folder.startswith(str(path).rstrip('/') + '/')
               for path in paths for folder in folders):
            result.append(item)
    return result


def _update_status(findings, summary):
    levels = {item.severity for item in findings}
    summary['status'] = next((status for level, status in
                             (('error', 'failed'), ('review', 'needs_review'),
                              ('not_assessed', 'not_assessed')) if level in levels), 'passed')


def suppress_repeated_early_terminations(checked, integrity_findings=()):
    """Accept supported MR early stops only with a valid complete later repeat."""
    for records, findings, summary in checked:
        localizer = summary.get('mode') == 'localizer_mr' and any(
            item.code == 'spatial_coverage_incomplete'
            or item.code in {'image_number_gaps', 'missing_images_at_end'} and any(
                coverage['code'] == 'spatial_coverage_incomplete'
                for coverage in item.details.get('spatial_coverage', {}).get('coverage_findings', []))
            for item in findings)
        early_tail = _early_tail(records, summary)
        candidate = summary.get('interleaved_terminal_volume_candidate') if not early_tail else None
        first_fragment = (summary.get('count_model') == 'ge_prescribed_diffusion_dimensions'
                          and summary.get('observed_volumes') == 1
                          and (summary.get('expected_volumes') or 0) > 1
                          and bool(summary.get('incomplete_volumes')))
        if candidate and sum(bool(record.get('is_image')) for record in records) != summary.get('unique_dicom_objects'):
            candidate = None
        if not localizer and (not any(item.code == 'temporal_coverage_incomplete' for item in findings)
                              or not early_tail and candidate is None and not first_fragment):
            continue
        uid, study = _single(records, 'SeriesInstanceUID'), _single(records, 'StudyInstanceUID')
        if uid is None or study is None:
            continue
        incomplete_matches = []
        for later_records, later_findings, later_summary in checked:
            if (_single(later_records, 'StudyInstanceUID') != study
                    or _single(later_records, 'SeriesInstanceUID') in {None, uid}
                    or later_summary.get('mode') != summary.get('mode')
                    or not localizer and (
                        later_summary.get('expected_spatial_locations') != summary.get('expected_spatial_locations')
                        or later_summary.get('expected_volumes') != summary.get('expected_volumes'))
                    or not _later(records, later_records)
                    or not _matching_protocol(records, later_records, localizer=localizer,
                                              positions_subset=first_fragment)):
                continue
            blockers = [*later_findings, *_related_findings(later_records, integrity_findings)]
            if not _complete_repeat(later_records, later_summary, blockers):
                if not localizer and not first_fragment and any(item.code in {'temporal_coverage_incomplete', 'spatial_coverage_incomplete',
                                                       'image_number_gaps', 'missing_images_at_end'}
                                         for item in later_findings):
                    incomplete_matches.append((later_records, later_findings, later_summary))
                continue
            localizer_evidence = _localizer_repeat(records, summary, later_records, later_summary) if localizer else None
            if localizer and localizer_evidence is None:
                continue
            if first_fragment:
                candidate = _first_volume_diffusion_fragment(records, summary, later_records, later_summary)
                if candidate is None:
                    continue
            excluded = {'temporal_coverage_incomplete'}
            if localizer:
                excluded = {'image_number_gaps', 'missing_images_at_end', 'spatial_coverage_incomplete'}
            elif candidate:
                excluded.update(('image_number_gaps', 'missing_images_at_end', 'spatial_coverage_incomplete'))
            removed = [item for item in findings if item.code in excluded]
            findings[:] = [item for item in findings if item not in removed]
            _note(summary, 'early_termination_repeated',
                  'An incomplete localizer is followed by an independently valid complete later localizer in this exam; the earlier deficit is informational without requiring its acquisition parameters or retained orientations to match. Acquisition and transfer causes remain unresolved.' if localizer else
                  'A first-volume diffusion fragment is followed by a complete matching later series; the earlier deficit is informational. Acquisition and transfer causes remain unresolved.' if first_fragment else
                  'A terminal interleaved partial volume is followed by a complete matching acquisition; its explained completeness findings are treated as an early termination.' if candidate else
                  'Trailing planned volumes are absent and a complete matching acquisition appears later in this exam; the volume-count mismatch is treated as an early termination.',
                  repeated_by_series_instance_uid=_single(later_records, 'SeriesInstanceUID'),
                  repeated_by_series_number=_single(later_records, 'SeriesNumber'),
                  repeated_by_path=later_records[0].get('unit_path'),
                  **({'localizer': localizer_evidence} if localizer else {
                      'observed_volumes': summary['observed_volumes'], 'expected_volumes': summary['expected_volumes'],
                      'missing_trailing_volume_range': [summary['observed_volumes'] + 1, summary['expected_volumes']]}),
                  **({'interleaved_terminal_volume': candidate} if candidate else {}),
                  suppressed_findings=[{'code': item.code, 'details': item.details} for item in removed])
            _update_status(findings, summary)
            break
        else:
            if incomplete_matches:
                for _, issues, numbering in [(records, findings, summary), *incomplete_matches]:
                    for item in issues:
                        if item.code == 'temporal_coverage_incomplete':
                            item.severity = 'error'
                            item.details['incomplete_matching_repeats'] = {
                                'reason': 'No complete matching later acquisition is available.',
                                'series_numbers': [_single(group, 'SeriesNumber')
                                                   for group, _, _ in [(records, findings, summary), *incomplete_matches]]}
                    _update_status(issues, numbering)
