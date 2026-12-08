"""Sequence-specific completeness checks on classic single-frame DICOMs.

GE ImagesInSeries is intentionally informational only. Spatial locations,
observed geometry, and standard temporal/PET dimensions govern these checks.
"""
from collections import Counter, defaultdict
import re

import numpy as np

from .models import finding
from .amri import amri_temporal_count, validate_amri_grid
from .derived_mr import is_mip_projection, is_pasted_localizer, validate_derived_geometry
from .exam_rules import (suppress_incomplete_multiband_interleaving,
                         suppress_interleaved_diffusion_early_stop)
from .missing import consolidate_missing, consolidate_pet_missing
from .policy import automatic_pet_completeness_exemption
from .qsm import ge_qsm_groups


_DERIVED_CBF_NAMES = {'(cbf) easl llld pld4 ld3', '(color cbf) easl llld pld4 ld3'}
_SOURCE_DIFFUSION_NAME = 'source: dti_108_7s_2thick_2space_dl'


def _cbf_map_candidate(records):
    names = {str(r.get('SeriesDescription', '')).strip().casefold() for r in records}
    # Legacy maps omit the parent ASL technique fields, sometimes with all GE
    # dimensions removed. Their existing spatial/derived-unknown models apply.
    return bool(names & _DERIVED_CBF_NAMES) and any(
        r.get('GE_asl_technique') is not None or r.get('GE_asl_technique_description') is not None
        for r in records)
from .mrac import check_mrac_component
from .interpolated_mr import check_interpolated_mr
from .delenc_asl import check_delenc_asl, check_delenc_composite
from .cardiac_pc import check_cardiac_pc
from .b1_map import check_b1_map


def _status(findings):
    levels = {item.severity for item in findings}
    return 'failed' if 'error' in levels else 'needs_review' if 'review' in levels else 'not_assessed' if 'not_assessed' in levels else 'passed'


def _positive(value):
    try:
        number = int(value)
        return number if number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _declared(records, key, findings, path):
    values = {_positive(record.get(key)) for record in records}
    values.discard(None)
    if len(values) > 1:
        findings.append(finding('expected_counts_inconsistent', 'review', path,
                                f'{key} is inconsistent within the series.', field=key, values=sorted(values)))
    return next(iter(values)) if len(values) == 1 else None


def _gaps(numbers, start, end):
    count, intervals, previous = 0, [], start - 1
    for number in sorted({n for n in numbers if start <= n <= end}) + [end + 1]:
        if number > previous + 1:
            count += number - previous - 1
            if len(intervals) < 200:
                intervals.append([previous + 1, number - 1])
        previous = number
    return count, intervals


def _geometry(records):
    """Assign stable spatial-location IDs using physical plane positions."""
    try:
        orientation = np.asarray(records[0]['ImageOrientationPatient'], dtype=float)
        if orientation.shape != (6,) or not np.all(np.isfinite(orientation)):
            raise ValueError('Invalid ImageOrientationPatient.')
        normal = np.cross(orientation[:3], orientation[3:])
        length = np.linalg.norm(normal)
        if length < .99 or length > 1.01:
            raise ValueError('Invalid image-plane orientation vectors.')
        normal /= length
        projections, orientations, positions = [], set(), {}
        for record in records:
            position = np.asarray(record['ImagePositionPatient'], dtype=float)
            direction = np.asarray(record['ImageOrientationPatient'], dtype=float)
            if position.shape != (3,) or direction.shape != (6,):
                raise ValueError('Invalid image-plane geometry.')
            position_key, direction_key = position.tobytes(), direction.tobytes()
            projection = positions.get(position_key)
            if projection is None and not np.all(np.isfinite(position)):
                raise ValueError('Invalid image-plane geometry.')
            # Dynamic/echo volumes repeat geometry. Reuse only byte-identical
            # float64 values; every distinct value retains the same checks and
            # arithmetic, including the original tolerance boundary behavior.
            if direction_key not in orientations:
                other = np.cross(direction[:3], direction[3:])
                other_length = np.linalg.norm(other)
                if not np.isfinite(other_length) or other_length < .99 or other_length > 1.01:
                    raise ValueError('Invalid image-plane orientation vectors.')
                if abs(np.dot(normal, other / other_length)) < 1 - 1e-5:
                    raise ValueError('Image planes are not parallel within this series.')
                orientations.add(direction_key)
            if projection is None:
                projection = float(np.dot(position, normal))
                positions[position_key] = projection
            projections.append(projection)
        centres, locations = [], [None] * len(records)
        for index in sorted(range(len(projections)), key=projections.__getitem__):
            value = projections[index]
            if not centres or abs(value - centres[-1]) > .01:
                centres.append(value)
            locations[index] = len(centres) - 1
        return locations, centres, None
    except (KeyError, TypeError, ValueError, IndexError) as error:
        return None, None, str(error)


