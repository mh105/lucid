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


def _interleaved_terminal_candidate(records, numbers, context, summary):
    """Describe an interleaved terminal partial volume; do not suppress it yet."""
    if (not numbers or context is None or not _original_mr(records)
            or not summary.get('missing_number_count')
            or any(not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                   or str(record.get('MRAcquisitionType', '')).upper() != '2D' for record in records)):
        return None
    labels, locations, spatial = context
    expected = summary.get('expected_volumes')
    if not spatial or not expected or len(set(numbers)) != len(numbers) or min(numbers) != 1:
        return None
    groups = defaultdict(list)
    for number, label, location in zip(numbers, labels, locations):
        volume = _volume_index(label)
        if volume is None:
            return None
        groups[volume].append((number, location))
    last = max(groups)
    if last < 2 or last >= expected or set(groups) != set(range(1, last + 1)):
        return None
    for volume, group in groups.items():
        planes = [location for _, location in group]
        if len(set(planes)) != len(planes) or volume < last and len(planes) != spatial:
            return None
    retained = {location for _, location in groups[last]}
    if not 2 <= len(retained) < spatial:
        return None
    reference = {location: (number - 1) % spatial for number, location in groups[1]}
    if set(reference) != set(range(spatial)) or set(reference.values()) != set(range(spatial)):
        return None
    if any(location not in reference or (number - 1) // spatial + 1 != volume
           or (number - 1) % spatial != reference[location]
           for volume, group in groups.items() for number, location in group):
        return None
    for descending in (False, True):
        planes = list(range(spatial))[::(-1 if descending else 1)]
        for first_parity in (0, 1):
            order = planes[first_parity::2] + planes[1 - first_parity::2]
            if retained == set(order[:len(retained)]):
                return {'last_observed_volume': last, 'complete_prior_volumes': last - 1,
                        'observed_last_volume_locations': len(retained), 'expected_spatial_locations': spatial,
                        'retained_physical_location_ids': sorted(retained),
                        'candidate_slice_order': 'descending' if descending else 'ascending',
                        'first_parity': first_parity,
                        'evidence_scope': 'Odd/even physical-plane prefix; a complete later matching acquisition is required. Multiband factor and acquisition cause are not established.'}
    return None


