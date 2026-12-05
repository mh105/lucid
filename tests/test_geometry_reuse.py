"""Repeated physical geometry must not conceal a later invalid image."""
from copy import deepcopy

import pytest

from lucid.completeness import _geometry


def records():
    return [{'ImageOrientationPatient': [1, 0, 0, 0, 1, 0],
             'ImagePositionPatient': [0, 0, z]}
            for z in (0, .01, .01000000001, .02, .02000000002) * 10]


def test_repeated_geometry_preserves_location_tolerance_and_record_order():
    locations, centres, error = _geometry(records())
    assert error is None
    assert locations == [0, 0, 1, 1, 2] * 10
    assert centres == [0, .01000000001, .02000000002]


@pytest.mark.parametrize('field,value,reason', [
    ('ImagePositionPatient', [0, 0, float('nan')], 'Invalid image-plane geometry.'),
    ('ImagePositionPatient', [0, 0, float('inf')], 'Invalid image-plane geometry.'),
    ('ImagePositionPatient', [[0, 0, 0]], 'Invalid image-plane geometry.'),
    ('ImageOrientationPatient', [1, 0, 0, 0, 0, 1], 'Image planes are not parallel within this series.'),
    ('ImageOrientationPatient', [1, 0, 0, 0, float('nan'), 0], 'Invalid image-plane orientation vectors.'),
    ('ImageOrientationPatient', [1, 0, 0, 0, 2, 0], 'Invalid image-plane orientation vectors.'),
    ('ImageOrientationPatient', [[1, 0, 0, 0, 1, 0]], 'Invalid image-plane geometry.'),
])
def test_distinct_late_geometry_is_checked_after_many_repeated_values(field, value, reason):
    images = records()
    changed = deepcopy(images[-1])
    changed[field] = value
    images.append(changed)
    assert _geometry(images) == (None, None, reason)


def test_missing_late_geometry_is_not_replaced_with_earlier_values():
    images = records()
    del images[-1]['ImageOrientationPatient']
    assert _geometry(images) == (None, None, "'ImageOrientationPatient'")
