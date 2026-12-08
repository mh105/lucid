"""Independent dimensions for the verified raw and composite GE DelEnc outputs."""
from collections import Counter, defaultdict

import numpy as np

from .models import finding
from .mrac import _integer
from .mr_reformats import _single, _types


_RECIPE = {'PW': 3, 'PD': 2, 'REF': 1}
_KINDS = {
    frozenset({'DERIVED', 'PRIMARY', 'ASL', 'PERFUSION_ASL'}):
        ('PW', 'PSEUDOCONTINUOUS', '3D pulsed continuous ASL technique'),
    frozenset({'ORIGINAL', 'PRIMARY', 'ASL'}):
        ('PD', 'CONTINUOUS', '3D continuous ASL technique'),
    frozenset({'ORIGINAL', 'PRIMARY', 'OTHER'}): ('REF', None, None),
}


def _validate_grid(records, offsets):
    directions = np.asarray([r['ImageOrientationPatient'] for r in records], dtype=float)
    positions = np.asarray([r['ImagePositionPatient'] for r in records], dtype=float)
    pixels = np.asarray([r['PixelSpacing'] for r in records], dtype=float)
    shapes = np.asarray([[r['Rows'], r['Columns']] for r in records], dtype=float)
    steps = np.asarray([r['SpacingBetweenSlices'] for r in records], dtype=float)
    thicknesses = np.asarray([r['SliceThickness'] for r in records], dtype=float)
    if (directions.shape != (len(records), 6) or positions.shape != (len(records), 3)
            or pixels.shape != (len(records), 2) or shapes.shape != (len(records), 2)
            or not all(np.isfinite(values).all() for values in (directions, positions, pixels, shapes, steps, thicknesses))
            or np.any(pixels <= 0) or np.any(shapes <= 0) or np.any(shapes != np.floor(shapes))
            or np.any(steps <= .02) or not np.allclose(steps, steps[0], atol=.01, rtol=0)
            or not np.allclose(thicknesses, steps, atol=.01, rtol=0)
            or not np.allclose(directions, directions[0], atol=1e-5, rtol=0)
            or not np.allclose(pixels, pixels[0], atol=1e-5, rtol=0)
            or not np.allclose(shapes, shapes[0], atol=0, rtol=0)):
        raise ValueError('Passes do not share one valid reconstruction grid.')
    row, column = directions[0, :3], directions[0, 3:]
    axes = np.asarray([row, column, np.cross(row, column)])
    if not np.allclose(axes @ axes.T, np.eye(3), atol=1e-5, rtol=0):
        raise ValueError('Image orientation is not orthonormal.')
    coordinates = positions @ axes.T
    if not np.allclose(coordinates[:, :2], coordinates[0, :2], atol=.01, rtol=0):
        raise ValueError('Passes do not share in-plane origins.')
    starts = [coordinates[:, 2] + sign * np.asarray(offsets) * steps[0] for sign in (-1, 1)]
    if not any(np.allclose(values, values[0], atol=.01, rtol=0) for values in starts):
        raise ValueError('Image numbering does not identify the same physical planes in every pass.')


