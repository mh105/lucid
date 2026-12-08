"""Completeness for the verified GE B1 mapping two-output reconstruction."""
import numpy as np

from .models import finding


def _integer(value):
    try:
        number = int(value)
        return number if number > 0 and number == float(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def check_b1_map(records, findings, summary, path):
    summary.update(mode='b1_map_mr', count_model='ge_b1_two_output')
    counts = {_integer(r.get('GE_locations_in_acquisition')) for r in records}
    spatial = next(iter(counts)) if len(counts) == 1 else None
    kinds = [r.get('ImageType') or () for r in records]
    kinds = [{str(value).strip().upper() for value in
              (kind.split('\\') if isinstance(kind, str) else kind)} for kind in kinds]
    if (not spatial or any(
            not str(r.get('Manufacturer', '')).upper().startswith('GE ')
            or str(r.get('MRAcquisitionType', '')).upper() != '2D'
            or 'ORIGINAL' not in kind or 'DERIVED' in kind
            or _integer(r.get('EchoNumbers')) != 1 or _integer(r.get('GE_num_echoes')) != 1
            or _integer(r.get('AcquisitionNumber')) != 1
            or r.get('GE_complex_component') != 0
            or _integer(r.get('GE_number_of_acquisitions')) != spatial
            or _integer(r.get('ImagesInAcquisition')) != 2 * spatial
            or r.get('GE_vas_collapse') not in {0, 2}
            or any(r.get(field) is not None and _integer(r[field]) != 1
                   for field in ('NumberOfTemporalPositions', 'TemporalPositionIdentifier'))
            for r, kind in zip(records, kinds))):
        findings.append(finding('b1_map_model_unavailable', 'not_assessed', path,
                                'B1 MAP completeness needs the original GE 2D single-echo two-output profile with consistent declared image and location counts.'))
        return
    summary.update(expected_count=2 * spatial, expected_spatial_locations=spatial,
                   expected_output_types=[0, 2], grouping='GE B1 output type and physical plane position',
                   expected_count_source=['GE Locations in Acquisition × two verified B1 output types, corroborated by ImagesInAcquisition'])
    try:
        first = records[0]
        directions = np.asarray([r['ImageOrientationPatient'] for r in records], dtype=float)
        positions = np.asarray([r['ImagePositionPatient'] for r in records], dtype=float)
        pixels = np.asarray([r['PixelSpacing'] for r in records], dtype=float)
        if (directions.shape != (len(records), 6) or positions.shape != (len(records), 3)
                or pixels.shape != (len(records), 2)
                or not np.isfinite(directions).all() or not np.isfinite(positions).all()
                or not np.isfinite(pixels).all() or np.any(pixels <= 0)
                or not np.allclose(directions, directions[0], atol=1e-5, rtol=0)
                or not np.allclose(pixels, pixels[0], atol=1e-5, rtol=0)):
            raise ValueError('Inconsistent image-plane geometry.')
        row, column = directions[0, :3], directions[0, 3:]
        axes = np.asarray([row, column, np.cross(row, column)])
        if not np.allclose(axes @ axes.T, np.eye(3), atol=1e-5, rtol=0):
            raise ValueError('Invalid orthonormal orientation.')
        frame = first.get('FrameOfReferenceUID')
        rows, columns = _integer(first['Rows']), _integer(first['Columns'])
        step = float(first['SpacingBetweenSlices'])
        if not frame or not rows or not columns or not np.isfinite(step) or step <= .02:
            raise ValueError('Invalid image grid or reconstructed spacing.')
        for record in records:
            if (record.get('FrameOfReferenceUID') != frame or _integer(record['Rows']) != rows
                    or _integer(record['Columns']) != columns
                    or not np.isclose(float(record['SpacingBetweenSlices']), step, atol=.01, rtol=0)):
                raise ValueError('Output images do not share a consistent image grid.')
        coordinates = positions @ axes.T
        if not np.allclose(coordinates[:, :2], coordinates[0, :2], atol=.01, rtol=0):
            raise ValueError('Output images have inconsistent in-plane origins.')
    except (KeyError, TypeError, ValueError) as error:
        findings.append(finding('b1_map_geometry_unavailable', 'not_assessed', path,
                                'B1 MAP completeness requires matching physical image grids.', reason=str(error)))
        return
    groups = {kind: np.sort([position for r, position in zip(records, coordinates[:, 2])
                            if r['GE_vas_collapse'] == kind]) for kind in (0, 2)}
    coverage = [{'output_type': kind, 'dicom_objects': len(values),
                 'observed_spatial_locations': int(bool(len(values))) + int(np.count_nonzero(np.diff(values) > .01)),
                 'expected_locations': spatial} for kind, values in groups.items()]
    summary['output_groups'] = coverage
    summary['observed_spatial_locations'] = int(1 + np.count_nonzero(np.diff(np.sort(coordinates[:, 2])) > .01))
    complete = all(group['dicom_objects'] == spatial and group['observed_spatial_locations'] == spatial
                   for group in coverage)
    regular = all(np.allclose(np.diff(values), step, atol=.01, rtol=0) for values in groups.values())
    shared_grid = (len(groups[0]) == len(groups[2])
                   and np.allclose(groups[0], groups[2], atol=.01, rtol=0))
    if not complete or not regular or not shared_grid:
        findings.append(finding('b1_map_coverage_incomplete', 'review', path,
                                'B1 MAP requires one image per declared plane for each of its two output types on the same regularly spaced grid.',
                                expected_images=2 * spatial, output_groups=coverage,
                                regular_plane_spacing=regular, matching_plane_grids=shared_grid))
