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


def qsm_files(tmp_path):
    records = qsm()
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
