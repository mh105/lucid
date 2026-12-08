import pydicom
import pytest

from lucid import validate_exam
from lucid.completeness import _geometry, check_completeness
from lucid.dicom import inspect_dicom
from lucid.qsm import ge_qsm_groups
from test_validator import codes, series


def qsm(slices=3, echoes=2, components=(0, 2, 3)):
    records = []
    total = slices * echoes * len(components)
    for z in range(slices):
        for echo in range(1, echoes + 1):
            for component in components:
                number = len(records) + 1
                records.append({
                    'is_image': True, 'path': f'I{number}.dcm', 'SOPInstanceUID': f'1.2.30.{number}',
                    'Modality': 'MR', 'Manufacturer': 'GE MEDICAL SYSTEMS',
                    'SeriesDescription': 'QSM synthetic', 'InstanceNumber': number,
                    'MRAcquisitionType': '3D', 'ImageType': ['ORIGINAL', 'PRIMARY', 'OTHER'],
                    'ImagePositionPatient': [0, 0, z],
                    'ImageOrientationPatient': [1, 0, 0, 0, 1, 0],
                    'EchoNumbers': echo, 'EchoTime': 3.2 * echo, 'GE_num_echoes': echoes,
                    'GE_complex_component': component, 'GE_locations_in_acquisition': slices,
                    'ImagesInAcquisition': total, 'GE_images_in_series': total * 4,
                    'AcquisitionNumber': 1,
                })
    return records


def grouped(records):
    locations, _, error = _geometry(records)
    assert error is None
    findings, summary = [], {}
    result = ge_qsm_groups(records, locations, records[0]['GE_locations_in_acquisition'],
                           findings, summary, '/qsm')
    return result, findings, summary


@pytest.mark.parametrize('slices,echoes,components', [(3, 2, (0, 2, 3)), (4, 3, (0, 1))])
def test_ge_qsm_groups_use_echo_component_and_declared_spatial_count(slices, echoes, components):
    records = qsm(slices, echoes, components)
    (labels, total, sources), findings, result = grouped(records)
    assert findings == []
    assert total == len(records) and sources
    assert len(set(labels)) == echoes * len(components)
    assert all(item['observed_spatial_locations'] == slices for item in result['qsm_echo_component_groups'])


def test_actual_interleaved_qsm_pattern_exposes_two_incomplete_real_stacks():
    records = [record for record in qsm(116, 12) if record['InstanceNumber'] not in {2984, 3623}]
    (labels, total, sources), findings, result = grouped(records)
    assert findings == []
    assert total == 4176 and len(labels) == 4174
    incomplete = [item for item in result['qsm_echo_component_groups'] if item['observed_spatial_locations'] != 116]
    assert {(item['echo'], item['component'], item['observed_spatial_locations'])
            for item in incomplete} == {(8, 'real', 115), (11, 'real', 115)}
    assert all(len(item['missing_reference_location_ids']) == 1 for item in incomplete)


@pytest.mark.parametrize('field,value', [('EchoNumbers', 0), ('GE_complex_component', 9),
                                        ('GE_complex_component', None), ('EchoTime', None)])
def test_missing_or_unsupported_qsm_group_metadata_stays_explicit(field, value):
    records = qsm()
    records[0][field] = value
    (labels, total, sources), findings, result = grouped(records)
    assert labels is None and total is None
    assert {item.code for item in findings} == {'qsm_grouping_unavailable'}


def test_qsm_echo_time_must_be_consistent_across_components_and_positions():
    records = qsm()
    records[0]['EchoTime'] += 1
    (labels, total, sources), findings, result = grouped(records)
    assert labels is None
    assert {item.code for item in findings} == {'qsm_grouping_unavailable'}


@pytest.mark.parametrize('field', ['ImagesInAcquisition', 'GE_num_echoes'])
def test_unknown_expected_total_preserves_received_qsm_stack_grouping(field):
    records = qsm()
    del records[0][field]
    (labels, total, sources), findings, result = grouped(records)
    assert labels is not None and total is None
    assert len(result['qsm_echo_component_groups']) == 6


def test_unknown_qsm_total_with_explicit_single_timepoint_keeps_component_groups():
    records = qsm()
    for record in records:
        record['NumberOfTemporalPositions'] = 1
        del record['ImagesInAcquisition']
    findings, result = check_completeness(records, '/qsm')
    assert result['grouping'] == 'GE EchoNumbers + image component'
    assert result['observed_volumes'] == 6
    assert result['expected_count'] is None
    assert 'temporal_coverage_incomplete' not in {item.code for item in findings}
    assert 'planned_count_unavailable' in {item.code for item in findings}