def _volume_groups(records, locations, spatial_count, numbers):
    """Use explicit volume IDs or a geometry-verified GE numbering cycle."""
    temporal = [record.get('TemporalPositionIdentifier') for record in records]
    echoes = [record.get('EchoNumbers') for record in records]
    echo_varies = all(value is not None for value in echoes) and len(set(map(str, echoes))) > 1
    if all(value is not None for value in temporal):
        labels = [(str(value), str(echoes[i]) if echo_varies else '') for i, value in enumerate(temporal)]
        groups = defaultdict(list)
        for label, location in zip(labels, locations):
            groups[label].append(location)
        if all(len(group) == len(set(group)) for group in groups.values()):
            return labels, 'TemporalPositionIdentifier' + (' + EchoNumbers' if echo_varies else '')
    # AcquisitionNumber is not intrinsically a volume index: accept its groups
    # only when geometry demonstrates one image per location in a full group.
    keys = ['AcquisitionNumber'] + (['EchoNumbers'] if echo_varies else [])
    for key in keys:
        values = [record.get(key) for record in records]
        if not all(value is not None for value in values) or len(set(map(str, values))) < 2:
            continue
        groups = defaultdict(list)
        labels = [str(value) for value in values]
        if key == 'AcquisitionNumber' and echo_varies:
            labels = [(label, str(echoes[i])) for i, label in enumerate(labels)]
        for label, location in zip(labels, locations):
            groups[label].append(location)
        if ((key == 'EchoNumbers' or any(len(set(group)) == spatial_count for group in groups.values()))
                and all(len(group) == len(set(group)) for group in groups.values())):
            return labels, key + (' + EchoNumbers' if key == 'AcquisitionNumber' and echo_varies else '')
    if numbers is not None and spatial_count:
        offsets, reverse = {}, {}
        for number, location in zip(numbers, locations):
            offset = (number - 1) % spatial_count
            if offset in offsets and offsets[offset] != location:
                break
            if location in reverse and reverse[location] != offset:
                break
            offsets[offset], reverse[location] = location, offset
        else:
            return [(number - 1) // spatial_count + 1 for number in numbers], 'geometry-verified InstanceNumber cycle'
    return None, None


def _localizer(records, numbers, spatial, originals, findings, summary, path):
    summary['mode'] = 'localizer_mr'
    temporal_ids = {str(r['TemporalPositionIdentifier']) for r in records
                    if r.get('TemporalPositionIdentifier') is not None}
    if (not originals or len(temporal_ids) > 1
            or any(str(r.get('MRAcquisitionType', '')).upper() != '2D'
                   or _positive(r.get('EchoNumbers')) != 1
                   or r.get('GE_num_echoes') is not None and _positive(r['GE_num_echoes']) != 1
                   or r.get('NumberOfTemporalPositions') is not None and _positive(r['NumberOfTemporalPositions']) != 1
                   for r in records)):
        findings.append(finding('localizer_model_unavailable', 'not_assessed', path,
                                'Localizer completeness currently supports original 2D, single-echo, single-timepoint images.'))
        return
    missing = sum(_positive(r.get('GE_locations_in_acquisition')) is None for r in records)
    if spatial is None or missing:
        findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                'Localizer completeness requires a consistent acquisition-location total on every image.',
                                missing_count_headers=missing))
        return
    groups = []
    try:
        for record in records:
            direction = np.asarray(record['ImageOrientationPatient'], dtype=float)
            if direction.shape != (6,) or not np.all(np.isfinite(direction)):
                raise ValueError('Invalid ImageOrientationPatient.')
            normal = np.cross(direction[:3], direction[3:])
            length = np.linalg.norm(normal)
            if length < .99 or length > 1.01:
                raise ValueError('Invalid image-plane orientation vectors.')
            normal /= length
            group = next((group for axis, group in groups
                          if abs(np.dot(axis, normal)) >= 1 - 1e-5), None)
            if group is None:
                group = []
                groups.append((normal, group))
            group.append(record)
    except (KeyError, TypeError, ValueError) as error:
        findings.append(finding('spatial_geometry_unavailable', 'not_assessed', path,
                                'Localizer completeness needs valid geometry within each orientation group.', reason=str(error)))
        return
    coverage, plane_locations = [], {}
    for group_number, (normal, group) in enumerate(groups):
        locations, centres, error = _geometry(group)
        if error:
            findings.append(finding('spatial_geometry_unavailable', 'not_assessed', path,
                                    'Localizer completeness needs valid geometry within each orientation group.', reason=error))
            return
        coverage.append({'normal': normal.tolist(), 'dicom_objects': len(group),
                         'observed_spatial_locations': len(centres)})
        plane_locations.update((id(record), (group_number, location))
                               for record, location in zip(group, locations))
    observed = sum(group['observed_spatial_locations'] for group in coverage)
    summary.update(expected_count=spatial,
                   expected_count_source=['GE Locations in Acquisition (0021,104F), single-set 2D localizer'],
                   grouping='orientation and physical plane position', orientation_group_count=len(groups),
                   orientation_groups=coverage, observed_spatial_locations=observed)
    if numbers is not None and max(numbers) <= spatial:
        summary['terminal_image_present'] = spatial in numbers
    if len(records) != spatial or observed != spatial:
        findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                'Localizer image and distinct-plane counts differ from the declared acquisition-location total.',
                                expected_locations=spatial, observed_locations=observed,
                                unique_dicom_objects=len(records)))
    return [0] * len(records), [plane_locations[id(record)] for record in records], spatial


