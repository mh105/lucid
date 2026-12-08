"""Count the confirmed GE Dixon MRAC reconstructed component outputs."""
import re

import numpy as np

from .models import finding
from .mr_reformats import _single, _stack, _types


_COMPONENTS = {'water': 'WATER', 'fat': 'FAT', 'inphase': 'IN_PHASE', 'outphase': 'OUT_PHASE'}


def _integer(value):
    try:
        number = int(value)
        return number if number > 0 and number == float(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def check_mrac_component(records, numbers, spatial, findings, summary, path):
    """Return (recognized, spatial context); never infer totals from received files."""
    descriptions = [str(record.get('SeriesDescription', '')).strip().casefold() for record in records]
    matches = [re.match(r'^(water|fat|inphase|outphase):\s*mrac(?:[\s_-]|$)', value)
               for value in descriptions]
    if not any(matches):
        return False, None
    totals = {_integer(record.get('ImagesInAcquisition')) for record in records}
    locations = {_integer(record.get('GE_locations_in_acquisition')) for record in records}
    # Newer exports already declare reconstructed locations per component.
    # Keep their existing spatial model when the four-component total agrees;
    # this is not evidence for doubling that declared per-component count.
    if (spatial is not None and len(set(descriptions)) == 1 and all(matches)
            and locations == {spatial} and totals == {spatial * 4}):
        return False, None
    summary.update(mode='single_volume_mr', count_model='ge_dixon_mrac_component',
                   declared_spatial_locations=spatial)
    component = _COMPONENTS[matches[0][1]] if matches[0] else None
    valid = (len(set(descriptions)) == 1 and all(matches) and spatial is not None
             and locations == {spatial} and totals == {spatial * 8})
    for record in records:
        kind = _types(record)
        component_type = ({'DERIVED', 'DIXON'} <= kind and 'ORIGINAL' not in kind
                          if component in {'WATER', 'FAT'} else
                          {'ORIGINAL', 'OTHER'} <= kind and 'DERIVED' not in kind)
        if (not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                or str(record.get('MRAcquisitionType', '')).upper() != '3D'
                or kind & set(_COMPONENTS.values()) != {component}
                or 'PRIMARY' not in kind or 'REFORMATTED' in kind or 'PROJECTION IMAGE' in kind
                or not component_type):
            valid = False
        if (any(_integer(record.get(field)) != 1 for field in ('EchoNumbers', 'GE_num_echoes'))
                or record.get('GE_complex_component') != 0
                or any(record.get(field) is not None and _integer(record[field]) != 1
                       for field in ('NumberOfTemporalPositions', 'TemporalPositionIdentifier'))):
            valid = False
    acquisitions = {_integer(record.get('AcquisitionNumber')) for record in records}
    if None in acquisitions or len(acquisitions) != 1:
        valid = False
    try:
        sampling = np.asarray([float(_single(records, field)) for field in ('EchoTime', 'RepetitionTime')])
        valid = valid and np.isfinite(sampling).all() and np.all(sampling > 0)
    except (TypeError, ValueError):
        valid = False
    if not _single(records, 'FrameOfReferenceUID'):
        valid = False
    if not valid:
        findings.append(finding('mrac_output_model_unavailable', 'not_assessed', path,
                                'Dixon MRAC completeness requires the confirmed GE 3D component metadata and a consistent four-component, 2x reconstructed output prescription.'))
        return True, None
    expected = spatial * 2
    summary.update(expected_count=expected, expected_spatial_locations=expected,
                   expected_count_source=['GE acquisition locations × 2 reconstructed planes, corroborated by ImagesInAcquisition ÷ 4 Dixon components'],
                   acquisition_output_total=spatial * 8, dixon_component=component,
                   declared_output_components=4, observed_volumes=1,
                   grouping='single Dixon component and physical plane position')
    try:
        axes, _, planes, step, thickness = _stack(records)
        if not np.isclose(thickness, step * 2, atol=.01, rtol=0):
            raise ValueError('Slice thickness is not twice the reconstructed plane spacing.')
    except (KeyError, TypeError, ValueError, IndexError) as error:
        findings.append(finding('mrac_geometry_unavailable', 'not_assessed', path,
                                'Dixon MRAC needs one regular reconstructed physical plane per component image.',
                                reason=str(error)))
        return True, None
    summary['observed_spatial_locations'] = len(planes)
    if numbers is not None and max(numbers) <= expected:
        summary['terminal_image_present'] = expected in numbers
    if len(records) != expected:
        findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                'Dixon MRAC component coverage differs from the declared reconstructed output count.',
                                expected_locations=expected, observed_locations=len(planes), unique_dicom_objects=len(records)))
    positions = np.asarray([record['ImagePositionPatient'] for record in records], dtype=float) @ axes[2]
    order = {plane: index for index, plane in enumerate(sorted(positions))}
    return True, ([0] * len(records), [order[plane] for plane in positions], expected)
