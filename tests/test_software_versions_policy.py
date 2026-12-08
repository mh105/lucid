"""Only accepted metadata values receive LO length-warning exceptions."""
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
SOURCE_DESCRIPTION = 'SOURCE: Ax WMn v1 nTE4 pf70 bw62 ti500 rt2200 sr100 arc2x2 DLhigh du5:43'
SOURCE_MESSAGE = 'The value length (72) exceeds the maximum length of 64 allowed for VR LO.'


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
@pytest.mark.parametrize('description', [None, SOURCE_DESCRIPTION])
def test_accepted_overlong_text_keeps_full_metadata_and_pixels(tmp_path, monkeypatch, native, cached, description):
    if native and fast_reader._scan is None:
        pytest.skip('Optional native module unavailable')
    if not native:
        monkeypatch.setattr(fast_reader, '_scan', None)
    path, _ = image(tmp_path, **({'SeriesDescription': description} if description else {}))
    original = path.read_bytes()
    cache = MetadataCache() if cached else None
    filters = warnings.filters[:]
    warn = warnings.warn
    for _ in range(2):
        record, findings = inspect_dicom(path, metadata_cache=cache)
        assert findings == []
        assert record['SoftwareVersions'] == SOFTWARE
        if description:
            assert record['SeriesDescription'] == description
        assert record['pixel_sha256'] == record['decoded_pixel_sha256']
        assert record['decoded_shape'] == [4, 4]
        record['SoftwareVersions'][0] = 'MUTATED'
    assert warnings.filters == filters and warnings.warn is warn
    assert path.read_bytes() == original


@pytest.mark.parametrize('field,value', [
    ('SeriesDescription', 'A' * 70 + 'é'),
    ('SeriesDescription', 'A' * 72),
    ('SeriesDescription', SOURCE_DESCRIPTION + 'XX'),
    ('ProtocolName', 'A' * 70 + 'é'),
    ('PatientID', 'A' * 70 + 'é'),
    ('ProtocolName', SOURCE_DESCRIPTION),
    ('PatientID', SOURCE_DESCRIPTION),
])
def test_identical_length_warning_on_other_lo_fields_still_requires_review(tmp_path, field, value):
    path, _ = image(tmp_path, **{field: value})
    cache = MetadataCache()
    for selected in (None, cache, cache):
        record, findings = inspect_dicom(path, metadata_cache=selected)
        assert record['SoftwareVersions'] == SOFTWARE
        assert notices(findings) == [
            f'The value length ({len(value)}) exceeds the maximum length of 64 allowed for VR LO.']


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
@pytest.mark.parametrize('field,tag,value,message', [
    ('SoftwareVersions', 0x00181020, 'VALID', MESSAGE),
    ('SeriesDescription', 0x0008103E, SOURCE_DESCRIPTION, SOURCE_MESSAGE),
])
def test_identical_text_from_another_warning_category_or_module_survives(category, module, field, tag, value, message):
    class WarningDataset(Dataset):
        def __getitem__(self, tag):
            warnings.warn_explicit(message, category, __file__, 1, module=module)
            return super().__getitem__(tag)
    ds = WarningDataset()
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        setattr(ds, field, value)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        assert metadata_value(ds, tag) == value
    assert [str(item.message) for item in caught] == [message]


@pytest.mark.parametrize('field,accepted', [('SoftwareVersions', LONG),
                                          ('SeriesDescription', SOURCE_DESCRIPTION)])
def test_non_length_warning_survives_alongside_the_exception(tmp_path, monkeypatch, field, accepted):
    original = values.validate_value
    def validate(vr, value, mode, *args, **kwargs):
        original(vr, value, mode, *args, **kwargs)
        if vr == 'LO' and value == accepted:
            warnings.warn(f'Additional {field} metadata warning.', UserWarning)
    monkeypatch.setattr(values, 'validate_value', validate)
    path, _ = image(tmp_path, **({'SeriesDescription': accepted} if field == 'SeriesDescription' else {}))
    cache = MetadataCache()
    for selected in (None, cache, cache):
        assert notices(inspect_dicom(path, metadata_cache=selected)[1]) == [
            f'Additional {field} metadata warning.']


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


@pytest.mark.parametrize('tag', [0x00181020, 0x0008103E])
def test_wrong_sequence_vr_does_not_hide_nested_lo_warnings(tmp_path, tag):
    path, ds = image(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        child = Dataset()
        child.SeriesDescription = 'A' * 70 + 'é'
        if tag in ds:
            del ds[tag]
        ds.add_new(tag, 'SQ', Sequence([child]))
        ds.save_as(path, enforce_file_format=True)
    cache = MetadataCache()
    for selected in (None, cache, cache):
        assert notices(inspect_dicom(path, metadata_cache=selected)[1]) == [MESSAGE]


@pytest.mark.parametrize('custom', ['callback', 'hook'])
@pytest.mark.parametrize('tag', [0x00181020, 0x0008103E])
def test_custom_conversion_nested_other_field_warning_is_not_hidden(tmp_path, monkeypatch, custom, tag):
    path, ds = image(tmp_path, **({'SeriesDescription': SOURCE_DESCRIPTION} if tag == 0x0008103E else {}))
    ds.SoftwareVersions = 'VALID'
    ds.save_as(path, enforce_file_format=True)
    other, _ = image(tmp_path / 'other', ProtocolName='A' * 70 + 'é')
    blob = other.read_bytes()
    def inspect_other(raw):
        if raw.tag == tag:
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
        expected = [MESSAGE, SOURCE_MESSAGE] if tag == 0x0008103E else [MESSAGE]
        assert sorted(notices(inspect_dicom(path, metadata_cache=selected)[1])) == sorted(expected)


@pytest.mark.parametrize('description', [None, SOURCE_DESCRIPTION])
def test_implicit_vr_has_the_same_length_exception(tmp_path, description):
    path, ds = image(tmp_path, **({'SeriesDescription': description} if description else {}))
    ds.file_meta.TransferSyntaxUID = ImplicitVRLittleEndian
    ds.save_as(path, enforce_file_format=True)
    cache = MetadataCache()
    for selected in (None, cache, cache):
        record, findings = inspect_dicom(path, metadata_cache=selected)
        assert record['SoftwareVersions'] == SOFTWARE and not findings
        if description:
            assert record['SeriesDescription'] == description


@pytest.mark.parametrize('description', [None, SOURCE_DESCRIPTION])
def test_strict_validation_errors_remain_errors_after_cache_warmup(tmp_path, monkeypatch, description):
    path, ds = image(tmp_path, **({'SeriesDescription': description} if description else {}))
    if description:
        ds.SoftwareVersions = 'VALID'
        ds.save_as(path, enforce_file_format=True)
    cache = MetadataCache()
    assert not inspect_dicom(path, metadata_cache=cache)[1]
    monkeypatch.setattr(config.settings, 'reading_validation_mode', config.RAISE)
    for selected in (None, cache):
        _, findings = inspect_dicom(path, metadata_cache=selected)
        assert any(item.code == 'dicom_read_error' and 'maximum length of 64' in item.details['error']
                   for item in findings)
