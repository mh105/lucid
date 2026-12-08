"""Missing or unrecognized source PET tracer metadata are exam-level errors."""
from pathlib import Path

import pytest

from test_manual_pet import add_series, assess, codes, session


@pytest.mark.parametrize('tracer', [None, '', '  ', 'Other', 'UNKNOWN', '18Fluorine'])
def test_unresolved_source_tracer_is_one_exam_error(tmp_path, tracer):
    state = session(tmp_path)
    for number, description in ((401, 'i3_dynamic'), (402, 'SCAN_dynamic')):
        add_series(state, number, description, tracer=tracer)

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_tracer_unavailable'}
    assert len(findings) == 1 and findings[0].severity == 'error'
    exam = assessment['exams'][0]
    assert findings[0].path == exam['exam']
    assert assessment['status'] == exam['status'] == 'failed'
    assert {family['status'] for family in exam['families']} == {'passed'}
    assert assessment['valid_manual_exams'] == []


def test_unresolved_tracer_remains_visible_when_manual_family_is_missing(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic', tracer='Other')

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_reconstruction_missing', 'manual_pet_tracer_unavailable'}
    assert sum(issue.code == 'manual_pet_tracer_unavailable' for issue in findings) == 1
    assert all(issue.severity == 'error' for issue in findings)
    assert assessment['status'] == 'failed'


def test_automatic_pet_still_requires_recognized_tracer(tmp_path):
    state = session(tmp_path)
    for number, description in ((5, 'i3_dynamic'), (6, 'SCAN_dynamic')):
        add_series(state, number, description, tracer=None,
                   recon_protocol='Automatic', protocol_status='not_applicable')

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_reconstruction_missing', 'manual_pet_tracer_unavailable'}
    assert all(issue.severity == 'error' for issue in findings)
    assert assessment['manual_exams'] == []


def test_mr_only_exam_does_not_claim_missing_pet_tracer_metadata(tmp_path):
    state = session(tmp_path)
    summary = add_series(state, 13, 'QSM-rhrcctrl29', tracer=None)
    summary['pet_protocol'] = {'status': 'not_applicable'}
    for record in state.units[0][1]:
        record['Modality'] = 'MR'

    findings, assessment = assess(state)

    assert findings == []
    assert assessment['status'] == 'not_applicable' and assessment['reason'] == 'mr_only'


@pytest.mark.parametrize('tracer', [None, 'Other'])
def test_early_automatic_exam_requires_tracer_without_manual_reconstruction_requirements(tmp_path, tracer):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic')
    add_series(state, 402, 'SCAN_dynamic')
    early = add_series(state, 5, 'Static Brain 3D MAC', tracer=tracer, exam='8206_10292026',
                       recon_protocol='Automatic', protocol_status='not_applicable')

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_tracer_unavailable'}
    assert len(findings) == 1 and findings[0].severity == 'error'
    assert findings[0].path == early['exam']
    assert assessment['status'] == 'failed'
    assert len(assessment['exams']) == len(assessment['valid_manual_exams']) == 1
    assert assessment['exams'][0]['exam'].endswith('8207_10292026')
    assert assessment['exams'][0]['status'] == 'passed'


@pytest.mark.parametrize('tracer', [None, 'Other', 'PI2620'])
def test_automatic_only_exam_checks_tracer_before_returning_without_manual_requirements(tmp_path, tracer):
    state = session(tmp_path, dated=False)
    add_series(state, 5, 'Static Brain 3D MAC', tracer=tracer,
               recon_protocol='Automatic', protocol_status='not_applicable')

    findings, assessment = assess(state)

    assert assessment['exams'] == [] and assessment['manual_exams'] == []
    if tracer == 'PI2620':
        assert findings == [] and assessment['status'] == 'not_applicable'
    else:
        assert codes(findings) == {'manual_pet_tracer_unavailable'}
        assert findings[0].path == str(state.root)
        assert assessment['status'] == 'failed'


def test_isolated_manual_output_keeps_session_limitation_and_tracer_error(tmp_path):
    state = session(tmp_path, dated=False)
    summary = add_series(state, 401, 'i3_dynamic', tracer=None, standalone=True)
    state.root = Path(summary['path'])

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_tracer_unavailable', 'manual_pet_session_unavailable'}
    assert next(f for f in findings if f.code == 'manual_pet_tracer_unavailable').severity == 'error'
    assert next(f for f in findings if f.code == 'manual_pet_session_unavailable').severity == 'not_assessed'
    assert assessment['scope'] == 'acquisition' and assessment['status'] == 'failed'
