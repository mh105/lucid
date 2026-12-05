"""Only SoftwareVersions LO length warnings are exempt from review findings."""
import io
import warnings

import pydicom
from pydicom import config, values
from pydicom.dataset import Dataset
from pydicom.hooks import hooks
from pydicom.sequence import Sequence
from pydicom.uid import ImplicitVRLittleEndian
import pytest

from lucid import fast_reader
from lucid.dicom import inspect_dicom
from lucid.metadata_cache import MetadataCache, metadata_value
from test_dicom import image_file


LONG = 'MR Software release:MP26.0_R03_2125.b PET Software release:petmr_k1.147'
SOFTWARE = ['27', 'LX', LONG, 'Orchestra SDK']
MESSAGE = 'The value length (71) exceeds the maximum length of 64 allowed for VR LO.'


def image(tmp_path, **fields):
    tmp_path.mkdir(parents=True, exist_ok=True)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return image_file(tmp_path, SpecificCharacterSet='ISO_IR 192',
                          SoftwareVersions=SOFTWARE, **fields)


def notices(findings):
    return [message for item in findings if item.code == 'dicom_parser_warning'
            for message in item.details['warnings']]


@pytest.mark.parametrize('native', [True, False])
@pytest.mark.parametrize('cached', [True, False])
def test_overlong_software_versions_keeps_full_metadata_and_pixels(tmp_path, monkeypatch, native, cached):
    if native and fast_reader._scan is None:
        pytest.skip('Optional native module unavailable')
    if not native:
        monkeypatch.setattr(fast_reader, '_scan', None)
    path, _ = image(tmp_path)
    original = path.read_bytes()
    cache = MetadataCache() if cached else None
    filters = warnings.filters[:]
    warn = warnings.warn
    for _ in range(2):
        record, findings = inspect_dicom(path, metadata_cache=cache)
        assert findings == []
        assert record['SoftwareVersions'] == SOFTWARE
        assert record['pixel_sha256'] == record['decoded_pixel_sha256']
        assert record['decoded_shape'] == [4, 4]
        record['SoftwareVersions'][0] = 'MUTATED'
    assert warnings.filters == filters and warnings.warn is warn
    assert path.read_bytes() == original


@pytest.mark.parametrize('field', ['SeriesDescription', 'ProtocolName', 'PatientID'])
def test_identical_length_warning_on_other_lo_fields_still_requires_review(tmp_path, field):
    path, _ = image(tmp_path, **{field: 'A' * 70 + 'é'})
    cache = MetadataCache()
    for selected in (None, cache, cache):
        record, findings = inspect_dicom(path, metadata_cache=selected)
        assert record['SoftwareVersions'] == SOFTWARE
        assert notices(findings) == [MESSAGE]


def test_other_warning_order_is_preserved(tmp_path):
    path, _ = image(tmp_path, SeriesDescription='A' * 66, ProtocolName='B' * 68)
    expected = [f'The value length ({n}) exceeds the maximum length of 64 allowed for VR LO.'
                for n in (66, 68)]
    cache = MetadataCache()
    for selected in (None, cache, cache):
        assert notices(inspect_dicom(path, metadata_cache=selected)[1]) == expected


def test_invalid_software_text_encoding_warning_is_not_suppressed(tmp_path):
    path, ds = image(tmp_path)
    ds.SoftwareVersions = 'XX'
    ds.save_as(path, enforce_file_format=True)
    data = path.read_bytes()
    pattern = b'\x18\0\x20\x10LO\x02\0XX'
    assert pattern in data
    path.write_bytes(data.replace(pattern, pattern[:-2] + b'\xff ', 1))
    cache = MetadataCache()
    for selected in (None, cache, cache):
        messages = notices(inspect_dicom(path, metadata_cache=selected)[1])
        assert any('Failed to decode' in message for message in messages)


@pytest.mark.parametrize('category,module', [(RuntimeWarning, 'pydicom.valuerep'),
                                           (UserWarning, 'another_module')])
def test_identical_text_from_another_warning_category_or_module_survives(category, module):
    class SoftwareDataset(Dataset):
        def __getitem__(self, tag):
            warnings.warn_explicit(MESSAGE, category, __file__, 1, module=module)
            return super().__getitem__(tag)
    ds = SoftwareDataset()
    ds.SoftwareVersions = 'VALID'
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        assert metadata_value(ds, 0x00181020) == 'VALID'
    assert [str(item.message) for item in caught] == [MESSAGE]


