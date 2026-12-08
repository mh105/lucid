"""Bounded reuse of warning-free scalar conversions within an inspection batch."""
from contextlib import contextmanager
import warnings

from pydicom import config
from pydicom.hooks import hooks, raw_element_value, raw_element_vr


_SCALAR_VRS = frozenset({'CS', 'DA', 'DS', 'DT', 'IS', 'LO', 'SH', 'TM', 'UI',
                         'PN', 'AE', 'AS', 'UR', 'UC', 'US', 'SS', 'UL', 'SL',
                         'FL', 'FD', 'SV', 'UV'})
_UNIQUE_FIELDS = frozenset({'SOPInstanceUID', 'InstanceNumber', 'ImageIndex'})
_MISSING = object()
_SOFTWARE_VERSIONS = 0x00181020
_SERIES_DESCRIPTION = 0x0008103E
_ACCEPTED_SERIES_DESCRIPTION = (
    b'SOURCE: Ax WMn v1 nTE4 pf70 bw62 ti500 rt2200 sr100 arc2x2 DLhigh du5:43')


def metadata_value(ds, tag):
    """Allow approved LO length exceptions without hiding other parser warnings."""
    raw = ds._dict[tag]
    approved = (tag == _SOFTWARE_VERSIONS or tag == _SERIES_DESCRIPTION
                and raw.value == _ACCEPTED_SERIES_DESCRIPTION)
    if (not approved or raw.VR not in ('LO', 'UN', None)
            or config.settings.reading_validation_mode != config.WARN
            or config.data_element_callback is not None
            or hooks.raw_element_value is not raw_element_value
            or hooks.raw_element_vr is not raw_element_vr or hooks.raw_element_kwargs):
        return ds[tag].value
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore',
            message=r'^The value length \(\d+\) exceeds the maximum length of 64 allowed for VR LO\.$',
            category=UserWarning, module=r'^pydicom\.valuerep$')
        return ds[tag].value


@contextmanager
def _conversion_warnings():
    notices = []
    try:
        with warnings.catch_warnings(record=True) as notices:
            warnings.simplefilter('always')
            yield notices
    finally:
        for notice in notices:
            warnings.warn(notice.message, notice.category)


class MetadataCache:
    """Never reuse a decoded value without matching its raw bytes and context.

    Each batch holds at most 8,192 values across 16 encoding/configuration
    contexts, with at most 256 distinct public values per field. Private values
    must be immutable scalars. Sequences, implicit/unknown/ambiguous VRs,
    deferred values, large values and custom conversion hooks use pydicom.
    """

    def __init__(self):
        self._contexts = {}
        self._entries = 0

    def _state(self, ds):
        state = ds.__dict__.get('_lucid_metadata_cache')
        if state is not None and state[0] is self:
            return state
        implicit, little = ds.original_encoding
        context = None
        if (not implicit and config.data_element_callback is None
                and hooks.raw_element_value is raw_element_value
                and hooks.raw_element_vr is raw_element_vr and not hooks.raw_element_kwargs):
            encoding = ds.original_character_set
            encoding = (encoding,) if isinstance(encoding, str) else tuple(encoding or ())
            key = (encoding, implicit, little, config.use_DS_decimal, config.use_DS_numpy,
                   config.use_IS_numpy, config.datetime_conversion, config.allow_DS_float,
                   config.use_none_as_empty_text_VR_value, config.convert_wrong_length_to_UN,
                   config.replace_un_with_known_vr, config.settings.reading_validation_mode)
            context = self._contexts.get(key)
            if context is None and len(self._contexts) < 16:
                self._contexts[key] = context = ({}, {})
        state = self, context, {}, implicit, little
        ds.__dict__['_lucid_metadata_cache'] = state
        return state

    @staticmethod
    def _eligible(raw, implicit, little):
        return (raw.is_raw and raw.VR in _SCALAR_VRS and isinstance(raw.value, bytes)
                and len(raw.value) <= 512 and raw.is_implicit_VR == implicit
                and raw.is_little_endian == little)

    def fields(self, ds, field_tags, json_value):
        _, context, _, implicit, little = self._state(ds)
        if context is None:
            return {field: json_value(metadata_value(ds, tag) if tag in (_SOFTWARE_VERSIONS, _SERIES_DESCRIPTION) else ds[tag].value)
                    for field, tag in field_tags if tag in ds._dict}
        public = context[0]
        result = {}
        with _conversion_warnings() as notices:
            for field, tag in field_tags:
                raw = ds._dict.get(tag)
                if raw is None:
                    continue
                if field in _UNIQUE_FIELDS or not self._eligible(raw, implicit, little):
                    result[field] = json_value(metadata_value(ds, tag) if tag in (_SOFTWARE_VERSIONS, _SERIES_DESCRIPTION) else ds[tag].value)
                    continue
                table = public.get(tag)
                if table is None:
                    public[tag] = table = {}
                key = raw.VR, raw.value
                value = table.get(key, _MISSING)
                if value is _MISSING:
                    before = len(notices)
                    value = json_value(metadata_value(ds, tag) if tag in (_SOFTWARE_VERSIONS, _SERIES_DESCRIPTION) else ds[tag].value)
                    if len(notices) == before and len(table) < 256 and self._entries < 8192:
                        table[key] = value
                        self._entries += 1
                # Supported non-sequence VRs produce scalar or flat-list JSON.
                result[field] = value[:] if isinstance(value, list) else value
        return result

    def value(self, ds, tag):
        raw = ds._dict[tag]
        if not raw.is_raw:
            return raw.value
        _, context, memo, implicit, little = self._state(ds)
        if context is None or not self._eligible(raw, implicit, little):
            return ds[tag].value
        value = memo.get(tag, _MISSING)
        if value is not _MISSING:
            return value
        private = context[1]
        key = tag, raw.VR, raw.value
        value = private.get(key, _MISSING)
        if value is _MISSING:
            with _conversion_warnings() as notices:
                value = ds[tag].value
            if (not notices and isinstance(value, (str, int, float, bytes, type(None)))
                    and self._entries < 8192):
                private[key] = value
                self._entries += 1
        memo[tag] = value
        return value
