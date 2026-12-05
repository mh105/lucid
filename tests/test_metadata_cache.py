"""Metadata reuse preserves fresh evidence, parser warnings and caller settings."""
import warnings

import pydicom
from pydicom import config
from pydicom.tag import Tag
import pytest

from lucid.dicom import inspect_dicom
from lucid.metadata_cache import MetadataCache
from test_dicom import image_file


def result(path, cache=None):
    record, findings = inspect_dicom(path, metadata_cache=cache)
    return record, [item.to_dict() for item in findings]


def test_cached_lists_are_independent_and_changed_header_bytes_are_rechecked(tmp_path):
    path, ds = image_file(tmp_path, PixelSpacing=[1.25, 2.5])
    cache = MetadataCache()
    first, _ = result(path, cache)
    first['PixelSpacing'][0] = 99
    assert result(path, cache) == result(path)
    ds.Rows = 8
    ds.save_as(path, enforce_file_format=True)
    assert result(path, cache) == result(path)
    assert 'pixel_length_mismatch' in {item['code'] for item in result(path, cache)[1]}


@pytest.mark.parametrize('setting', ['use_DS_decimal', 'use_DS_numpy', 'use_IS_numpy',
                                     'datetime_conversion', 'use_none_as_empty_text_VR_value'])
def test_cache_distinguishes_conversion_configuration(tmp_path, monkeypatch, setting):
    path, _ = image_file(tmp_path, PixelSpacing=[1.25, 2.5], AcquisitionDateTime='20261205120000')
    cache = MetadataCache()
    assert result(path, cache) == result(path)
    monkeypatch.setattr(config, setting, not getattr(config, setting))
    assert result(path, cache) == result(path)


def test_cache_distinguishes_character_encoding(tmp_path):
    path, ds = image_file(tmp_path, PatientName='Example^Person')
    cache = MetadataCache()
    assert result(path, cache) == result(path)
    ds.SpecificCharacterSet = 'ISO_IR 192'
    ds.PatientName = 'Example^é'
    ds.save_as(path, enforce_file_format=True)
    assert result(path, cache) == result(path)


@pytest.mark.parametrize('deferred', [False, True])
def test_private_creator_warnings_remain_ordered_on_every_cache_hit(tmp_path, deferred):
    path, ds = image_file(tmp_path, Modality='PT')
    block = ds.private_block(0x09, 'GEMS_PETD_01', create=True)
    block.add_new(0xE4, 'LO', '')
    block.add_new(0xB2, 'US', 3)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        ds.SeriesDescription = 'X' * 65
        for slot in range(0x11, 0x20):
            ds.add_new((0x09, slot), 'LO', 'Y' * (66 + 2 * slot))
        if deferred:
            ds.add_new((0x09, 0x12), 'LO', 'Z' * (1024 * 1024 + 2))
        ds.save_as(path, enforce_file_format=True)
    expected = result(path)
    cache = MetadataCache()
    assert result(path, cache) == expected
    assert result(path, cache) == expected
    assert next(item for item in expected[1] if item['code'] == 'dicom_parser_warning')


def test_custom_raw_conversion_callback_runs_after_cache_warmup(tmp_path, monkeypatch):
    path, _ = image_file(tmp_path, SeriesDescription='ORIGINAL')
    cache = MetadataCache()
    result(path, cache)
    calls = []

    def callback(raw, **kwargs):
        if raw.tag == Tag(0x0008103E):
            calls.append(raw.tag)
            return raw._replace(value=b'CHANGED ')
        return raw

    monkeypatch.setattr(config, 'data_element_callback', callback)
    expected = result(path)
    calls.clear()
    assert result(path, cache) == expected
    assert calls == [Tag(0x0008103E)]


def test_private_blocks_are_resolved_again_after_creator_remapping(tmp_path):
    path, ds = image_file(tmp_path, Modality='PT')
    block = ds.private_block(0x09, 'GEMS_PETD_01', create=True)
    block.add_new(0xE4, 'LO', '')
    block.add_new(0xB2, 'US', 3)
    ds.save_as(path, enforce_file_format=True)
    cache = MetadataCache()
    assert result(path, cache) == result(path)
    del ds[(0x09, 0x10)]
    ds.add_new((0x09, 0x10), 'LO', 'OTHER_CREATOR')
    remapped = ds.private_block(0x09, 'GEMS_PETD_01', create=True)
    remapped.add_new(0xE4, 'LO', 'automatic')
    remapped.add_new(0xB2, 'US', 4)
    ds.save_as(path, enforce_file_format=True)
    assert result(path, cache) == result(path)
    assert result(path, cache)[0]['GE_pet_iterations'] == 4


def test_cache_remains_bounded_for_many_distinct_values(tmp_path):
    path, _ = image_file(tmp_path)
    cache = MetadataCache()
    tag = Tag(0x0008103E)
    for index in range(300):
        ds = pydicom.dcmread(path)
        ds.add_new(tag, 'LO', str(index))
        # Round-trip to retain the same raw representation used by inspection.
        ds.save_as(path, enforce_file_format=True)
        assert result(path, cache) == result(path)
    assert cache._entries < 300  # Later distinct values are still read, without growing this field's cache.