def _coil_calibration(records, numbers, spatial, originals, findings, summary, path):
    """Check the confirmed GE body/head-coil, 2x reconstructed calibration profile."""
    summary.update(mode='coil_calibration_mr', count_model='ge_two_coil_calibration',
                   declared_spatial_locations=spatial)
    total = _declared(records, 'ImagesInAcquisition', findings, path)
    # These are declared output dimensions, independent of the received count.
    # GE ImagesInSeries remains informational; it is not an expected total.
    valid_counts = spatial is not None and total == 4 * spatial
    for field in ('GE_locations_in_acquisition', 'ImagesInAcquisition'):
        valid_counts = valid_counts and all(
            _positive(r.get(field)) is not None and _positive(r[field]) == float(r[field])
            for r in records)
    if (not valid_counts or not originals
            or any(not str(r.get('Manufacturer', '')).upper().startswith('GE ')
                   or str(r.get('MRAcquisitionType', '')).upper() != '3D'
                   or 'DERIVED' in str(r.get('ImageType') or ()).upper()
                   or _positive(r.get('EchoNumbers')) != 1
                   or _positive(r.get('GE_num_echoes')) != 1
                   or r.get('GE_complex_component') != 0
                   or _positive(r.get('AcquisitionNumber')) != 1
                   or any(r.get(field) is not None and _positive(r[field]) != 1
                          for field in ('TemporalPositionIdentifier', 'NumberOfTemporalPositions'))
                   for r in records)):
        findings.append(finding('calibration_model_unavailable', 'not_assessed', path,
                                'Coil calibration needs the original GE 3D, single-echo magnitude profile with a consistent declared two-coil reconstructed output total.'))
        return
    expected = total // 2
    summary.update(expected_count=total, expected_spatial_locations=expected,
                   expected_count_source=['ImagesInAcquisition (0020,1002), two-coil GE calibration with 2x reconstructed acquisition locations'],
                   expected_coils=['BODY', 'RM:8HRBrain'], expected_volumes=2,
                   grouping='ReceiveCoilName and physical plane position')
    coils = [str(r.get('ReceiveCoilName', '')).strip().upper() for r in records]
    if any(coil not in {'BODY', 'RM:8HRBRAIN'} for coil in coils):
        findings.append(finding('calibration_model_unavailable', 'not_assessed', path,
                                'Coil calibration requires BODY or RM:8HRBrain ReceiveCoilName on every image.'))
        return
    locations, centres, error = _geometry(records)
    try:
        if error:
            raise ValueError(error)
        first = records[0]
        orientation = np.asarray(first['ImageOrientationPatient'], dtype=float).reshape(2, 3)
        if not np.allclose(orientation @ orientation.T, np.eye(2), atol=1e-5, rtol=0):
            raise ValueError('Invalid orthonormal image orientation.')
        grid = np.asarray([first['Rows'], first['Columns'], *first['PixelSpacing']], dtype=float)
        if grid.shape != (4,) or not np.all(np.isfinite(grid)) or np.any(grid <= 0):
            raise ValueError('Invalid image grid.')
        origin = orientation @ np.asarray(first['ImagePositionPatient'], dtype=float)
        step = float(first['SpacingBetweenSlices'])
        if not np.isfinite(step) or step <= .02:
            raise ValueError('Unsupported reconstructed plane spacing.')
        frame = str(first.get('FrameOfReferenceUID') or '').strip()
        if not frame:
            raise ValueError('FrameOfReferenceUID is required.')
        for record in records:
            direction = np.asarray(record['ImageOrientationPatient'], dtype=float).reshape(2, 3)
            position = np.asarray(record['ImagePositionPatient'], dtype=float)
            other_grid = np.asarray([record['Rows'], record['Columns'], *record['PixelSpacing']], dtype=float)
            if (not np.allclose(direction, orientation, atol=1e-5, rtol=0)
                    or other_grid.shape != (4,) or not np.allclose(other_grid, grid, atol=1e-5, rtol=0)
                    or not np.allclose(orientation @ position, origin, atol=.01, rtol=0)
                    or not np.isclose(float(record['SpacingBetweenSlices']), step, atol=.01, rtol=0)
                    or not np.isclose(float(record['SliceThickness']), 2 * step, atol=.01, rtol=0)
                    or str(record.get('FrameOfReferenceUID') or '').strip() != frame):
                raise ValueError('Coil images do not share a consistent reconstructed grid.')
        if len(centres) > 1 and not np.allclose(np.diff(centres), step, atol=.01, rtol=0):
            raise ValueError('Physical plane spacing differs from the declared reconstructed spacing.')
    except (KeyError, TypeError, ValueError) as error:
        findings.append(finding('calibration_geometry_unavailable', 'not_assessed', path,
                                'Coil calibration needs matching physical image grids and regular reconstructed plane spacing.',
                                reason=str(error)))
        return
    groups = {coil: [location for label, location in zip(coils, locations) if label == coil]
              for coil in ('BODY', 'RM:8HRBRAIN')}
    coverage = [{'receive_coil': coil, 'dicom_objects': len(values),
                 'observed_spatial_locations': len(set(values)), 'expected_locations': expected}
                for coil, values in groups.items()]
    incomplete = [group for group in coverage
                  if group['dicom_objects'] != expected or group['observed_spatial_locations'] != expected]
    summary.update(observed_spatial_locations=len(centres),
                   observed_volumes=sum(bool(values) for values in groups.values()),
                   coil_groups=coverage, incomplete_volumes=incomplete)
    if numbers is not None and max(numbers) <= total:
        summary['terminal_image_present'] = total in numbers
    if incomplete or set(groups['BODY']) != set(groups['RM:8HRBRAIN']):
        findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                'Coil calibration requires one image at every declared reconstructed plane for each of the two receive coils.',
                                expected_images=total, expected_locations_per_coil=expected, coil_groups=coverage))
    return coils, locations, expected


