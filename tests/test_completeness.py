from copy import deepcopy

import pytest

from lucid.completeness import check_completeness


def mr(slices=3, volumes=1, temporal=None, explicit_temporal=False):
    records = []
    for volume in range(volumes):
        for z in range(slices):
            number = volume * slices + z + 1
            record = {'is_image': True, 'path': f'I{number:04}.dcm', 'SOPInstanceUID': f'1.2.3.{number}',
                      'Modality': 'MR', 'InstanceNumber': number, 'GE_locations_in_acquisition': slices,
                      'ImagePositionPatient': [0, 0, float(z)],
                      'ImageOrientationPatient': [1, 0, 0, 0, 1, 0],
                      'AcquisitionNumber': 1, 'EchoNumbers': 1}
            if temporal is not None:
                record['NumberOfTemporalPositions'] = temporal
            if explicit_temporal:
                record['TemporalPositionIdentifier'] = volume + 1
            records.append(record)
    return records


def pet(slices=3, times=1, kind='STATIC', rr=1, slots=1):
    total = slices * times * rr * slots
    return [{'is_image': True, 'path': f'I{index:04}.dcm', 'SOPInstanceUID': f'1.2.4.{index}',
             'Modality': 'PT', 'InstanceNumber': total - index + 1,
             'ImageIndex': index, 'SeriesType': [kind, 'IMAGE'], 'NumberOfSlices': slices,
             'NumberOfTimeSlices': times, 'NumberOfRRIntervals': rr, 'NumberOfTimeSlots': slots}
            for index in range(1, total + 1)]


def inspect(records):
    findings, summary = check_completeness(records, '/series')
    return {item.code for item in findings}, summary


@pytest.mark.parametrize('slices,inherited', [(120, 480), (302, 1208), (116, 4176)])
def test_split_single_volume_uses_spatial_count_not_inherited_series_total(slices, inherited):
    records = mr(slices)
    for record in records:
        record.update(GE_images_in_series=inherited, ImagesInAcquisition=inherited,
                      expected_count=inherited, GE_num_echoes=12, EchoNumbers=12)
    codes, result = inspect(records)
    assert codes == set()
    assert result['mode'] == 'single_volume_mr'
    assert result['expected_count'] == slices


def test_single_volume_missing_tail_is_reported_as_missing_at_end():
    codes, result = inspect(mr()[:-1])
    assert codes == {'missing_images_at_end'}
    assert result['missing_number_count'] == 0
    assert result['terminal_image_present'] is False


def test_single_volume_internal_gap_is_preserved():
    records = mr()
    codes, result = inspect([records[0], records[2]])
    assert codes == {'image_number_gaps'}
    assert result['missing_intervals'] == [[2, 2]]
    assert result['terminal_image_present'] is True


def test_duplicates_cannot_hide_a_missing_spatial_image():
    records = mr()[:2]
    records.append(deepcopy(records[-1]))
    codes, result = inspect(records)
    assert 'missing_images_at_end' in codes
    assert result['unique_dicom_objects'] == 2


def test_missing_geometry_is_unassessed_even_with_old_ge_total():
    records = mr()
    for record in records:
        del record['ImagePositionPatient']
        record['expected_count'] = 3
    codes, result = inspect(records)
    assert codes == {'spatial_geometry_unavailable'}
    assert result['status'] == 'not_assessed'
    assert result['expected_count'] is None


def test_no_spatial_header_does_not_infer_expected_total_from_observed_positions():
    records = mr()
    for record in records:
        del record['GE_locations_in_acquisition']
    codes, result = inspect(records)
    assert codes == {'planned_count_unavailable'}
    assert result['expected_count'] is None


def test_multivolume_declared_temporal_dimensions_pass():
    codes, result = inspect(mr(volumes=2, temporal=2, explicit_temporal=True))
    assert codes == set()
    assert result['mode'] == 'multi_volume_mr'
    assert result['expected_count'] == 6
    assert result['observed_volumes'] == 2


