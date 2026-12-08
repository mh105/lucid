"""B1 mapping has two independently declared output types on one slice grid."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_completeness import mr
from test_validator import codes, series


def b1_map(slices=4):
    records = mr(slices=slices, volumes=2)
    for index, record in enumerate(records):
        record.update(SeriesDescription='B1 MAP', Manufacturer='GE MEDICAL SYSTEMS',
                      MRAcquisitionType='2D', ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'],
                      ImagesInAcquisition=2*slices, GE_num_echoes=1, GE_complex_component=0,
                      GE_number_of_acquisitions=slices, GE_vas_collapse=0 if index < slices else 2,
                      Rows=4, Columns=4, PixelSpacing=[1.875, 1.875],
                      ImagePositionPatient=[0, 0, (index % slices)*6.0],
                      SpacingBetweenSlices=6.0, SliceThickness=5.0,
                      FrameOfReferenceUID='1.2.826.0.1.3680043.8.498.45')
    return records


def inspect(records):
    return check_completeness(records, '/b1')


@pytest.mark.parametrize('slices', [4, 28])
def test_declared_b1_pair_passes_without_a_temporal_total(slices):
    findings, result = inspect(b1_map(slices))
    assert findings == []
    assert result['status'] == 'passed'
    assert result['count_model'] == 'ge_b1_two_output'
    assert result['expected_count'] == 2*slices


@pytest.mark.parametrize('missing', ['first', 'interior', 'last', 'whole_type', 'same_plane_both'])
def test_missing_b1_images_cannot_redefine_the_output_total(missing):
    records = b1_map()
    if missing in {'first', 'interior', 'last'}:
        records.pop({'first': 0, 'interior': 2, 'last': -1}[missing])
    elif missing == 'whole_type':
        records = records[:4]
    else:
        records = [r for r in records if r['InstanceNumber'] not in (4, 8)]
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'
    assert result['expected_count'] == 8


@pytest.mark.parametrize('same_sop', [False, True])
def test_b1_duplicate_cannot_replace_a_missing_plane(same_sop):
    records = b1_map()
    if same_sop:
        records[-1] = deepcopy(records[-2])
    else:
        records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient'][:]
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('ImagesInAcquisition', None), ('ImagesInAcquisition', 9),
    ('GE_locations_in_acquisition', 3), ('GE_vas_collapse', None), ('GE_vas_collapse', 3),
    ('GE_number_of_acquisitions', 2), ('GE_num_echoes', 2), ('EchoNumbers', 2),
    ('AcquisitionNumber', 2),
    ('GE_complex_component', 2), ('MRAcquisitionType', '3D'), ('Manufacturer', 'OTHER'),
    ('ImageType', ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
    ('ImageType', ['NOT_ORIGINAL', 'PRIMARY', 'OTHER']),
    ('NumberOfTemporalPositions', 2),
])
def test_unsupported_b1_dimensions_remain_explicit(field, value):
    records = b1_map()
    records[-1][field] = value
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('ImagePositionPatient', [1, 0, 18]), ('ImagePositionPatient', [0]),
    ('ImagePositionPatient', [0, 0, 18.5]), ('PixelSpacing', [1.875]),
    ('ImageOrientationPatient', [0, 1, 0, 1, 0, 0]),
    ('SpacingBetweenSlices', 7), ('FrameOfReferenceUID', '1.2.3.56'),
])
def test_b1_outputs_require_matching_physical_plane_grids(field, value):
    records = b1_map()
    records[-1][field] = value
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


def write_b1(tmp_path):
    records = b1_map()
    paths = series(tmp_path/'009', instances=range(1, len(records)+1), expected=4)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for key in ('SeriesDescription', 'Manufacturer', 'MRAcquisitionType', 'ImageType',
                    'ImagesInAcquisition', 'EchoNumbers', 'AcquisitionNumber',
                    'PixelSpacing', 'ImagePositionPatient', 'ImageOrientationPatient',
                    'SpacingBetweenSlices', 'SliceThickness', 'FrameOfReferenceUID'):
            setattr(ds, key, record[key])
        ds.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        ds.add_new((0x19, 0x107E), 'SS', 1)
        ds.add_new((0x25, 0x10), 'LO', 'GEMS_SERS_01')
        ds.add_new((0x25, 0x1011), 'SS', record['GE_number_of_acquisitions'])
        ds.add_new((0x43, 0x10), 'LO', 'GEMS_PARM_01')
        ds.add_new((0x43, 0x102F), 'SS', 0)
        ds.add_new((0x43, 0x1030), 'SS', record['GE_vas_collapse'])
        ds.save_as(path, enforce_file_format=True)
    return paths


def test_b1_count_model_works_through_real_dicom_parsing(tmp_path):
    write_b1(tmp_path)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == 8


def test_b1_count_model_preserves_pixel_corruption(tmp_path):
    paths = write_b1(tmp_path)
    ds = pydicom.dcmread(paths[0]); ds.PixelData = b'\0\0'
    ds.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
