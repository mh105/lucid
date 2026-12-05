"""Count models must work through real DICOM parsing, with private creators."""
import pydicom
import pytest

from lucid.dicom import inspect_dicom
from lucid.validator import validate_exam
from test_ge_asl_completeness import ge_product_asl
from test_ge_diffusion_completeness import diffusion
from test_validator import codes, series


PRIVATE_FIELDS = {
    'GE_diffusion_directions': (0x19, 0x10E0, 'DS'),
    'GE_diffusion_b0_volumes': (0x19, 0x10DF, 'DS'),
    'GE_diffusion_type': (0x21, 0x105A, 'SL'),
    'GE_number_of_acquisitions': (0x25, 0x1011, 'SS'),
    'GE_vas_collapse': (0x43, 0x1030, 'SS'),
    'GE_asl_technique': (0x43, 0x10A3, 'CS'),
    'GE_asl_technique_description': (0x43, 0x10A4, 'LO'),
}
CREATORS = {0x19: 'GEMS_ACQU_01', 0x21: 'GEMS_RELA_01',
            0x25: 'GEMS_SERS_01', 0x43: 'GEMS_PARM_01'}


def write_records(tmp_path, records):
    paths = series(tmp_path / '007', instances=range(1, len(records) + 1),
                   expected=records[0]['GE_locations_in_acquisition'])
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for name in ('Manufacturer', 'SoftwareVersions', 'ImageType', 'MRAcquisitionType',
                     'EchoNumbers', 'ImagesInAcquisition', 'ImagePositionPatient', 'ImageOrientationPatient'):
            if name in record:
                setattr(ds, name, record[name])
        for group, creator in CREATORS.items():
            ds.add_new((group, 0x10), 'LO', creator)
        for name, (group, element, vr) in PRIVATE_FIELDS.items():
            if name in record:
                ds.add_new((group, element), vr, record[name])
        ds.save_as(path, enforce_file_format=True)
    return paths


@pytest.mark.parametrize('kind', ['dti', 'dwi', 'asl'])
def test_ge_count_model_runs_through_real_header_extraction(tmp_path, kind):
    records = ge_product_asl(slices=4) if kind == 'asl' else diffusion(kind=7 if kind == 'dwi' else 16)
    write_records(tmp_path, records)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == len(records)


@pytest.mark.parametrize('group', CREATORS)
def test_new_private_fields_require_their_correct_creator(tmp_path, group):
    records = diffusion()
    records[0].update(GE_asl_technique='PSEUDOCONTINUOUS',
                      GE_asl_technique_description='3D pulsed continuous ASL technique',
                      GE_number_of_acquisitions=2)
    path = write_records(tmp_path, records)[0]
    ds = pydicom.dcmread(path)
    ds[(group, 0x10)].value = 'OTHER_VENDOR'
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert not findings
    for key, (field_group, _, _) in PRIVATE_FIELDS.items():
        if field_group == group:
            assert key not in record


def test_known_ge_output_count_does_not_hide_pixel_corruption(tmp_path):
    path = write_records(tmp_path, diffusion())[0]
    ds = pydicom.dcmread(path)
    ds.PixelData = b'\0\0'
    ds.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)


@pytest.mark.parametrize('raw,expected', [('3\\1\\0', 3), ('1', 1), ('2.5', None), ('invalid', None)])
def test_multiband_factor_uses_the_first_ge_component(tmp_path, raw, expected):
    path = write_records(tmp_path, diffusion())[0]
    ds = pydicom.dcmread(path)
    ds.add_new((0x43, 0x10B6), 'LO', raw)
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert not findings
    assert record.get('GE_multiband_factor') == expected
    ds[(0x43, 0x10)].value = 'OTHER_VENDOR'
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert 'GE_multiband_factor' not in record


def test_repeat_and_reverse_reference_metadata_survives_header_extraction(tmp_path):
    path = write_records(tmp_path, diffusion())[0]
    ds = pydicom.dcmread(path)
    values = {'ProtocolName': 'Lab DTI', 'RepetitionTime': 3000,
              'SeriesDate': '20261116', 'SeriesTime': '143105',
              'AcquisitionDate': '20261116', 'RectilinearPhaseEncodeReordering': 'REVERSE_LINEAR',
              'ParallelReductionFactorOutOfPlane': 3}
    for field, value in values.items():
        setattr(ds, field, value)
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert not findings
    for field, value in values.items():
        assert str(record[field]) == str(value) or float(record[field]) == float(value)
