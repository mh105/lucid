"""Verify orthogonal MR reformat coverage against an independent original grid."""
from itertools import product

import numpy as np

from .exam_rules import _related_findings, _seconds
from .models import finding


_TOL = .01  # Millimetres; smaller than a missing plane in the supported stacks.


def _types(record):
    values = record.get('ImageType') or ()
    return {str(value).strip().upper() for value in
            (values.split('\\') if isinstance(values, str) else values)}


def _single(records, key):
    values = [record.get(key) for record in records]
    return values[0] if values and values[0] not in (None, '') and all(
        value == values[0] for value in values) else None


def _compatible(left, right):
    for key in ('StudyInstanceUID', 'FrameOfReferenceUID', 'AcquisitionDate',
                'MRAcquisitionType'):
        a, b = _single(left, key), _single(right, key)
        if a is None or b is None or str(a) != str(b):
            return False
    # Some originals stamp successive images one second apart. The reformat
    # must retain the exact source start; a nearby but different start is not
    # evidence of the same acquisition.
    start = _seconds(_single(left, 'AcquisitionTime'))
    times = [_seconds(record.get('AcquisitionTime')) for record in right]
    if (start is None or not times or None in times or min(times) != start
            or max(times) - min(times) > 1):
        return False
    for key in ('RepetitionTime', 'EchoTime'):
        try:
            a, b = float(_single(left, key)), float(_single(right, key))
        except (TypeError, ValueError):
            return False
        if not np.isfinite([a, b]).all() or min(a, b) <= 0 or not np.isclose(a, b, atol=.001, rtol=1e-5):
            return False
    if any(len({str(record.get('ProtocolName') or '') for record in group}) > 1 for group in (left, right)):
        return False
    a, b = _single(left, 'ProtocolName'), _single(right, 'ProtocolName')
    return a == b if a is not None or b is not None else True


def _stack(records):
    """Return a regular single-volume grid; no expected count comes from it."""
    if len(records) < 2 or any(float(record.get('NumberOfFrames') or 1) != 1
                               or record.get('has_per_frame_functional_groups') for record in records):
        raise ValueError('Only classic single-volume image stacks are supported.')
    uids = [record.get('SOPInstanceUID') for record in records]
    numbers = [float(record['InstanceNumber']) for record in records]
    if (not all(uids) or len(set(uids)) != len(records)
            or any(not np.isfinite(number) or number < 1 or number != int(number) for number in numbers)
            or sorted(numbers) != list(range(int(min(numbers)), int(min(numbers))+len(records)))):
        raise ValueError('Image identities and positive contiguous numbering must be unique.')
    directions = np.asarray([record['ImageOrientationPatient'] for record in records], dtype=float)
    positions = np.asarray([record['ImagePositionPatient'] for record in records], dtype=float)
    if (directions.shape != (len(records), 6) or positions.shape != (len(records), 3)
            or not np.isfinite(directions).all() or not np.isfinite(positions).all()
            or not np.allclose(directions, directions[0], atol=1e-5, rtol=0)):
        raise ValueError('Image orientation and physical positions must be consistent.')
    row, column = directions[0, :3], directions[0, 3:]
    axes = np.asarray([row, column, np.cross(row, column)])
    if not np.allclose(axes @ axes.T, np.eye(3), atol=1e-5, rtol=0):
        raise ValueError('Image orientation must be orthonormal.')
    shape = np.asarray([float(_single(records, 'Rows')), float(_single(records, 'Columns'))])
    pixels = np.asarray([record['PixelSpacing'] for record in records], dtype=float)
    step = abs(float(_single(records, 'SpacingBetweenSlices')))
    thickness = float(_single(records, 'SliceThickness'))
    if (pixels.shape != (len(records), 2) or not np.isfinite(pixels).all()
            or not np.allclose(pixels, pixels[0], atol=1e-5, rtol=0)
            or not np.isfinite([*shape, step, thickness]).all()
            or min(*shape, *pixels[0], step, thickness) <= 0
            or any(value != int(value) for value in shape)):
        raise ValueError('Image dimensions and spacings must be positive and consistent.')
    if step <= 4*_TOL:
        raise ValueError('Slice spacing is too small for the supported geometric tolerance.')
    coordinates = positions @ axes.T
    planes = np.sort(coordinates[:, 2])
    if (not np.allclose(coordinates[:, :2], coordinates[0, :2], atol=_TOL, rtol=0)
            or not np.allclose(np.diff(planes), step, atol=_TOL, rtol=0)):
        raise ValueError('The stack has repeated, irregular, or shifted image planes.')
    origin = positions[0]
    corners = np.asarray([
        origin + row*x + column*y + axes[2]*z
        for x, y, z in product(
            (-pixels[0, 1]/2, (shape[1]-.5)*pixels[0, 1]),
            (-pixels[0, 0]/2, (shape[0]-.5)*pixels[0, 0]),
            (planes[0]-coordinates[0, 2]-step/2, planes[-1]-coordinates[0, 2]+step/2))])
    return axes, corners, planes, step, thickness


def _source_complete(item, integrity_findings):
    records, findings, summary = item
    count = len(records)
    return (summary.get('mode') == 'single_volume_mr' and summary.get('status') == 'passed'
            and not findings and not _related_findings(records, integrity_findings)
            and not summary.get('completeness_exclusion') and not summary.get('allowlist_match')
            and not summary.get('incomplete_volumes') and not summary.get('missing_number_count')
            and summary.get('expected_count') == count
            and summary.get('expected_spatial_locations') == count
            and summary.get('observed_spatial_locations') == count
            and summary.get('unique_dicom_objects') == count)


