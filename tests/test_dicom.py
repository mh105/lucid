import io
import struct

import numpy as np
import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import (ExplicitVRBigEndian, ExplicitVRLittleEndian, ImplicitVRLittleEndian,
                         MRImageStorage, RLELossless, generate_uid)
import pytest

from lucid.dicom import embedded_headers, inspect_dicom


def image_file(tmp_path, **changes):
    path = tmp_path / 'image.dcm'
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = MRImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b'\0' * 128)
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.SeriesNumber = 1
    ds.InstanceNumber = 1
    ds.PatientID = 'SYNTHETIC'
    ds.Modality = 'MR'
    ds.Rows = 4
    ds.Columns = 4
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = 'MONOCHROME2'
    ds.PixelData = np.arange(16, dtype='<u2').tobytes()
    for key, value in changes.items():
        setattr(ds, key, value)
    ds.save_as(path, enforce_file_format=True)
    return path, ds


def element(tag, vr, value):
    value += b'\0' * (len(value) % 2)
    prefix = struct.pack('<HH', *tag) + vr.encode()
    return prefix + ((b'\0\0' + struct.pack('<I', len(value))) if vr in {'OB', 'OW'}
                     else struct.pack('<H', len(value))) + value


def donor_fragment(implicit=False):
    sop_class = str(MRImageStorage).encode()
    sop = b'1.2.826.0.1.3680043.8.498.12345'
    syntax = str(ImplicitVRLittleEndian if implicit else ExplicitVRLittleEndian).encode()
    rest = b''.join(element((2, tag), vr, value) for tag, vr, value in (
        (1, 'OB', b'\0\1'), (2, 'UI', sop_class), (3, 'UI', sop),
        (0x10, 'UI', syntax), (0x12, 'UI', b'1.2.826.0.1.3680043.8.498.1')))
    meta = element((2, 0), 'UL', struct.pack('<I', len(rest))) + rest
    if implicit:
        body = b''.join(struct.pack('<HHI', 8, tag, len(value) + len(value) % 2)
                        + value + b'\0' * (len(value) % 2)
                        for tag, value in ((0x16, sop_class), (0x18, sop)))
    else:
        body = element((8, 0x16), 'UI', sop_class) + element((8, 0x18), 'UI', sop)
    return b'DICM' + meta + body


@pytest.mark.parametrize('pixels', [b'xxDICMyy', b'DICM' + b'\x02\0', b'DICM' + b'\x03\0' * 100,
                                   b'DICM 1.2.840.10008.5.1.4.1.1.4'])
def test_bare_signature_is_ignored(pixels):
    assert embedded_headers(pixels) == []


@pytest.mark.parametrize('implicit', [False, True])
def test_confirmed_header_needs_no_preamble_or_complete_donor_body(implicit):
    pixels = b'xx' + donor_fragment(implicit) + b'\x43\0\xc3\x10LO\x90\0partial'
    candidates = embedded_headers(pixels)
    assert candidates[0]['classification'] == 'confirmed_header'
    assert candidates[0]['pixel_byte_offset'] == 2


def test_partial_meta_is_reviewable():
    candidates = embedded_headers(donor_fragment()[:49])
    assert candidates[0]['classification'] == 'partial_header'


def test_meta_without_body_identifiers_is_not_confirmed():
    data = donor_fragment()
    candidates = embedded_headers(data[:data.index(b'\x08\0\x16\0')])
    assert candidates[0]['classification'] == 'partial_header'


def test_tagged_identity_without_file_meta_is_reviewable():
    data = b'DICM' + element((8, 0x18), 'UI', b'1.2.826.0.1.3680043.8.498.12345')
    assert embedded_headers(data)[0]['classification'] == 'partial_header'


def test_valid_image_reads_without_findings(tmp_path):
    path, _ = image_file(tmp_path)
    record, findings = inspect_dicom(path, 'source.zip!image.img')
    assert findings == []
    assert record['path'] == 'source.zip!image.img'
    assert record['decoded_shape'] == [4, 4]
    assert record['pixel_sha256'] == record['decoded_pixel_sha256']


def test_signature_only_inside_valid_pixels_has_no_finding(tmp_path):
    pixels = b'DICM' + b'\0' * 28
    path, _ = image_file(tmp_path, PixelData=pixels)
    _, findings = inspect_dicom(path)
    assert findings == []


def test_embedded_header_inside_image_is_error(tmp_path):
    fragment = donor_fragment()
    pixels = fragment + b'\0' * (1024 - len(fragment))
    path, _ = image_file(tmp_path, Rows=16, Columns=32, PixelData=pixels)
    _, findings = inspect_dicom(path)
    assert [(item.code, item.severity) for item in findings] == [('embedded_dicom_header', 'error')]


def test_truncated_pixels_report_length_and_decode_errors(tmp_path):
    path, _ = image_file(tmp_path)
    path.write_bytes(path.read_bytes()[:-4])
    _, findings = inspect_dicom(path)
    codes = {item.code for item in findings}
    assert {'truncated_dicom_value', 'pixel_length_mismatch', 'pixel_decode_error'} <= codes


def test_wrong_dimensions_detected_even_without_dicom_signature(tmp_path):
    path, _ = image_file(tmp_path, Rows=8)
    _, findings = inspect_dicom(path)
    assert 'pixel_length_mismatch' in {item.code for item in findings}