def _ge_mr_output_model(records, spatial, originals, findings, summary, path):
    """Return a validated GE output total and optional per-pass volume labels."""
    def declared(key):
        total = _declared(records, key, findings, path)
        missing = sum(_positive(record.get(key)) is None
                      or _positive(record[key]) != float(record[key]) for record in records)
        if missing or total is None:
            findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                    f'The GE output model requires a consistent positive {key} on every image.',
                                    field=key, missing_images=missing))
            return None
        return total

    descriptions = {str(r.get('SeriesDescription', '')).strip().casefold() for r in records}
    if _cbf_map_candidate(records):
        summary['count_model'] = 'ge_derived_asl_cbf_map'
        locations = declared('GE_locations_in_acquisition')
        total = declared('ImagesInAcquisition')
        valid = len(descriptions) == 1 and locations is not None and total == 2 * locations
        for record in records:
            kind = record.get('ImageType') or ()
            kind = {str(value).strip().upper() for value in
                    (kind.split('\\') if isinstance(kind, str) else kind)}
            valid = valid and kind == {'DERIVED', 'PRIMARY', 'ASL', 'PERFUSION_ASL'}
            valid = valid and str(record.get('Manufacturer', '')).upper().startswith('GE ')
            valid = valid and str(record.get('MRAcquisitionType', '')).upper() == '3D'
            valid = valid and record.get('GE_asl_technique') == 'PSEUDOCONTINUOUS'
            valid = valid and record.get('GE_asl_technique_description') == '3D pulsed continuous ASL technique'
            valid = valid and all(record.get(key) == value for key, value in (
                ('GE_number_of_acquisitions', 2), ('AcquisitionNumber', 2),
                ('EchoNumbers', 1), ('GE_num_echoes', 1), ('GE_complex_component', 2)))
            valid = valid and all(record.get(key) is None or record[key] == 1
                                  for key in ('TemporalPositionIdentifier', 'NumberOfTemporalPositions'))
        if not valid:
            findings.append(finding('asl_output_model_unavailable', 'not_assessed', path,
                                    'Derived CBF-map completeness requires the verified single-volume GE ASL map profile.'))
            return None, [], None
        return locations, ['GE Locations in Acquisition, single derived CBF map'], None

    if not all(str(record.get('Manufacturer', '')).upper().startswith('GE ') for record in records):
        return None

    pairs = {
        ('PSEUDOCONTINUOUS', '3D pulsed continuous ASL technique'): 'PW',
        ('CONTINUOUS', '3D continuous ASL technique'): 'PD',
    }
    labels = [pairs.get((record.get('GE_asl_technique'), record.get('GE_asl_technique_description')))
              for record in records]
    image_types = []
    for record in records:
        value = record.get('ImageType') or ()
        image_types.append(set(value.split('\\') if isinstance(value, str) else value))
    valid_passes = [label == 'PW' and {'DERIVED', 'PERFUSION_ASL'} <= kind
                    or label == 'PD' and 'ORIGINAL' in kind
                    for label, kind in zip(labels, image_types)]
    if any(valid_passes) and all('ASL' in kind and str(record.get('MRAcquisitionType', '')).upper() == '3D'
                                 for record, kind in zip(records, image_types)):
        summary['count_model'] = 'ge_product_asl_two_pass'
        if not all(valid_passes):
            findings.append(finding('asl_output_model_unavailable', 'not_assessed', path,
                                    'GE product ASL needs the documented PW/PD technique and image-type metadata on every image.'))
            return None, [], None
        acquisitions = declared('GE_number_of_acquisitions')
        if acquisitions != 2:
            findings.append(finding('asl_output_model_unavailable', 'not_assessed', path,
                                    'The GE product ASL model requires two declared output passes.',
                                    declared_acquisitions=acquisitions))
            return None, [], None
        return spatial * 2, ['GE product 3D ASL PW + PD passes × Locations in Acquisition'], labels

    if not originals or not all(str(record.get('MRAcquisitionType', '')).upper() == '2D'
                                and _positive(record.get('EchoNumbers')) == 1
                                and _positive(record.get('GE_num_echoes', 1)) == 1 for record in records):
        return None
    kinds = {_positive(record.get('GE_diffusion_type')) for record in records}
    families = {2: {4, 14}, 7: {14, 15}, 16: {14, 16}}
    if len(kinds) != 1 or next(iter(kinds)) not in families:
        return None
    kind = next(iter(kinds))
    if not all(_positive(record.get('GE_vas_collapse')) in families[kind] for record in records):
        findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                'The GE diffusion output model needs supported image-type flags on every image.'))
        return None, [], None
    if kind == 16:
        for record in records:
            version = record.get('SoftwareVersions') or ()
            version = version[0] if isinstance(version, (list, tuple)) and version else str(version).split('\\')[0]
            match = re.match(r'^(\d+)', str(version))
            if match is None or int(match.group(1)) < 10:
                findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                        'The GE direction/b0 count model requires a recognized modern software release.'))
                return None, [], None
        if all(re.match(r'^REV[_\s-]+POL(?:[:_\s-]|$)', str(record.get('SeriesDescription', '')).strip(), re.I)
               and str(record.get('RectilinearPhaseEncodeReordering', '')).upper() == 'REVERSE_LINEAR'
               and _positive(record.get('GE_vas_collapse')) == 14
               and record.get('GE_bvalue') == 0 for record in records):
            # These reference outputs inherit the parent DTI prescription.
            # Check received spatial volumes without inventing their planned total.
            summary['count_model'] = 'ge_reverse_polarity_b0_reference'
            return None, [], None
        summary['count_model'] = 'ge_prescribed_diffusion_dimensions'
        directions = declared('GE_diffusion_directions')
        source_output = all(
            str(r.get('SeriesDescription', '')).strip().casefold() == _SOURCE_DIFFUSION_NAME
            and 'DIFFUSION' in (r.get('ImageType') or ())
            and r.get('GE_diffusion_b0_volumes') == 0 for r in records)
        if source_output and directions == 108:
            if any('DERIVED' in str(r.get('ImageType') or ()).upper() for r in records):
                findings.append(finding('source_diffusion_model_unavailable', 'not_assessed', path,
                                        'The declared SOURCE diffusion output model requires original acquisition images.'))
                return None, [], None
            total = declared('ImagesInAcquisition')
            locations = declared('GE_locations_in_acquisition')
            flags = {r.get('GE_vas_collapse') for r in records}
            if (locations == spatial and total == spatial * (directions + 1)
                    and flags and flags <= {14, 16} and all(
                        r.get('GE_bvalue') == 0 if r.get('GE_vas_collapse') == 14
                        else isinstance(r.get('GE_bvalue'), (int, float))
                        and np.isfinite(r['GE_bvalue']) and r['GE_bvalue'] > 0
                        for r in records)):
                summary['count_model'] = 'ge_source_diffusion_declared_output'
                return total, ['ImagesInAcquisition, full original GE SOURCE diffusion output corroborated by declared directions and received b0/diffusion image types'], None
        b0 = declared('GE_diffusion_b0_volumes')
        if directions is None or b0 is None:
            return None, [], None
        total = spatial * (directions + b0)
        return total, ['GE Locations in Acquisition × (diffusion directions (0019,10E0) + b0 volumes (0019,10DF))'], None

    # For full original diffusion outputs, this is a declared exported-image
    # total, not proof that the prescribed acquisition finished. Do not use the
    # inherited field on derived maps or projection/other modality outputs.
    summary['count_model'] = 'ge_diffusion_declared_acquisition_output'
    total = declared('ImagesInAcquisition')
    if total is not None and total % spatial:
        findings.append(finding('expected_counts_inconsistent', 'review', path,
                                'The declared diffusion output total is not divisible by its spatial count.',
                                ImagesInAcquisition=total, spatial_locations=spatial))
        return None, [], None
    return total, ['ImagesInAcquisition (0020,1002), full original GE diffusion output'], None


