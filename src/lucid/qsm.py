"""Physical stack grouping for original GE multi-echo complex MR exports."""
from collections import Counter, defaultdict
import math

from .models import finding


# GE GEMS_PARM_01 (0043,102F), matching dcm2niix's kImageTypeGE.
COMPONENTS = {0: 'magnitude', 1: 'phase', 2: 'real', 3: 'imaginary'}


def _integer(value, minimum=1):
    try:
        number = int(value)
        return number if number >= minimum and number == float(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def ge_qsm_groups(records, locations, spatial, findings, summary, path):
    """Return (echo/component labels, optional expected total, count sources).

    GE_complex_component is populated only for the verified GE private creator.
    A missing planned total does not prevent checking received physical stacks.
    """
    if not any('GE_complex_component' in record for record in records):
        return None
    for record in records:
        image_type = record.get('ImageType') or ()
        if isinstance(image_type, str):
            image_type = image_type.split('\\')
        if (not str(record.get('Manufacturer', '')).upper().startswith('GE ')
                or str(record.get('MRAcquisitionType', '')).upper() != '3D'
                or _integer(record.get('NumberOfTemporalPositions', 1)) != 1
                or 'ORIGINAL' not in {str(value).upper() for value in image_type}):
            return None
    temporal_ids = {str(record['TemporalPositionIdentifier']) for record in records
                    if record.get('TemporalPositionIdentifier') is not None}
    acquisitions = {str(record['AcquisitionNumber']) for record in records
                    if record.get('AcquisitionNumber') is not None}
    if len(temporal_ids) > 1 or len(acquisitions) > 1:
        return None
    echoes = [_integer(record.get('EchoNumbers')) for record in records]
    declared_echoes = [_integer(record.get('GE_num_echoes')) for record in records]
    components = {_integer(record.get('GE_complex_component'), minimum=0) for record in records}
    observed_component_profile = {str(record.get('SeriesDescription', '')).strip().casefold()
                                  for record in records} == {'qsm-rhrcctrl29'}
    if len(set(echoes) - {None}) <= 1 and len(components - {None}) <= 1 and not observed_component_profile:
        return None
    summary['count_model'] = 'ge_echo_component'
    labels, times = [], defaultdict(list)
    for record, echo in zip(records, echoes):
        component = _integer(record.get('GE_complex_component'), minimum=0)
        try:
            echo_time = float(record.get('EchoTime'))
        except (TypeError, ValueError, OverflowError):
            echo_time = float('nan')
        if echo is None or component not in COMPONENTS or not math.isfinite(echo_time) or echo_time <= 0:
            findings.append(finding('qsm_grouping_unavailable', 'not_assessed', path,
                                    'GE echo/component grouping requires an echo number, echo time and supported image component on every image.'))
            return None, None, []
        labels.append((echo, component))
        times[echo].append(echo_time)
    if any(max(values) - min(values) > .001 for values in times.values()):
        findings.append(finding('qsm_grouping_unavailable', 'not_assessed', path,
                                'EchoTime is inconsistent within a GE echo number.'))
        return None, None, []

    groups = defaultdict(list)
    for label, location in zip(labels, locations):
        groups[label].append(location)
    grids = {label: frozenset(values) for label, values in groups.items()}
    full_grids = Counter(grid for grid in grids.values() if len(grid) == spatial)
    reference = frozenset(locations) if len(set(locations)) == spatial else (
        full_grids.most_common(1)[0][0] if full_grids else None)
    evidence, unexpected = [], []
    for (echo, component), grid in sorted(grids.items()):
        item = {'echo': echo, 'echo_time_ms': times[echo][0], 'component_code': component,
                'component': COMPONENTS[component], 'dicom_objects': len(groups[(echo, component)]),
                'observed_spatial_locations': len(grid), 'expected_locations': spatial,
                'missing_reference_location_ids': sorted(reference - grid) if reference is not None else None,
                'unexpected_location_ids': sorted(grid - reference) if reference is not None else None}
        evidence.append(item)
        if item['unexpected_location_ids']:
            unexpected.append(item)
    if unexpected:
        findings.append(finding('qsm_spatial_grid_inconsistent', 'review', path,
                                'GE echo/component stacks contain inconsistent physical slice-position grids.',
                                affected_stack_count=len(unexpected), examples=unexpected[:20]))
    summary['qsm_echo_component_groups'] = evidence
    summary['qsm_component_codes'] = sorted({component for echo, component in labels})
    expected_echoes = declared_echoes[0] if declared_echoes and None not in declared_echoes and len(set(declared_echoes)) == 1 else None
    summary['expected_echoes'] = expected_echoes
    if len(set(declared_echoes) - {None}) > 1:
        findings.append(finding('expected_counts_inconsistent', 'review', path,
                                'GE_num_echoes is inconsistent within the series.',
                                field='GE_num_echoes', values=sorted(set(declared_echoes) - {None})))
    if expected_echoes and any(echo > expected_echoes for echo in echoes):
        findings.append(finding('expected_counts_inconsistent', 'review', path,
                                'An echo number exceeds the declared GE echo count.',
                                field='EchoNumbers', expected_echoes=expected_echoes, observed_echoes=sorted(set(echoes))))

    totals = [_integer(record.get('ImagesInAcquisition')) for record in records]
    if len(set(totals) - {None}) > 1:
        findings.append(finding('expected_counts_inconsistent', 'review', path,
                                'ImagesInAcquisition is inconsistent within the GE echo/component output.',
                                field='ImagesInAcquisition', values=sorted(set(totals) - {None})))
    total = totals[0] if totals and None not in totals and len(set(totals)) == 1 else None
    product = spatial * expected_echoes * len(summary['qsm_component_codes']) if expected_echoes else None
    if (observed_component_profile
            and expected_echoes and total == spatial * expected_echoes
            and all(_integer(record.get('GE_locations_in_acquisition')) == spatial
                    and (record.get('GE_images_in_series') is None
                         or _integer(record['GE_images_in_series']) == total)
                    for record in records)
            and all(echo <= expected_echoes for echo in echoes)):
        evidence = {'declared_images_per_component': total,
                    'observed_component_codes': summary['qsm_component_codes'],
                    'observed_component_count': len(summary['qsm_component_codes']),
                    'calculated_expected_total': product, 'planned_component_set': None,
                    'limitation': 'The component set is observed, not independently prescribed; a wholly absent component is not detected by this count model.'}
        summary['qsm_observed_component_total'] = evidence
        summary.setdefault('informational_notes', []).append({
            'code': 'qsm_observed_component_total',
            'message': 'The QSM-rhrcctrl29 expected total uses declared images per component multiplied by the observed component count.',
            'details': evidence})
        return labels, product, ['ImagesInAcquisition per component × observed GE image components, QSM-rhrcctrl29']
    # With one observed component, per-component and whole-output totals coincide.
    if (total is not None and total == product and all(echo <= expected_echoes for echo in echoes)
            and not (observed_component_profile and len(summary['qsm_component_codes']) == 1)):
        return labels, total, ['ImagesInAcquisition corroborated by GE locations × declared echoes × observed image components']
    return labels, None, []