def test_non_length_software_warning_survives_alongside_the_exception(tmp_path, monkeypatch):
    original = values.validate_value
    def validate(vr, value, mode, *args, **kwargs):
        original(vr, value, mode, *args, **kwargs)
        if vr == 'LO' and value == LONG:
            warnings.warn('Additional SoftwareVersions metadata warning.', UserWarning)
    monkeypatch.setattr(values, 'validate_value', validate)
    path, _ = image(tmp_path)
    cache = MetadataCache()
    for selected in (None, cache, cache):
        assert notices(inspect_dicom(path, metadata_cache=selected)[1]) == [
            'Additional SoftwareVersions metadata warning.']


def test_warning_exception_does_not_cross_cache_field_boundaries(tmp_path):
    first, first_ds = image(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        first_ds.SoftwareVersions = 'A' * 70 + 'é'
        first_ds.save_as(first, enforce_file_format=True)
    second, second_ds = image(tmp_path / 'other', ProtocolName='A' * 70 + 'é')
    second_ds.SoftwareVersions = 'VALID'
    second_ds.save_as(second, enforce_file_format=True)
    cache = MetadataCache()
    assert not inspect_dicom(first, metadata_cache=cache)[1]
    assert notices(inspect_dicom(second, metadata_cache=cache)[1]) == [MESSAGE]
    assert not inspect_dicom(first, metadata_cache=cache)[1]


def test_wrong_sequence_vr_does_not_hide_nested_lo_warnings(tmp_path):
    path, ds = image(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        child = Dataset()
        child.SeriesDescription = 'A' * 70 + 'é'
        del ds.SoftwareVersions
        ds.add_new(0x00181020, 'SQ', Sequence([child]))
        ds.save_as(path, enforce_file_format=True)
    cache = MetadataCache()
    for selected in (None, cache, cache):
        assert notices(inspect_dicom(path, metadata_cache=selected)[1]) == [MESSAGE]


@pytest.mark.parametrize('custom', ['callback', 'hook'])
def test_custom_conversion_nested_other_field_warning_is_not_hidden(tmp_path, monkeypatch, custom):
    path, ds = image(tmp_path)
    ds.SoftwareVersions = 'VALID'
    ds.save_as(path, enforce_file_format=True)
    other, _ = image(tmp_path / 'other', ProtocolName='A' * 70 + 'é')
    blob = other.read_bytes()
    def inspect_other(raw):
        if raw.tag == 0x00181020:
            other_ds = pydicom.dcmread(io.BytesIO(blob))
            other_ds.ProtocolName
    if custom == 'callback':
        def callback(raw, **kwargs):
            inspect_other(raw)
            return raw
        monkeypatch.setattr(config, 'data_element_callback', callback)
    else:
        original = hooks.raw_element_value
        def value(raw, data, **kwargs):
            original(raw, data, **kwargs)
            inspect_other(raw)
        monkeypatch.setattr(hooks, 'raw_element_value', value)
    cache = MetadataCache()
    for selected in (None, cache, cache):
        assert notices(inspect_dicom(path, metadata_cache=selected)[1]) == [MESSAGE]


def test_implicit_software_vr_has_the_same_length_exception(tmp_path):
    path, ds = image(tmp_path)
    ds.file_meta.TransferSyntaxUID = ImplicitVRLittleEndian
    ds.save_as(path, enforce_file_format=True)
    cache = MetadataCache()
    for selected in (None, cache, cache):
        record, findings = inspect_dicom(path, metadata_cache=selected)
        assert record['SoftwareVersions'] == SOFTWARE and not findings


def test_strict_validation_errors_remain_errors_after_cache_warmup(tmp_path, monkeypatch):
    path, _ = image(tmp_path)
    cache = MetadataCache()
    assert not inspect_dicom(path, metadata_cache=cache)[1]
    monkeypatch.setattr(config.settings, 'reading_validation_mode', config.RAISE)
    for selected in (None, cache):
        _, findings = inspect_dicom(path, metadata_cache=selected)
        assert any(item.code == 'dicom_read_error' and 'maximum length of 64' in item.details['error']
                   for item in findings)