def check_delenc_asl(records, spatial, findings, summary, path):
    summary.update(mode='multi_volume_mr', count_model='ge_delenc_asl_six_pass')
    valid = spatial is not None
    kinds = []
    for record in records:
        profile = _KINDS.get(frozenset(_types(record)))
        if (profile is None or not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                or str(record.get('MRAcquisitionType', '')).upper() != '3D'
                or _integer(record.get('GE_locations_in_acquisition')) != spatial
                or _integer(record.get('GE_number_of_acquisitions')) != 6
                or spatial is None or _integer(record.get('ImagesInAcquisition')) != spatial * 6
                or _integer(record.get('EchoNumbers')) != 1 or _integer(record.get('GE_num_echoes')) != 1
                or record.get('GE_complex_component') != 2
                or any(record.get(field) is not None and _integer(record[field]) != 1
                       for field in ('TemporalPositionIdentifier', 'NumberOfTemporalPositions'))):
            valid = False
        if profile is not None:
            label, technique, description = profile
            kinds.append(label)
            if (record.get('GE_asl_technique') != technique
                    or record.get('GE_asl_technique_description') != description):
                valid = False
    acquisitions = {_integer(record.get('AcquisitionNumber')) for record in records}
    valid = valid and None not in acquisitions and len(acquisitions) == 1 and bool(_single(records, 'FrameOfReferenceUID'))
    try:
        sampling = np.asarray([float(_single(records, key)) for key in ('RepetitionTime', 'EchoTime')])
        valid = valid and np.isfinite(sampling).all() and np.all(sampling > 0)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        findings.append(finding('delenc_asl_model_unavailable', 'not_assessed', path,
                                'Raw DelEnc ASL requires the verified GE 3D PW/PD/reference profile, six declared passes, and consistent independent output dimensions.'))
        return
    total = spatial * 6
    summary.update(expected_count=total, expected_spatial_locations=spatial, expected_volumes=6,
                   expected_pass_recipe=dict(_RECIPE),
                   expected_count_source=['GE Locations in Acquisition × six GE NumberOfAcquisitions output passes, corroborated by ImagesInAcquisition'])
    numbers = [_integer(record.get('InstanceNumber')) for record in records]
    if any(number is None or number > total for number in numbers):
        findings.append(finding('delenc_asl_grouping_unavailable', 'not_assessed', path,
                                'Raw DelEnc ASL requires positive image numbers within its declared six-pass output range.'))
        return
    labels = [(number - 1) // spatial + 1 for number in numbers]
    offsets = [(number - 1) % spatial for number in numbers]
    groups = defaultdict(list)
    for index, label in enumerate(labels):
        groups[label].append(index)
    pass_kinds = {label: {kinds[index] for index in indices} for label, indices in groups.items()}
    recipe = Counter(next(iter(values)) for values in pass_kinds.values() if len(values) == 1)
    if any(len(values) != 1 for values in pass_kinds.values()) or any(recipe[key] > count for key, count in _RECIPE.items()):
        findings.append(finding('delenc_asl_grouping_unavailable', 'not_assessed', path,
                                'Raw DelEnc ASL output passes do not follow the supported three-PW, two-PD, one-reference recipe.'))
        return
    try:
        _validate_grid(records, offsets)
    except (KeyError, TypeError, ValueError) as error:
        findings.append(finding('delenc_asl_geometry_unavailable', 'not_assessed', path,
                                'Raw DelEnc ASL requires a common regular physical grid across its numbered output passes.',
                                reason=str(error)))
        return
    incomplete = [{'volume': label, 'observed_locations': len({offsets[index] for index in indices}),
                   'dicom_objects': len(indices), 'expected_locations': spatial}
                  for label, indices in sorted(groups.items())
                  if len(indices) != spatial or len({offsets[index] for index in indices}) != spatial]
    summary.update(observed_volumes=len(groups), observed_spatial_locations=len(set(offsets)),
                   observed_pass_recipe=dict(recipe),
                   pass_types={str(label): next(iter(values)) for label, values in pass_kinds.items()},
                   grouping='geometry-verified InstanceNumber pass and ASL output type', incomplete_volumes=incomplete,
                   terminal_image_present=total in numbers)
    if incomplete:
        findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                'One or more raw DelEnc ASL output passes have missing or repeated reconstructed planes.',
                                incomplete_volumes=incomplete))
    if len(groups) != 6:
        findings.append(finding('temporal_coverage_incomplete', 'review', path,
                                'Raw DelEnc ASL output coverage differs from its six independently declared passes.',
                                expected_volumes=6, observed_volumes=len(groups), missing_passes=sorted(set(range(1, 7)) - set(groups))))
    return labels, offsets, spatial


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if np.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def check_delenc_composite(records, spatial, findings, summary, path):
    """Validate the declared linear per-delay PW, full-label PW, reference recipe."""
    summary.update(mode='multi_volume_mr', count_model='ge_delenc_asl_linear_composite')
    initial, duration, delays, linear = [_number(_single(records, field))
                                         for field in ('GE_CV4', 'GE_CV5', 'GE_CV6', 'GE_CV7')]
    valid = (spatial is not None and initial is not None and initial >= 0
             and duration is not None and duration > 0 and delays == 3 and linear == 1
             and bool(_single(records, 'StudyInstanceUID')) and bool(_single(records, 'FrameOfReferenceUID'))
             and _integer(_single(records, 'AcquisitionNumber')) is not None)
    for record in records:
        if (not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                or str(record.get('MRAcquisitionType', '')).upper() != '3D'
                or _types(record) != {'ORIGINAL', 'PRIMARY', 'OTHER'}
                or record.get('GE_pulse_sequence') != 'easl_del_bir8_pld'
                or _integer(record.get('GE_locations_in_acquisition')) != spatial
                or _integer(record.get('GE_number_of_acquisitions')) != 6
                or spatial is None or _integer(record.get('ImagesInAcquisition')) != spatial * 6
                or _integer(record.get('EchoNumbers')) != 1 or _integer(record.get('GE_num_echoes')) != 1
                or record.get('GE_complex_component') != 2
                or any(record.get(field) is not None and _integer(record[field]) != 1
                       for field in ('TemporalPositionIdentifier', 'NumberOfTemporalPositions'))):
            valid = False
    sampling = [_number(_single(records, key)) for key in ('RepetitionTime', 'EchoTime')]
    if not valid or any(value is None or value <= 0 for value in sampling):
        findings.append(finding('delenc_composite_model_unavailable', 'not_assessed', path,
                                'DelEnc composite completeness requires the verified GE 3D original-tagged linear 3PLD recipe and consistent creator-checked CV4–CV7 prescription.'))
        return
    delays = int(delays)
    components, total = delays + 2, spatial * (delays + 2)
    timings = [(initial + index * duration / delays, duration / delays) for index in range(delays)]
    timings.extend(((initial, duration), (0, 0)))
    recipe = [{'component': index + 1, 'kind': 'per_delay_pw' if index < delays else
               'full_label_pw' if index == delays else 'reference',
               'inversion_time_ms': inversion, 'label_duration_ms': label}
              for index, (inversion, label) in enumerate(timings)]
    summary.update(expected_count=total, expected_spatial_locations=spatial, expected_volumes=components,
                   delenc_composite_prescription={'delay_count': delays, 'initial_delay_ms': initial,
                                                 'full_label_duration_ms': duration, 'linear_mode': linear},
                   expected_component_recipe=recipe,
                   expected_count_source=['GE Locations in Acquisition × (creator-checked GE CV6 delay count + full-label PW + reference), validated against the supported linear CV4/CV5/CV7 timing recipe'])
    numbers = [_integer(record.get('InstanceNumber')) for record in records]
    if (any(number is None or number > total for number in numbers) or len(set(numbers)) != len(numbers)
            or any(not record.get('SOPInstanceUID') for record in records)
            or len({record['SOPInstanceUID'] for record in records}) != len(records)):
        findings.append(finding('delenc_composite_grouping_unavailable', 'not_assessed', path,
                                'DelEnc composite output requires unique SOP identities and positive unique image numbers within the independently prescribed component range.'))
        return
    labels = [(number - 1) // spatial + 1 for number in numbers]
    offsets = [(number - 1) % spatial for number in numbers]
    for record, component in zip(records, labels):
        actual = [_number(record.get(field)) for field in ('InversionTime', 'GE_label_duration_ms')]
        if any(value is None or not np.isclose(value, expected, atol=.001, rtol=0)
               for value, expected in zip(actual, timings[component - 1])):
            findings.append(finding('delenc_composite_grouping_unavailable', 'not_assessed', path,
                                    'DelEnc composite component TI and label duration do not match the independently declared linear recipe.',
                                    component=component, expected_recipe=recipe[component - 1]))
            return
    try:
        _validate_grid(records, offsets)
    except (KeyError, TypeError, ValueError) as error:
        findings.append(finding('delenc_composite_geometry_unavailable', 'not_assessed', path,
                                'DelEnc composite components require one common regular physical grid and a consistent numbered plane mapping.',
                                reason=str(error)))
        return
    groups = defaultdict(list)
    for label, offset in zip(labels, offsets):
        groups[label].append(offset)
    incomplete = [{'volume': label, 'observed_locations': len(set(group)), 'dicom_objects': len(group),
                   'expected_locations': spatial} for label, group in sorted(groups.items())
                  if len(group) != spatial or len(set(group)) != spatial]
    summary.update(observed_volumes=len(groups), observed_spatial_locations=len(set(offsets)),
                   grouping='declared linear DelEnc timing components and geometry-verified InstanceNumber planes',
                   incomplete_volumes=incomplete, terminal_image_present=total in numbers)
    if incomplete:
        findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                'One or more DelEnc composite components have missing reconstructed planes.',
                                incomplete_volumes=incomplete))
    if len(groups) != components:
        findings.append(finding('temporal_coverage_incomplete', 'review', path,
                                'DelEnc composite coverage differs from its independently prescribed delay/PW/reference components.',
                                expected_volumes=components, observed_volumes=len(groups),
                                missing_components=sorted(set(range(1, components + 1)) - set(groups))))
    return labels, offsets, spatial
