"""A terminal GE diffusion stop must retain a whole multiband packet prefix."""
from copy import deepcopy

import pytest

from lucid.validator import _series_checks
from test_exam_rules import checked, codes, run


def packet_stop(*, factor=3, packets=9, received=4, planned=9,
                descending=False, first_parity=0, retained_packets=None,
                clock='tied', original=False):
    slices = factor * packets
    order = list(range(packets))[::(-1 if descending else 1)]
    order = order[first_parity::2] + order[1 - first_parity::2]
    retained = set(order[:4] if retained_packets is None else retained_packets)
    number = 1310 if original else 13
    records = run(volumes=received, planned=planned, slices=slices, number=number)
    result = []
    for record in records:
        volume = (record['InstanceNumber'] - 1) // slices + 1
        plane = (record['InstanceNumber'] - 1) % slices
        del record['NumberOfTemporalPositions'], record['TemporalPositionIdentifier']
        record.update(
            SeriesDescription=('ORIG: ' if original else '') + 'Axial HB dMRI (MS21)',
            ProtocolName='HB diffusion protocol', GE_diffusion_type=16,
            GE_diffusion_directions=planned - 1, GE_diffusion_b0_volumes=1,
            GE_multiband_factor=factor, GE_num_echoes=1, SoftwareVersions=['30', 'LX'],
            GE_vas_collapse=14 if volume == 1 else 16,
            GE_bvalue=0 if volume == 1 else 2000,
            GE_gradient=[0, 0, 0] if volume == 1 else [1, 0, 0],
            ImagesInAcquisition=slices * planned, GE_images_in_series=slices * planned,
            RepetitionTime=5285, EchoTime=103.4, AcquisitionTime='115702')
        if clock == 'missing':
            del record['AcquisitionTime']
        elif clock == 'contradictory':
            record['AcquisitionTime'] = f'1200{volume:02d}.{plane % packets:03d}'
        elif clock == 'ordered':
            record['AcquisitionTime'] = f'1200{volume:02d}.{order.index(plane % packets):03d}'
        elif clock == 'coarse':
            record['AcquisitionTime'] = '115703' if record['InstanceNumber'] > slices + 1 else '115702'
        if volume < received or plane % packets in retained:
            result.append(record)
    return result


def early_notes(result):
    return [note for note in result[2].get('informational_notes', [])
            if note['code'] == 'early_termination_interleaved']


@pytest.mark.parametrize('original', [False, True])
def test_exam_6996_both_outputs_are_informational_with_actual_counts_preserved(original):
    records = packet_stop(packets=27, received=108, planned=127, original=original)
    result = checked(records)
    assert not codes(result)
    summary = result[2]
    assert summary['status'] == 'passed'
    assert summary['expected_count'] == 10287
    assert summary['unique_dicom_objects'] == 8679
    assert summary['observed_volumes'] == 108 and summary['expected_volumes'] == 127
    assert summary['missing_number_count'] == 49
    assert summary['first_instance'] == 1 and summary['last_instance'] == 8728
    assert summary['incomplete_volumes'] == [
        {'volume': '108', 'observed_locations': 12, 'dicom_objects': 12, 'expected_locations': 81}]
    note, = early_notes(result)
    assert note['details']['multiband_factor'] == 3
    assert note['details']['complete_prior_volumes'] == 107
    assert note['details']['retained_acquisition_packets'] == 4
    assert note['details']['total_acquisition_packets'] == 27
    assert note['details']['packet_order_model'] == 'odd_even_separated_bands'
    assert {finding['code'] for finding in note['details']['suppressed_findings']} == {
        'image_number_gaps', 'spatial_coverage_incomplete', 'temporal_coverage_incomplete'}


@pytest.mark.parametrize('factor', [2, 3, 4])
@pytest.mark.parametrize('descending,first_parity', [(False, 0), (False, 1), (True, 0), (True, 1)])
@pytest.mark.parametrize('clock', ['tied', 'missing', 'ordered', 'coarse'])
def test_complete_packet_prefix_does_not_require_slice_clocks_or_a_repeat(factor, descending, first_parity, clock):
    records = packet_stop(factor=factor, packets=11, descending=descending,
                          first_parity=first_parity, clock=clock)
    result = checked(records[::-1])
    assert not codes(result)
    note, = early_notes(result)
    assert note['details']['multiband_factor'] == factor
    assert note['details']['candidate_slice_order'] == ('descending' if descending else 'ascending')
    assert note['details']['first_parity'] == first_parity
    assert note['details']['observed_last_volume_locations'] == 4 * factor


def test_standard_out_of_plane_factor_can_supply_the_declared_multiband_evidence():
    records = packet_stop()
    for record in records:
        record['ParallelReductionFactorOutOfPlane'] = record.pop('GE_multiband_factor')
    result = checked(records)
    assert not codes(result)
    assert early_notes(result)[0]['details']['multiband_factor'] == 3


@pytest.mark.parametrize('placeholder', [None, '', 0])
def test_prescribed_dimensions_remain_available_without_an_independent_image_total(placeholder):
    records = packet_stop()
    for record in records:
        if placeholder is None:
            del record['ImagesInAcquisition']
        else:
            record['ImagesInAcquisition'] = placeholder
    result = checked(records)
    assert not codes(result)
    assert early_notes(result)[0]['details']['multiband_factor'] == 3


