"""Missing-image reports may absorb only the spatial deficits they explain."""
import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid import validate_exam
from lucid.policy import DEFAULT_COMPLETENESS_ALLOWLIST
from test_completeness import mr, pet
from test_validator import codes, series


def inspect(records):
    findings, summary = check_completeness(records, '/series')
    return {item.code for item in findings}, findings, summary


@pytest.mark.parametrize('volumes,missing', [(1, [2]), (2, [5]), (3, [2, 5, 8])])
def test_number_gaps_report_same_missing_slices_only_once(volumes, missing):
    records = mr(volumes=volumes, temporal=volumes, explicit_temporal=True)
    observed = [record for record in records if record['InstanceNumber'] not in missing]
    observed_codes, findings, summary = inspect(observed)
    assert observed_codes == {'image_number_gaps'}
    assert len(findings) == 1
    assert findings[0].details['spatial_coverage']
    assert summary['status'] == 'failed'
    assert findings[0].severity == 'error'
    assert summary['missing_number_count'] == len(missing)
    if volumes > 1:
        assert len(summary['incomplete_volumes']) == len(missing)
        assert all(group['observed_locations'] == 2 for group in summary['incomplete_volumes'])
    else:
        assert summary['observed_spatial_locations'] == 2


def test_number_gap_does_not_hide_a_separate_geometry_ambiguity():
    records = [record for record in mr(volumes=3, temporal=3, explicit_temporal=True)
               if record['InstanceNumber'] != 2]
    duplicate = next(record for record in records if record['InstanceNumber'] == 5)
    duplicate['ImagePositionPatient'] = [0, 0, 0]
    observed_codes, _, summary = inspect(records)
    assert 'image_number_gaps' in observed_codes
    assert {'spatial_coverage_incomplete', 'volume_grouping_unavailable'} & observed_codes
    assert summary['status'] != 'passed'


def test_equal_deficit_counts_in_different_volumes_are_not_assumed_to_overlap():
    records = [record for record in mr(volumes=3, temporal=3, explicit_temporal=True)
               if record['InstanceNumber'] != 8]
    # The only numbering hole falls in the first (spatially complete) volume.
    # The physical slice deficit is in the third volume. Counts alone agree.
    for record, number in zip(records, (1, 3, 4, 5, 6, 7, 8, 9)):
        record['InstanceNumber'] = number
    observed_codes, _, summary = inspect(records)
    assert {'image_number_gaps', 'spatial_coverage_incomplete'} <= observed_codes
    assert summary['missing_number_count'] == 1
    assert len(summary['incomplete_volumes']) == 1


def test_gap_does_not_explain_coverage_when_timepoint_identifiers_disagree():
    records = [record for record in mr(volumes=2, temporal=2, explicit_temporal=True)
               if record['InstanceNumber'] != 2]
    next(record for record in records if record['InstanceNumber'] == 5)['TemporalPositionIdentifier'] = 1
    observed_codes, _, summary = inspect(records)
    assert {'image_number_gaps', 'spatial_coverage_incomplete'} <= observed_codes
    assert summary['missing_number_count'] == 1
    assert len(summary['incomplete_volumes']) == 1


def test_consecutive_renumbering_does_not_establish_a_missing_terminal_image():
    records = [record for record in mr(volumes=2, temporal=2, explicit_temporal=True)
               if record['InstanceNumber'] != 2]
    for number, record in enumerate(records, 1):
        record['InstanceNumber'] = number
    observed_codes, _, summary = inspect(records)
    assert observed_codes == {'spatial_coverage_incomplete'}
    assert summary['expected_count'] == 6
    assert summary['missing_number_count'] == 0
    assert summary['incomplete_volumes'][0]['observed_locations'] == 2


def test_unknown_planned_total_does_not_invent_an_entire_missing_tail():
    observed_codes, _, summary = inspect(mr(volumes=2))
    assert observed_codes == {'planned_count_unavailable'}
    assert summary['expected_count'] is None
    assert summary['observed_volumes'] == 2


@pytest.mark.parametrize('missing_count', [1, 2])
def test_single_volume_missing_end_is_reported_once(missing_count):
    observed_codes, findings, summary = inspect(mr(slices=4)[:-missing_count])
    assert observed_codes == {'missing_images_at_end'}
    assert len(findings) == 1
    assert findings[0].severity == 'review'
    assert findings[0].details['index_field'] == 'InstanceNumber'
    assert findings[0].details['missing_number_count'] == missing_count
    assert findings[0].details['missing_intervals'] == [[5 - missing_count, 4]]
    assert findings[0].details['spatial_coverage']
    assert summary['terminal_image_present'] is False
    assert summary['status'] == 'needs_review'


def test_last_slice_of_last_timepoint_is_an_end_finding_with_spatial_evidence():
    records = mr(volumes=2, temporal=2, explicit_temporal=True)[:-1]
    observed_codes, findings, summary = inspect(records)
    assert observed_codes == {'missing_images_at_end'}
    assert findings[0].details['missing_intervals'] == [[6, 6]]
    assert findings[0].details['spatial_coverage']
    assert summary['expected_count'] == 6
    assert summary['incomplete_volumes'][0]['observed_locations'] == 2