def test_observed_components_do_not_invent_a_whole_output_total():
    records = [record for record in qsm() if record['GE_complex_component'] != 2]
    (labels, total, sources), findings, result = grouped(records)
    assert labels is not None and total is None
    assert all(item['observed_spatial_locations'] == 3 for item in result['qsm_echo_component_groups'])


def per_component_qsm():
    records = qsm()
    for record in records:
        record.update(SeriesDescription='QSM-rhrcctrl29', ImagesInAcquisition=6, GE_images_in_series=6)
    return records


@pytest.mark.parametrize('description', ['QSM-rhrcctrl29', ' qsm-RHRCCTRL29 '])
def test_named_qsm_uses_declared_per_component_count_and_records_empirical_scope(description):
    records = per_component_qsm()
    for record in records:
        record['SeriesDescription'] = description
    findings, result = check_completeness(records, '/qsm')
    assert findings == [] and result['status'] == 'passed'
    assert result['expected_count'] == 18 and result['expected_volumes'] == 6
    evidence = result['qsm_observed_component_total']
    assert evidence['declared_images_per_component'] == 6
    assert evidence['observed_component_codes'] == [0, 2, 3]
    assert evidence['observed_component_count'] == 3 and evidence['calculated_expected_total'] == 18
    assert evidence['planned_component_set'] is None
    assert 'wholly absent component' in evidence['limitation']
    assert result['informational_notes'][0]['details'] == evidence


def test_named_qsm_missing_slice_retains_expected_total_and_spatial_deficit():
    records = per_component_qsm()
    records.pop(4)
    findings, result = check_completeness(records, '/qsm')
    assert result['expected_count'] == 18
    assert len(result['incomplete_volumes']) == 1
    assert result['incomplete_volumes'][0]['observed_locations'] == 2
    assert 'image_number_gaps' in {item.code for item in findings}
    assert 'planned_count_unavailable' not in {item.code for item in findings}


@pytest.mark.parametrize('whole_echo', [True, False])
def test_named_qsm_missing_echo_or_component_echo_stack_keeps_volume_mismatch(whole_echo):
    records = [record for record in per_component_qsm()
               if record['EchoNumbers'] != 2 or not whole_echo and record['GE_complex_component'] != 2]
    for index, record in enumerate(records, 1):
        record['InstanceNumber'] = index
    findings, result = check_completeness(records, '/qsm')
    assert result['expected_count'] == 18 and result['expected_volumes'] == 6
    assert result['observed_volumes'] == (3 if whole_echo else 5)
    assert 'temporal_coverage_incomplete' in {item.code for item in findings}
    assert 'planned_count_unavailable' not in {item.code for item in findings}


def test_named_qsm_observed_component_policy_cannot_detect_a_wholly_absent_component():
    records = [record for record in per_component_qsm() if record['GE_complex_component'] != 2]
    for index, record in enumerate(records, 1):
        record['InstanceNumber'] = index
    findings, result = check_completeness(records, '/qsm')
    assert findings == [] and result['expected_count'] == 12
    assert result['qsm_observed_component_total']['observed_component_codes'] == [0, 3]
    assert result['qsm_observed_component_total']['planned_component_set'] is None


def test_named_qsm_one_surviving_component_echo_stack_does_not_become_a_single_volume_map():
    records = [record for record in per_component_qsm()
               if record['GE_complex_component'] == 0 and record['EchoNumbers'] == 1]
    for index, record in enumerate(records, 1):
        record['InstanceNumber'] = index
    findings, result = check_completeness(records, '/qsm')
    assert result['expected_count'] == 6
    assert result['expected_volumes'] == 2 and result['observed_volumes'] == 1
    assert 'temporal_coverage_incomplete' in {item.code for item in findings}


@pytest.mark.parametrize('invalid_echoes', [None, 3])
def test_named_qsm_one_surviving_stack_does_not_certify_missing_or_conflicting_echo_counts(invalid_echoes):
    records = [record for record in per_component_qsm()
               if record['GE_complex_component'] == 0 and record['EchoNumbers'] == 1]
    records[1]['GE_num_echoes'] = invalid_echoes
    findings, result = check_completeness(records, '/qsm')
    assert result['expected_count'] is None
    assert 'planned_count_unavailable' in {item.code for item in findings}


