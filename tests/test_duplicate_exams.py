"""An exam basename repeated across dated owners is one cohort naming case."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from lucid.cli import main, render_text
from lucid.cohort import CODE, apply_duplicate_exam_assessment, assess_duplicate_exams


def report(owner='/raw/2019/19-11-06.1_3T1', exam='3951_11062019', uid='1.2.3951', layout='server'):
    path = owner+'/'+exam+'/012'
    return {'input': owner, 'layout': layout, 'status': 'passed', 'elapsed_seconds': 0,
            'counts': {'dicom_files_checked': 5445, 'image_objects': 5445, 'findings': 0},
            'finding_counts': {}, 'findings': [], 'scope': {'limitation': 'Provided inputs only.'},
            'units': [{'path': path, 'exam': owner+'/'+exam, 'dicom_objects': 5445}],
            'series': [{'path': path, 'exam': owner+'/'+exam, 'study_instance_uid': uid,
                        'series_instance_uid': '1.2.3951.12', 'image_objects': 5445,
                        'modality': ['MR'], 'numbering': {'status': 'needs_review', 'expected_count': 9000}}],
            'manual_pet_assessment': {'status': 'failed', 'candidates': []}}


def three_copies():
    return [report(), report('/raw/2023/19-11-06.1_3T1'), report('/raw/2023/19-11-06.2_3T1')]


def combined(reports, root='/raw'):
    result = report(root)
    result['units'] = [u for r in reports for u in r['units']]
    result['series'] = [s for r in reports for s in r['series']]
    return result


def test_three_copies_across_years_are_one_group_with_three_linked_local_errors():
    originals = three_copies(); before = deepcopy(originals)
    assessment = assess_duplicate_exams(iter(originals))
    assert assessment['status'] == 'failed' and assessment['unique_group_count'] == 1
    assert assessment['affected_subject_count'] == 3
    group = assessment['groups'][0]
    assert len(group['exam_paths']) == len(group['owner_paths']) == len(group['copies']) == 3
    assert group['study_uid_evidence'] == 'consistent' and group['study_instance_uids'] == ['1.2.3951']
    assert group['byte_identity_assessed'] is False
    for original in originals:
        updated = apply_duplicate_exam_assessment(original, assessment)
        assert updated['status'] == 'failed' and updated['counts']['findings'] == 1
        assert updated['finding_counts'] == {'error': 1}
        finding = updated['findings'][0]
        assert finding['code'] == CODE and finding['path'] == original['units'][0]['exam']
        assert finding['details']['group_id'] == group['group_id']
        assert finding['details']['exam_paths'] == group['exam_paths']
        assert 'folders' not in finding['details'] and 'files' not in finding['details']
        assert finding['details']['byte_identity_assessed'] is False
    assert originals == before
    assert assess_duplicate_exams(reversed(originals)) == assessment


@pytest.mark.parametrize('uids,evidence', [
    ([None, None], 'unavailable'), (['1.2.3', None], 'incomplete'),
    (['1.2.3', '1.2.4'], 'conflicting'), (['1.2.3', '1.2.3'], 'consistent'),
])
def test_study_uids_corroborate_but_do_not_gate_naming_errors(uids, evidence):
    reports = [report('/raw/2023/23-01-01.1_3T1', uid=uids[0]),
               report('/raw/2023/23-01-02.1_3T1', uid=uids[1])]
    assessment = assess_duplicate_exams(reports)
    assert assessment['unique_group_count'] == 1
    assert assessment['groups'][0]['study_uid_evidence'] == evidence
    assert all(apply_duplicate_exam_assessment(r, assessment)['status'] == 'failed' for r in reports)


def test_multiple_recorded_study_uids_inside_one_copy_are_not_claimed_identical():
    reports = three_copies()
    extra = deepcopy(reports[0]['series'][0]); extra['study_instance_uid'] = '1.2.999'
    reports[0]['series'].append(extra)
    group = assess_duplicate_exams(reports)['groups'][0]
    assert group['study_uid_evidence'] == 'conflicting'
    assert group['study_instance_uids'] == ['1.2.3951', '1.2.999']


def test_overlapping_reports_of_one_physical_exam_do_not_create_a_group():
    subject = report()
    year = combined([subject], '/raw/2019')
    duplicate = deepcopy(subject)
    duplicate['units'][0]['path'] = duplicate['units'][0]['path'].replace('/012', '/other/../012')
    duplicate['series'][0]['path'] = duplicate['units'][0]['path']
    assert assess_duplicate_exams([subject, year, duplicate])['groups'] == []


def test_overlap_deduplicates_group_paths_without_hiding_another_owner():
    subjects = three_copies()
    assessment = assess_duplicate_exams([combined(subjects), *subjects, deepcopy(subjects[0])])
    assert assessment == assess_duplicate_exams(subjects)


def test_two_exam_copies_under_only_one_owner_are_outside_this_rule():
    subject = report()
    copy = deepcopy(subject)
    for field in ('units', 'series'):
        copy[field][0]['path'] = copy[field][0]['path'].replace('/3951_', '/backup/3951_')
    assert assess_duplicate_exams([subject, copy])['groups'] == []


@pytest.mark.parametrize('other_name', ['3951_11072019', '03951_11062019', 'Exam3951',
                                      '3951_11062019_old', '3951_11062019_extra'])
def test_numeric_prefix_or_noncanonical_suffix_alone_is_not_a_duplicate(other_name):
    assert assess_duplicate_exams([report(), report('/raw/2023/19-11-06.1_3T1', exam=other_name)])['groups'] == []


def test_case_insensitive_exam_basename_keeps_stable_group_id_as_members_expand():
    a, b = report(exam='Exam3951'), report('/raw/2023/19-11-06.1_3T1', exam='exam3951')
    first = assess_duplicate_exams([a, b])
    third = report('/raw/2023/19-11-06.2_3T1', exam='Exam3951')
    assert first['groups'][0]['group_id'] == assess_duplicate_exams([third, b, a])['groups'][0]['group_id']


@pytest.mark.parametrize('owner', ['/raw/2023/19-11-06.1_3T1_old', '/raw/2023/random',
                                    '/raw/2023/19-11-06.1_3T1.2'])
def test_only_exact_dated_subject_owners_are_eligible(owner):
    assert assess_duplicate_exams([report(), report(owner)])['groups'] == []


def test_flywheel_sessions_and_repeated_petmr_labels_are_not_server_exam_duplicates():
    reports = [report(layout='flywheel'), report('/raw/2023/19-11-06.1_3T1', layout='flywheel')]
    assert assess_duplicate_exams(reports)['groups'] == []
    assert assess_duplicate_exams([report(), reports[1]])['groups'] == []


@pytest.mark.parametrize('field', ['units', 'series'])
def test_either_saved_path_inventory_can_identify_an_exam(field):
    reports = three_copies()
    for item in reports:
        item[field] = []
    assessment = assess_duplicate_exams(reports)
    assert assessment['unique_group_count'] == 1
    if field == 'series': assert assessment['groups'][0]['study_uid_evidence'] == 'unavailable'


def test_path_inventory_controls_scope_and_does_not_trust_an_unrelated_exam_field():
    original = report()
    foreign = report('/raw/2023/19-11-06.1_3T1')
    original['units'].extend(foreign['units']); original['series'].extend(foreign['series'])
    for item in original['units'] + original['series']: item['exam'] = '/unrelated/Exam99'
    assert assess_duplicate_exams([original])['groups'] == []


def test_helpers_are_pure_and_do_not_resolve_or_read_source_paths(monkeypatch):
    reports = three_copies()
    def forbidden(*args, **kwargs): raise AssertionError('Filesystem access is outside this saved-report check.')
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'resolve', forbidden)
        patch.setattr(Path, 'stat', forbidden)
        patch.setattr('os.scandir', forbidden)
        assessment = assess_duplicate_exams(reports)
        updated = apply_duplicate_exam_assessment(reports[0], assessment)
    assert updated['status'] == 'failed'


def test_reapplying_replaces_only_own_findings_and_preserves_all_data_assessments():
    reports = three_copies(); item = reports[0]
    original_finding = {'code': 'temporal_coverage_incomplete', 'severity': 'review',
                        'path': item['series'][0]['path'], 'message': 'Existing finding.', 'details': {'expected': 200, 'observed': 121}}
    item['findings'] = [deepcopy(original_finding)]; item['finding_counts'] = {'review': 1}
    item['counts']['findings'] = 1; item['status'] = 'needs_review'
    assessment = assess_duplicate_exams(reports)
    once = apply_duplicate_exam_assessment(item, assessment)
    assert apply_duplicate_exam_assessment(once, assessment) == once
    assert once['findings'][0] == original_finding
    for key in ('units', 'series', 'manual_pet_assessment', 'scope'): assert once[key] == item[key]
    assert {k:v for k,v in once['counts'].items() if k != 'findings'} == {
        k:v for k,v in item['counts'].items() if k != 'findings'}
    fresh = apply_duplicate_exam_assessment(once, assess_duplicate_exams([item]))
    assert fresh['findings'] == [original_finding] and fresh['status'] == 'needs_review'


def test_unaffected_legacy_reports_remain_structurally_identical():
    original = report()
    assert apply_duplicate_exam_assessment(original, assess_duplicate_exams([original])) == original


def test_one_local_reference_per_owner_when_a_report_contains_multiple_owners_or_copies():
    subjects = three_copies()
    extra = deepcopy(subjects[0])
    for field in ('units', 'series'):
        extra[field][0]['path'] = extra[field][0]['path'].replace('/3951_', '/backup/3951_')
    whole = combined([*subjects, extra])
    assessment = assess_duplicate_exams([whole])
    updated = apply_duplicate_exam_assessment(whole, assessment)
    assert len(updated['findings']) == 3 and updated['cohort_assessment']['unique_group_count'] == 1
    assert len(updated['findings'][0]['details']['local_exam_paths']) == 2


def test_cli_batch_adds_linked_errors_and_updates_exit_status(tmp_path, monkeypatch, capsys):
    reports = [report(str(tmp_path/'2019/19-11-06.1_3T1')),
               report(str(tmp_path/'2023/19-11-06.1_3T1'))]
    by_input = {r['input']:r for r in reports}
    monkeypatch.setattr('lucid.cli.validate_exam', lambda path, **kwargs: deepcopy(by_input[str(path)]))
    assert main(['validate', *(r['input'] for r in reports), '--layout', 'server']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'failed' and result['cohort_assessment']['unique_group_count'] == 1
    assert all(r['finding_counts'] == {'error': 1} for r in result['reports'])
    assert 'Duplicate exam-folder groups: 1' in render_text(result)


def test_cli_single_year_root_has_full_cohort_assessment(tmp_path, monkeypatch, capsys):
    whole = combined(three_copies(), str(tmp_path))
    for field in ('units', 'series'):
        for item in whole[field]: item['path'] = str(tmp_path)+item['path']
    monkeypatch.setattr('lucid.cli.validate_exam', lambda *args, **kwargs: deepcopy(whole))
    assert main(['validate', str(tmp_path), '--layout', 'server']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['cohort_assessment']['unique_group_count'] == 1 and len(result['findings']) == 3
    assert len(result['cohort_assessment']['groups'][0]['exam_paths']) == 3


def test_cli_overlap_alone_does_not_turn_passed_reports_into_duplicate_exams(tmp_path, monkeypatch, capsys):
    subject = report(str(tmp_path/'2019/19-11-06.1_3T1'))
    year = combined([subject], str(tmp_path/'2019'))
    by_input = {r['input']:r for r in (subject, year)}
    monkeypatch.setattr('lucid.cli.validate_exam', lambda path, **kwargs: deepcopy(by_input[str(path)]))
    assert main(['validate', *by_input, '--layout', 'server']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['cohort_assessment']['unique_group_count'] == 0
