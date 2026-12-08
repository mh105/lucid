"""Completeness for the verified GE single-plane FastCINE phase-contrast output."""
from collections import Counter
from itertools import product

import numpy as np

from .models import finding


_OUTPUT_TYPES = (2, 3, 4, 5, 7)  # GEMS_PARM_01 (0043,1030), verified PC output profile.


def _integer(value):
    try:
        number = int(value)
        return number if number > 0 and number == float(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _tokens(value):
    return {str(item).strip().upper() for item in
            (value.split('\\') if isinstance(value, str) else value or ())}


def check_cardiac_pc(records, findings, summary, path):
    summary.update(mode='cardiac_phase_contrast_mr', count_model='ge_cardiac_phase_contrast')
    phase_counts = {_integer(r.get('CardiacNumberOfImages')) for r in records}
    phases = next(iter(phase_counts)) if len(phase_counts) == 1 else None
    if (not phases or any(
            not str(r.get('Manufacturer', '')).upper().startswith('GE ')
            or str(r.get('MRAcquisitionType', '')).upper() != '2D'
            or 'ORIGINAL' not in _tokens(r.get('ImageType'))
            or 'DERIVED' in _tokens(r.get('ImageType'))
            or 'VASCPC_GEMS' not in _tokens(r.get('ScanOptions'))
            or _integer(r.get('GE_locations_in_acquisition')) != 1
            or _integer(r.get('EchoNumbers')) != 1 or _integer(r.get('GE_num_echoes')) != 1
            or r.get('GE_complex_component') != 0
            or _integer(r.get('GE_number_of_acquisitions')) != 1
            or _integer(r.get('ImagesInAcquisition')) != phases * len(_OUTPUT_TYPES)
            for r in records)):
        findings.append(finding('cardiac_pc_model_unavailable', 'not_assessed', path,
                                'FastCINE PC completeness needs the original GE single-plane, single-echo phase-contrast profile and consistent declared cardiac/output counts.'))
        return
    expected = phases * len(_OUTPUT_TYPES)
    summary.update(expected_count=expected, expected_spatial_locations=1,
                   expected_cardiac_phases=phases, expected_pc_output_types=list(_OUTPUT_TYPES),
                   expected_count_source=['CardiacNumberOfImages × five verified GE phase-contrast output types, corroborated by ImagesInAcquisition'],
                   grouping='GE cardiac phase and phase-contrast output type')
    labels = [(_integer(r.get('GE_cardiac_phase')), _integer(r.get('GE_vas_collapse')))
              for r in records]
    if any(phase is None or phase > phases or kind not in _OUTPUT_TYPES for phase, kind in labels):
        findings.append(finding('cardiac_pc_grouping_unavailable', 'not_assessed', path,
                                'FastCINE PC requires supported cardiac-phase and output-type identifiers on every image.'))
        return
    try:
        first = records[0]
        orientation = np.asarray(first['ImageOrientationPatient'], dtype=float).reshape(2, 3)
        position = np.asarray(first['ImagePositionPatient'], dtype=float)
        pixels = np.asarray(first['PixelSpacing'], dtype=float)
        rows, columns = _integer(first['Rows']), _integer(first['Columns'])
        frame = first.get('FrameOfReferenceUID')
        if (position.shape != (3,) or pixels.shape != (2,) or not rows or not columns or not frame
                or not np.isfinite(position).all() or not np.isfinite(pixels).all()
                or np.any(pixels <= 0)
                or not np.allclose(orientation @ orientation.T, np.eye(2), atol=1e-5, rtol=0)):
            raise ValueError('Invalid image grid.')
        for record in records:
            other_position = np.asarray(record['ImagePositionPatient'], dtype=float)
            other_pixels = np.asarray(record['PixelSpacing'], dtype=float)
            if (_integer(record['Rows']) != rows or _integer(record['Columns']) != columns
                    or record.get('FrameOfReferenceUID') != frame
                    or other_position.shape != (3,) or other_pixels.shape != (2,)
                    or not np.allclose(np.asarray(record['ImageOrientationPatient']).reshape(2, 3), orientation, atol=1e-5, rtol=0)
                    or not np.allclose(other_position, position, atol=.01, rtol=0)
                    or not np.allclose(other_pixels, pixels, atol=1e-5, rtol=0)):
                raise ValueError('Cardiac outputs do not share one physical image grid.')
    except (KeyError, TypeError, ValueError) as error:
        findings.append(finding('cardiac_pc_geometry_unavailable', 'not_assessed', path,
                                'FastCINE PC completeness requires consistent physical image-plane geometry.', reason=str(error)))
        return
    counts = Counter(labels)
    missing = [(phase, kind) for phase, kind in product(range(1, phases+1), _OUTPUT_TYPES)
               if counts[(phase, kind)] != 1]
    summary.update(observed_spatial_locations=1,
                   observed_cardiac_phases=len({phase for phase, kind in labels}),
                   observed_pc_output_types=sorted({kind for phase, kind in labels}),
                   observed_phase_output_pairs=len(counts))
    if missing:
        findings.append(finding('cardiac_pc_coverage_incomplete', 'review', path,
                                'FastCINE PC requires exactly one image for every declared cardiac phase and each of its five output types.',
                                expected_images=expected, unique_dicom_objects=len(records),
                                missing_or_repeated_phase_outputs=[{'cardiac_phase': phase, 'output_type': kind,
                                                                  'observed_images': counts[(phase, kind)]}
                                                                 for phase, kind in missing]))