def test_named_qsm_single_observed_component_retains_empirical_count_provenance():
    records = [record for record in per_component_qsm() if record['GE_complex_component'] == 0]
    for index, record in enumerate(records, 1):
        record['InstanceNumber'] = index
    findings, result = check_completeness(records, '/qsm')
    assert findings == [] and result['expected_count'] == 6
    assert result['qsm_observed_component_total']['observed_component_codes'] == [0]
    assert result['informational_notes'][0]['code'] == 'qsm_observed_component_total'


@pytest.mark.parametrize('field,value', [('GE_locations_in_acquisition', None), ('GE_images_in_series', 7)])
def test_named_qsm_single_component_cannot_bypass_failed_count_corroboration(field, value):
    records = [record for record in per_component_qsm() if record['GE_complex_component'] == 0]
    records[1][field] = value
    (labels, total, sources), _, result = grouped(records)
    assert labels is not None and total is None
    assert 'qsm_observed_component_total' not in result


@pytest.mark.parametrize('field,value', [
    ('ImagesInAcquisition', None), ('ImagesInAcquisition', 7), ('ImagesInAcquisition', 6.5),
    ('GE_num_echoes', None), ('GE_num_echoes', 3), ('GE_num_echoes', 2.5),
    ('GE_locations_in_acquisition', None), ('GE_locations_in_acquisition', 3.5),
    ('GE_images_in_series', 7), ('GE_images_in_series', 6.5),
])
def test_named_qsm_does_not_derive_total_from_missing_or_conflicting_count_metadata(field, value):
    records = per_component_qsm()
    records[1][field] = value
    (labels, total, sources), _, result = grouped(records)
    assert labels is not None and total is None
    assert 'qsm_observed_component_total' not in result


def test_named_qsm_can_use_standard_per_component_count_without_redundant_private_count():
    records = per_component_qsm()
    for record in records:
        del record['GE_images_in_series']
    findings, result = check_completeness(records, '/qsm')
    assert findings == [] and result['expected_count'] == 18


@pytest.mark.parametrize('description', ['QSM synthetic', 'QSM-rhrcctrl29 repeat'])
def test_observed_component_count_policy_does_not_apply_to_other_qsm_descriptions(description):
    records = per_component_qsm()
    records[0]['SeriesDescription'] = description
    (labels, total, sources), _, result = grouped(records)
    assert labels is not None and total is None
    assert 'qsm_observed_component_total' not in result


def test_named_qsm_geometry_and_duplicate_planes_remain_reportable():
    records = per_component_qsm()
    records[1]['ImagePositionPatient'] = [0, 0, .5]
    findings, result = check_completeness(records, '/qsm')
    assert result['expected_count'] == 18
    assert 'qsm_spatial_grid_inconsistent' in {item.code for item in findings}
    records = per_component_qsm()
    records[-1]['ImagePositionPatient'] = records[5]['ImagePositionPatient']
    findings, result = check_completeness(records, '/qsm')
    assert result['expected_count'] == 18
    assert 'spatial_coverage_incomplete' in {item.code for item in findings}


def test_equal_plane_counts_do_not_hide_disagreement_between_qsm_spatial_grids():
    records = qsm()
    records[1]['ImagePositionPatient'] = [0, 0, .5]
    (labels, total, sources), findings, result = grouped(records)
    assert all(item['observed_spatial_locations'] == 3 for item in result['qsm_echo_component_groups'])
    assert {item.code for item in findings} == {'qsm_spatial_grid_inconsistent'}


@pytest.mark.parametrize('field,value', [('Manufacturer', 'SIEMENS'), ('MRAcquisitionType', '2D'),
                                        ('NumberOfTemporalPositions', 2),
                                        ('ImageType', ['DERIVED', 'PRIMARY', 'OTHER'])])
def test_qsm_rule_does_not_claim_unverified_export_types(field, value):
    records = qsm()
    for record in records:
        record[field] = value
    result, findings, summary = grouped(records)
    assert result is None


def qsm_files(tmp_path, records=None):
    records = qsm() if records is None else records
    paths = series(tmp_path / '010', instances=range(1, len(records) + 1), expected=3)
    for path, record in zip(paths, records):
        image = pydicom.dcmread(path)
        for field in ('Manufacturer', 'SeriesDescription', 'MRAcquisitionType', 'ImageType',
                      'ImagePositionPatient', 'ImageOrientationPatient', 'EchoNumbers', 'EchoTime',
                      'ImagesInAcquisition', 'AcquisitionNumber'):
            setattr(image, field, record[field])
        image.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        image.add_new((0x19, 0x107E), 'SS', 2)
        image.add_new((0x43, 0x10), 'LO', 'GEMS_PARM_01')
        image.add_new((0x43, 0x102F), 'SS', record['GE_complex_component'])
        image[(0x25, 0x1007)].value = record['GE_images_in_series']
        image.save_as(path, enforce_file_format=True)
    return paths


