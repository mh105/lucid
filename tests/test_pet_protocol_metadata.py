"""PET protocol metadata is decoded only through its declared private creators."""
import json

from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.uid import PositronEmissionTomographyImageStorage, generate_uid
import pytest

from lucid.dicom import _json_value, _private_metadata, inspect_dicom
from test_dicom import image_file


CREATOR = 'GEMS_PETD_01'


def pet_file(tmp_path):
    path, ds = image_file(tmp_path, Modality='PT', Manufacturer='GE MEDICAL SYSTEMS')
    ds.SOPClassUID = PositronEmissionTomographyImageStorage
    ds.file_meta.MediaStorageSOPClassUID = PositronEmissionTomographyImageStorage
    return path, ds


def block(ds, group, *, remapped=False):
    if remapped:
        ds.add_new((group, 0x10), 'LO', 'OTHER_CREATOR')
    return ds.private_block(group, CREATOR, create=True)


def mrac_item(key_offset, indicator_offset, indicator, *, remapped=False, creator=CREATOR):
    item = Dataset()
    if creator is None:
        item.add_new((0x23, 0x1000 + key_offset), 'CS', 'HEAD')
        item.add_new((0x23, 0x1000 + indicator_offset), 'CS', indicator)
    else:
        if remapped:
            item.add_new((0x23, 0x10), 'LO', 'OTHER_CREATOR')
        child = item.private_block(0x23, creator, create=True)
        child.add_new(key_offset, 'CS', 'HEAD')
        child.add_new(indicator_offset, 'CS', indicator)
    return item


def test_extracts_standard_pet_protocol_attributes(tmp_path):
    path, ds = pet_file(tmp_path)
    values = {
        'ReconstructionMethod': 'VPFX-S', 'ReconstructionDiameter': 300,
        'ActualFrameDuration': 300000, 'AttenuationCorrectionMethod': 'measured',
        'RandomsCorrectionMethod': 'SING', 'ScatterCorrectionMethod': 'Model Based',
        'CorrectedImage': ['ATTN', 'SCAT', 'DTIM', 'DCAL', 'NORM'],
        'DecayCorrection': 'START', 'DoseCalibrationFactor': 0.42,
        'DeadTimeFactor': 1.12, 'DecayFactor': 1.05,
        'FrameOfReferenceUID': generate_uid(), 'ConvolutionKernel': '',
        'SoftwareVersions': 'SIGNA_LX1.MP1.3_R03_138',
    }
    for key, value in values.items():
        setattr(ds, key, value)
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    for key, expected in values.items():
        assert record[key] == expected
    json.dumps(record)


def test_extracts_nested_injection_timestamps_and_tracer(tmp_path):
    path, ds = pet_file(tmp_path)
    item = Dataset()
    item.RadiopharmaceuticalStartTime = '112100.00'
    item.RadiopharmaceuticalStartDateTime = '20260415112100.00'
    item.Radiopharmaceutical = 'Florbetaben'
    item.RadiopharmaceuticalVolume = 2.5
    ds.RadiopharmaceuticalInformationSequence = Sequence([item])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert record['RadiopharmaceuticalInformationSequence'] == [{
        'RadiopharmaceuticalStartTime': '112100.00',
        'RadiopharmaceuticalStartDateTime': '20260415112100.00',
        'Radiopharmaceutical': 'Florbetaben',
    }]
    json.dumps(record)


def test_extracts_coded_tracer_without_unrelated_sequence_fields(tmp_path):
    path, ds = pet_file(tmp_path)
    tracer = Dataset()
    tracer.CodeMeaning = 'PI2620'
    tracer.CodeValue = 'PI2620'
    tracer.CodingSchemeDesignator = '99LOCAL'
    tracer.CodingSchemeVersion = 'not required'
    item = Dataset()
    item.RadiopharmaceuticalCodeSequence = Sequence([tracer])
    ds.RadiopharmaceuticalInformationSequence = Sequence([item])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert record['RadiopharmaceuticalInformationSequence'] == [{
        'RadiopharmaceuticalCodeSequence': [{'CodeMeaning': 'PI2620', 'CodeValue': 'PI2620',
                                             'CodingSchemeDesignator': '99LOCAL'}]}]