def _mr(records, numbers, findings, summary, path):
    spatial = _declared(records, 'GE_locations_in_acquisition', findings, path)
    temporal = _declared(records, 'NumberOfTemporalPositions', findings, path)
    summary.update(mode='mr_unclassified', expected_spatial_locations=spatial,
                   expected_temporal_positions=temporal)
    projections, originals = True, True
    for record in records:
        image_type = record.get('ImageType') or ()
        if isinstance(image_type, str):
            image_type = image_type.split('\\')
        image_type = {str(value).strip().upper() for value in image_type}
        projections = projections and {'DERIVED', 'PROJECTION IMAGE'} <= image_type
        originals = originals and 'ORIGINAL' in image_type
    descriptions = {re.sub(r'[\s_-]+', ' ', str(record.get('SeriesDescription', '')).strip()).casefold()
                    for record in records}
    if descriptions & {'(per del, mean pw, ref) easl delenc 3pld vascrush'}:
        if descriptions != {'(per del, mean pw, ref) easl delenc 3pld vascrush'}:
            findings.append(finding('delenc_composite_model_unavailable', 'not_assessed', path,
                                    'DelEnc composite completeness requires a consistent supported recipe description.'))
            return
        return check_delenc_composite(records, spatial, findings, summary, path)
    if 'b1 map' in descriptions:
        if descriptions != {'b1 map'}:
            findings.append(finding('b1_map_model_unavailable', 'not_assessed', path,
                                    'B1 MAP requires a consistent series description.'))
            return
        return check_b1_map(records, findings, summary, path)
    if descriptions & {'easl delenc 3pld vascrush'}:
        if descriptions != {'easl delenc 3pld vascrush'}:
            findings.append(finding('delenc_asl_model_unavailable', 'not_assessed', path,
                                    'Raw DelEnc ASL requires a consistent series description.'))
            return
        return check_delenc_asl(records, spatial, findings, summary, path)
    cbf_model = None
    if _cbf_map_candidate(records):
        cbf_model = _ge_mr_output_model(records, spatial, originals, findings, summary, path)
        if cbf_model is None or cbf_model[0] is None:
            return
    source_model = None
    source_names = {str(r.get('SeriesDescription', '')).strip().casefold() for r in records}
    if _SOURCE_DIFFUSION_NAME in source_names:
        if spatial is None or source_names != {_SOURCE_DIFFUSION_NAME} or any(
                r.get('GE_diffusion_type') != 16 or _positive(r.get('GE_num_echoes')) != 1
                for r in records):
            findings.append(finding('source_diffusion_model_unavailable', 'not_assessed', path,
                                    'SOURCE diffusion completeness requires its verified original single-echo GE diffusion profile.'))
            return
        source_model = _ge_mr_output_model(records, spatial, originals, findings, summary, path)
        if source_model is None or source_model[0] is None:
            if not findings:
                findings.append(finding('source_diffusion_model_unavailable', 'not_assessed', path,
                                        'SOURCE diffusion completeness requires a corroborated declared original output total.'))
            return
        if any(r.get('NumberOfTemporalPositions') is not None
               and _positive(r['NumberOfTemporalPositions']) != source_model[0] // spatial
               for r in records):
            findings.append(finding('expected_counts_inconsistent', 'review', path,
                                    'SOURCE diffusion temporal dimensions conflict with the declared image total.'))
            return
    if descriptions & {'fastcine pc 1', 'fastcine pc 2'}:
        if len(descriptions) != 1:
            findings.append(finding('cardiac_pc_model_unavailable', 'not_assessed', path,
                                    'FastCINE PC requires a consistent series description.'))
            return
        return check_cardiac_pc(records, findings, summary, path)
    amri = bool(descriptions & {'amri anatomy'})
    if amri:
        if descriptions != {'amri anatomy'}:
            findings.append(finding('amri_model_unavailable', 'not_assessed', path,
                                    'aMRI Anatomy requires a consistent series description.'))
            return
        temporal = amri_temporal_count(records, spatial, findings, summary, path)
        if temporal is None:
            return
    if descriptions & {'asset cal', 'cal rm:8hrbrain', 'calibration scan'}:
        if len(descriptions) != 1:
            findings.append(finding('calibration_model_unavailable', 'not_assessed', path,
                                    'Coil calibration requires a consistent series description.'))
            return
        return _coil_calibration(records, numbers, spatial, originals, findings, summary, path)
    mrac, context = check_mrac_component(records, numbers, spatial, findings, summary, path)
    if mrac:
        return context
    interpolated, context = check_interpolated_mr(records, numbers, spatial, findings, summary, path)
    if interpolated:
        return context
    mip, pasted = is_mip_projection(records), is_pasted_localizer(records)
    if projections or mip or pasted:
        summary.update(mode='derived_mr_composite' if pasted else 'derived_mr_projection', declared_spatial_locations=spatial,
                       expected_spatial_locations=None)
        if mip or pasted:
            summary['derived_output_type'] = 'pasted_wb_localizer' if pasted else 'rotating_mip'
            validate_derived_geometry(records, findings, path)
        findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                'Acquisition spatial counts do not establish the number of derived projection or composite images.'))
        return
    if descriptions in ({'3 plane localizer'}, {'hv 3ploc reference'}, {'3plane loc ssfse'}, {'station 1'}):
        return _localizer(records, numbers, spatial, originals, findings, summary, path)
    locations, centres, error = _geometry(records)
    if error:
        findings.append(finding('spatial_geometry_unavailable', 'not_assessed', path,
                                'MR volume completeness needs consistent physical image-plane geometry.', reason=error))
        return
    observed_spatial = len(centres)
    if amri and not validate_amri_grid(records, centres, spatial, findings, path):
        return
    summary['observed_spatial_locations'] = observed_spatial
    repeated_positions = observed_spatial < len(records)
    temporal_ids = {str(r['TemporalPositionIdentifier']) for r in records if r.get('TemporalPositionIdentifier') is not None}
    echoes = {str(r['EchoNumbers']) for r in records if r.get('EchoNumbers') is not None}
    multiple = repeated_positions or len(temporal_ids) > 1 or len(echoes) > 1 or (temporal is not None and temporal > 1)
    summary['mode'] = 'multi_volume_mr' if multiple else 'single_volume_mr'
    zte = all(re.match(r'^ZTE[\s_-]+MRAC(?:[\s_]|$)', str(record.get('SeriesDescription', '')).strip(), re.I)
              for record in records)
    if zte:
        summary.update(count_model='ge_zte_declared_acquisition_output', declared_spatial_locations=spatial,
                       expected_spatial_locations=None)
        if (not originals or len(temporal_ids) > 1
                or any(not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                       or str(record.get('MRAcquisitionType', '')).upper() != '3D'
                       or _positive(record.get('EchoNumbers')) != 1
                       or _positive(record.get('GE_num_echoes', 1)) != 1
                       or record.get('NumberOfTemporalPositions') is not None
                       and _positive(record['NumberOfTemporalPositions']) != 1 for record in records)):
            findings.append(finding('spatial_count_model_unavailable', 'not_assessed', path,
                                    'The ZTE-MRAC output model supports original GE 3D, single-echo, single-timepoint images.'))
            return
        total = _declared(records, 'ImagesInAcquisition', findings, path)
        invalid = sum(_positive(record.get('ImagesInAcquisition')) is None
                      or _positive(record['ImagesInAcquisition']) != float(record['ImagesInAcquisition'])
                      for record in records)
        if total is None or invalid:
            findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                    'ZTE-MRAC requires a consistent positive integer ImagesInAcquisition on every image.',
                                    field='ImagesInAcquisition', missing_or_invalid_images=invalid))
            return
        # This is the declared reconstruction/export total, not the prescribed
        # acquisition locations or a fixed correction to that field.
        spatial, multiple = total, False
        summary.update(expected_spatial_locations=total, mode='single_volume_mr')
    if spatial is None:
        findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                'MR spatial count is unavailable; observed positions cannot establish missing end slices.'))
        return
    qsm_model = ge_qsm_groups(records, locations, spatial, findings, summary, path)
    if qsm_model is not None and qsm_model[0] is None:
        return
    if qsm_model is not None:
        output_model = qsm_model[1], qsm_model[2], qsm_model[0]
    else:
        output_model = cbf_model or source_model or (_ge_mr_output_model(records, spatial, originals, findings, summary, path) if temporal is None else None)
    if output_model is not None:
        output_total, output_sources, output_labels = output_model
        if output_total is None:
            # Missing total metadata must not disable coverage of received
            # volumes, or let one surviving volume establish its own total.
            output_model, multiple = None, True
        else:
            multiple = multiple or output_total > spatial
        summary['mode'] = 'multi_volume_mr' if multiple else 'single_volume_mr'
    if not multiple:
        summary.update(expected_count=spatial, expected_count_source=[
                           'ImagesInAcquisition (0020,1002), original GE 3D ZTE-MRAC output' if zte
                           else 'GE Locations in Acquisition (0021,104F), single spatial volume'],
                       observed_volumes=1, grouping='one image per observed physical position')
        if numbers is not None and max(numbers) <= spatial:
            summary['terminal_image_present'] = spatial in numbers
        if observed_spatial != spatial or len(records) != spatial:
            findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                    'ZTE-MRAC spatial coverage differs from ImagesInAcquisition.' if zte
                                    else 'Single-volume MR spatial coverage differs from Locations in Acquisition.',
                                    expected_locations=spatial, observed_locations=observed_spatial,
                                    unique_dicom_objects=len(records)))
        if temporal is not None and temporal_ids and any(
                _positive(value) is None or _positive(value) > temporal for value in temporal_ids):
            findings.append(finding('temporal_coverage_incomplete', 'review', path,
                                    'TemporalPositionIdentifier exceeds the declared temporal dimensions.',
                                    expected_temporal_positions=temporal,
                                    observed_temporal_identifiers=sorted(temporal_ids)))
        return [0] * len(records), locations, spatial
    if qsm_model is not None:
        labels, source = qsm_model[0], 'GE EchoNumbers + image component'
    elif output_model is not None and output_labels is not None:
        labels, source = output_labels, 'GE ASL PW/PD technique'
    else:
        labels, source = _volume_groups(records, locations, spatial, numbers)
    if labels is None:
        findings.append(finding('volume_grouping_unavailable', 'not_assessed', path,
                                'Repeated MR spatial positions could not be assigned to validated volumes.'))
        return
    groups = defaultdict(list)
    for label, location in zip(labels, locations):
        groups[label].append(location)
    incomplete = [{'volume': str(label), 'observed_locations': len(set(values)),
                   'dicom_objects': len(values), 'expected_locations': spatial}
                  for label, values in groups.items() if len(set(values)) != spatial or len(values) != spatial]
    summary.update(observed_volumes=len(groups), grouping=source, incomplete_volumes=incomplete)
    context = labels, locations, spatial
    if incomplete:
        findings.append(finding('spatial_coverage_incomplete', 'review', path,
                                'One or more observed MR volumes have incomplete or repeated spatial locations.',
                                incomplete_volume_count=len(incomplete), examples=incomplete[:20]))
    if output_model is None and (temporal is None or qsm_model is not None):
        findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                'Spatial coverage was checked per observed echo/component stack; the expected output total is unknown.'
                                if qsm_model is not None else
                                'Spatial coverage was checked per observed volume; the planned temporal total is unknown.'))
        return context
    # EchoNumber can identify separately encoded volumes, but a constant value
    # such as 12 on a derived QSM output does not mean twelve output volumes.
    echo_values = {str(r['EchoNumbers']) for r in records if r.get('EchoNumbers') is not None}
    echo_count = len(echo_values) if len(echo_values) > 1 else 1
    expected_volumes = output_total // spatial if output_model is not None else temporal * echo_count
    summary.update(expected_count=spatial * expected_volumes,
                   expected_count_source=output_sources if output_model is not None else [
                       'GE Locations in Acquisition × CardiacNumberOfImages (0018,1090)' if amri else
                       'GE Locations in Acquisition × NumberOfTemporalPositions × observed echo groups'],
                   expected_volumes=expected_volumes)
    if source == 'geometry-verified InstanceNumber cycle' and numbers is not None:
        summary['terminal_image_present'] = summary['expected_count'] in numbers
    temporal_ids = {_positive(record.get('TemporalPositionIdentifier')) for record in records}
    temporal_ids.discard(None)
    expected_temporal = temporal if temporal is not None else expected_volumes
    temporal_index_mismatch = source.startswith('TemporalPositionIdentifier') and (
        len(temporal_ids) != expected_temporal or min(temporal_ids, default=0) != 1
        or max(temporal_ids, default=0) != expected_temporal)
    if len(groups) != expected_volumes or temporal_index_mismatch:
        internal_temporal_gaps = bool(temporal_ids) and source.startswith('TemporalPositionIdentifier') and (
            max(temporal_ids) - min(temporal_ids) + 1 != len(temporal_ids))
        findings.append(finding('temporal_coverage_incomplete', 'error' if internal_temporal_gaps else 'review', path,
                                'Observed MR volume coverage differs from the declared output dimensions.',
                                expected_volumes=expected_volumes, observed_volumes=len(groups),
                                observed_temporal_identifiers=sorted(temporal_ids)))
    return context