def test_ge_component_zero_is_extracted_with_verified_private_creator(tmp_path):
    paths = qsm_files(tmp_path)
    record, findings = inspect_dicom(paths[0])
    assert record['GE_complex_component'] == 0
    image = pydicom.dcmread(paths[0])
    image[(0x43, 0x10)].value = 'OTHER_VENDOR'
    image.save_as(paths[0], enforce_file_format=True)
    record, findings = inspect_dicom(paths[0])
    assert 'GE_complex_component' not in record


def test_complete_real_dicom_qsm_uses_component_grouping(tmp_path):
    qsm_files(tmp_path)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    result = report['series'][0]['numbering']
    assert result['grouping'] == 'GE EchoNumbers + image component'
    assert result['expected_count'] == 18
    assert result['observed_volumes'] == 6


def test_missing_qsm_slice_keeps_per_stack_spatial_evidence(tmp_path):
    paths = qsm_files(tmp_path)
    paths[4].unlink()
    report = validate_exam(tmp_path, layout='server')
    assert 'image_number_gaps' in codes(report)
    assert 'volume_grouping_unavailable' not in codes(report)
    result = report['series'][0]['numbering']
    assert result['expected_count'] == 18
    assert len(result['incomplete_volumes']) == 1
    assert result['incomplete_volumes'][0]['observed_locations'] == 2


def test_qsm_geometry_mismatch_survives_an_unrelated_numbering_gap():
    records = qsm()
    records[1]['ImagePositionPatient'] = [0, 0, .5]
    records = [record for record in records if record['InstanceNumber'] != 5]
    findings, summary = check_completeness(records, '/qsm')
    assert {'image_number_gaps', 'qsm_spatial_grid_inconsistent'} <= {item.code for item in findings}


def test_qsm_grouping_does_not_mask_pixel_corruption(tmp_path):
    paths = qsm_files(tmp_path)
    image = pydicom.dcmread(paths[0])
    image.PixelData = b'\0\0'
    image.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert 'pixel_length_mismatch' in codes(report)
    assert report['status'] == 'failed'


@pytest.mark.parametrize('issue', ['duplicate', 'pixel_corruption'])
def test_named_qsm_empirical_total_does_not_waive_integrity_findings(tmp_path, issue):
    paths = qsm_files(tmp_path, per_component_qsm())
    if issue == 'duplicate':
        (paths[0].parent / 'extra_copy.dcm').write_bytes(paths[0].read_bytes())
    else:
        image = pydicom.dcmread(paths[0])
        image.PixelData = b'\0\0'
        image.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['series'][0]['numbering']['expected_count'] == 18
    assert ('duplicate_sop_instance' if issue == 'duplicate' else 'pixel_length_mismatch') in codes(report)
    assert report['status'] in {'needs_review', 'failed'}


def test_multiple_acquisitions_are_not_merged_into_one_echo_component_set():
    first, second = qsm(), qsm()
    records = first + second
    for index, record in enumerate(records):
        record.update(InstanceNumber=index + 1, SOPInstanceUID=f'1.2.50.{index + 1}',
                      AcquisitionNumber=1 if index < len(first) else 2,
                      ImagesInAcquisition=len(records))
    findings, summary = check_completeness(records, '/qsm')
    assert summary['status'] == 'not_assessed'
    assert 'volume_grouping_unavailable' in {item.code for item in findings}
    assert 'spatial_coverage_incomplete' not in {item.code for item in findings}


@pytest.mark.parametrize('description', ['MAG', 'PHS', 'QSM', 'SWI', 'R2*'])
def test_single_volume_maps_do_not_inherit_source_echo_component_dimensions(description):
    records = qsm(slices=3, echoes=1, components=(3,))
    for record in records:
        record.update(SeriesDescription=description, EchoNumbers=12, EchoTime=38.408,
                      GE_num_echoes=12, ImagesInAcquisition=4176, GE_images_in_series=4176)
    findings, summary = check_completeness(records, '/map')
    assert findings == []
    assert summary['mode'] == 'single_volume_mr'
    assert summary['expected_count'] == 3
    assert 'qsm_echo_component_groups' not in summary
