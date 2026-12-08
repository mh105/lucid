from lucid import validate_exam
from test_validator import series


CODE = 'duplicate_exam_folder_across_subjects'


def test_python_validation_checks_all_dated_subjects_within_input(tmp_path):
    owners = [tmp_path / '2019' / '19-11-06.1_3T1',
              tmp_path / '2023' / '19-11-06.1_3T1',
              tmp_path / '2023' / '19-11-06.2_3T1']
    for owner in owners:
        series(owner / '3951_11062019' / '007', study_uid='1.2.3.3951')

    report = validate_exam(tmp_path, layout='server')

    assert report['cohort_assessment']['unique_group_count'] == 1
    assert report['cohort_assessment']['affected_subject_count'] == 3
    assert len([f for f in report['findings'] if f['code'] == CODE]) == 3
    assert report['status'] == 'failed'
    assert report['counts']['dicom_files_checked'] == 6
    assert report['counts']['findings'] == len(report['findings'])


def test_single_subject_validation_does_not_search_siblings(tmp_path):
    first = tmp_path / '2019' / '19-11-06.1_3T1'
    second = tmp_path / '2023' / '19-11-06.1_3T1'
    for owner in (first, second):
        series(owner / '3951_11062019' / '007')

    report = validate_exam(first, layout='server')

    assert report['cohort_assessment']['unique_group_count'] == 0
    assert not any(f['code'] == CODE for f in report['findings'])
    assert report['counts']['dicom_files_checked'] == 2


def test_empty_exam_folders_still_establish_name_collision(tmp_path):
    for date in ('19-11-06.1_3T1', '19-11-06.2_3T1'):
        (tmp_path / date / '3951_11062019').mkdir(parents=True)

    report = validate_exam(tmp_path, layout='server')

    assert report['cohort_assessment']['unique_group_count'] == 1
    assert len([f for f in report['findings'] if f['code'] == CODE]) == 2
    assert report['counts'].get('dicom_files_checked', 0) == 0
