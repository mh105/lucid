import shutil
import zipfile

import pydicom
import pytest
from pydicom.uid import generate_uid

from lucid.inputs import discover_units, nested_series_finding
from lucid.models import finding
from lucid.validator import consolidate_nested_duplicates, validate_exam
from test_validator import series


def images(folder, number=7, **kwargs):
    paths = series(folder, **kwargs)
    for path in paths:
        ds = pydicom.dcmread(path)
        ds.SeriesNumber = number
        ds.save_as(path, enforce_file_format=True)
    return paths


def issues(report, code):
    return [item for item in report['findings'] if item['code'] == code]


def test_server_nested_copies_are_one_structural_error_and_all_files_are_read(tmp_path):
    exam = tmp_path / '2022' / '22-11-21.1_3T1' / '5290_11212022'
    parent = exam / '014'
    study = generate_uid()
    images(parent, number=14, study_uid=study)
    children = [1250, 1251, 1450, 1451, 1452]
    for number in children:
        images(exam / str(number), number=number, study_uid=study)
        shutil.copytree(exam / str(number), parent / str(number))
    report = validate_exam(exam.parent.parent, layout='server')
    structural = issues(report, 'nested_series_folder')
    assert len(structural) == 1
    assert structural[0]['path'] == str(parent)
    assert structural[0]['severity'] == 'error'
    assert structural[0]['details']['exam'] == str(exam)
    assert structural[0]['details']['nested_paths'] == sorted(str(parent / str(n)) for n in children)
    assert structural[0]['details']['consolidated_duplicate_counts'] == {
        'duplicate_sop_instance': 10, 'duplicate_series_number': 5}
    assert len(structural[0]['details']['consolidated_duplicate_findings']) == 15
    assert not issues(report, 'duplicate_sop_instance')
    assert not issues(report, 'duplicate_series_number')
    assert report['counts']['dicom_files_checked'] == 22
    assert report['counts']['image_objects'] == 22
    assert all(item['exam'] == str(exam) for item in report['units'])
    assert sum(item['dicom_objects'] for item in report['series']) == 22


@pytest.mark.parametrize('own_images', [False, True])
def test_server_parent_with_unique_child_series_is_invalid(tmp_path, own_images):
    exam = tmp_path / 'Exam1'
    parent = exam / '014'
    images(parent / '1250', number=1250)
    if own_images:
        images(parent, number=14)
    report = validate_exam(exam, layout='server')
    assert len(issues(report, 'nested_series_folder')) == 1
    assert report['counts']['dicom_files_checked'] == (4 if own_images else 2)
    assert not issues(report, 'empty_acquisition')


def test_sibling_server_series_are_valid_and_year_is_not_a_series(tmp_path):
    subject = tmp_path / '2022' / '22-11-21.1_3T1'
    images(subject / '5290_11212022' / '014', number=14)
    images(subject / '5290_11212022' / '1250', number=1250)
    _, _, found = discover_units(tmp_path / '2022', layout='server')
    assert not [item for item in found if item.code == 'nested_series_folder']


@pytest.mark.parametrize('nested_name', ['1250_ADC', 'acquisitions/ADC'])
def test_flywheel_explicit_nested_acquisition_is_invalid(tmp_path, nested_name):
    parent = tmp_path / 'session' / 'acquisitions' / '014_DTI'
    images(parent / nested_name, number=1250)
    images(parent, number=14)
    report = validate_exam(tmp_path / 'session', layout='flywheel')
    structural = issues(report, 'nested_series_folder')
    assert len(structural) == 1
    assert structural[0]['path'] == str(parent)
    assert str(parent / nested_name) in structural[0]['details']['nested_paths']
    assert report['counts']['dicom_files_checked'] == 4


def test_flywheel_unlabeled_different_series_child_is_structural(tmp_path):
    parent = tmp_path / 'session' / 'acquisitions' / 'DTI'
    images(parent / 'files', number=14)
    images(parent / 'other_scan', number=1250)
    report = validate_exam(tmp_path / 'session', layout='flywheel')
    structural = issues(report, 'nested_series_folder')
    assert len(structural) == 1
    assert structural[0]['details']['nested_paths'] == [str(parent / 'other_scan')]
    assert issues(report, 'mixed_series_folder')
    assert report['counts']['dicom_files_checked'] == 4


@pytest.mark.parametrize('archived', [False, True])
def test_standalone_flywheel_payload_and_numeric_child_are_structural(tmp_path, archived):
    parent = tmp_path / '014_DTI'
    paths = images(parent, number=14)
    if archived:
        with zipfile.ZipFile(parent / 'images.dicom.zip', 'w') as archive:
            for path in paths:
                archive.writestr('storage/014/' + path.name, path.read_bytes())
                path.unlink()
    images(parent / '002', number=2)
    report = validate_exam(parent, layout='flywheel')
    structural = issues(report, 'nested_series_folder')
    assert len(structural) == 1 and structural[0]['path'] == str(parent)
    assert structural[0]['details']['nested_paths'] == [str(parent / '002')]
    assert report['counts']['dicom_files_checked'] == 4


