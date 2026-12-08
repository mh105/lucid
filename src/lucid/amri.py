"""Declared cardiac dimensions for the GE aMRI Anatomy reconstruction."""
import numpy as np

from .models import finding


def _integer(value):
    try:
        number = float(value)
        return int(number) if np.isfinite(number) and number > 0 and number.is_integer() else None
    except (TypeError, ValueError, OverflowError):
        return None


def amri_temporal_count(records, spatial, findings, summary, path):
    """Supply a declared phase count without inventing a temporal DICOM field."""
    phases = {_integer(record.get('CardiacNumberOfImages')) for record in records}
    total = next(iter(phases)) if len(phases) == 1 else None
    summary['count_model'] = 'ge_amri_cardiac_phases'
    temporal = {_integer(record['NumberOfTemporalPositions']) for record in records
                if record.get('NumberOfTemporalPositions') is not None}
    if total is not None and any(value is not None and value != total for value in temporal):
        findings.append(finding('expected_counts_inconsistent', 'review', path,
                                'NumberOfTemporalPositions conflicts with CardiacNumberOfImages for aMRI Anatomy.',
                                cardiac_phases=total, temporal_positions=sorted(value for value in temporal if value is not None)))
    valid = spatial is not None and total is not None
    for record in records:
        image_type = record.get('ImageType') or ()
        image_type = {str(value).strip().upper() for value in
                      (image_type.split('\\') if isinstance(image_type, str) else image_type)}
        valid = valid and (
            str(record.get('Manufacturer', '')).upper().startswith('GE ')
            and str(record.get('MRAcquisitionType', '')).upper() == '3D'
            and 'ORIGINAL' in image_type and 'DERIVED' not in image_type
            and _integer(record.get('EchoNumbers')) == 1
            and _integer(record.get('GE_num_echoes')) == 1
            and record.get('GE_complex_component') == 0
            and _integer(record.get('GE_locations_in_acquisition')) == spatial
            and _integer(record.get('TemporalPositionIdentifier')) is not None
            and _integer(record['TemporalPositionIdentifier']) <= total
            and (record.get('NumberOfTemporalPositions') is None
                 or _integer(record['NumberOfTemporalPositions']) == total))
    if not valid:
        findings.append(finding('amri_model_unavailable', 'not_assessed', path,
                                'aMRI Anatomy completeness requires original GE 3D, single-echo magnitude images with consistent positive CardiacNumberOfImages and acquisition locations, plus valid temporal identifiers.'))
        return
    summary.update(expected_temporal_positions=total, declared_cardiac_phases=total,
                   expected_count=spatial * total,
                   expected_count_source=['GE Locations in Acquisition × CardiacNumberOfImages (0018,1090)'])
    acquisition = {_integer(record.get('ImagesInAcquisition')) for record in records}
    if acquisition == {(total + 1) * spatial}:
        summary.setdefault('informational_notes', []).append({
            'code': 'amri_acquisition_total_includes_preview',
            'message': 'ImagesInAcquisition includes an additional Preview stack; Anatomy completeness follows the declared cardiac phases.',
            'details': {'acquisition_output_images': (total + 1) * spatial,
                        'anatomy_output_images': total * spatial, 'preview_images': spatial}})
    return total


def validate_amri_grid(records, centres, spatial, findings, path):
    """Cardiac phases must use one common physical reconstruction grid."""
    try:
        first = records[0]
        orientation = np.asarray(first['ImageOrientationPatient'], dtype=float).reshape(2, 3)
        grid = np.asarray([first['Rows'], first['Columns'], *first['PixelSpacing']], dtype=float)
        if (grid.shape != (4,) or not np.isfinite(grid).all() or np.any(grid <= 0)
                or any(value != int(value) for value in grid[:2])
                or not np.allclose(orientation @ orientation.T, np.eye(2), atol=1e-5, rtol=0)):
            raise ValueError('Invalid reconstruction grid.')
        step = float(first['SpacingBetweenSlices'])
        thickness = float(first['SliceThickness'])
        if not np.isfinite([step, thickness]).all() or min(step, thickness) <= .02:
            raise ValueError('Invalid slice dimensions.')
        frame = str(first.get('FrameOfReferenceUID') or '').strip()
        if not frame:
            raise ValueError('FrameOfReferenceUID is required.')
        origin = orientation @ np.asarray(first['ImagePositionPatient'], dtype=float)
        for record in records:
            other_grid = np.asarray([record['Rows'], record['Columns'], *record['PixelSpacing']], dtype=float)
            if (other_grid.shape != (4,) or not np.allclose(other_grid, grid, atol=1e-5, rtol=0)
                    or not np.allclose(record['ImageOrientationPatient'], orientation.ravel(), atol=1e-5, rtol=0)
                    or not np.allclose(orientation @ np.asarray(record['ImagePositionPatient']), origin, atol=.01, rtol=0)
                    or not np.isclose(float(record['SpacingBetweenSlices']), step, atol=.01, rtol=0)
                    or not np.isclose(float(record['SliceThickness']), thickness, atol=.01, rtol=0)
                    or str(record.get('FrameOfReferenceUID') or '').strip() != frame):
                raise ValueError('Cardiac phases do not share a consistent physical grid.')
        if len(centres) > spatial or len(centres) > 1 and not np.allclose(np.diff(centres), step, atol=.01, rtol=0):
            raise ValueError('Observed planes do not follow one declared reconstruction grid.')
    except (KeyError, TypeError, ValueError) as error:
        findings.append(finding('amri_geometry_unavailable', 'not_assessed', path,
                                'aMRI Anatomy completeness needs matching physical grids across cardiac phases.',
                                reason=str(error)))
        return False
    return True