def _pet(records, findings, summary, path):
    raw_types = [record.get('SeriesType') for record in records]
    types = set()
    for value in raw_types:
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        elif isinstance(value, str):
            value = value.split('\\')[0]
        if value:
            types.add(str(value).upper())
    kind = next(iter(types)) if len(types) == 1 else None
    if any(not value for value in raw_types):
        findings.append(finding('pet_series_type_unavailable', 'not_assessed', path,
                                'SeriesType is missing on some PET images; its dimensional model is not established.',
                                field='SeriesType', missing_images=sum(not value for value in raw_types)))
        kind = None
    elif len(types) > 1:
        findings.append(finding('pet_series_type_inconsistent', 'review', path,
                                'SeriesType is inconsistent within this PET series.', values=sorted(types)))
    summary['mode'] = 'pet_' + kind.lower().replace(' ', '_') if kind else 'pet_unspecified'
    dimensions = ['NumberOfSlices']
    if kind == 'DYNAMIC':
        dimensions.append('NumberOfTimeSlices')
    elif kind == 'GATED':
        dimensions.extend(('NumberOfRRIntervals', 'NumberOfTimeSlots'))
    total = 1
    for key in dimensions:
        value = _declared(records, key, findings, path)
        summary[key] = value
        total = total * value if total is not None and value else None
        missing = sum(_positive(record.get(key)) is None for record in records)
        if missing:
            findings.append(finding('pet_dimensions_unavailable', 'not_assessed', path,
                                    f'{key} is missing or invalid on some PET images.',
                                    field=key, missing_images=missing))
            total = None
    if kind not in {'STATIC', 'WHOLE BODY', 'DYNAMIC', 'GATED'}:
        total = None
    indices = [_positive(record.get('ImageIndex')) for record in records]
    if any(index is None for index in indices):
        findings.append(finding('pet_image_index_unavailable', 'not_assessed', path,
                                'PET completeness requires ImageIndex on every image; InstanceNumber alone is not its dimensional index.'))
        total = None
    else:
        summary['instance_number_missing_count'] = summary['missing_number_count']
        summary['instance_number_missing_intervals'] = summary['missing_intervals']
        summary['index_field'] = 'ImageIndex'
        summary['image_index_first'] = min(indices)
        summary['image_index_last'] = max(indices)
        duplicate = [index for index, count in Counter(indices).items() if count > 1]
        if duplicate:
            findings.append(finding('duplicate_pet_image_index', 'review', path,
                                    'Distinct PET objects share an ImageIndex.', indices=sorted(duplicate)[:200]))
        end = max(max(indices), total or 0)
        missing, intervals = _gaps(indices, 1, end)
        internal_count, internal_intervals = _gaps(indices, min(indices), max(indices))
        summary.update(missing_number_count=internal_count, missing_intervals=internal_intervals)
        summary.update(coverage_missing_count=missing, coverage_missing_intervals=intervals)
        if missing or total is not None and (len(set(indices)) != total or max(indices) > total):
            findings.append(finding('pet_index_coverage_incomplete', 'error' if internal_count else 'review', path,
                                    'PET ImageIndex coverage differs from the declared slice/time/gating dimensions.',
                                    index_field='ImageIndex', expected_count=total,
                                    unique_image_indices=len(set(indices)), missing_index_count=missing,
                                    missing_index_intervals=intervals))
    if total is None:
        findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                'A complete PET series type, dimensional count and image-index model could not be established.'))
    else:
        summary.update(expected_count=total, expected_count_source=['PET ' + ' × '.join(dimensions)],
                       terminal_image_present=total in indices)


