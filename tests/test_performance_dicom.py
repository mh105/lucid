"""Guard identical validation across the buffered and deferred read paths."""
import hashlib
import warnings

import numpy as np
import pydicom
from pydicom.dataset import Dataset
import pytest

from lucid import dicom
from test_dicom import image_file


@pytest.mark.parametrize('buffered', [True, False])
def test_large_deferred_pixels_keep_full_hashes_and_findings(tmp_path, monkeypatch, buffered):
    # The pixel element exceeds pydicom's deferred-read threshold on both paths.
    pixels = np.arange(1024 * 1024, dtype='<u2').tobytes()
    path, _ = image_file(tmp_path, Rows=1024, Columns=1024, PixelData=pixels)
    monkeypatch.setattr(dicom, 'BUFFERED_READ_LIMIT', 8 * 1024 * 1024 if buffered else 0)
    original = path.read_bytes()
    record, findings = dicom.inspect_dicom(path)
    assert findings == []
    assert record['file_sha256'] == hashlib.sha256(original).hexdigest()
    assert record['pixel_sha256'] == hashlib.sha256(pixels).hexdigest()
    assert record['decoded_pixel_sha256'] == record['pixel_sha256']
    assert record['decoded_shape'] == [1024, 1024]
    assert path.read_bytes() == original


def test_noncontiguous_decoded_samples_keep_c_order_hash(tmp_path, monkeypatch):
    path, _ = image_file(tmp_path)
    array = np.arange(16, dtype='<u2').reshape(4, 4).T
    assert not array.flags.c_contiguous
    monkeypatch.setattr(pydicom.dataset.Dataset, 'pixel_array', property(lambda _self: array))
    record, findings = dicom.inspect_dicom(path)
    assert findings == []
    assert record['decoded_pixel_sha256'] == hashlib.sha256(array.tobytes()).hexdigest()


def test_remapped_last_private_creator_keeps_cached_block_and_absence():
    ds = Dataset()
    ds.add_new((0x09, 0x10), 'LO', 'OTHER_CREATOR')
    ds.add_new((0x09, 0xFF), 'LO', 'GEMS_PETD_01')
    block = ds.private_block(0x09, 'GEMS_PETD_01')
    assert dicom._private_block(ds, 0x09, 'GEMS_PETD_01') is block
    assert block.get_tag(0xE4) == 0x0009FFE4
    # A cached block cannot supply a creator that is no longer declared.
    del ds[(0x09, 0xFF)]
    assert dicom._private_block(ds, 0x09, 'GEMS_PETD_01') is None


def test_private_creators_after_match_still_emit_parser_warnings(tmp_path):
    path, ds = image_file(tmp_path, Modality='PT')
    block = ds.private_block(0x09, 'GEMS_PETD_01', create=True)
    block.add_new(0xE4, 'LO', '')
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        ds.add_new((0x09, 0xFF), 'LO', 'X' * 65)
        ds.save_as(path, enforce_file_format=True)
    record, findings = dicom.inspect_dicom(path)
    assert record['GE_reconstruction_protocol_creator'] == 'GEMS_PETD_01'
    notices = next(item for item in findings if item.code == 'dicom_parser_warning')
    assert any('66' in message and '64' in message for message in notices.details['warnings'])


@pytest.mark.parametrize('buffered', [True, False])
def test_deferred_private_creators_keep_warning_order_and_limit(tmp_path, monkeypatch, buffered):
    path, ds = image_file(tmp_path, Modality='PT')
    block = ds.private_block(0x09, 'GEMS_PETD_01', create=True)
    block.add_new(0xE4, 'LO', '')
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        ds.add_new((0x09, 0x11), 'LO', 'X' * 66)
        ds.add_new((0x09, 0x12), 'LO', 'X' * (1024 * 1024 + 2))
        for slot in range(0x13, 0x20):
            ds.add_new((0x09, slot), 'LO', 'X' * (68 + 2 * (slot - 0x13)))
        ds.save_as(path, enforce_file_format=True)
    monkeypatch.setattr(dicom, 'BUFFERED_READ_LIMIT', 8 * 1024 * 1024 if buffered else 0)
    actual = dicom.inspect_dicom(path)

    def original_block(dataset, group, creator, metadata_cache=None):
        return (dataset.private_block(group, creator)
                if creator in dataset.private_creators(group) else None)

    with monkeypatch.context() as original:
        original.setattr(dicom, '_private_block', original_block)
        expected = dicom.inspect_dicom(path)
    assert actual == expected
    notices = next(item for item in actual[1] if item.code == 'dicom_parser_warning')
    retained = notices.details['warnings']
    assert len(retained) == 10
    assert '1048578' in retained[0]
    assert '(66)' in retained[1]
