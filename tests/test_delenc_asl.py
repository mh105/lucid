"""Raw DelEnc ASL has six independently prescribed reconstructed output passes."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_completeness import mr
from test_validator import codes, series


def delenc(slices=4):
    records = mr(slices=slices, volumes=6)
    recipe = ('PW', 'PD', 'REF', 'PD', 'PW', 'PW')
    for index, record in enumerate(records):
        kind = recipe[index // slices]
        record.update(SeriesDescription='eASL DelEnc 3PLD VasCrush',
                      Manufacturer='GE MEDICAL SYSTEMS', MRAcquisitionType='3D',
                      GE_number_of_acquisitions=6, GE_num_echoes=1, GE_complex_component=2,
                      ImagesInAcquisition=slices * 6, GE_images_in_series=slices * 6,
                      RepetitionTime=6891, EchoTime=22.748,
                      Rows=4, Columns=4, PixelSpacing=[2, 2], SliceThickness=4,
                      SpacingBetweenSlices=4, FrameOfReferenceUID='1.2.826.0.1.3680043.8.498.44')
        record['ImagePositionPatient'][2] *= 4
        if kind == 'PW':
            record.update(ImageType=['DERIVED', 'PRIMARY', 'ASL', 'PERFUSION_ASL'],
                          GE_asl_technique='PSEUDOCONTINUOUS',
                          GE_asl_technique_description='3D pulsed continuous ASL technique')
        elif kind == 'PD':
            record.update(ImageType=['ORIGINAL', 'PRIMARY', 'ASL'],
                          GE_asl_technique='CONTINUOUS',
                          GE_asl_technique_description='3D continuous ASL technique')
        else:
            record['ImageType'] = ['ORIGINAL', 'PRIMARY', 'OTHER']
    return records


def inspect(records):
    return check_completeness(records, '/raw_delenc')


@pytest.mark.parametrize('slices', [4, 36])
def test_six_pass_total_comes_from_independent_declared_dimensions(slices):
    findings, result = inspect(delenc(slices))
    assert findings == []
    assert result['status'] == 'passed'
    assert result['count_model'] == 'ge_delenc_asl_six_pass'
    assert result['expected_count'] == slices * 6
    assert result['expected_volumes'] == 6
    assert result['observed_pass_recipe'] == {'PW': 3, 'PD': 2, 'REF': 1}


@pytest.mark.parametrize('phase', range(6))
def test_whole_missing_passes_are_not_recounted_from_surviving_stacks(phase):
    records = [record for index, record in enumerate(delenc()) if index // 4 != phase]
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'
    assert result['expected_count'] == 24
    assert any(item.code == 'temporal_coverage_incomplete' for item in findings)


@pytest.mark.parametrize('phase', [0, 2])
def test_a_single_surviving_pw_or_reference_stack_cannot_pass(phase):
    records = delenc()[phase * 4:(phase + 1) * 4]
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'
    assert result['expected_count'] == 24
    assert result['observed_volumes'] == 1


@pytest.mark.parametrize('number', [1, 6, 24])
def test_missing_first_interior_and_terminal_images_remain_findings(number):
    records = [record for record in delenc() if record['InstanceNumber'] != number]
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'
    assert result['expected_count'] == 24
    if number == 6:
        assert 'image_number_gaps' in {item.code for item in findings}


def test_equally_shortened_passes_cannot_establish_their_own_spatial_count():
    records = [record for record in delenc() if record['InstanceNumber'] % 4]
    for number, record in enumerate(records, 1):
        record['InstanceNumber'] = number
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'
    assert result['expected_count'] == 24


@pytest.mark.parametrize('same_sop', [False, True])
def test_duplicate_objects_or_planes_cannot_supply_a_missing_output(same_sop):
    records = delenc()
    if same_sop:
        records[-1] = deepcopy(records[-2])
    else:
        records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient'][:]
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


@pytest.mark.parametrize('scope,field,value', [
    ('all', 'GE_number_of_acquisitions', None), ('all', 'GE_number_of_acquisitions', 5),
    ('one', 'GE_number_of_acquisitions', 5), ('all', 'ImagesInAcquisition', 20),
    ('one', 'ImagesInAcquisition', None), ('all', 'GE_locations_in_acquisition', None),
    ('one', 'GE_locations_in_acquisition', 5), ('all', 'GE_locations_in_acquisition', 4.5),
    ('all', 'Manufacturer', 'OTHER VENDOR'), ('all', 'MRAcquisitionType', '2D'),
    ('all', 'GE_num_echoes', 2), ('all', 'EchoNumbers', 2), ('all', 'GE_complex_component', 0),
    ('all', 'NumberOfTemporalPositions', 2), ('one', 'FrameOfReferenceUID', '1.2.3.99'),
    ('one', 'AcquisitionNumber', 2), ('one', 'EchoTime', 10),
    ('one', 'SeriesDescription', 'Other sequence'),
    ('all', 'ImageType', ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
    ('all', 'ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
])
def test_unsupported_or_inconsistent_profiles_cannot_bypass_the_named_model(scope, field, value):
    records = delenc()
    for record in records if scope == 'all' else records[:1]:
        record[field] = value
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


def test_pw_pass_cannot_replace_the_plain_reference_pass():
    records = delenc()
    for index in range(8, 12):
        for field in ('ImageType', 'GE_asl_technique', 'GE_asl_technique_description'):
            records[index][field] = deepcopy(records[0][field])
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('ImagePositionPatient', [1, 0, 12]), ('ImagePositionPatient', [0, 0, 13]),
    ('ImagePositionPatient', [0, 0, float('nan')]), ('ImageOrientationPatient', [0, 1, 0, -1, 0, 0]),
    ('PixelSpacing', [3, 3]), ('Rows', 8), ('SpacingBetweenSlices', 5), ('SliceThickness', 5),
])
def test_all_passes_must_share_one_valid_numbered_physical_grid(field, value):
    records = delenc()
    records[-1][field] = value
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


def test_composite_reconstruction_does_not_inherit_the_raw_six_pass_contract():
    records = delenc()[:20]
    for record in records:
        record.update(SeriesDescription='(per del, mean PW, REF) eASL DelEnc 3PLD VasCrush',
                      ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'])
        record.pop('GE_asl_technique', None)
        record.pop('GE_asl_technique_description', None)
    findings, result = inspect(records)
    assert 'delenc_composite_model_unavailable' in {item.code for item in findings}
    assert result.get('count_model') != 'ge_delenc_asl_six_pass'
    assert result['expected_count'] is None


def write_delenc(tmp_path):
    records = delenc()
    paths = series(tmp_path/'012', instances=range(1, 25), expected=4)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for field in ('SeriesDescription', 'Manufacturer', 'MRAcquisitionType', 'ImageType',
                      'ImagesInAcquisition', 'AcquisitionNumber', 'EchoNumbers', 'RepetitionTime', 'EchoTime',
                      'PixelSpacing', 'SliceThickness', 'SpacingBetweenSlices', 'FrameOfReferenceUID',
                      'ImagePositionPatient', 'ImageOrientationPatient'):
            setattr(ds, field, record[field])
        for group, creator in ((0x19, 'GEMS_ACQU_01'), (0x25, 'GEMS_SERS_01'), (0x43, 'GEMS_PARM_01')):
            ds.add_new((group, 0x10), 'LO', creator)
        ds.add_new((0x19, 0x107E), 'SS', 1)
        ds.add_new((0x25, 0x1011), 'SS', 6)
        ds.add_new((0x43, 0x102F), 'SS', 2)
        if 'GE_asl_technique' in record:
            ds.add_new((0x43, 0x10A3), 'CS', record['GE_asl_technique'])
            ds.add_new((0x43, 0x10A4), 'LO', record['GE_asl_technique_description'])
        ds.save_as(path, enforce_file_format=True)
    return paths


def test_the_six_pass_contract_works_through_real_metadata_extraction(tmp_path):
    write_delenc(tmp_path)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == 24


def test_independent_output_count_does_not_hide_pixel_corruption(tmp_path):
    path = write_delenc(tmp_path)[0]
    ds = pydicom.dcmread(path)
    ds.PixelData = b'\0\0'
    ds.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