@pytest.mark.parametrize('wrapper', ['files', 'dicom', 'image-stack', '002'])
def test_standalone_flywheel_single_series_storage_remains_valid(tmp_path, wrapper):
    parent = tmp_path / '014_DTI'
    paths = images(parent, number=14)
    (parent / wrapper).mkdir()
    for path in paths:
        shutil.copyfile(path, parent / wrapper / path.name)
    report = validate_exam(parent, layout='flywheel')
    assert not issues(report, 'nested_series_folder')
    assert report['counts']['dicom_files_checked'] == 4
    assert len(issues(report, 'duplicate_sop_instance')) == 2


def test_flywheel_session_root_payload_is_not_an_enclosing_acquisition(tmp_path):
    images(tmp_path / 'session', number=14)
    images(tmp_path / 'session' / 'acquisitions' / '002_MR', number=2)
    report = validate_exam(tmp_path / 'session', layout='flywheel')
    assert not issues(report, 'nested_series_folder')
    assert report['counts']['dicom_files_checked'] == 4


def test_acquisitions_container_with_own_payload_is_not_an_acquisition(tmp_path):
    container = tmp_path / 'session' / 'acquisitions'
    images(container, number=14)
    images(container / '002_MR', number=2)
    report = validate_exam(container, layout='flywheel')
    assert not issues(report, 'nested_series_folder')
    assert report['counts']['dicom_files_checked'] == 4


@pytest.mark.parametrize('wrapper', ['files', 'dicom', 'files/dicom', 'image-stack', '002'])
def test_flywheel_one_series_storage_directories_are_valid(tmp_path, wrapper):
    parent = tmp_path / 'session' / 'acquisitions' / '001_MR'
    images(parent / wrapper)
    (parent / 'notes.json').write_text('{}')
    report = validate_exam(tmp_path / 'session', layout='flywheel')
    assert not issues(report, 'nested_series_folder')
    assert report['counts']['dicom_files_checked'] == 2


def test_zip_member_directories_are_not_nested_acquisitions(tmp_path):
    source = images(tmp_path / 'source')
    parent = tmp_path / 'session' / 'acquisitions' / '001_MR'
    parent.mkdir(parents=True)
    with zipfile.ZipFile(parent / 'images.dicom.zip', 'w') as archive:
        for path in source:
            archive.writestr('014/1250/' + path.name, path.read_bytes())
    report = validate_exam(tmp_path / 'session', layout='flywheel')
    assert not issues(report, 'nested_series_folder')
    assert report['counts']['dicom_files_checked'] == 2


def duplicate_case(byte_identical=True, files=None):
    parent = '/session/Exam1/014'
    nested = parent + '/1250'
    external = '/session/Exam1/1250'
    structure = nested_series_finding(parent, [nested], '/session/Exam1')
    sop = finding('duplicate_sop_instance', 'review', nested, 'duplicate',
                  sop_instance_uid='1.2.3', byte_identical=byte_identical,
                  files=files or [nested + '/I0001.dcm', external + '/I0001.dcm'])
    number = finding('duplicate_series_number', 'review', '/session/Exam1', 'duplicate series',
                     series_number='1250', series_instance_uids=['1.2.4'], folders=[nested, external])
    return [structure, sop, number], {nested: 1, external: 1}


def test_saved_evidence_consolidation_retains_all_original_details_and_is_idempotent():
    findings, counts = duplicate_case()
    result = consolidate_nested_duplicates(findings, counts)
    assert len(result) == 1
    assert result[0].details['consolidated_duplicate_findings'] == [item.to_dict() for item in findings[1:]]
    assert 'consolidated_duplicate_findings' not in findings[0].details
    assert consolidate_nested_duplicates(result, counts) == result


@pytest.mark.parametrize('byte_identical', [False, None])
def test_unknown_or_different_file_hashes_keep_duplicate_diagnostics(byte_identical):
    findings, counts = duplicate_case(byte_identical=byte_identical)
    assert len(consolidate_nested_duplicates(findings, counts)) == 3


@pytest.mark.parametrize('extra', ['/session/Exam1/1250/extra.dcm', '/session/Exam1/other/I0001.dcm',
                                   '/session/Exam1/014/1250/extra.dcm'])
def test_independent_or_same_nested_folder_extra_copy_is_not_consolidated(extra):
    findings, counts = duplicate_case()
    findings[1].details['files'].append(extra)
    assert len(consolidate_nested_duplicates(findings, counts)) == 3