def test_wrong_vr_coded_tracer_is_not_decoded(tmp_path):
    path, ds = pet_file(tmp_path)
    item = Dataset()
    item.Radiopharmaceutical = 'Florbetaben'
    item.add_new((0x54, 0x304), 'LO', 'not a sequence')
    ds.RadiopharmaceuticalInformationSequence = Sequence([item])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert record['RadiopharmaceuticalInformationSequence'] == [{'Radiopharmaceutical': 'Florbetaben'}]


@pytest.mark.parametrize('empty', [False, True])
def test_absent_and_empty_injection_sequences_remain_distinct(tmp_path, empty):
    path, ds = pet_file(tmp_path)
    if empty:
        ds.RadiopharmaceuticalInformationSequence = Sequence([])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    if empty:
        assert record['RadiopharmaceuticalInformationSequence'] == []
    else:
        assert 'RadiopharmaceuticalInformationSequence' not in record


def test_injection_sequence_retains_missing_fields_and_multiple_items(tmp_path):
    path, ds = pet_file(tmp_path)
    first = Dataset()
    first.RadiopharmaceuticalStartTime = '112100'
    second = Dataset()
    second.RadiopharmaceuticalStartDateTime = '20260415112100'
    ds.RadiopharmaceuticalInformationSequence = Sequence([first, second, Dataset()])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert record['RadiopharmaceuticalInformationSequence'] == [
        {'RadiopharmaceuticalStartTime': '112100'},
        {'RadiopharmaceuticalStartDateTime': '20260415112100'}, {},
    ]


@pytest.mark.parametrize('value', [None, ''])
def test_empty_injection_values_do_not_become_populated_strings(tmp_path, value):
    path, ds = pet_file(tmp_path)
    item = Dataset()
    item.RadiopharmaceuticalStartTime = value
    item.RadiopharmaceuticalStartDateTime = value
    ds.RadiopharmaceuticalInformationSequence = Sequence([item])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    values = record['RadiopharmaceuticalInformationSequence'][0]
    assert set(values) == {'RadiopharmaceuticalStartTime', 'RadiopharmaceuticalStartDateTime'}
    assert all(value is None or value == '' for value in values.values())


def test_wrong_vr_injection_sequence_is_not_decoded(tmp_path):
    path, ds = pet_file(tmp_path)
    ds.add_new((0x54, 0x16), 'LO', 'not a sequence')
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert not any(finding.code == 'dicom_read_error' for finding in findings)
    assert 'RadiopharmaceuticalInformationSequence' not in record


def test_top_level_injection_times_cannot_replace_nested_fields(tmp_path):
    path, ds = pet_file(tmp_path)
    ds.RadiopharmaceuticalStartTime = '112100'
    ds.RadiopharmaceuticalStartDateTime = '20260415112100'
    ds.RadiopharmaceuticalInformationSequence = Sequence([Dataset()])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert record['RadiopharmaceuticalInformationSequence'] == [{}]
    assert 'RadiopharmaceuticalStartTime' not in record
    assert 'RadiopharmaceuticalStartDateTime' not in record


def test_non_pet_records_do_not_gain_injection_metadata(tmp_path):
    path, ds = image_file(tmp_path)
    item = Dataset()
    item.RadiopharmaceuticalStartTime = '112100'
    item.RadiopharmaceuticalStartDateTime = '20260415112100'
    ds.RadiopharmaceuticalInformationSequence = Sequence([item])
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert 'RadiopharmaceuticalInformationSequence' not in record


