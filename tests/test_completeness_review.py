"""Independent regression checks for partial dimension metadata and exclusions."""
import pydicom
import pytest
from pydicom.uid import PositronEmissionTomographyImageStorage

from lucid import validate_exam
from lucid.completeness import check_completeness
from lucid.policy import DEFAULT_COMPLETENESS_ALLOWLIST
from test_completeness import mr, pet
from test_validator import codes, series


@pytest.mark.parametrize('kind,field', [
    ('STATIC', 'SeriesType'),
    ('STATIC', 'NumberOfSlices'),
    ('DYNAMIC', 'NumberOfTimeSlices'),
    ('GATED', 'NumberOfRRIntervals'),
    ('GATED', 'NumberOfTimeSlots'),
])
def test_pet_missing_required_dimension_on_one_image_is_explicit(kind, field):
    records = pet(slices=3, times=2 if kind == 'DYNAMIC' else 1,
                  kind=kind, rr=2 if kind == 'GATED' else 1,
                  slots=2 if kind == 'GATED' else 1)
    del records[0][field]
    findings, summary = check_completeness(records, '/series')
    assert findings
    assert summary['status'] != 'passed'
    assert any(field in str(finding.details) or field in finding.message for finding in findings)


def test_single_volume_temporal_identifier_respects_declared_range():
    records = mr(slices=3, volumes=1, temporal=1, explicit_temporal=True)
    for record in records:
        record['TemporalPositionIdentifier'] = 2
    findings, summary = check_completeness(records, '/series')
    assert summary['status'] != 'passed'
    assert any(finding.code == 'temporal_coverage_incomplete' for finding in findings)


def test_developmental_allowlist_does_not_hide_identity_inconsistency(tmp_path):
    paths = series(tmp_path / '007', instances=(1, 3), expected=3)
    for index, path in enumerate(paths):
        image = pydicom.dcmread(path)
        image.SeriesDescription = DEFAULT_COMPLETENESS_ALLOWLIST[0]
        image.PatientID = f'different-{index}'
        image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['series'][0]['numbering']['status'] == 'excluded'
    assert report['status'] == 'needs_review'
    assert 'inconsistent_series_header' in codes(report)


def test_partial_description_match_does_not_exempt_a_series(tmp_path):
    paths = series(tmp_path / '007', instances=(1, 3), expected=3)
    for index, path in enumerate(paths):
        image = pydicom.dcmread(path)
        image.SeriesDescription = DEFAULT_COMPLETENESS_ALLOWLIST[0] if index == 0 else 'production'
        image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['counts']['completeness_exempt_series'] == 0
    assert 'image_number_gaps' in codes(report)


@pytest.mark.parametrize('description', [DEFAULT_COMPLETENESS_ALLOWLIST[0], 'NOT_DIAGNOSTIC_MRgTOFBSREM_b50_bm20'])
def test_developmental_allowlist_does_not_hide_duplicate_pet_image_indices(tmp_path, description):
    paths = series(tmp_path / '007', instances=(1, 2, 3), expected=3, modality='PT')
    for path, image_index in zip(paths, (1, 1, 3)):
        image = pydicom.dcmread(path)
        image.SOPClassUID = image.file_meta.MediaStorageSOPClassUID = PositronEmissionTomographyImageStorage
        image.SeriesType = ['STATIC', 'IMAGE']
        image.NumberOfSlices = 3
        image.ImageIndex = image_index
        image.SeriesDescription = description
        image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['series'][0]['numbering']['status'] == 'excluded'
    assert report['status'] != 'passed'
    assert 'duplicate_pet_image_index' in codes(report)
    assert 'pet_index_coverage_incomplete' not in codes(report)