@pytest.mark.parametrize('problem', [
    'nonprefix_packets', 'broken_packet', 'missing_prior_plane', 'missing_prior_volume',
    'no_complete_prior_volume', 'not_before_planned_end', 'duplicate_sop', 'duplicate_instance',
    'shifted_final_plane', 'changed_plane_mapping', 'mixed_final_gradient', 'mixed_final_bvalue',
    'invalid_final_gradient', 'missing_factor', 'inconsistent_factor', 'contradictory_factors',
    'invalid_factor', 'nondivisible_factor', 'non_ge', 'derived', 'unsupported_model',
    'contradictory_slice_clocks', 'contradictory_prior_packet_clocks',
    'contradictory_final_packet_clocks', 'contradictory_total',
])
def test_multiband_pattern_does_not_hide_unexplained_loss_or_invalid_evidence(problem):
    records = packet_stop(
        retained_packets=(0, 2, 6, 8) if problem == 'nonprefix_packets' else None,
        received=1 if problem == 'no_complete_prior_volume' else 4,
        planned=4 if problem == 'not_before_planned_end' else 9,
        clock=('contradictory' if problem == 'contradictory_slice_clocks' else
               'ordered' if problem in {'contradictory_prior_packet_clocks', 'contradictory_final_packet_clocks'} else
               'tied'))
    first_final = (next(record for record in records if record['InstanceNumber'] > 3 * 27)
                   if problem != 'no_complete_prior_volume' else records[0])
    if problem == 'broken_packet':
        records.remove(first_final)
    elif problem == 'missing_prior_plane':
        records = [record for record in records if record['InstanceNumber'] != 28]
    elif problem == 'missing_prior_volume':
        records = [record for record in records if not 28 <= record['InstanceNumber'] <= 54]
    elif problem == 'duplicate_sop':
        first_final['SOPInstanceUID'] = records[-1]['SOPInstanceUID']
    elif problem == 'duplicate_instance':
        first_final['InstanceNumber'] = records[-1]['InstanceNumber']
    elif problem == 'shifted_final_plane':
        first_final['ImagePositionPatient'][2] += 0.25
    elif problem == 'changed_plane_mapping':
        first_final['ImagePositionPatient'] = deepcopy(records[-1]['ImagePositionPatient'])
    elif problem == 'mixed_final_gradient':
        first_final['GE_gradient'] = [0, 1, 0]
    elif problem == 'mixed_final_bvalue':
        first_final['GE_bvalue'] = 1000
    elif problem == 'invalid_final_gradient':
        first_final['GE_gradient'] = [float('nan'), 0, 0]
    elif problem == 'contradictory_total':
        first_final['ImagesInAcquisition'] += 27
    elif problem in {'contradictory_prior_packet_clocks', 'contradictory_final_packet_clocks'}:
        target_volume = 2 if problem == 'contradictory_prior_packet_clocks' else 4
        for record in records:
            if (record['InstanceNumber'] - 1) // 27 + 1 == target_volume:
                record['AcquisitionTime'] = f"120000.{(record['InstanceNumber'] - 1) % 27:03d}"
    elif problem == 'missing_factor':
        for record in records:
            del record['GE_multiband_factor']
    elif problem == 'inconsistent_factor':
        records[0]['GE_multiband_factor'] = 2
    elif problem == 'contradictory_factors':
        for record in records:
            record['ParallelReductionFactorOutOfPlane'] = 2
    elif problem in {'invalid_factor', 'nondivisible_factor'}:
        for record in records:
            record['GE_multiband_factor'] = 3.5 if problem == 'invalid_factor' else 2
    elif problem == 'non_ge':
        for record in records:
            record['Manufacturer'] = 'Another manufacturer'
    elif problem == 'derived':
        for record in records:
            record['ImageType'] = ['DERIVED', 'PRIMARY']
    elif problem == 'unsupported_model':
        for record in records:
            record['GE_diffusion_type'] = 2
            record['GE_vas_collapse'] = 14
    result = checked(records)
    assert result[1]
    assert not early_notes(result)


@pytest.mark.parametrize('problem', ['broken_packets', 'invalid_factor', 'mixed_factor', 'conflicting_factors'])
def test_declared_multiband_data_cannot_fall_back_to_flat_plane_prefix(problem):
    records = [record for record in packet_stop()
               if record['InstanceNumber'] <= 81 or (record['InstanceNumber'] - 1) % 27 in {0, 2, 4, 6}]
    if problem == 'invalid_factor':
        for record in records:
            record['GE_multiband_factor'] = 3.5
    elif problem == 'mixed_factor':
        records[0]['GE_multiband_factor'] = 2
    elif problem == 'conflicting_factors':
        for record in records:
            record['ParallelReductionFactorOutOfPlane'] = 2
    result = checked(records)
    assert 'image_number_gaps' in codes(result)
    assert not early_notes(result)


def test_independent_image_geometry_finding_remains_after_early_stop_is_recognized():
    records = packet_stop()
    records[0]['Rows'] = 128
    findings, summary = _series_checks(records, records[0]['unit_path'], {})
    assert {finding.code for finding in findings} == {'varying_image_geometry'}
    assert summary['informational_notes'][0]['code'] == 'early_termination_interleaved'


@pytest.mark.parametrize('exam', ['5277', '5414'])
def test_the_two_legacy_diffusion_cases_are_not_waived_by_the_multiband_rule(exam):
    slices, retained, kind = (80, 8, 2) if exam == '5277' else (38, 5, 7)
    records = run(volumes=2, slices=slices, planned=2)
    keep = set(range(slices + 1, slices + 2 * retained, 2))
    if exam == '5277':
        keep.update(range(1, slices + 1))
    records = [record for record in records if record['InstanceNumber'] in keep]
    for record in records:
        del record['NumberOfTemporalPositions'], record['TemporalPositionIdentifier']
        record.update(GE_diffusion_type=kind, GE_multiband_factor=1,
                      GE_vas_collapse=14, GE_num_echoes=1, ImagesInAcquisition=slices * 2,
                      GE_diffusion_directions=0, GE_diffusion_b0_volumes=0)
    result = checked(records)
    assert result[1]
    assert not early_notes(result)
