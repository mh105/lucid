"""The optional scanner preserves pydicom's public calls and exact fallbacks."""
import functools
import importlib.util
import io
import struct
import warnings

import pydicom
from pydicom import config, filereader
from pydicom.hooks import hooks
import pytest

from lucid import fast_reader
from test_dicom import image_file


@pytest.fixture
def image_bytes(tmp_path):
    path, _ = image_file(tmp_path)
    return path.read_bytes()


def forbid_scan(*args):
    raise AssertionError('The native scanner must not run for this input.')


def load_reader():
    spec = importlib.util.spec_from_file_location('lucid._guard_test_reader', fast_reader.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse(function, data, **kwargs):
    fp = io.BytesIO(data)
    with warnings.catch_warnings(record=True) as notices:
        warnings.simplefilter('always')
        dataset = function(fp, False, True, **kwargs)
    return (list(dataset._dict.items()), dataset.original_encoding,
            dataset.original_character_set, fp.tell(), [str(item.message) for item in notices])


@pytest.mark.parametrize('form', ['positional', 'keyword', 'all_positional', 'selected_tags'])
def test_public_argument_forms_match_pydicom(image_bytes, form):
    def call(function):
        stream = io.BytesIO(image_bytes)
        if form == 'keyword':
            return function(fp=stream, defer_size=1024)
        if form == 'all_positional':
            return function(stream, 1024, False, False, None)
        if form == 'selected_tags':
            return function(fp=stream, stop_before_pixels=True, specific_tags=['SOPInstanceUID'])
        return function(stream)
    assert call(fast_reader.read_dicom) == call(pydicom.dcmread)


@pytest.mark.parametrize('charset,name', [('ISO_IR 100', 'Müller^Jörg'),
                                         ('ISO_IR 192', '王^小明')])
def test_supported_character_sets_preserve_non_ascii_names(tmp_path, charset, name):
    path, _ = image_file(tmp_path, SpecificCharacterSet=charset, PatientName=name)
    data = path.read_bytes()
    actual = fast_reader.read_dicom(io.BytesIO(data))
    assert actual == pydicom.dcmread(io.BytesIO(data))
    assert str(actual.PatientName) == name


def test_clone_preserves_keyword_defaults_without_mutating_original():
    def function(value, *, increment=3):
        return value + increment
    clone = fast_reader._clone(function, {})
    assert clone(7) == 10
    assert clone(7, increment=5) == 12
    assert clone.__kwdefaults__ == function.__kwdefaults__
    assert clone.__kwdefaults__ is not function.__kwdefaults__


def test_import_and_use_do_not_replace_global_pydicom_readers(image_bytes):
    names = ('dcmread', 'read_partial', 'read_dataset', 'data_element_generator')
    before = {name: getattr(filereader, name) for name in names}
    public = pydicom.dcmread
    module = load_reader()
    assert module.read_dicom(io.BytesIO(image_bytes)) == public(io.BytesIO(image_bytes))
    assert all(getattr(filereader, name) is original for name, original in before.items())
    assert pydicom.dcmread is public


def test_installed_native_backend_is_active_with_default_configuration():
    if fast_reader._scan is None:
        pytest.skip('Optional native module is unavailable')
    assert fast_reader._SUPPORTED
    assert fast_reader._dcmread is not None
    assert fast_reader._standard_reader()


@pytest.mark.parametrize('name', ['dcmread', 'read_partial'])
@pytest.mark.parametrize('kind', ['partial', 'python_wrapper'])
def test_nonstandard_functions_at_import_disable_cloning(monkeypatch, image_bytes, name, kind):
    original = getattr(filereader, name)
    if kind == 'partial':
        replacement = functools.partial(original)
    else:
        @functools.wraps(original)
        def replacement(*args, **kwargs):
            return original(*args, **kwargs)
    monkeypatch.setattr(filereader, name, replacement)
    module = load_reader()
    assert not module._SUPPORTED
    assert module._dcmread is None
    assert module.read_dicom(io.BytesIO(image_bytes)) == pydicom.dcmread(io.BytesIO(image_bytes))


@pytest.mark.parametrize('owner,name,value', [
    (config, 'debugging', True), (config, 'use_DS_decimal', True),
    (config, 'use_DS_numpy', True), (config, 'use_IS_numpy', True),
    (config, 'datetime_conversion', True), (config, 'allow_DS_float', True),
    (config, 'use_none_as_empty_text_VR_value', True),
    (config, 'convert_wrong_length_to_UN', True), (config, 'replace_un_with_known_vr', False),
    (config, 'assume_implicit_vr_switch', False),
    (config.settings, 'infer_sq_for_un_vr', False),
    (config.settings, 'reading_validation_mode', config.RAISE),
    (config, 'data_element_callback', lambda raw, **kwargs: raw),
    (config, 'data_element_callback_kwargs', {'unused': 1}),
    (hooks, 'raw_element_value', lambda *args, **kwargs: fast_reader.raw_element_value(*args, **kwargs)),
    (hooks, 'raw_element_vr', lambda *args, **kwargs: fast_reader.raw_element_vr(*args, **kwargs)),
    (hooks, 'raw_element_kwargs', {'unused': 1}),
    (pydicom, '__version__', '3.0.99'),
])
def test_nondefault_config_uses_original_reader(monkeypatch, image_bytes, owner, name, value):
    monkeypatch.setattr(owner, name, value)
    monkeypatch.setattr(fast_reader, '_scan', forbid_scan)
    assert not fast_reader._standard_reader()
    assert fast_reader.read_dicom(io.BytesIO(image_bytes)) == pydicom.dcmread(io.BytesIO(image_bytes))


@pytest.mark.parametrize('name', ['dcmread', 'read_partial', 'read_dataset',
                                 'data_element_generator', 'RawDataElement', 'BaseTag'])
def test_replaced_reader_dependencies_use_original_path(monkeypatch, image_bytes, name):
    original = getattr(filereader, name)
    if name == 'BaseTag':
        class replacement(original):
            pass
    else:
        replacement = lambda *args, **kwargs: original(*args, **kwargs)
    monkeypatch.setattr(filereader, name, replacement)
    monkeypatch.setattr(fast_reader, '_scan', forbid_scan)
    assert not fast_reader._standard_reader()
    assert fast_reader.read_dicom(io.BytesIO(image_bytes)) == pydicom.dcmread(io.BytesIO(image_bytes))


def test_changed_raw_schema_disables_native_reader(monkeypatch):
    monkeypatch.setattr(fast_reader.RawDataElement, '_fields', (*fast_reader._RAW_FIELDS, 'future_field'))
    assert not fast_reader._standard_reader()


def test_missing_extension_uses_pydicom(monkeypatch, image_bytes):
    monkeypatch.setattr(fast_reader, '_scan', None)
    assert fast_reader.read_dicom(io.BytesIO(image_bytes)) == pydicom.dcmread(io.BytesIO(image_bytes))


def test_bytesio_subclass_keeps_custom_read_behavior(monkeypatch, image_bytes):
    class CustomStream(io.BytesIO):
        reads = 0
        def read(self, *args):
            self.reads += 1
            return super().read(*args)
    monkeypatch.setattr(fast_reader, '_scan', forbid_scan)
    stream = CustomStream(image_bytes)
    assert fast_reader.read_dicom(stream) == pydicom.dcmread(io.BytesIO(image_bytes))
    assert stream.reads > 0
    raw = CustomStream(b'\x10\0\x10\0PN\4\0NAME')
    fast_reader._read_dataset(raw, False, True)
    assert raw.reads > 0


@pytest.mark.parametrize('kwargs', [
    {'bytelength': 0}, {'stop_when': lambda tag, vr, length: True},
    {'defer_size': -1}, {'defer_size': '1 KB'}, {'defer_size': 1.5},
    {'specific_tags': [0x00100010]}, {'at_top_level': False},
])
def test_unsupported_read_options_preserve_raw_output(monkeypatch, kwargs):
    monkeypatch.setattr(fast_reader, '_scan', forbid_scan)
    data = b'\x10\0\x10\0PN\4\0NAME'
    assert parse(fast_reader._read_dataset, data, **kwargs) == parse(filereader.read_dataset, data, **kwargs)


@pytest.mark.parametrize('implicit,little', [(True, True), (False, False)])
def test_other_transfer_encodings_keep_original_reader(monkeypatch, implicit, little):
    monkeypatch.setattr(fast_reader, '_scan', forbid_scan)
    data = (struct.pack('<HHI', 0x10, 0x10, 4) + b'NAME' if implicit else
            struct.pack('>HH', 0x10, 0x10) + b'PN\0\4NAME')
    a = fast_reader._read_dataset(io.BytesIO(data), implicit, little)
    b = filereader.read_dataset(io.BytesIO(data), implicit, little)
    assert list(a._dict.items()) == list(b._dict.items())


def test_large_buffer_retains_original_reader(monkeypatch):
    monkeypatch.setattr(fast_reader, '_scan', forbid_scan)
    length = 8 * 1024 * 1024
    data = struct.pack('<HH', 0x7FE0, 0x10) + b'OB\0\0' + struct.pack('<I', length) + bytes(length)
    assert parse(fast_reader._read_dataset, data) == parse(filereader.read_dataset, data)


@pytest.mark.skipif(fast_reader._scan is None, reason='Optional native module is unavailable')
def test_ordinary_raw_dataset_uses_native_scanner(monkeypatch):
    native = fast_reader._scan
    outcomes = []
    def scan(*args):
        result = native(*args)
        outcomes.append(result)
        return result
    monkeypatch.setattr(fast_reader, '_scan', scan)
    data = b'\x10\0\x10\0PN\4\0NAME'
    assert parse(fast_reader._read_dataset, data) == parse(filereader.read_dataset, data)
    assert len(outcomes) == 1 and outcomes[0] is not None


@pytest.mark.skipif(fast_reader._scan is None, reason='Optional native module is unavailable')
@pytest.mark.parametrize('data', [
    b'\x10\0\x10\0PN\x10\0short', b'\x10\0\x10\0ZZ\4\0NAME',
    b'\x08\0\x05\0CS\x0a\0ISO_IR 999',
    b'\x08\0\x11\x11SQ\0\0\xff\xff\xff\xff' + struct.pack('<HHI', 0xFFFE, 0xE0DD, 0),
])
def test_unsupported_bytes_request_exact_original_fallback(monkeypatch, data):
    native = fast_reader._scan
    outcomes = []
    def scan(*args):
        result = native(*args)
        outcomes.append(result)
        return result
    monkeypatch.setattr(fast_reader, '_scan', scan)
    assert parse(fast_reader._read_dataset, data) == parse(filereader.read_dataset, data)
    assert outcomes == [None]
