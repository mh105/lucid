"""The manual static output is required by tracer, not by a copied series label."""
from pathlib import Path

import pytest

from test_manual_pet import add_series, assess, codes, session


def dynamic_pair(state, tracer='Florbetaben', exam='8207_10292026'):
    add_series(state, 401, 'i3_dynamic', tracer=tracer, exam=exam)
    add_series(state, 402, 'SCAN_dynamic', tracer=tracer, exam=exam)


@pytest.mark.parametrize('tracer', ['Florbetaben', '[18F]Florbetaben', 'FBB'])
def test_fbb_pair_requires_the_static_family(tmp_path, tracer):
    state = session(tmp_path)
    dynamic_pair(state, tracer)
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert findings[0].details['missing_families'] == ['static']
    assert assessment['exams'][0]['tracer'] == 'fbb'
    assert assessment['valid_manual_exams'] == []


@pytest.mark.parametrize('description', ['STATIC 90-110 MIN', 'STATIC 90-110', 'e+1 STATIC 90-110 MIN'])
def test_three_complete_compliant_fbb_families_pass(tmp_path, description):
    state = session(tmp_path)
    dynamic_pair(state)
    add_series(state, 403, description, tracer='Florbetaben')
    findings, assessment = assess(state)
    assert findings == []
    assert assessment['status'] == 'passed'
    assert assessment['required_profiles'] == ['i3_dynamic', 'scan_dynamic', 'static']
    assert len(assessment['valid_manual_exams']) == 1


def test_populated_protocol_static_is_not_a_manual_substitute(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state)
    add_series(state, 403, 'STATIC 90-110 MIN', tracer='Florbetaben',
               recon_protocol='Automatic FBB', protocol_status='not_applicable')
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert findings[0].details['missing_families'] == ['static']
    assert assessment['candidates'][-1]['classification'] == 'automatic'


def test_present_wrong_static_protocol_is_not_reported_as_absent(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state)
    add_series(state, 403, 'STATIC 90-110 MIN', tracer='Florbetaben', protocol_status='failed')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_reconstruction_protocol_mismatch'}
    assert findings[0].details['manual_pet_requirement']['unmet_families'] == ['static']
    assert assessment['exams'][0]['missing_families'] == []
    assert assessment['candidates'][-1]['complete'] and not assessment['candidates'][-1]['valid']


def test_pi2620_does_not_require_static_even_with_a_copied_late_description(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state, 'PI2620')
    add_series(state, 2, 'STATIC 90-110 MIN', tracer='PI2620',
               recon_protocol='PI2620 automatic', protocol_status='not_applicable')
    findings, assessment = assess(state)
    assert findings == []
    assert assessment['required_profiles'] == ['i3_dynamic', 'scan_dynamic']
    assert assessment['exams'][0]['tracer'] == 'pi2620'


@pytest.mark.parametrize('dated', [True, False])
def test_pi2620_manual_static_is_prohibited_even_when_complete_and_compliant(tmp_path, dated):
    state = session(tmp_path, dated=dated)
    dynamic_pair(state, 'PI2620')
    summary = add_series(state, 403, 'STATIC 90-110 MIN', tracer='PI2620')

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_static_prohibited'}
    issue = findings[0]
    assert issue.severity == 'error' and issue.path == summary['path']
    assert issue.details['exam'] == summary['exam']
    assert issue.details['tracer'] == 'pi2620'
    assert issue.details['tracer_basis'] == 'radiopharmaceutical_metadata'
    assert assessment['status'] == assessment['exams'][0]['status'] == 'failed'
    assert assessment['valid_manual_exams'] == []
    assert len(assessment['manual_exams']) == len(assessment['complete_manual_exams']) == 1
    candidate = assessment['candidates'][-1]
    assert candidate['complete'] and candidate['compliant']
    assert candidate['protocol_status'] == 'passed'
    assert candidate['prohibited'] and candidate['status'] == 'failed' and not candidate['valid']


def test_pi2620_prohibition_accepts_explicit_coded_tracer_evidence(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state, None)
    add_series(state, 403, 'STATIC 90-110 MIN', tracer=None)
    for _, records, _ in state.units:
        for record in records:
            record['RadiopharmaceuticalInformationSequence'] = [{
                'RadiopharmaceuticalCodeSequence': [{'CodeMeaning': '[18F]PI-2620'}]}]

    findings, _ = assess(state)

    assert codes(findings) == {'manual_pet_static_prohibited'}
    assert findings[0].details['tracer_names'] == ['[18F]PI-2620']


