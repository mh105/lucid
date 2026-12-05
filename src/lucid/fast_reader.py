"""Optional native raw-header scan with pydicom's reader as the exact fallback."""
import io
import os
from types import FunctionType

import pydicom
from pydicom import config
from pydicom import filereader as reader
from pydicom.charset import convert_encodings
from pydicom.dataelem import RawDataElement, convert_raw_data_element, empty_value_for_VR
from pydicom.dataset import Dataset
from pydicom.hooks import hooks, raw_element_value, raw_element_vr
from pydicom.tag import BaseTag

try:
    from ._rawscan import scan as _scan
except ImportError:
    _scan = None

_ORIGINAL_DATASET = reader.read_dataset
_ORIGINAL_PARTIAL = reader.read_partial
_ORIGINAL_DCMREAD = reader.dcmread
_ORIGINAL_GENERATOR = reader.data_element_generator
_VRS = ('AE', 'AS', 'AT', 'CS', 'DA', 'DS', 'DT', 'FD', 'FL', 'IS', 'LO', 'LT',
        'OB', 'OD', 'OF', 'OL', 'OV', 'OW', 'PN', 'SH', 'SL', 'SQ', 'SS', 'ST',
        'SV', 'TM', 'UC', 'UI', 'UL', 'UN', 'UR', 'US', 'UT', 'UV')
_RAW_FIELDS = ('tag', 'VR', 'length', 'value', 'value_tell', 'is_implicit_VR',
               'is_little_endian', 'is_raw', 'is_buffered')
_READER_SOURCE = os.path.realpath(reader.__file__)
_SUPPORTED = (pydicom.__version__ == '3.0.2'
              and getattr(RawDataElement, '_fields', None) == _RAW_FIELDS
              and getattr(RawDataElement.__new__, '__defaults__', None) == (True, False)
              and all(isinstance(function, FunctionType)
                      and function.__code__.co_name == name
                      and os.path.realpath(function.__code__.co_filename) == _READER_SOURCE
                      for name, function in (('read_dataset', _ORIGINAL_DATASET),
                                             ('read_partial', _ORIGINAL_PARTIAL),
                                             ('dcmread', _ORIGINAL_DCMREAD),
                                             ('data_element_generator', _ORIGINAL_GENERATOR))))


def _standard_reader():
    return (_SUPPORTED and _scan is not None and not config.debugging
            and pydicom.__version__ == '3.0.2'
            and getattr(RawDataElement, '_fields', None) == _RAW_FIELDS
            and getattr(RawDataElement.__new__, '__defaults__', None) == (True, False)
            and pydicom.dcmread is _ORIGINAL_DCMREAD and reader.dcmread is _ORIGINAL_DCMREAD
            and reader.read_partial is _ORIGINAL_PARTIAL and reader.read_dataset is _ORIGINAL_DATASET
            and reader.data_element_generator is _ORIGINAL_GENERATOR
            and reader.RawDataElement is RawDataElement and reader.BaseTag is BaseTag
            and config.data_element_callback is None and not config.data_element_callback_kwargs
            and hooks.raw_element_value is raw_element_value and hooks.raw_element_vr is raw_element_vr
            and not hooks.raw_element_kwargs
            and not any((config.use_DS_decimal, config.use_DS_numpy, config.use_IS_numpy,
                         config.datetime_conversion, config.allow_DS_float,
                         config.use_none_as_empty_text_VR_value, config.convert_wrong_length_to_UN))
            and config.replace_un_with_known_vr and config.assume_implicit_vr_switch
            and config.settings.infer_sq_for_un_vr
            and config.settings.reading_validation_mode == config.WARN)


def _read_dataset(fp, is_implicit_VR, is_little_endian, bytelength=None, stop_when=None,
                  defer_size=None, parent_encoding=reader.default_encoding,
                  specific_tags=None, at_top_level=True):
    if (_standard_reader() and type(fp) is io.BytesIO and not is_implicit_VR and is_little_endian
            and bytelength is None and stop_when is None and not specific_tags and at_top_level
            and (defer_size is None or isinstance(defer_size, int) and defer_size >= 0)):
        data = fp.getvalue()
        if len(data) <= 8 * 1024 * 1024:
            raw = _scan(data, fp.tell(), -1 if defer_size is None else defer_size,
                        RawDataElement, BaseTag, [empty_value_for_VR(vr, raw=True) for vr in _VRS])
            if raw is not None:
                fp.seek(len(data))
                dataset = Dataset(raw, parent_encoding=parent_encoding)
                encoding = (convert_encodings(convert_raw_data_element(raw[0x00080005]).value)
                            if 0x00080005 in raw else parent_encoding)
                dataset.set_original_encoding(False, True, encoding)
                return dataset
    return _ORIGINAL_DATASET(fp, is_implicit_VR, is_little_endian, bytelength, stop_when,
                             defer_size, parent_encoding, specific_tags, at_top_level)


def _clone(function, replacements):
    clone = FunctionType(function.__code__, {**function.__globals__, **replacements},
                         function.__name__, function.__defaults__, function.__closure__)
    clone.__kwdefaults__ = function.__kwdefaults__.copy() if function.__kwdefaults__ else None
    return clone


# Private copies isolate the fast reader from every other pydicom caller.
if _SUPPORTED and _scan is not None:
    _partial = _clone(_ORIGINAL_PARTIAL, {'read_dataset': _read_dataset})
    _dcmread = _clone(_ORIGINAL_DCMREAD, {'read_partial': _partial})
else:
    _dcmread = None


def read_dicom(*args, **kwargs):
    source = args[0] if args else kwargs.get('fp')
    target = _dcmread if _standard_reader() and type(source) is io.BytesIO else pydicom.dcmread
    return target(*args, **kwargs)
