"""Boundary and malformed-value controls for nearby embedded identifiers."""
import random
import struct

import pytest

from lucid.dicom import IDENTITY_TAGS, _nearby_identity, _valid_uid


def identifier(tag=(8, 0x18), endian='<', value=b'1.2\0', length=None):
    return (struct.pack(endian + 'HH', *tag) + b'UI'
            + struct.pack(endian + 'H', len(value) if length is None else length) + value)


@pytest.mark.parametrize('tag', IDENTITY_TAGS)
@pytest.mark.parametrize('endian', ['<', '>'])
def test_every_identity_tag_and_byte_order_is_supported(tag, endian):
    assert _nearby_identity(identifier(tag, endian), 0)


@pytest.mark.parametrize('ui_at', range(9))
def test_ui_needs_its_complete_preceding_tag(ui_at):
    packet = identifier()
    data = packet[4 - ui_at:] if ui_at < 4 else b'x' * (ui_at - 4) + packet
    assert _nearby_identity(data, 0) is (ui_at >= 4)


@pytest.mark.parametrize('endian', ['<', '>'])
@pytest.mark.parametrize('boundary,offset,expected', [
    ('left', -1, False), ('left', 0, True),
    ('right', 0, True), ('right', 1, False),
])
def test_tag_and_value_must_fit_the_bounded_region(endian, boundary, offset, expected):
    packet, at = identifier(endian=endian), 300
    start = at - 256 + offset if boundary == 'left' else at + 65536 - len(packet) + offset
    data = b'x' * start + packet + b'x' * 100
    assert _nearby_identity(data, at) is expected


@pytest.mark.parametrize('length,expected', [(0, False), (1, False), (2, True),
                                            (3, False), (4, True), (62, True),
                                            (64, True), (66, False)])
def test_uid_length_limits(length, expected):
    value = (b'1\0' if length == 2 else b'1.' + b'1' * max(0, length - 2))[:length]
    assert _nearby_identity(identifier(value=value), 0) is expected


@pytest.mark.parametrize('value', [b'1..2', b'abcd', b'\xff123', b'    ', b'\0\0\0\0'])
def test_invalid_identifiers_do_not_supply_support(value):
    assert not _nearby_identity(identifier(value=value), 0)


def test_invalid_and_unrelated_ui_markers_do_not_hide_later_valid_identity():
    data = (b'UIUIUIUI' + identifier(value=b'1..2')
            + identifier((0x10, 0x10)) + b'x' * 200
            + identifier((0x20, 0x0E), '>'))
    assert _nearby_identity(data, 0)


def test_randomized_cases_match_previous_pattern_scan():
    def previous(data, at):
        region = data[max(0, at - 256):at + 65536]
        for tag in IDENTITY_TAGS:
            for endian in ('<', '>'):
                pattern = struct.pack(endian + 'HH', *tag) + b'UI'
                start = region.find(pattern)
                while start >= 0:
                    if start + 8 <= len(region):
                        length = struct.unpack_from(endian + 'H', region, start + 6)[0]
                        raw = region[start + 8:start + 8 + length]
                        if 0 < length <= 64 and not length % 2 and len(raw) == length:
                            if _valid_uid(raw.rstrip(b'\0 ').decode('ascii', errors='replace')):
                                return True
                    start = region.find(pattern, start + 1)
        return False

    rng = random.Random(3205)
    for _ in range(1000):
        data = rng.randbytes(rng.randrange(1024))
        for _ in range(rng.randrange(5)):
            value = rng.choice([b'1.2\0', b'1..2', b'\xff123', b'1.' + b'1' * 62])
            packet = identifier(rng.choice(list(IDENTITY_TAGS)), rng.choice(['<', '>']),
                                value, rng.choice([len(value), 0, 3, 66, 65535]))
            position = rng.randrange(len(data) + 1)
            data = data[:position] + packet + data[position:]
        at = rng.randrange(len(data) + 513)
        assert _nearby_identity(data, at) == previous(data, at)
