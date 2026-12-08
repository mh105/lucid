"""Reconstructed-plane dimensions for verified original GE 3D profiles."""
import re

import numpy as np

from .models import finding
from .mr_reformats import _single, _stack, _types
from .mrac import _integer


_PROFILES = {'sag cube t2', 'ax 1 slab hr aif', 'ax 1 slab hr aif pet', 'ax 1 slab hr aif neck'}


def check_interpolated_mr(records, numbers, spatial, findings, summary, path):
    """Recognize only the verified 2x through-plane reconstruction profiles."""
    names = {re.sub(r'[\s_-]+', ' ', str(record.get('SeriesDescription', '')).strip()).casefold()
             for record in records}
    if not names & _PROFILES:
        return False, None
    locations = {_integer(record.get('GE_locations_in_acquisition')) for record in records}
    totals = {_integer(record.get('ImagesInAcquisition')) for record in records}
    # AIF families can already report reconstructed locations. Their family
    # total also includes projection images, but cannot be smaller than an
    # original volume reconstructed from twice these declared locations.
    if (spatial is not None and len(names) == 1 and names != {'sag cube t2'}
            and locations == {spatial} and len(totals) == 1 and None not in totals
            and spatial <= next(iter(totals)) < spatial * 2):
        return False, None
    interpolated = False
    for record in records:
        try:
            step, thickness = float(record['SpacingBetweenSlices']), float(record['SliceThickness'])
            interpolated = interpolated or step > .02 and np.isclose(thickness, 2 * step, atol=.01, rtol=0)
        except (KeyError, TypeError, ValueError):
            pass
    if names == {'sag cube t2'} and spatial is not None:
        interpolated = interpolated or any(_integer(record.get('ImagesInAcquisition')) == spatial * 2
                                          for record in records)
    # The same AIF name also appears on ordinary, non-interpolated volumes.
    # A label or missing legacy metadata alone does not select this model.
    if not interpolated:
        return False, None
    summary.update(mode='single_volume_mr', count_model='ge_2x_reconstructed_spatial_output',
                   declared_spatial_locations=spatial)
    valid = len(names) == 1 and spatial is not None
    valid = valid and locations == {spatial}
    for record in records:
        if (not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                or str(record.get('MRAcquisitionType', '')).upper() != '3D'
                or _types(record) != {'ORIGINAL', 'PRIMARY', 'OTHER'}
                or any(_integer(record.get(field)) != 1 for field in ('EchoNumbers', 'GE_num_echoes'))
                or record.get('GE_complex_component') != 0
                or any(record.get(field) is not None and _integer(record[field]) != 1
                       for field in ('NumberOfTemporalPositions', 'TemporalPositionIdentifier'))):
            valid = False
    acquisitions = {_integer(record.get('AcquisitionNumber')) for record in records}
    if None in acquisitions or len(acquisitions) != 1 or not _single(records, 'FrameOfReferenceUID'):
        valid = False
    try:
        sampling = np.asarray([float(_single(records, field)) for field in ('EchoTime', 'RepetitionTime')])
        valid = valid and np.isfinite(sampling).all() and np.all(sampling > 0)
    except (TypeError, ValueError):
        valid = False
    # AIF's acquisition-family total includes derived projection outputs, so
    # it cannot supply this original volume's expected reconstructed count.
    if names == {'sag cube t2'}:
        totals = {_integer(record.get('ImagesInAcquisition')) for record in records}
        valid = valid and spatial is not None and totals == {spatial * 2}
    if not valid:
        findings.append(finding('reconstructed_spatial_model_unavailable', 'not_assessed', path,
                                'Reconstructed spatial completeness needs the confirmed original GE 3D, single-echo magnitude profile and consistent acquisition metadata.'))
        return True, None
    expected = spatial * 2
    summary.update(expected_count=expected, expected_spatial_locations=expected, observed_volumes=1,
                   expected_count_source=['GE acquisition locations × 2 reconstructed planes, corroborated by slice thickness and physical plane spacing'],
                   grouping='single original volume and reconstructed physical plane position')
    try:
        axes, _, planes, step, thickness = _stack(records)
        if not np.isclose(thickness, 2 * step, atol=.01, rtol=0):
            raise ValueError('Slice thickness is not twice the reconstructed physical plane spacing.')
    except (KeyError, TypeError, ValueError, IndexError) as error:
        findings.append(finding('reconstructed_spatial_geometry_unavailable', 'not_assessed', path,
                                'Reconstructed spatial completeness needs a regular 2x reconstructed physical image grid.',
                                reason=str(error)))
        return True, None
    summary.update(observed_spatial_locations=len(planes), reconstructed_plane_spacing_mm=step,
                   slice_thickness_mm=thickness)
    if numbers is not None and max(numbers) <= expected:
        summary['terminal_image_present'] = expected in numbers
    if len(records) != expected:
        findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                'Original MR reconstructed coverage differs from the declared reconstructed spatial dimensions.',
                                expected_locations=expected, observed_locations=len(planes), unique_dicom_objects=len(records)))
    positions = np.asarray([record['ImagePositionPatient'] for record in records], dtype=float) @ axes[2]
    order = {plane: index for index, plane in enumerate(sorted(positions))}
    return True, ([0] * len(records), [order[plane] for plane in positions], expected)