def test_internal_and_terminal_omissions_do_not_also_generate_spatial_finding():
    records = [record for record in mr(volumes=2, temporal=2, explicit_temporal=True)
               if record['InstanceNumber'] not in {2, 6}]
    observed_codes, findings, summary = inspect(records)
    assert observed_codes == {'image_number_gaps', 'missing_images_at_end'}
    assert sum(item.details['missing_number_count'] for item in findings) == 2
    assert summary['incomplete_volumes']


def test_partial_last_volume_with_unknown_total_keeps_spatial_finding():
    observed_codes, _, summary = inspect(mr(volumes=2)[:-1])
    assert observed_codes == {'spatial_coverage_incomplete', 'planned_count_unavailable'}
    assert summary['expected_count'] is None
    assert summary['incomplete_volumes']


def test_offset_numbering_does_not_establish_a_missing_terminal_number():
    records = mr()[:-1]
    for record in records:
        record['InstanceNumber'] += 100
    observed_codes, _, summary = inspect(records)
    assert observed_codes == {'spatial_coverage_incomplete'}
    assert summary['terminal_image_present'] is None


def test_duplicate_instance_numbers_do_not_establish_a_missing_end():
    records = mr()[:-1]
    records[1]['InstanceNumber'] = records[0]['InstanceNumber']
    observed_codes, _, summary = inspect(records)
    assert 'missing_images_at_end' not in observed_codes
    assert 'spatial_coverage_incomplete' in observed_codes
    assert summary['status'] == 'needs_review'


def test_spatial_deficit_survives_without_numbering_or_a_known_planned_total():
    records = [record for record in mr(volumes=2, explicit_temporal=True)
               if record['InstanceNumber'] != 2]
    for number, record in enumerate(records, 1):
        record['InstanceNumber'] = number
    observed_codes, _, summary = inspect(records)
    assert {'spatial_coverage_incomplete', 'planned_count_unavailable'} <= observed_codes
    assert summary['expected_count'] is None
    assert summary['incomplete_volumes']


def test_pet_holes_continue_to_follow_image_index_not_instance_number():
    records = pet()
    for record, number in zip(records, (1, 2, 3)):
        record['InstanceNumber'] = number
    observed_codes, findings, summary = inspect([records[0], records[2]])
    assert observed_codes == {'pet_index_coverage_incomplete'}
    assert summary['index_field'] == 'ImageIndex'
    assert summary['missing_intervals'] == [[2, 2]]
    assert findings[0].details['index_field'] == 'ImageIndex'


def test_pet_complete_indices_do_not_generate_mr_gap_findings():
    records = pet()
    for record, number in zip(records, (1, 3, 99)):
        record['InstanceNumber'] = number
    observed_codes, _, summary = inspect(records)
    assert observed_codes == set()
    assert summary['index_field'] == 'ImageIndex'
    assert summary['missing_number_count'] == 0


def test_pet_terminal_hole_remains_an_image_index_finding():
    observed_codes, findings, summary = inspect(pet()[:-1])
    assert observed_codes == {'pet_index_coverage_incomplete'}
    assert summary['index_field'] == 'ImageIndex'
    assert summary['coverage_missing_intervals'] == [[3, 3]]
    assert findings[0].details['index_field'] == 'ImageIndex'


def physical_dynamic_pet(slices=3, times=2):
    records = pet(slices=slices, times=times, kind='DYNAMIC')
    for record in records:
        frame, plane = divmod(record['ImageIndex'] - 1, slices)
        number = frame * slices + slices - plane
        record.update(InstanceNumber=number, path=f'I{number:04}.dcm',
                      FrameReferenceTime=frame * 300000,
                      ImagePositionPatient=[0, 0, float(plane)],
                      ImageOrientationPatient=[1, 0, 0, 0, 1, 0])
    return records


def test_pet_reverse_index_order_reports_one_missing_dicom_with_coverage_evidence():
    records = [record for record in physical_dynamic_pet(slices=89, times=8)
               if record['InstanceNumber'] != 118]
    observed_codes, findings, summary = inspect(records)
    assert observed_codes == {'image_number_gaps'}
    assert len(findings) == 1
    item = findings[0]
    assert item.severity == 'error'
    assert item.details['index_field'] == 'InstanceNumber'
    assert item.details['missing_intervals'] == [[118, 118]]
    assert item.details['missing_number_count'] == 1
    evidence = item.details['pet_coverage']
    assert evidence['missing_index_intervals'] == [[150, 150]]
    assert evidence['expected_count'] == 712
    assert evidence['observed_image_count'] == 711
    assert evidence['incomplete_frames'] == [{'frame': 2, 'expected_locations': 89,
                                             'observed_locations': 88, 'frame_reference_time': 300000}]
    assert evidence['instance_slice_to_image_index_slice'][28] == [29, 61]
    assert summary['index_field'] == 'ImageIndex'
    assert summary['missing_intervals'] == [[150, 150]]
    assert summary['instance_number_missing_intervals'] == [[118, 118]]
    assert summary['pet_coverage_consolidation'] == evidence
    assert summary['status'] == 'failed'