def test_unavailable_metadata_stays_json_null():
    assert _json_value(None) is None
    assert _json_value([None, 4]) == [None, 4]
    ds = Dataset()
    pet = block(ds, 0x09)
    pet.add_new(0xB2, 'SL', None)
    attenuation = block(ds, 0x23)
    attenuation.add_new(0x31, 'CS', None)
    record = {'Modality': 'PT'}
    _private_metadata(ds, record)
    assert record['GE_pet_truncation_completion'] is None
    assert 'GE_pet_iterations' not in record


def test_extracts_private_reconstruction_parameters(tmp_path):
    path, ds = pet_file(tmp_path)
    pet = block(ds, 0x09)
    pet.add_new(0xE4, 'LO', '')
    fields = {
        'iterations': (0xB2, 'SL', 3), 'subsets': (0xB3, 'SL', 28),
        'reconstruction_fov_cm': (0xB4, 'FL', 30.0),
        'post_filter': (0xBA, 'SL', 1), 'post_filter_parameter': (0xBB, 'FL', 4.0),
        'z_filter': (0xDB, 'SL', 2), 'z_filter_parameter': (0xDC, 'FL', 4.0),
        '3d_filter': (0xEA, 'SL', 0), '3d_filter_cutoff': (0xEB, 'FL', 0.0),
        '3d_filter_order': (0xEC, 'SL', 0),
        'scan_datetime': (0x0D, 'DT', '20260415123000.000000'),
        'acquisition_start': (0x6C, 'DT', '20260415125000.000000'),
        'acquisition_delay_s': (0x6B, 'SL', 0), 'frame_duration_s': (0x6D, 'SL', 300),
        'mrac_shift_left_mm': (0xE5, 'FL', 0.0),
        'mrac_shift_posterior_mm': (0xE6, 'FL', 0.0),
        'mrac_shift_superior_mm': (0xE7, 'FL', 0.0),
        'wellcounter_calibration_uid': (0x96, 'UI', generate_uid()),
        'normalization_calibration_uid': (0x98, 'UI', generate_uid()),
        'regularization_method': (0xBC, 'SL', 0),
        'regularization_parameter': (0xBD, 'FL', 0.0),
    }
    for offset, vr, value in fields.values():
        pet.add_new(offset, vr, value)
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert record['GE_reconstruction_protocol_creator'] == CREATOR
    assert record['GE_reconstruction_protocol_present'] is True
    assert record['GE_reconstruction_protocol'] == ''
    for name, (_, _, expected) in fields.items():
        assert record['GE_pet_' + name] == expected


@pytest.mark.parametrize('remapped', [False, True])
def test_private_creator_remapping_is_respected_at_every_level(tmp_path, remapped):
    path, ds = pet_file(tmp_path)
    pet = block(ds, 0x09, remapped=remapped)
    pet.add_new(0xE4, 'LO', 'Actual PET protocol')
    pet.add_new(0xB2, 'SL', 4)
    if remapped:
        ds.add_new((0x09, 0x10E4), 'LO', 'Wrong creator protocol')
        ds.add_new((0x09, 0x10B2), 'SL', 99)
    attenuation = block(ds, 0x23, remapped=remapped)
    attenuation.add_new(0x31, 'CS', 'NO')
    attenuation.add_new(0x40, 'SQ', Sequence([mrac_item(0x41, 0x42, 'ZTEAC', remapped=remapped)]))
    attenuation.add_new(0x58, 'SQ', Sequence([mrac_item(0x59, 0x5A, 'ZTE', remapped=remapped)]))
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert findings == []
    assert record['GE_reconstruction_protocol_creator'] == CREATOR
    assert record['GE_reconstruction_protocol_present'] is True
    assert record['GE_reconstruction_protocol'] == 'Actual PET protocol'
    assert record['GE_pet_iterations'] == 4
    assert record['GE_pet_creator_group_0023'] == CREATOR
    assert record['GE_pet_truncation_completion'] == 'NO'
    assert record['GE_pet_truncation_completion_vr'] == 'CS'
    assert record['GE_pet_mrac_acquisition_types'] == [{'key': 'HEAD', 'indicator': 'ZTEAC'}]
    assert record['GE_pet_mrac_segmentation_types'] == [{'key': 'HEAD', 'indicator': 'ZTE'}]