@pytest.mark.parametrize('protocol_status,existing_code', [
    ('failed', 'pet_reconstruction_protocol_mismatch'),
    ('not_assessed', 'pet_reconstruction_protocol_unavailable'),
])
def test_pi_prohibition_does_not_hide_static_parameter_findings(tmp_path, protocol_status, existing_code):
    state = session(tmp_path)
    dynamic_pair(state, 'PI2620')
    add_series(state, 403, 'STATIC 90-110 MIN', tracer='PI2620', protocol_status=protocol_status)

    findings, assessment = assess(state)

    assert codes(findings) == {existing_code, 'manual_pet_static_prohibited'}
    assert assessment['candidates'][-1]['protocol_status'] == protocol_status
    assert assessment['status'] == 'failed' and assessment['valid_manual_exams'] == []


@pytest.mark.parametrize('creator', [None, 'WRONG_CREATOR'])
def test_unverified_static_classification_cannot_establish_pi_prohibition(tmp_path, creator):
    state = session(tmp_path)
    dynamic_pair(state, 'PI2620')
    add_series(state, 403, 'STATIC 90-110 MIN', tracer='PI2620',
               creator=creator, protocol_status='not_assessed')

    findings, assessment = assess(state)

    assert codes(findings) == {'pet_reconstruction_protocol_unavailable'}
    assert assessment['candidates'][-1]['classification'] == 'unverified'


@pytest.mark.parametrize('tracer', [None, '18Fluorine'])
def test_static_label_does_not_establish_tracer_or_allow_unknown_tracer_to_pass(tmp_path, tracer):
    state = session(tmp_path)
    dynamic_pair(state, tracer)
    add_series(state, 403, 'STATIC 90-110 MIN', tracer=tracer)

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_tracer_unavailable'}
    assert findings[0].severity == 'error'
    assert assessment['status'] == assessment['exams'][0]['status'] == 'failed'
    assert assessment['exams'][0]['tracer_basis'] == 'late_interval_description'
    assert assessment['valid_manual_exams'] == []


def test_conflicting_exam_tracers_cannot_establish_pi_static_prohibition(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state, 'Florbetaben')
    add_series(state, 403, 'STATIC 90-110 MIN', tracer='PI2620')

    findings, assessment = assess(state)

    assert codes(findings) == {'pet_tracer_conflict'}
    assert assessment['exams'][0]['tracer'] == 'conflicting'


def test_isolated_pi_manual_static_is_prohibited_despite_unavailable_session_scope(tmp_path):
    state = session(tmp_path, dated=False)
    summary = add_series(state, 403, 'STATIC 90-110 MIN', tracer='PI2620', standalone=True)
    state.root = Path(summary['path'])

    findings, assessment = assess(state)

    assert codes(findings) == {'manual_pet_static_prohibited', 'manual_pet_session_unavailable'}
    assert assessment['scope'] == 'acquisition' and assessment['status'] == 'failed'
    assert assessment['valid_manual_exams'] == []


def test_each_prohibited_pi_static_series_is_reported_without_changing_physical_counts(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state, 'PI2620')
    for number in (403, 404):
        add_series(state, number, 'STATIC 90-110 MIN', tracer='PI2620')

    findings, assessment = assess(state)

    assert len(findings) == 2 and codes(findings) == {'manual_pet_static_prohibited'}
    assert {Path(issue.path).name for issue in findings} == {'403', '404'}
    assert len(assessment['complete_manual_exams']) == 1
    assert assessment['valid_manual_exams'] == []


def test_coded_radiopharmaceutical_identifies_fbb(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state, None)
    for _, records, _ in state.units:
        for record in records:
            record['RadiopharmaceuticalInformationSequence'] = [{
                'RadiopharmaceuticalCodeSequence': [{'CodeMeaning': 'Florbetaben', 'CodeValue': 'UNKNOWN'}]}]
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert findings[0].details['missing_families'] == ['static']


def test_radionuclide_alone_cannot_identify_a_tracer(tmp_path):
    state = session(tmp_path)
    dynamic_pair(state, '18Fluorine')
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_tracer_unavailable'}
    assert findings[0].severity == 'error'
    assert assessment['status'] == 'failed'
    assert assessment['valid_manual_exams'] == []


def test_conflicting_tracer_names_remain_visible(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic', tracer='Florbetaben')
    add_series(state, 402, 'SCAN_dynamic', tracer='PI2620')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_tracer_conflict'}
    assert assessment['status'] == 'failed'


def test_early_fbb_exam_is_not_required_to_have_manual_reconstructions(tmp_path):
    state = session(tmp_path)
    add_series(state, 2, 'Early STATIC_MIN', tracer='Florbetaben', exam='8206_10292026')
    dynamic_pair(state, exam='8207_10292026')
    add_series(state, 403, 'STATIC 90-110 MIN', tracer='Florbetaben')
    findings, assessment = assess(state)
    assert findings == []
    assert len(assessment['exams']) == 1
    assert assessment['exams'][0]['exam'].endswith('8207_10292026')