def test_missing_image_checks_each_explicit_temporal_volume():
    records = mr(volumes=2, temporal=2, explicit_temporal=True)
    codes, result = inspect([record for record in records if record['InstanceNumber'] != 5])
    assert codes == {'image_number_gaps'}
    assert result['missing_intervals'] == [[5, 5]]
    assert result['incomplete_volumes'][0]['observed_locations'] == 2


def test_whole_missing_middle_volume_is_detected():
    records = mr(volumes=3, temporal=3, explicit_temporal=True)
    codes, result = inspect([record for record in records if record['TemporalPositionIdentifier'] != 2])
    assert {'image_number_gaps', 'temporal_coverage_incomplete'} <= codes
    assert 'spatial_coverage_incomplete' not in codes
    assert result['expected_count'] == 9


def test_missing_whole_final_volume_uses_declared_temporal_total():
    codes, result = inspect(mr(volumes=2, temporal=3, explicit_temporal=True))
    assert codes == {'temporal_coverage_incomplete'}
    assert result['expected_count'] == 9


def test_one_received_timepoint_does_not_hide_a_declared_second_timepoint():
    codes, result = inspect(mr(volumes=1, temporal=2, explicit_temporal=True))
    assert codes == {'temporal_coverage_incomplete'}
    assert result['expected_count'] == 6


def test_constant_inherited_temporal_id_does_not_collapse_valid_numbered_cycles():
    records = mr(volumes=2, temporal=2)
    for record in records:
        record['TemporalPositionIdentifier'] = 1
    codes, result = inspect(records)
    assert codes == set()
    assert result['observed_volumes'] == 2
    assert result['grouping'] == 'geometry-verified InstanceNumber cycle'


def test_temporal_identifier_range_is_checked_not_just_number_of_groups():
    records = mr(volumes=2, temporal=2, explicit_temporal=True)
    for record in records:
        if record['TemporalPositionIdentifier'] == 2:
            record['TemporalPositionIdentifier'] = 3
    codes, _ = inspect(records)
    assert 'temporal_coverage_incomplete' in codes


def test_dti_repeated_b0_is_not_collapsed_into_one_volume():
    records = mr(slices=4, volumes=3)
    for record in records:
        record.update(GE_bvalue=0, GE_gradient=[0, 0, 0])
    codes, result = inspect(records)
    assert codes == {'planned_count_unavailable'}
    assert result['observed_volumes'] == 3
    assert result['grouping'] == 'geometry-verified InstanceNumber cycle'
    assert result['expected_count'] is None


def test_unknown_temporal_total_still_checks_last_observed_volume():
    codes, result = inspect(mr(volumes=2)[:-1])
    assert codes == {'spatial_coverage_incomplete', 'planned_count_unavailable'}
    assert result['observed_volumes'] == 2
    assert result['incomplete_volumes'][0]['observed_locations'] == 2


def test_acquisition_number_is_not_blindly_interpreted_as_volume_number():
    records = mr(volumes=2)
    for index, record in enumerate(records):
        record['AcquisitionNumber'] = index + 1
    codes, result = inspect(records)
    assert codes == {'planned_count_unavailable'}
    assert result['observed_volumes'] == 2
    assert result['grouping'] == 'geometry-verified InstanceNumber cycle'


def test_acquisition_number_groups_accepted_when_geometry_demonstrates_volumes():
    records = mr(volumes=2, temporal=2)
    for record in records:
        record['AcquisitionNumber'] = (record['InstanceNumber'] - 1) // 3 + 100
    codes, result = inspect(records)
    assert codes == set()
    assert result['grouping'] == 'AcquisitionNumber'


def test_number_cycle_must_agree_with_physical_position():
    records = mr(volumes=2)
    for record, z in zip(records, (0, 1, 2, 2, 1, 0)):
        record['ImagePositionPatient'][2] = z
    codes, result = inspect(records)
    assert codes == {'volume_grouping_unavailable'}
    assert result['status'] == 'not_assessed'


def test_observed_echo_groups_are_separate_without_multiplying_constant_echo_label():
    records = mr(volumes=2, temporal=1, explicit_temporal=True)
    for index, record in enumerate(records):
        record['TemporalPositionIdentifier'] = 1
        record['EchoNumbers'] = index // 3 + 1
    codes, result = inspect(records)
    assert codes == set()
    assert result['expected_count'] == 6