def test_pet_without_instance_hole_keeps_coverage_finding():
    records = [record for record in physical_dynamic_pet() if record['ImageIndex'] != 2]
    for number, record in enumerate(records, 1):
        record['InstanceNumber'] = number
    observed_codes, findings, summary = inspect(records)
    assert observed_codes == {'pet_index_coverage_incomplete'}
    assert summary['instance_number_missing_count'] == 0
    assert 'pet_coverage' not in findings[0].details


@pytest.mark.parametrize('change', ['missing_geometry', 'duplicate_index', 'duplicate_number',
                                  'different_frame_hole', 'conflicting_plane', 'conflicting_time'])
def test_pet_equal_deficit_counts_do_not_replace_unvalidated_coverage(change):
    records = [record for record in physical_dynamic_pet(slices=4, times=3)
               if record['InstanceNumber'] != 2]
    if change == 'missing_geometry':
        del records[0]['ImagePositionPatient']
    elif change == 'duplicate_index':
        records[1]['ImageIndex'] = records[0]['ImageIndex']
    elif change == 'duplicate_number':
        records[1]['InstanceNumber'] = records[0]['InstanceNumber']
    elif change == 'different_frame_hole':
        next(record for record in records if record['InstanceNumber'] == 6)['InstanceNumber'] = 2
    elif change == 'conflicting_plane':
        records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient']
    elif change == 'conflicting_time':
        records[-1]['FrameReferenceTime'] = -1
    observed_codes, _, summary = inspect(records)
    assert 'pet_index_coverage_incomplete' in observed_codes
    assert 'image_number_gaps' not in observed_codes
    assert 'pet_coverage_consolidation' not in summary


def test_pet_holes_without_a_complete_observed_plane_map_remain_coverage():
    records = [record for record in physical_dynamic_pet(slices=4, times=3)
               if (record['ImageIndex'] - 1) % 4 != 1]
    observed_codes, _, summary = inspect(records)
    assert observed_codes == {'pet_index_coverage_incomplete'}
    assert 'pet_coverage_consolidation' not in summary


def test_pet_missing_tail_is_not_promoted_even_when_geometry_is_available():
    records = [record for record in physical_dynamic_pet() if record['ImageIndex'] < 6]
    observed_codes, findings, summary = inspect(records)
    assert observed_codes == {'pet_index_coverage_incomplete'}
    assert findings[0].severity == 'review'
    assert summary['coverage_missing_intervals'] == [[6, 6]]


def test_pet_declared_dimension_mismatch_does_not_invent_an_instance_gap():
    records = physical_dynamic_pet()
    for record in records:
        record['NumberOfTimeSlices'] = 3
    observed_codes, findings, summary = inspect(records)
    assert observed_codes == {'pet_index_coverage_incomplete'}
    assert findings[0].severity == 'review'
    assert summary['expected_count'] == 9
    assert summary['instance_number_missing_count'] == 0
    assert 'pet_coverage_consolidation' not in summary


def test_pet_consolidation_preserves_conditional_automatic_reconstruction_exclusion():
    records = [record for record in physical_dynamic_pet() if record['ImageIndex'] != 2]
    for record in records:
        record.update(Manufacturer='GE MEDICAL SYSTEMS', SeriesDescription='i3_dynamic',
                      GE_reconstruction_protocol='Automatic protocol')
    observed_codes, _, summary = inspect(records)
    assert observed_codes == set()
    assert summary['status'] == 'excluded'
    suppressed = summary['suppressed_completeness_findings']
    assert len(suppressed) == 1
    assert suppressed[0]['code'] == 'image_number_gaps'
    assert suppressed[0]['details']['pet_coverage']


@pytest.mark.parametrize('description', DEFAULT_COMPLETENESS_ALLOWLIST)
def test_reporting_consolidation_preserves_developmental_exemptions(tmp_path, description):
    paths = series(tmp_path / '007', instances=(1, 3), expected=3)
    for path in paths:
        image = pydicom.dcmread(path)
        image.SeriesDescription = description
        image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert codes(report) == set()
    assert report['series'][0]['numbering']['status'] == 'excluded'


def test_duplicate_sop_still_has_a_separate_finding_after_consolidation(tmp_path):
    paths = series(tmp_path / '007', instances=(1, 3), expected=3)
    (paths[0].parent / 'copy.dcm').write_bytes(paths[0].read_bytes())
    report = validate_exam(tmp_path, layout='server')
    assert 'image_number_gaps' in codes(report)
    assert 'duplicate_sop_instance' in codes(report)
    assert report['status'] == 'failed'
