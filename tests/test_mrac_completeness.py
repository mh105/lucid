"""GE Dixon component counts must come from independent reconstruction metadata."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_completeness import mr
from test_validator import codes, series


def mrac(component='water', acquired=4):
    records = mr(slices=acquired * 2)
    labels = {'water': 'WATER', 'fat': 'FAT', 'inphase': 'InPhase', 'outphase': 'OutPhase'}
    tokens = {'water': 'WATER', 'fat': 'FAT', 'inphase': 'IN_PHASE', 'outphase': 'OUT_PHASE'}
    for index, record in enumerate(records):
        record.update(SeriesDescription=f'{labels[component]}: MRAC 1 - Static Emission',
                      Manufacturer='GE MEDICAL SYSTEMS', MRAcquisitionType='3D',
                      ImageType=['DERIVED', 'PRIMARY', 'DIXON', tokens[component]]
                      if component in {'water', 'fat'} else ['ORIGINAL', 'PRIMARY', 'OTHER', tokens[component]],
                      GE_locations_in_acquisition=acquired, ImagesInAcquisition=acquired * 8,
                      GE_images_in_series=acquired * 8, GE_num_echoes=1, GE_complex_component=0,
                      Rows=4, Columns=4, PixelSpacing=[2, 2],
                      EchoTime=1.674, RepetitionTime=4.048,
                      FrameOfReferenceUID='1.2.826.0.1.3680043.8.498.42',
                      SliceThickness=5.2, SpacingBetweenSlices=2.6,
                      ImagePositionPatient=[0, 0, index * 2.6])
    return records


def inspect(records):
    return check_completeness(records, '/mrac')


@pytest.mark.parametrize('component', ['water', 'fat', 'inphase', 'outphase'])
@pytest.mark.parametrize('acquired', [4, 60])
def test_dixon_components_use_the_declared_reconstructed_output_count(component, acquired):
    findings, summary = inspect(mrac(component, acquired))
    assert not findings
    assert summary['status'] == 'passed'
    assert summary['count_model'] == 'ge_dixon_mrac_component'
    assert summary['expected_count'] == acquired * 2
    assert summary['acquisition_output_total'] == acquired * 8
    assert summary['observed_spatial_locations'] == acquired * 2


@pytest.mark.parametrize('number', [1, 4, 8])
def test_missing_component_planes_remain_flagged(number):
    records = [record for record in mrac() if record['InstanceNumber'] != number]
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 8
    if number == 4:
        assert 'image_number_gaps' in {item.code for item in findings}


def test_only_the_acquisition_plane_count_surviving_cannot_pass_a_generic_model():
    findings, summary = inspect(mrac()[:4])
    assert findings
    assert summary['status'] != 'passed'
    assert summary['count_model'] == 'ge_dixon_mrac_component'
    assert summary['expected_count'] == 8


@pytest.mark.parametrize('component', ['water', 'fat', 'inphase', 'outphase'])
def test_already_reconstructed_120_location_exports_keep_the_existing_count(component):
    records = mrac(component, acquired=60)
    for record in records:
        record['GE_locations_in_acquisition'] = 120
    findings, summary = inspect(records)
    assert not findings
    assert summary['status'] == 'passed'
    assert summary['expected_count'] == 120
    assert summary.get('count_model') != 'ge_dixon_mrac_component'


@pytest.mark.parametrize('missing', [0, -1])
def test_missing_planes_in_already_reconstructed_exports_remain_flagged(missing):
    records = mrac(acquired=60)
    for record in records:
        record['GE_locations_in_acquisition'] = 120
    records.pop(missing)
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 120


def test_a_31_image_fragment_keeps_the_independently_declared_120_location_target():
    records = mrac('outphase', acquired=60)[:31]
    for record in records:
        record['GE_locations_in_acquisition'] = 120
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 120
    assert summary.get('count_model') != 'ge_dixon_mrac_component'


@pytest.mark.parametrize('field,value', [
    ('ImagesInAcquisition', None), ('ImagesInAcquisition', 24), ('ImagesInAcquisition', 32.5),
    ('GE_locations_in_acquisition', None), ('GE_locations_in_acquisition', 4.5),
    ('Manufacturer', 'OTHER VENDOR'), ('MRAcquisitionType', '2D'),
    ('EchoNumbers', 2), ('GE_num_echoes', 2), ('GE_complex_component', 2),
    ('FrameOfReferenceUID', None), ('EchoTime', 0), ('RepetitionTime', None),
    ('NumberOfTemporalPositions', 2), ('TemporalPositionIdentifier', 2),
    ('ImageType', ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE', 'DIXON', 'WATER']),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY', 'DIXON', 'WATER']),
    ('ImageType', ['DERIVED', 'PRIMARY', 'DIXON', 'FAT']),
])
def test_unsupported_component_metadata_does_not_silently_fall_through(field, value):
    records = mrac()
    for record in records:
        record[field] = value
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'
    assert summary['count_model'] == 'ge_dixon_mrac_component'


@pytest.mark.parametrize('field,value', [
    ('ImagesInAcquisition', None), ('ImagesInAcquisition', 40),
    ('GE_locations_in_acquisition', None), ('GE_locations_in_acquisition', 5),
    ('AcquisitionNumber', 2), ('SeriesDescription', 'FAT: MRAC 1 - Static Emission'),
    ('FrameOfReferenceUID', '1.2.826.0.1.3680043.8.498.43'), ('EchoTime', 2),
])
def test_partial_or_inconsistent_metadata_cannot_define_the_prescription(field, value):
    records = mrac()
    records[-1][field] = value
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'


@pytest.mark.parametrize('problem', ['duplicate_sop', 'duplicate_plane', 'wrong_spacing',
                                    'wrong_thickness', 'in_plane_shift', 'bad_orientation'])
def test_invalid_reconstructed_geometry_is_not_a_clean_count(problem):
    records = mrac()
    if problem == 'duplicate_sop':
        records[-1] = deepcopy(records[-2])
    elif problem == 'duplicate_plane':
        records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient'][:]
    elif problem == 'wrong_spacing':
        for record in records:
            record['SpacingBetweenSlices'] = 5.2
    elif problem == 'wrong_thickness':
        for record in records:
            record['SliceThickness'] = 2.6
    elif problem == 'in_plane_shift':
        records[-1]['ImagePositionPatient'][0] = 1
    else:
        records[-1]['ImageOrientationPatient'] = [0, 1, 0, 0, 0, 1]
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'


def test_ge_images_in_series_is_still_informational():
    records = mrac()
    for record in records:
        record['GE_images_in_series'] = 9999
    findings, summary = inspect(records)
    assert not findings
    assert summary['expected_count'] == 8


def test_unrelated_sequence_does_not_receive_the_dixon_count_model():
    records = mrac()
    for record in records:
        record['SeriesDescription'] = 'Other reconstruction'
    findings, summary = inspect(records)
    assert findings
    assert summary.get('count_model') != 'ge_dixon_mrac_component'


def write_mrac(tmp_path, component):
    records = mrac(component)
    paths = series(tmp_path / '009', instances=range(1, len(records) + 1), expected=4)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for field in ('SeriesDescription', 'Manufacturer', 'MRAcquisitionType', 'ImageType',
                      'ImagesInAcquisition', 'EchoNumbers', 'AcquisitionNumber', 'Rows', 'Columns', 'PixelSpacing',
                      'EchoTime', 'RepetitionTime', 'FrameOfReferenceUID',
                      'SliceThickness', 'SpacingBetweenSlices', 'ImagePositionPatient', 'ImageOrientationPatient'):
            setattr(ds, field, record[field])
        ds.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        ds.add_new((0x19, 0x107E), 'SS', 1)
        ds.add_new((0x43, 0x10), 'LO', 'GEMS_PARM_01')
        ds.add_new((0x43, 0x102F), 'SS', 0)
        ds.save_as(path, enforce_file_format=True)
    return paths


@pytest.mark.parametrize('component', ['water', 'inphase'])
def test_dixon_component_model_runs_through_real_dicom_extraction(tmp_path, component):
    write_mrac(tmp_path, component)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['count_model'] == 'ge_dixon_mrac_component'
    assert report['series'][0]['numbering']['expected_count'] == 8


def test_complete_mrac_component_does_not_hide_pixel_corruption(tmp_path):
    path = write_mrac(tmp_path, 'water')[0]
    ds = pydicom.dcmread(path)
    ds.PixelData = b'\0\0'
    ds.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
