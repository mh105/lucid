import shutil

import pytest

from lucid.validator import validate_exam
from test_validator import codes, series


@pytest.mark.parametrize('instances,expected', [((1, 2), 2), ((1, 3), 3)])
def test_subject_old_copy_does_not_change_active_validation(tmp_path, instances, expected):
    subject = tmp_path / '23-11-03.1_3T1'
    active = subject / '5926_11032023' / '007'
    series(active, instances=instances, expected=expected)
    before = validate_exam(subject, layout='server')
    shutil.copytree(active, subject / 'old' / '007')
    (subject / 'old' / 'unknown.data').write_bytes(b'archived processing data')

    after = validate_exam(subject, layout='server')

    for key in ('counts', 'status', 'findings', 'units', 'series',
                'manual_pet_assessment', 'exam_count_assessment', 'cohort_assessment'):
        assert after[key] == before[key]
    assert after['counts']['dicom_files_checked'] == len(instances)
    assert 'duplicate_sop_instance' not in codes(after)
    assert 'unsupported_file' not in codes(after)
    if instances == (1, 3):
        assert 'image_number_gaps' in codes(after)
        assert after['status'] == 'failed'
        assert after['series'][0]['numbering']['missing_intervals'] == [[2, 2]]