def test_pixel_conflict_and_other_corruption_evidence_are_never_consolidated():
    findings, counts = duplicate_case()
    conflict = finding('conflicting_sop_pixels', 'error', '/session/Exam1/014/1250', 'conflict',
                       sop_instance_uid='1.2.3')
    corruption = finding('embedded_dicom_header', 'error', '/session/Exam1/014/1250/I0001.dcm', 'corrupt')
    result = consolidate_nested_duplicates([*findings, conflict, corruption], counts)
    assert len(result) == 5
    assert conflict in result and corruption in result


def test_copies_in_two_nested_folders_without_a_valid_external_copy_remain_flagged():
    findings, counts = duplicate_case(files=['/session/Exam1/014/1250/I0001.dcm',
                                            '/session/Exam1/014/1251/I0001.dcm'])
    findings[0].details['nested_paths'].append('/session/Exam1/014/1251')
    assert len(consolidate_nested_duplicates(findings, counts)) == 3


@pytest.mark.parametrize('counts', [{}, {'/session/Exam1/014/1250': 2, '/session/Exam1/1250': 2}])
def test_unknown_or_partially_duplicate_series_retains_series_warning(counts):
    findings, _ = duplicate_case()
    result = consolidate_nested_duplicates(findings, counts)
    assert [item.code for item in result] == ['nested_series_folder', 'duplicate_series_number']


def test_distinct_series_sharing_a_number_still_requires_review():
    findings, counts = duplicate_case()
    findings[2].details['series_instance_uids'].append('1.2.5')
    result = consolidate_nested_duplicates(findings, counts)
    assert [item.code for item in result] == ['nested_series_folder', 'duplicate_series_number']


def test_disjoint_sop_sets_in_two_clean_external_folders_keep_series_warning():
    findings, counts = duplicate_case()
    nested = '/session/Exam1/014/1251'
    external = '/session/Exam1/1251'
    findings[0].details['nested_paths'].append(nested)
    extra = finding('duplicate_sop_instance', 'review', nested, 'duplicate', sop_instance_uid='1.2.6',
                    byte_identical=True, files=[nested + '/I0002.dcm', external + '/I0002.dcm'])
    findings.insert(2, extra)
    findings[-1].details['folders'].extend([nested, external])
    counts.update({nested: 1, external: 1})
    result = consolidate_nested_duplicates(findings, counts)
    assert [item.code for item in result] == ['nested_series_folder', 'duplicate_series_number']
    assert result[0].details['consolidated_duplicate_counts'] == {'duplicate_sop_instance': 2}


def test_equal_complete_copies_in_two_nested_folders_and_one_external_folder_consolidate():
    findings, counts = duplicate_case()
    nested = '/session/Exam1/014/1251'
    findings[0].details['nested_paths'].append(nested)
    findings[1].details['files'].append(nested + '/I0001.dcm')
    findings[2].details['folders'].append(nested)
    counts[nested] = 1
    result = consolidate_nested_duplicates(findings, counts)
    assert len(result) == 1
    assert result[0].details['consolidated_duplicate_counts'] == {
        'duplicate_sop_instance': 1, 'duplicate_series_number': 1}


def test_actual_pixel_conflict_in_nested_copy_remains_an_error(tmp_path):
    exam = tmp_path / 'Exam1'
    paths = images(exam / '1250', number=1250)
    shutil.copytree(exam / '1250', exam / '014' / '1250')
    ds = pydicom.dcmread(paths[0])
    ds.PixelData = b'\xff\0' * 16
    ds.save_as(exam / '014' / '1250' / paths[0].name, enforce_file_format=True)
    report = validate_exam(exam, layout='server')
    assert issues(report, 'nested_series_folder')
    assert issues(report, 'conflicting_sop_pixels')
    assert issues(report, 'duplicate_series_number')
    assert report['counts']['dicom_files_checked'] == 4


def test_same_sop_with_changed_header_is_not_an_identical_nested_copy(tmp_path):
    exam = tmp_path / 'Exam1'
    paths = images(exam / '1250', number=1250)
    shutil.copytree(exam / '1250', exam / '014' / '1250')
    ds = pydicom.dcmread(paths[0])
    ds.SeriesDescription = 'Different header with the same SOP identity'
    ds.save_as(exam / '014' / '1250' / paths[0].name, enforce_file_format=True)
    report = validate_exam(exam, layout='server')
    retained = issues(report, 'duplicate_sop_instance')
    assert len(retained) == 1 and retained[0]['details']['byte_identical'] is False
    assert issues(report, 'duplicate_series_number')
    assert not issues(report, 'conflicting_sop_pixels')