def test_wrong_parent_creators_do_not_authorize_pet_decoding(tmp_path):
    path, ds = pet_file(tmp_path)
    for group in (0x09, 0x23):
        ds.add_new((group, 0x10), 'LO', 'GEMS_STDY_01')
    ds.add_new((0x09, 0x10E4), 'LO', 'Not a PET protocol')
    ds.add_new((0x09, 0x10B2), 'SL', 3)
    ds.add_new((0x23, 0x1031), 'CS', 'NO')
    ds.add_new((0x23, 0x1040), 'SQ', Sequence([mrac_item(0x41, 0x42, 'ZTEAC')]))
    ds.save_as(path, enforce_file_format=True)
    record, _ = inspect_dicom(path)
    assert record['GE_reconstruction_protocol_present'] is True
    assert record['GE_reconstruction_protocol_creator'] == 'GEMS_STDY_01'
    assert 'GE_reconstruction_protocol' not in record
    assert 'GE_pet_iterations' not in record
    assert 'GE_pet_truncation_completion' not in record
    assert 'GE_pet_mrac_acquisition_types' not in record


@pytest.mark.parametrize('creator', [None, 'GEMS_STDY_01'])
def test_parent_sequence_cannot_authorize_unqualified_child_values(tmp_path, creator):
    path, ds = pet_file(tmp_path)
    attenuation = block(ds, 0x23)
    attenuation.add_new(0x40, 'SQ', Sequence([mrac_item(0x41, 0x42, 'ZTEAC', creator=creator)]))
    attenuation.add_new(0x58, 'SQ', Sequence([mrac_item(0x59, 0x5A, 'ZTE', creator=creator)]))
    ds.save_as(path, enforce_file_format=True)
    record, _ = inspect_dicom(path)
    assert 'GE_pet_mrac_acquisition_types' not in record
    assert 'GE_pet_mrac_segmentation_types' not in record


@pytest.mark.parametrize('vr, value', [('CS', 'NO'), ('CS', 'YES'), ('UL', 0), ('UL', 1)])
def test_truncation_completion_retains_value_and_vr_without_assuming_enum(tmp_path, vr, value):
    path, ds = pet_file(tmp_path)
    attenuation = block(ds, 0x23)
    attenuation.add_new(0x31, vr, value)
    ds.save_as(path, enforce_file_format=True)
    record, _ = inspect_dicom(path)
    assert record['GE_pet_truncation_completion'] == value
    assert record['GE_pet_truncation_completion_vr'] == vr


def test_unreadable_private_sequence_does_not_become_zte_evidence():
    ds = Dataset()
    attenuation = block(ds, 0x23)
    attenuation.add_new(0x40, 'UN', b'opaque')
    record = {'Modality': 'PT'}
    _private_metadata(ds, record)
    assert 'GE_pet_mrac_acquisition_types' not in record


def test_missing_child_indicator_remains_unavailable():
    ds = Dataset()
    attenuation = block(ds, 0x23)
    item = Dataset()
    block(item, 0x23).add_new(0x41, 'CS', 'HEAD')
    attenuation.add_new(0x40, 'SQ', Sequence([item]))
    record = {'Modality': 'PT'}
    _private_metadata(ds, record)
    assert record['GE_pet_mrac_acquisition_types'] == [{'key': 'HEAD', 'indicator': None}]


def test_non_pet_records_do_not_gain_new_pet_private_fields(tmp_path):
    path, ds = image_file(tmp_path)
    pet = block(ds, 0x09)
    pet.add_new(0xE4, 'LO', 'Legacy metadata')
    pet.add_new(0xB2, 'SL', 3)
    block(ds, 0x23).add_new(0x31, 'CS', 'NO')
    ds.save_as(path, enforce_file_format=True)
    record, _ = inspect_dicom(path)
    assert record['GE_reconstruction_protocol'] == 'Legacy metadata'
    assert not any(key.startswith('GE_pet_') for key in record)