def test_disjoint_partial_echoes_do_not_look_like_one_complete_spatial_volume():
    records = mr(slices=4)
    for index, record in enumerate(records):
        record['EchoNumbers'] = index // 2 + 1
    codes, result = inspect(records)
    assert result['mode'] == 'multi_volume_mr'
    assert 'spatial_coverage_incomplete' in codes
    assert result['status'] == 'needs_review'
    assert len(result['incomplete_volumes']) == 2


def test_single_volume_numbering_need_not_start_at_one_when_spatial_coverage_is_complete():
    records = mr()
    for record in records:
        record['InstanceNumber'] += 100
    codes, result = inspect(records)
    assert codes == set()
    assert result['terminal_image_present'] is None


@pytest.mark.parametrize('kind,times,rr,slots,total', [
    ('STATIC', 1, 1, 1, 3), ('WHOLE BODY', 1, 1, 1, 3),
    ('DYNAMIC', 2, 1, 1, 6), ('GATED', 1, 2, 2, 12)])
def test_pet_uses_declared_dimension_model(kind, times, rr, slots, total):
    codes, result = inspect(pet(times=times, kind=kind, rr=rr, slots=slots))
    assert codes == set()
    assert result['expected_count'] == total
    assert result['index_field'] == 'ImageIndex'
    assert result['terminal_image_present'] is True


def test_pet_image_index_is_authoritative_when_instance_numbers_are_reordered():
    records = pet()
    for record, number in zip(records, (10, 20, 30)):
        record['InstanceNumber'] = number
    codes, result = inspect(records)
    assert codes == set()
    assert result['missing_number_count'] == 0
    assert result['instance_number_missing_count'] == 18


def test_pet_internal_image_index_hole_detected():
    records = pet()
    codes, result = inspect([records[0], records[2]])
    assert codes == {'pet_index_coverage_incomplete'}
    assert result['missing_intervals'] == [[2, 2]]
    assert result['terminal_image_present'] is True


def test_pet_tail_hole_is_coverage_not_an_internal_number_gap():
    codes, result = inspect(pet()[:-1])
    assert codes == {'pet_index_coverage_incomplete'}
    assert result['missing_number_count'] == 0
    assert result['coverage_missing_intervals'] == [[3, 3]]


def test_dynamic_pet_requires_temporal_dimension_not_implicit_static_default():
    records = pet(kind='DYNAMIC', times=2)
    for record in records:
        del record['NumberOfTimeSlices']
    codes, result = inspect(records)
    assert codes == {'planned_count_unavailable', 'pet_dimensions_unavailable'}
    assert result['expected_count'] is None


def test_pet_series_type_missing_does_not_default_to_static():
    records = pet()
    for record in records:
        del record['SeriesType']
    codes, result = inspect(records)
    assert codes == {'planned_count_unavailable', 'pet_series_type_unavailable'}
    assert result['expected_count'] is None


def test_missing_pet_image_index_uses_only_internal_instance_number_screen():
    records = pet()
    for record in records:
        del record['ImageIndex']
    codes, result = inspect([records[0], records[2]])
    assert {'pet_image_index_unavailable', 'planned_count_unavailable', 'image_number_gaps'} == codes
    assert result['expected_count'] is None


def test_duplicate_pet_indices_do_not_hide_missing_dimension_position():
    records = pet()
    records[1]['ImageIndex'] = 1
    codes, result = inspect(records)
    assert codes == {'duplicate_pet_image_index', 'pet_index_coverage_incomplete'}
    assert result['coverage_missing_count'] == 1


def test_enhanced_single_frame_is_explicitly_unassessed():
    records = mr()
    records[0]['has_per_frame_functional_groups'] = True
    codes, result = inspect(records)
    assert codes == {'numbering_multiframe_unsupported'}
    assert result['status'] == 'not_assessed'


def test_raw_only_series_have_no_image_completeness_requirement():
    codes, result = inspect([{'is_image': False, 'Modality': 'GEMS PET RAW'}])
    assert codes == set()
    assert result['status'] == 'not_applicable'
