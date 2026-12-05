import shutil

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid import validate_exam
from test_completeness import mr, pet
from test_validator import series


def derived_mr(*, spatial=None, **kwargs):
    records = mr(**kwargs)
    for record in records:
        record['ImageType'] = ['DERIVED', 'SECONDARY', 'PROCESSED']
        if spatial is None:
            del record['GE_locations_in_acquisition']
        else:
            record['GE_locations_in_acquisition'] = spatial
    return records


def inspect(records):
    findings, summary = check_completeness(records, '/series')
    return {item.code for item in findings}, summary


def test_missing_count_alone_is_informational_for_derived_mr():
    codes, summary = inspect(derived_mr())
    assert codes == set()
    assert summary['status'] == 'passed'
    assert summary['expected_count'] is None
    assert summary['terminal_image_present'] is None
    notes = summary['informational_notes']
    assert [item['code'] for item in notes] == ['planned_count_unavailable']
    assert notes[0]['message']


def test_missing_derived_temporal_total_is_informational_after_spatial_checks():
    codes, summary = inspect(derived_mr(spatial=3, volumes=2))
    assert codes == set()
    assert summary['expected_count'] is None
    assert summary['observed_volumes'] == 2
    assert summary['informational_notes'][0]['code'] == 'planned_count_unavailable'


def test_internal_numbering_gaps_still_flag_derived_mr_without_count():
    records = derived_mr()
    codes, summary = inspect([records[0], records[2]])
    assert codes == {'image_number_gaps'}
    assert summary['status'] == 'failed'
    assert summary['missing_intervals'] == [[2, 2]]
    assert summary['informational_notes'][0]['code'] == 'planned_count_unavailable'


def test_incomplete_derived_spatial_volume_remains_flagged():
    codes, summary = inspect(derived_mr(spatial=3, volumes=2)[:-1])
    assert codes == {'spatial_coverage_incomplete'}
    assert summary['status'] == 'needs_review'
    assert summary['incomplete_volumes']
    assert summary['informational_notes'][0]['code'] == 'planned_count_unavailable'


def test_inconsistent_derived_count_headers_are_not_suppressed():
    records = derived_mr(spatial=3)
    records[-1]['GE_locations_in_acquisition'] = 4
    codes, summary = inspect(records)
    assert codes == {'expected_counts_inconsistent'}
    assert summary['status'] == 'needs_review'


def test_missing_original_mr_count_remains_explicitly_unassessed():
    records = derived_mr()
    for record in records:
        record['ImageType'][0] = 'ORIGINAL'
    codes, summary = inspect(records)
    assert codes == {'planned_count_unavailable'}
    assert summary['status'] == 'not_assessed'


def test_mixed_original_and_derived_series_does_not_get_blanket_suppression():
    records = derived_mr()
    records[-1]['ImageType'][0] = 'ORIGINAL'
    codes, _ = inspect(records)
    assert codes == {'planned_count_unavailable'}


def test_derived_pet_dimensions_still_require_assessment():
    records = pet()
    for record in records:
        record['ImageType'] = ['DERIVED', 'SECONDARY']
        del record['NumberOfSlices']
    codes, summary = inspect(records)
    assert {'planned_count_unavailable', 'pet_dimensions_unavailable'} <= codes
    assert summary['status'] == 'not_assessed'


def test_derived_geometry_unavailable_is_not_hidden():
    records = derived_mr()
    for record in records:
        del record['ImagePositionPatient']
    codes, summary = inspect(records)
    assert codes == {'spatial_geometry_unavailable'}
    assert summary['status'] == 'not_assessed'


def derived_files(folder):
    paths = series(folder, expected=None)
    for path in paths:
        image = pydicom.dcmread(path)
        image.ImageType = ['DERIVED', 'SECONDARY', 'PROCESSED']
        image.save_as(path, enforce_file_format=True)
    return paths


def test_derived_missing_count_does_not_worsen_exam_status(tmp_path):
    derived_files(tmp_path / '007')
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['findings'] == []
    assert report['series'][0]['numbering']['expected_count'] is None
    assert report['series'][0]['numbering']['informational_notes']


@pytest.mark.parametrize('problem', ['duplicate', 'corrupt_pixels'])
def test_derived_missing_count_policy_does_not_hide_data_problems(tmp_path, problem):
    paths = derived_files(tmp_path / '007')
    if problem == 'duplicate':
        shutil.copyfile(paths[0], paths[0].parent / 'copy.dcm')
    else:
        image = pydicom.dcmread(paths[0])
        image.PixelData = b'\0\0'
        image.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    codes = {item['code'] for item in report['findings']}
    assert 'planned_count_unavailable' not in codes
    assert report['status'] != 'passed'
    expected = 'duplicate_sop_instance' if problem == 'duplicate' else 'pixel_length_mismatch'
    assert expected in codes