def test_odd_native_pixel_padding_is_allowed(tmp_path):
    path, _ = image_file(tmp_path, Rows=1, Columns=3, BitsAllocated=8,
                         BitsStored=8, HighBit=7, PixelData=b'\1\2\3')
    record, findings = inspect_dicom(path)
    assert record['expected_pixel_bytes'] == 3
    assert record['pixel_bytes'] == 4
    assert findings == []


def test_zero_and_non_dicom_files_fail(tmp_path):
    path = tmp_path / 'bad.dcm'
    path.touch()
    assert inspect_dicom(path)[1][0].code == 'empty_file'
    path.write_bytes(b'This is not a DICOM dataset.')
    assert inspect_dicom(path)[0] is None
    assert inspect_dicom(path)[1][0].code == 'dicom_read_error'


def test_missing_image_pixel_data_fails(tmp_path):
    path, ds = image_file(tmp_path)
    del ds.PixelData
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert record['is_image'] is False
    assert 'missing_pixel_data' in {item.code for item in findings}


def test_ge_raw_object_does_not_require_pixel_data(tmp_path):
    path, ds = image_file(tmp_path)
    del ds.PixelData
    ds.SOPClassUID = '1.2.840.113619.4.30'
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert record['is_raw']
    assert not record['is_image']
    assert findings == []


def test_ge_acquisition_counts_are_preserved_without_inferring_file_total(tmp_path):
    path, ds = image_file(tmp_path)
    ds.add_new((0x25, 0x10), 'LO', 'GEMS_SERS_01')
    ds.add_new((0x25, 0x1007), 'SL', 720)
    ds.add_new((0x21, 0x10), 'LO', 'GEMS_RELA_01')
    ds.add_new((0x21, 0x104F), 'SS', 80)
    ds.ImagesInAcquisition = 999
    ds.save_as(path, enforce_file_format=True)
    record, findings = inspect_dicom(path)
    assert record['expected_count'] is None
    assert record['GE_images_in_series'] == 720
    assert record['GE_locations_in_acquisition'] == 80
    assert record['ImagesInAcquisition'] == 999
    assert findings == []


def test_private_count_requires_correct_creator(tmp_path):
    path, ds = image_file(tmp_path)
    ds.add_new((0x25, 0x10), 'LO', 'SOME_OTHER_VENDOR')
    ds.add_new((0x25, 0x1007), 'SL', 720)
    ds.ImagesInAcquisition = 999
    ds.save_as(path, enforce_file_format=True)
    record, _ = inspect_dicom(path)
    assert record['expected_count'] is None


def test_pet_dimensions_are_preserved_for_series_level_completeness(tmp_path):
    path, _ = image_file(tmp_path, Modality='PT', NumberOfSlices=247, SeriesType=['STATIC', 'IMAGE'], ImageIndex=247)
    record, _ = inspect_dicom(path)
    assert record['expected_count'] is None
    assert record['NumberOfSlices'] == 247
    assert record['SeriesType'] == ['STATIC', 'IMAGE']
    assert record['ImageIndex'] == 247


def test_no_preamble_dataset_is_recognized_but_missing_syntax_is_explicit(tmp_path):
    path, ds = image_file(tmp_path)
    stream = io.BytesIO()
    ds.file_meta = FileMetaDataset()
    ds.preamble = None
    pydicom.dcmwrite(stream, ds, implicit_vr=False, little_endian=True, enforce_file_format=False)
    path.write_bytes(stream.getvalue())
    record, findings = inspect_dicom(path)
    assert record is not None
    assert 'dicom_read_error' not in {item.code for item in findings}
    assert 'unsupported_transfer_syntax' in {item.code for item in findings}


@pytest.mark.parametrize('message,expected', [('missing dependencies for plugins', 'pixel_decoding_unavailable'),
                                               ('decoder rejected frame', 'pixel_decode_error')])
def test_unavailable_decoder_is_distinct_from_failed_decode(tmp_path, monkeypatch, message, expected):
    path, _ = image_file(tmp_path)
    def fail(_self):
        raise RuntimeError(message)
    monkeypatch.setattr(pydicom.dataset.Dataset, 'pixel_array', property(fail))
    _, findings = inspect_dicom(path)
    assert expected in {item.code for item in findings}


def test_decoded_hash_ignores_native_byte_order(tmp_path):
    little_path, ds = image_file(tmp_path)
    little, findings = inspect_dicom(little_path)
    assert findings == []
    big_path = tmp_path / 'big_endian.dcm'
    ds.file_meta.TransferSyntaxUID = ExplicitVRBigEndian
    ds.PixelData = np.arange(16, dtype='>u2').tobytes()
    pydicom.dcmwrite(big_path, ds, enforce_file_format=True, little_endian=False)
    big, findings = inspect_dicom(big_path)
    assert findings == []
    assert little['pixel_sha256'] != big['pixel_sha256']
    assert little['decoded_pixel_sha256'] == big['decoded_pixel_sha256']


def test_decoded_hash_ignores_lossless_transfer_encoding(tmp_path):
    path, ds = image_file(tmp_path)
    native, findings = inspect_dicom(path)
    assert findings == []
    ds.compress(RLELossless, generate_instance_uid=False)
    compressed_path = tmp_path / 'rle.dcm'
    ds.save_as(compressed_path, enforce_file_format=True)
    compressed, findings = inspect_dicom(compressed_path)
    assert findings == []
    assert native['pixel_sha256'] != compressed['pixel_sha256']
    assert native['decoded_pixel_sha256'] == compressed['decoded_pixel_sha256']