def check_completeness(records, path):
    """Return completeness findings and the evidence used for one series."""
    images, seen = [], set()
    for record in records:
        if not record.get('is_image'):
            continue
        identity = record.get('SOPInstanceUID') or record.get('path') or id(record)
        if identity not in seen:
            seen.add(identity)
            images.append(record)
    summary = {'status': 'not_applicable', 'mode': 'not_applicable', 'expected_count': None,
               'expected_count_source': [], 'terminal_image_present': None,
               'unique_dicom_objects': len(images)}
    if not images:
        return [], summary
    if any(_positive(r.get('NumberOfFrames') or 1) != 1 or r.get('has_per_frame_functional_groups')
           or r.get('ConcatenationUID') for r in images):
        return [finding('numbering_multiframe_unsupported', 'not_assessed', path,
                        'File completeness is not assessed for enhanced, multi-frame or concatenated objects.')], {
                            **summary, 'status': 'not_assessed', 'mode': 'multiframe'}
    findings = []
    spatial_context = None
    numbers = [_positive(record.get('InstanceNumber')) for record in images]
    if any(number is None for number in numbers):
        numbers = None
    summary.update(unique_instance_numbers=len(set(numbers)) if numbers else 0,
                   first_instance=min(numbers) if numbers else None,
                   last_instance=max(numbers) if numbers else None,
                   missing_number_count=0, missing_intervals=[], index_field='InstanceNumber')
    if numbers is not None:
        count, intervals = _gaps(numbers, min(numbers), max(numbers))
        summary.update(missing_number_count=count, missing_intervals=intervals,
                       intervals_truncated=len(intervals) == 200)
    modalities = {str(record.get('Modality', '')).upper() for record in images}
    if modalities == {'PT'}:
        _pet(images, findings, summary, path)
        # With valid PET indices, completeness follows ImageIndex, not a
        # converter's possibly reordered or renumbered InstanceNumber values.
        numeric_gaps_apply = summary['index_field'] != 'ImageIndex'
    elif modalities == {'MR'}:
        spatial_context = _mr(images, numbers, findings, summary, path)
        numeric_gaps_apply = True
    else:
        summary['mode'] = 'unclassified'
        findings.append(finding('planned_count_unavailable', 'not_assessed', path,
                                'No validated expected-file model is available for this modality.'))
        numeric_gaps_apply = True
    if numeric_gaps_apply:
        if numbers is None:
            findings.append(finding('numbering_unavailable', 'not_assessed', path,
                                    'Positive InstanceNumber values are unavailable for some images.'))
        elif summary['missing_number_count']:
            findings.append(finding('image_number_gaps', 'error', path,
                                    'Internal InstanceNumber gaps are present; acquisition and transfer causes are unresolved.',
                                    missing_number_count=summary['missing_number_count'],
                                    missing_intervals=summary['missing_intervals']))
    if modalities == {'MR'}:
        consolidate_missing(findings, numbers, spatial_context, summary, path)
        suppress_incomplete_multiband_interleaving(images, numbers, spatial_context, findings, summary)
        suppress_interleaved_diffusion_early_stop(findings, summary)
    elif modalities == {'PT'} and summary.get('instance_number_missing_count') and summary.get('expected_count'):
        locations, _, error = _geometry(images)
        if not error:
            consolidate_pet_missing(images, numbers, locations, findings, summary, path)
    derived_mr = modalities == {'MR'}
    for record in images:
        image_type = record.get('ImageType') or ()
        if isinstance(image_type, str):
            image_type = image_type.split('\\')
        derived_mr = derived_mr and 'DERIVED' in {str(value).upper() for value in image_type}
    if derived_mr or summary.get('count_model') == 'ge_reverse_polarity_b0_reference':
        unavailable = [item for item in findings if item.code == 'planned_count_unavailable']
        if unavailable:
            summary['planned_count_assessment'] = 'unknown'
            summary.setdefault('informational_notes', []).extend([
                {'code': item.code, 'message': item.message, 'details': item.details}
                for item in unavailable])
            findings = [item for item in findings if item.code != 'planned_count_unavailable']
    automatic = automatic_pet_completeness_exemption(images)
    if automatic:
        suppressed = [item for item in findings if item.code != 'duplicate_pet_image_index']
        summary.update(completeness_exclusion=automatic, exclusion_scope='completeness_only',
                       suppressed_completeness_findings=[
                           {'code': item.code, 'message': item.message, 'details': item.details}
                           for item in suppressed], status='excluded')
        return [item for item in findings if item.code == 'duplicate_pet_image_index'], summary
    summary['status'] = _status(findings)
    return findings, summary
