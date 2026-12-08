import json

import pydicom
import pytest

from lucid import validate_exam
from lucid.cli import main
from lucid.policy import DEFAULT_COMPLETENESS_ALLOWLIST
from test_validator import codes, series


EXEMPT_DESCRIPTIONS = (*DEFAULT_COMPLETENESS_ALLOWLIST, 'NOT_DIAGNOSTIC_MRgTOFBSREM_b50_bm20')


@pytest.mark.parametrize('allowlisted', [True, False])
def test_saved_state_other_modality_excludes_only_the_exact_description(tmp_path, allowlisted):
    from pydicom.uid import SecondaryCaptureImageStorage

    path = series(tmp_path / '250', instances=(1,), expected=None, modality='OT')[0]
    image = pydicom.dcmread(path)
    image.SOPClassUID = SecondaryCaptureImageStorage
    image.file_meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    image.SeriesDescription = '3D Saved State - AutoSave' + ('' if allowlisted else ' EXTRA')
    image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == ('passed' if allowlisted else 'not_assessed')
    assert ('planned_count_unavailable' in codes(report)) is not allowlisted
    assert (report['series'][0]['numbering']['status'] == 'excluded') is allowlisted


def developmental_series(folder, description):
    paths = series(folder, instances=(1, 3), expected=3)
    for path in paths:
        image = pydicom.dcmread(path)
        image.SeriesDescription = description
        image.save_as(path, enforce_file_format=True)
    return paths


@pytest.mark.parametrize('description', EXEMPT_DESCRIPTIONS)
def test_developmental_description_excludes_only_completeness(tmp_path, description):
    developmental_series(tmp_path / '007', description)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['findings'] == []
    numbering = report['series'][0]['numbering']
    assert numbering['status'] == 'excluded'
    assert numbering['missing_number_count'] == 1
    assert numbering['exclusion_scope'] == 'completeness_only'
    assert report['counts']['completeness_exempt_series'] == 1


@pytest.mark.parametrize('description', EXEMPT_DESCRIPTIONS)
def test_allowlist_does_not_hide_pixel_corruption(tmp_path, description):
    paths = developmental_series(tmp_path / '007', description)
    image = pydicom.dcmread(paths[0])
    image.PixelData = b'\0\0'
    image.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path)
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
    assert 'image_number_gaps' not in codes(report)


@pytest.mark.parametrize('description', EXEMPT_DESCRIPTIONS)
def test_allowlist_does_not_hide_duplicate_images(tmp_path, description):
    paths = developmental_series(tmp_path / '007', description)
    (paths[0].parent / 'copy.dcm').write_bytes(paths[0].read_bytes())
    report = validate_exam(tmp_path)
    assert 'duplicate_sop_instance' in codes(report)
    assert report['series'][0]['numbering']['status'] == 'excluded'


@pytest.mark.parametrize('description', EXEMPT_DESCRIPTIONS)
def test_allowlist_does_not_hide_conflicting_spatial_count_headers(tmp_path, description):
    paths = developmental_series(tmp_path / '007', description)
    image = pydicom.dcmread(paths[0])
    image[(0x21, 0x104F)].value = 4
    image.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path)
    assert 'expected_counts_inconsistent' in codes(report)
    assert report['status'] == 'needs_review'


def test_developmental_matching_normalizes_case_whitespace_and_new_names(tmp_path):
    developmental_series(tmp_path / '007', 'not diagnostic tofbsrem b75 moco')
    assert validate_exam(tmp_path)['counts']['completeness_exempt_series'] == 1
    for path in (tmp_path / '007').glob('*.dcm'):
        image = pydicom.dcmread(path)
        image.SeriesDescription = 'NOT_DIAGNOSTIC_TOFBSREM_b50_MoCo'
        image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path)
    assert report['counts']['completeness_exempt_series'] == 1
    assert 'image_number_gaps' not in codes(report)