def _coverage(target, sources, integrity_findings):
    records, findings, summary = target
    axes, corners, planes, step, thickness = _stack(records)
    if summary.get('mode') != 'single_volume_mr' or not np.isclose(thickness, step, atol=_TOL, rtol=0):
        raise ValueError('Only single-volume reformats with non-overlapping contiguous slice slabs are supported.')
    if findings or _related_findings(records, integrity_findings):
        raise ValueError('Other image, geometry, or integrity findings prevent coverage acceptance.')
    if not sources:
        raise ValueError('No matching original source acquisition is available.')
    bounds, uids = [], []
    for source in sources:
        if not _source_complete(source, integrity_findings):
            raise ValueError('A matching original source is incomplete or has validation findings.')
        source_axes, source_corners, _, _, _ = _stack(source[0])
        alignment = np.abs(axes @ source_axes.T)
        if (not np.allclose(np.sort(alignment, axis=1), [[0, 0, 1]]*3, atol=1e-5, rtol=0)
                or max(alignment[2, :2]) < 1-1e-5):
            raise ValueError('Only orthogonal reformats of the source in-plane axes are supported.')
        projected = source_corners @ axes.T
        bounds.append(np.asarray([projected.min(axis=0), projected.max(axis=0)]))
        uids.append(str(_single(source[0], 'SeriesInstanceUID')))
    if any(not np.allclose(bound, bounds[0], atol=_TOL, rtol=0) for bound in bounds[1:]):
        raise ValueError('Matching original source acquisitions disagree about their field of view.')
    source_low, source_high = bounds[0]
    projected = corners @ axes.T
    low, high = projected.min(axis=0), projected.max(axis=0)
    if (np.any(low > source_low+_TOL) or np.any(high < source_high-_TOL)
            or planes[0] < source_low[2]-_TOL or planes[-1] > source_high[2]+_TOL):
        raise ValueError('The reformat does not establish full source field-of-view coverage.')
    return {'source_series_instance_uids': sorted(set(uids)),
            'source_acquisition_times': {str(_single(source[0], 'SeriesInstanceUID')):
                                         sorted({str(record['AcquisitionTime']) for record in source[0]})
                                         for source in sources},
            'output_acquisition_time': _single(records, 'AcquisitionTime'),
            'output_instance_number_range': [min(int(record['InstanceNumber']) for record in records),
                                             max(int(record['InstanceNumber']) for record in records)],
            'source_bounds_in_reformat_coordinates_mm': bounds[0].tolist(),
            'output_slab_bounds_in_reformat_coordinates_mm': [low.tolist(), high.tolist()],
            'output_plane_centres_mm': [float(planes[0]), float(planes[-1])],
            'output_spacing_mm': step, 'output_image_count': len(records)}


def assess_mr_reformats(checked, integrity_findings=()):
    """Correct inherited counts only with positive independent source coverage."""
    originals = [item for item in checked if item[0] and all(
        record.get('is_image') and str(record.get('Modality', '')).upper() == 'MR'
        and 'ORIGINAL' in _types(record) and 'DERIVED' not in _types(record) for record in item[0])]
    for records, findings, summary in checked:
        if summary.get('status') == 'excluded' or summary.get('allowlist_match') or summary.get('completeness_exclusion'):
            continue
        if not records or not all(record.get('is_image') and str(record.get('Modality', '')).upper() == 'MR'
                                  and {'DERIVED', 'REFORMATTED'} <= _types(record)
                                  and 'ORIGINAL' not in _types(record) for record in records):
            continue
        path = records[0].get('unit_path', records[0].get('path', ''))
        inherited = summary.get('expected_count')
        count_from_acquisition = (summary.get('mode') == 'single_volume_mr'
                                  and any(value.startswith('GE Locations in Acquisition')
                                          for value in summary.get('expected_count_source', [])))
        replaced = [item for item in findings if count_from_acquisition and item.code in
                    {'missing_images_at_end', 'spatial_coverage_incomplete'}]
        if not replaced:
            continue
        findings[:] = [item for item in findings if item not in replaced]
        receipt = {'status': 'unverified', 'inherited_expected_count': inherited,
                   'replaced_findings': [item.to_dict() for item in replaced]}
        try:
            sources = [source for source in originals if _compatible(records, source[0])]
            proof = _coverage((records, findings, summary), sources, integrity_findings)
        except (KeyError, TypeError, ValueError, IndexError) as error:
            receipt['reason'] = str(error)
            findings.append(finding('reformat_coverage_unverified', 'review', path,
                                    'Derived MR reformat coverage could not be verified against a complete original source.',
                                    reason=str(error), inherited_expected_count=inherited))
        else:
            receipt.update(proof, status='verified')
            summary.setdefault('informational_notes', []).append({
                'code': 'mr_reformat_source_coverage_verified',
                'message': 'Orthogonal reformat slabs cover the complete original source field of view; acquisition image counts do not prescribe the reformat output count.',
                'details': dict(receipt)})
        if count_from_acquisition:
            for key in ('expected_count_source', 'terminal_image_present', 'spatial_coverage_consolidation'):
                if key in summary:
                    receipt['inherited_'+key] = summary.pop(key)
            summary.update(expected_count=None, expected_count_source=[], terminal_image_present=None,
                           expected_spatial_locations=None)
        summary['reformat_coverage'] = receipt
        summary['count_model'] = 'source_verified_mr_reformat' if receipt['status'] == 'verified' else 'unverified_mr_reformat'
        levels = {item.severity for item in findings}
        summary['status'] = ('failed' if 'error' in levels else 'needs_review' if 'review' in levels
                             else 'not_assessed' if 'not_assessed' in levels else 'passed')
