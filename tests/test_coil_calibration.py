"""Body/head calibration stacks need independently declared output dimensions."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.dicom import inspect_dicom
from lucid.validator import validate_exam
from test_completeness import mr
from test_validator import codes, series


def calibration(acquired_locations=4, description='ASSET Cal'):
    """Portable form of the verified 32-acquired/64-reconstructed-plane output."""
    planes = 2 * acquired_locations
    records = mr(slices=planes, volumes=2)
    for index, record in enumerate(records):
        record.update(
            SeriesDescription=description, Manufacturer='GE MEDICAL SYSTEMS',
            ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'], MRAcquisitionType='3D',
            GE_locations_in_acquisition=acquired_locations,
            ImagesInAcquisition=2 * planes, GE_images_in_series=2 * planes,
            GE_num_echoes=1, GE_complex_component=0,
            ReceiveCoilName='RM:8HRBrain' if index < planes else 'BODY',
            Rows=4, Columns=4, PixelSpacing=[4.6875, 4.6875],
            SliceThickness=9.4, SpacingBetweenSlices=4.7,
            ImagePositionPatient=[0, 0, (index % planes) * 4.7],
            FrameOfReferenceUID='1.2.826.0.1.3680043.8.498.42',
            RepetitionTime=1.496, EchoTime=0.52)
    return records


def inspect(records):
    return check_completeness(records, '/calibration')


@pytest.mark.parametrize('description', ['ASSET Cal', 'Cal RM:8HRBrain', 'Calibration Scan'])
@pytest.mark.parametrize('acquired_locations', [4, 32])
def test_body_and_head_coils_pass_with_declared_reconstruction_total(description, acquired_locations):
    findings, result = inspect(calibration(acquired_locations, description))
    assert findings == []
    assert result['status'] == 'passed'
    assert result['mode'] == 'coil_calibration_mr'
    assert result['count_model'] == 'ge_two_coil_calibration'
    assert result['expected_count'] == 4 * acquired_locations
    assert result['unique_dicom_objects'] == 4 * acquired_locations


def test_images_in_series_remains_informational():
    records = calibration()
    for record in records:
        record['GE_images_in_series'] = 9999
    findings, result = inspect(records)
    assert findings == []
    assert result['expected_count'] == 16


@pytest.mark.parametrize('missing_number', [1, 5, 8, 16])
def test_missing_first_internal_and_last_coil_planes_remain_findings(missing_number):
    records = [r for r in calibration() if r['InstanceNumber'] != missing_number]
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'
    if missing_number not in (1, 16):
        assert 'image_number_gaps' in {finding.code for finding in findings}


@pytest.mark.parametrize('missing_coil', ['BODY', 'RM:8HRBrain'])
def test_an_entire_missing_coil_cannot_redefine_the_expected_total(missing_coil):
    records = [r for r in calibration() if r['ReceiveCoilName'] != missing_coil]
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


def test_matching_shortened_coil_stacks_do_not_establish_their_own_coverage():
    records = [r for r in calibration() if r['InstanceNumber'] not in (8, 16)]
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('body_only', [False, True])
def test_surviving_acquisition_plane_count_cannot_bypass_the_coil_model(body_only):
    records = [r for r in calibration()
               if (r['InstanceNumber'] - 1) % 8 < 4
               and (not body_only or r['ReceiveCoilName'] == 'BODY')]
    for number, record in enumerate(records, 1):
        record['InstanceNumber'] = number
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'
    assert result['count_model'] == 'ge_two_coil_calibration'


@pytest.mark.parametrize('same_sop', [False, True])
def test_a_duplicate_cannot_supply_a_missing_coil_plane(same_sop):
    records = calibration()
    if same_sop:
        records[-1] = deepcopy(records[-2])
    else:
        records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient'][:]
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('coil', [None, '', 'OTHER_COIL'])
def test_missing_or_unrecognized_receive_coil_is_not_assumed_complete(coil):
    records = calibration()
    records[-1]['ReceiveCoilName'] = coil
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('ImagePositionPatient', [0, 0, 33.4]),
    ('ImagePositionPatient', [1, 0, 32.9]),
    ('ImagePositionPatient', [0, 0, float('nan')]),
    ('ImageOrientationPatient', [0, 1, 0, -1, 0, 0]),
    ('PixelSpacing', [5, 5]),
    ('Rows', 8),
    ('FrameOfReferenceUID', '1.2.826.0.1.3680043.8.498.43'),
    ('SpacingBetweenSlices', 5),
    ('SpacingBetweenSlices', 0),
    ('SliceThickness', 10),
])
def test_coil_stacks_require_matching_physical_grids(field, value):
    records = calibration()
    records[-1][field] = value
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('scope,value', [('one', None), ('all', None), ('one', 20),
                                        ('all', 15), ('all', 16.5), ('all', 0)])
def test_output_total_must_be_independent_consistent_and_integral(scope, value):
    records = calibration()
    for record in records if scope == 'all' else records[:1]:
        record['ImagesInAcquisition'] = value
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('Manufacturer', 'OTHER VENDOR'),
    ('MRAcquisitionType', '2D'),
    ('ImageType', ['DERIVED', 'PRIMARY', 'OTHER']),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY']),
    ('ImageType', ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
    ('EchoNumbers', 2),
    ('GE_num_echoes', 2),
    ('GE_complex_component', 2),
    ('NumberOfTemporalPositions', 2),
    ('GE_locations_in_acquisition', 3),
])
def test_unsupported_calibration_dimensions_are_not_a_clean_count(field, value):
    records = calibration()
    for record in records:
        record[field] = value
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('field', ['AcquisitionNumber', 'TemporalPositionIdentifier'])
def test_different_time_or_acquisition_groups_cannot_hide_behind_coil_labels(field):
    records = calibration()
    for index, record in enumerate(records):
        record[field] = 1 if index < 8 else 2
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


def test_description_alone_does_not_accept_an_unrelated_mixed_series():
    records = calibration()
    records[-1]['SeriesDescription'] = 'Ax T2'
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


def test_generic_mr_completeness_is_unchanged():
    findings, result = inspect(mr(slices=4))
    assert findings == []
    assert result['mode'] == 'single_volume_mr'
    assert result['expected_count'] == 4


def write_calibration(tmp_path, description='ASSET Cal'):
    records = calibration(description=description)
    paths = series(tmp_path / '010', instances=range(1, len(records) + 1), expected=4)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for key in ('SeriesDescription', 'Manufacturer', 'ImageType', 'MRAcquisitionType',
                    'ImagesInAcquisition', 'EchoNumbers', 'AcquisitionNumber',
                    'ReceiveCoilName', 'PixelSpacing', 'SliceThickness', 'SpacingBetweenSlices',
                    'ImagePositionPatient', 'ImageOrientationPatient', 'FrameOfReferenceUID',
                    'RepetitionTime', 'EchoTime'):
            setattr(ds, key, record[key])
        ds.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        ds.add_new((0x19, 0x107E), 'SS', record['GE_num_echoes'])
        ds.add_new((0x43, 0x10), 'LO', 'GEMS_PARM_01')
        ds.add_new((0x43, 0x102F), 'SS', record['GE_complex_component'])
        ds.save_as(path, enforce_file_format=True)
    return paths


@pytest.mark.parametrize('description', ['ASSET Cal', 'Cal RM:8HRBrain', 'Calibration Scan'])
def test_real_header_extraction_and_exam_validation_use_the_coil_model(tmp_path, description):
    paths = write_calibration(tmp_path, description)
    record, findings = inspect_dicom(paths[0])
    assert findings == []
    assert record['ReceiveCoilName'] == 'RM:8HRBrain'
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == 16
    assert report['series'][0]['numbering']['count_model'] == 'ge_two_coil_calibration'


def test_complete_calibration_model_does_not_hide_pixel_corruption(tmp_path):
    paths = write_calibration(tmp_path)
    ds = pydicom.dcmread(paths[0])
    ds.PixelData = b'\0\0'
    ds.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