def suppress_incomplete_multiband_interleaving(records, numbers, context, findings, summary):
    """Accept only a timed acquisition prefix in the last partial MB volume.

    A missing terminal image or a multiband factor by itself is insufficient.
    The first complete volume supplies the actual slice acquisition ordering;
    no vendor-specific odd/even slice order is guessed.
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
    evidence = {**candidate, 'evidence_scope':
                'Geometry-verified odd/even terminal slice prefix, classified as early stopping under the lab policy. '
                'Multiband factor and acquisition cause are not established.'}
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


def _hv_localizer_pair(left, right):
    frame = _single(left, 'FrameOfReferenceUID')
    return (isinstance(frame, str) and bool(frame.strip())
            and frame == _single(right, 'FrameOfReferenceUID')
            and all(re.sub(r'[\s_-]+', ' ', str(_single(group, 'SeriesDescription')).strip()).casefold()
                    == 'hv 3ploc reference' for group in (left, right))
            and all(str(record.get('Manufacturer', '')).upper().startswith('GE ')
                    for group in (left, right) for record in group))


def _matching_protocol(left, right, *, localizer=False):
    if not _original_mr(left) or not _original_mr(right):
        return False
    hv_localizer = localizer and _hv_localizer_pair(left, right)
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
        if localizer and field == 'ImageOrientationPatient':
            continue  # Localizer orientations are matched per group below.
        a, b = _single(left, field), _single(right, field)
        if (field in {'SpacingBetweenSlices', 'FlipAngle'} and a is None and b is None
                and not any(record.get(field) is not None and record.get(field) != ''
                            for group in (left, right) for record in group)):
            continue
        if a is None or b is None:
            return False
        try:
            if hv_localizer and field == 'RepetitionTime':
                if any(isinstance(value, bool) or not np.isscalar(value)
                       or not np.isfinite(float(value)) or float(value) <= 0 for value in (a, b)):
                    return False
                continue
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


def _localizer_repeat(records, summary, later_records, later_summary):
    """Accept whole missing orientations; HV repeats may translate within planes."""
    images = [record for record in records if record.get('is_image')]
    later_images = [record for record in later_records if record.get('is_image')]
    total = summary.get('expected_count')
    if (not total or total != later_summary.get('expected_count')
            or len(images) != summary.get('unique_dicom_objects')
            or len(images) != summary.get('observed_spatial_locations')
            or not 0 < len(images) < total
            or any(not record.get('SOPInstanceUID') for record in images)
            or len({record.get('SOPInstanceUID') for record in images}) != len(images)):
        return None
    groups, later_by_number = [], {_integer(record.get('InstanceNumber')): record for record in later_images}
    retained_numbers = [_integer(record.get('InstanceNumber')) for record in images]
    if None in retained_numbers or len(set(retained_numbers)) != len(images):
        return None
    hv_localizer = _hv_localizer_pair(records, later_records)
    translations = defaultdict(list)
    try:
        for record in later_images:
            orientation = np.asarray(record['ImageOrientationPatient'], dtype=float)
            group = next((group for direction, group in groups
                          if np.allclose(direction, orientation, atol=1e-4, rtol=0)), None)
            if group is None:
                group = []
                groups.append((orientation, group))
            group.append(_integer(record.get('InstanceNumber')))
        retained = set(retained_numbers)
        missing_groups = [numbers for _, numbers in groups if not retained.intersection(numbers)]
        if not missing_groups or len(missing_groups) == len(groups):
            return None
        if any(retained.intersection(numbers) and not set(numbers) <= retained for _, numbers in groups):
            return None
        if hv_localizer:
            normals = np.asarray([np.cross(direction[:3], direction[3:]) for direction, _ in groups])
            if len(groups) != 3 or not np.allclose(normals @ normals.T, np.eye(3), atol=1e-4, rtol=0):
                return None
            for direction, _ in groups:
                axes = np.asarray([direction[:3], direction[3:], np.cross(direction[:3], direction[3:])])
                if not np.allclose(axes @ axes.T, np.eye(3), atol=1e-4, rtol=0):
                    return None
            pixels = np.asarray(_single(later_images, 'PixelSpacing'), dtype=float)
            if pixels.shape != (2,):
                return None
            extent = np.asarray([float(_single(later_images, 'Columns')),
                                 float(_single(later_images, 'Rows'))]) * pixels[::-1]
            if not np.isfinite(extent).all() or np.any(extent <= 0):
                return None
        for record, number in zip(images, retained_numbers):
            later = later_by_number.get(number)
            if later is None or not np.allclose(record['ImageOrientationPatient'], later['ImageOrientationPatient'],
                                               atol=1e-4 if hv_localizer else 1e-3, rtol=0):
                return None
            if hv_localizer:
                group = next(index for index, (_, numbers) in enumerate(groups) if number in numbers)
                translations[group].append(np.asarray(later['ImagePositionPatient'], dtype=float)
                                           - np.asarray(record['ImagePositionPatient'], dtype=float))
            elif not np.allclose(record['ImagePositionPatient'], later['ImagePositionPatient'], atol=1e-3, rtol=0):
                return None
        if translations:
            all_offsets = [offset for offsets in translations.values() for offset in offsets]
            if not np.allclose(all_offsets, all_offsets[0], atol=1e-3, rtol=0):
                return None
        shifts = []
        for group, offsets in translations.items():
            direction, numbers = groups[group]
            axes = np.asarray([direction[:3], direction[3:], np.cross(direction[:3], direction[3:])])
            offset = offsets[0]
            if offset.shape != (3,) or not np.isfinite(offsets).all():
                return None
            in_plane = axes[:2] @ offset
            through_plane = float(axes[2] @ offset)
            overlap = extent - np.abs(in_plane)
            if abs(through_plane) > 1e-3 or np.any(overlap <= 0):
                return None
            shifts.append({'image_numbers': sorted(numbers),
                           'later_minus_earlier_position_mm': offset.tolist(),
                           'in_plane_shift_mm': in_plane.tolist(), 'through_plane_shift_mm': through_plane,
                           'overlap_fraction': float(np.prod(overlap / extent))})
    except (KeyError, TypeError, ValueError):
        return None
    return {'expected_locations': total, 'observed_locations': len(images),
            'retained_orientation_groups': len(groups) - len(missing_groups),
            'expected_orientation_groups': len(groups),
            'missing_orientation_image_numbers': [sorted(numbers) for numbers in missing_groups],
            **({'hv_reference_repeat': {'earlier_repetition_time_ms': float(_single(records, 'RepetitionTime')),
                                       'later_repetition_time_ms': float(_single(later_records, 'RepetitionTime')),
                                       'frame_of_reference_uid': _single(records, 'FrameOfReferenceUID'),
                                       'retained_group_translations': shifts}} if hv_localizer else {})}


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
        if candidate and sum(bool(record.get('is_image')) for record in records) != summary.get('unique_dicom_objects'):
            candidate = None
        if not localizer and (not any(item.code == 'temporal_coverage_incomplete' for item in findings)
                              or not early_tail and candidate is None):
            continue
        uid, study = _single(records, 'SeriesInstanceUID'), _single(records, 'StudyInstanceUID')
        if uid is None or study is None:
            continue
        incomplete_matches = []
        for later_records, later_findings, later_summary in checked:
            if (_single(later_records, 'StudyInstanceUID') != study
                    or _single(later_records, 'SeriesInstanceUID') in {None, uid}
                    or later_summary.get('mode') != summary.get('mode')
                    or later_summary.get('expected_spatial_locations') != summary.get('expected_spatial_locations')
                    or later_summary.get('expected_volumes') != summary.get('expected_volumes')
                    or not _later(records, later_records)
                    or not _matching_protocol(records, later_records, localizer=localizer)):
                continue
            blockers = [*later_findings, *_related_findings(later_records, integrity_findings)]
            if not _complete_repeat(later_records, later_summary, blockers):
                if not localizer and any(item.code in {'temporal_coverage_incomplete', 'spatial_coverage_incomplete',
                                                       'image_number_gaps', 'missing_images_at_end'}
                                         for item in later_findings):
                    incomplete_matches.append((later_records, later_findings, later_summary))
                continue
            localizer_evidence = _localizer_repeat(records, summary, later_records, later_summary) if localizer else None
            if localizer and localizer_evidence is None:
                continue
            excluded = {'temporal_coverage_incomplete'}
            if localizer:
                excluded = {'image_number_gaps', 'missing_images_at_end', 'spatial_coverage_incomplete'}
            elif candidate:
                excluded.update(('image_number_gaps', 'missing_images_at_end', 'spatial_coverage_incomplete'))
            removed = [item for item in findings if item.code in excluded]
            findings[:] = [item for item in findings if item not in removed]
            _note(summary, 'early_termination_repeated',
                  'Whole localizer orientation groups are absent and a complete later acquisition matches every retained plane; the spatial deficit is treated as an early termination.' if localizer else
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