@pytest.mark.parametrize('description', [
    'PREFIX_NOT_DIAGNOSTIC_MRgTOFBSREM_b50_bm20_suffix',
    'prefixNOT_DIAGNOSTIC_reconSuffix',
    'prefix nOt  diagnostic  developmental bm20 suffix',
])
def test_not_diagnostic_substring_can_appear_anywhere_in_description(tmp_path, description):
    developmental_series(tmp_path / '007', description)
    report = validate_exam(tmp_path)
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['status'] == 'excluded'
    assert report['series'][0]['numbering']['allowlist_match'] == [description]


@pytest.mark.parametrize('description', ['DIAGNOSTIC_RECON', 'NOT_DIAGNOSTIC'])
def test_similar_words_without_not_diagnostic_prefix_are_not_exempt(tmp_path, description):
    developmental_series(tmp_path / '007', description)
    report = validate_exam(tmp_path)
    assert report['counts']['completeness_exempt_series'] == 0
    assert 'image_number_gaps' in codes(report)


def test_every_image_must_match_a_completeness_exception(tmp_path):
    paths = developmental_series(tmp_path / '007', 'NOT_DIAGNOSTIC_MRgTOFBSREM_b50_bm20')
    image = pydicom.dcmread(paths[-1])
    image.SeriesDescription = 'production'
    image.save_as(paths[-1], enforce_file_format=True)
    report = validate_exam(tmp_path)
    assert report['counts']['completeness_exempt_series'] == 0
    assert 'image_number_gaps' in codes(report)


@pytest.mark.parametrize('tracer', ['Florbetaben', None])
def test_new_developmental_name_excludes_incomplete_pet_index_coverage(tmp_path, tracer):
    from pydicom.uid import PositronEmissionTomographyImageStorage

    paths = series(tmp_path / '007', instances=(1, 2, 3), expected=4, modality='PT')
    for path, index in zip(paths, (1, 3, 4)):
        image = pydicom.dcmread(path)
        image.SOPClassUID = image.file_meta.MediaStorageSOPClassUID = PositronEmissionTomographyImageStorage
        image.SeriesType = ['STATIC', 'IMAGE']
        image.NumberOfSlices = 4
        image.ImageIndex = index
        image.SeriesDescription = 'NOT_DIAGNOSTIC_MRgTOFBSREM_b50_bm20'
        if tracer is not None:
            item = pydicom.Dataset()
            item.Radiopharmaceutical = tracer
            image.RadiopharmaceuticalInformationSequence = [item]
        image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path)
    assert report['status'] == ('passed' if tracer is not None else 'failed')
    assert ('manual_pet_tracer_unavailable' in codes(report)) is (tracer is None)
    assert report['series'][0]['numbering']['status'] == 'excluded'
    assert 'pet_index_coverage_incomplete' not in codes(report)
    assert 'image_number_gaps' not in codes(report)


def test_custom_allowlist_can_be_extended_from_python(tmp_path):
    developmental_series(tmp_path / '007', 'MY_DEVELOPMENTAL_RECON')
    assert 'image_number_gaps' in codes(validate_exam(tmp_path))
    report = validate_exam(tmp_path, ignore_completeness=['MY_DEVELOPMENTAL_RECON'])
    assert report['status'] == 'passed'
    assert 'MY_DEVELOPMENTAL_RECON' in report['scope']['completeness_allowlist']


def test_custom_allowlist_can_be_extended_from_cli(tmp_path, capsys):
    developmental_series(tmp_path / '007', 'MY_DEVELOPMENTAL_RECON')
    assert main(['validate', str(tmp_path), '--ignore-completeness', 'MY_DEVELOPMENTAL_RECON']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['counts']['completeness_exempt_series'] == 1


def test_exemptions_are_explicit_in_text_report(tmp_path, capsys):
    source = tmp_path / 'input'
    developmental_series(source / '007', DEFAULT_COMPLETENESS_ALLOWLIST[0])
    target = tmp_path / 'result.json'
    assert main(['validate', str(source), '--output', str(target)]) == 0
    assert 'Completeness excluded:' in capsys.readouterr().out
