"""Missing manual outputs belong to an exam only when that exam is identifiable."""
from pathlib import Path

import pytest

from lucid.inputs import Unit, discover_units
from test_manual_pet import add_series, assess, pair, session


EARLY = '8206_10292026'
LATE = '8207_10292026'


def add_exam_series(state, number, description, *, exam, modality='PT', **kwargs):
    summary = add_series(state, number, description, exam=exam, **kwargs)
    Path(summary['path']).mkdir(parents=True)
    for record in state.units[-1][1]:
        record['Modality'] = modality
    return summary


def add_empty_exam(state, name):
    path = state.root / name
    path.mkdir(parents=True)
    state.units.append((Unit(path, str(path), path.name), [], None))
    return str(path)


def missing_outputs(findings):
    return [item for item in findings if item.code == 'manual_pet_reconstruction_missing']


def test_discovery_preserves_a_wholly_empty_exam_as_the_exam(tmp_path):
    state = session(tmp_path)
    exam = state.root / LATE
    exam.mkdir(parents=True)
    _, units, findings = discover_units(state.root, layout='server')
    assert findings == []
    assert len(units) == 1 and units[0].exam == str(exam)
    state.units = [(units[0], [], None)]
    findings, _ = assess(state)
    assert [(issue.code, issue.path) for issue in findings] == [('pet_exam_type_unavailable', str(exam))]


@pytest.mark.parametrize('empty', [False, True])
def test_single_actual_exam_without_markers_gets_missing_output_finding(tmp_path, empty):
    state = session(tmp_path)
    if empty:
        exam = add_empty_exam(state, LATE)
    else:
        summary = add_exam_series(state, 2, 'STATIC', exam=LATE)
        exam = summary['exam']

    findings, assessment = assess(state)
    missing = missing_outputs(findings)

    if empty:
        assert not missing
        assert [(issue.code, issue.path) for issue in findings] == [('pet_exam_type_unavailable', exam)]
        assert assessment['status'] == 'not_assessed'
        return
    assert len(missing) == 1
    assert missing[0].path == missing[0].details['exam'] == exam
    assert assessment['exams'][0]['exam'] == exam
    assert assessment['candidates'] == []


@pytest.mark.parametrize('description,modality', [
    ('Static Emission 70-110_MIN', 'PT'),
    ('Static Emission 90-110_MIN', 'PT'),
])
def test_unique_late_window_in_pet_exam_attributes_to_late_exam(tmp_path, description, modality):
    state = session(tmp_path)
    add_exam_series(state, 5, 'i3_dynamic', exam=EARLY,
                    recon_protocol='Automatic', protocol_status='not_applicable')
    late = add_exam_series(state, 8, description, exam=LATE, modality=modality)['exam']

    findings, assessment = assess(state)
    missing = missing_outputs(findings)

    assert len(missing) == 1
    assert missing[0].path == missing[0].details['exam'] == late
    assert {item['exam'] for item in assessment['exams']} == {late}
    assert assessment['candidates'][0]['classification'] == 'automatic'


@pytest.mark.parametrize('description', ['Localizer', 'ZTE-MRAC 90-110_MIN'])
def test_multiple_mr_only_exams_do_not_require_pet_outputs(tmp_path, description):
    state = session(tmp_path)
    for number, exam in [(1, EARLY), (2, LATE)]:
        add_exam_series(state, number, description, exam=exam, modality='MR')

    findings, assessment = assess(state)
    missing = missing_outputs(findings)

    assert not missing and findings == []
    assert assessment['status'] == 'not_applicable' and assessment['reason'] == 'mr_only'
    assert set(assessment['mr_only_exams']) == {str(state.root / EARLY), str(state.root / LATE)}


def test_wholly_empty_extra_exam_prevents_single_exam_fallback(tmp_path):
    state = session(tmp_path)
    populated = add_exam_series(state, 2, 'STATIC', exam=LATE)['exam']
    empty = add_empty_exam(state, EARLY)

    findings, _ = assess(state)
    missing = missing_outputs(findings)

    assert len(missing) == 1
    assert missing[0].path == populated
    assert set(missing[0].details['candidate_exams']) == {populated}
    assert any(issue.code == 'pet_exam_type_unavailable' and issue.path == empty for issue in findings)


@pytest.mark.parametrize('description', ['ZTE-MRAC 170-110_MIN', 'ZTE-MRAC 90-1100_MIN'])
def test_late_window_matching_rejects_embedded_longer_numbers(tmp_path, description):
    state = session(tmp_path)
    add_exam_series(state, 1, 'Localizer', exam=EARLY, modality='MR')
    add_exam_series(state, 8, description, exam=LATE, modality='MR')

    findings, _ = assess(state)
    missing = missing_outputs(findings)

    assert not missing and findings == []


def test_isolated_acquisition_keeps_session_requirement_unassessed(tmp_path):
    state = session(tmp_path, dated=False)
    summary = add_series(state, 401, 'i3_dynamic', standalone=True)
    state.root = Path(summary['path'])

    findings, assessment = assess(state)

    assert {item.code for item in findings} == {'manual_pet_session_unavailable'}
    assert findings[0].severity == 'not_assessed'
    assert findings[0].path == str(state.root)
    assert assessment['scope'] == 'acquisition'
    assert assessment['status'] == 'not_assessed'


def test_valid_manual_pair_does_not_require_another_pair_in_early_fbb_exam(tmp_path):
    state = session(tmp_path)
    pair(state, exam=LATE)
    add_exam_series(state, 5, 'i3_dynamic', exam=EARLY,
                    recon_protocol='Early FBB', protocol_status='not_applicable')

    findings, assessment = assess(state)

    assert findings == []
    assert assessment['status'] == 'passed'
    assert assessment['valid_manual_exams'] == [str(state.root / LATE)]
    assert {item['exam'] for item in assessment['exams']} == {str(state.root / LATE)}
