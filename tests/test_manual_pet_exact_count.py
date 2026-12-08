"""Verified replacements leave one active manual output; duplicates still fail."""
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from lucid.manual_pet import assess_required_manual_families
from test_manual_pet import add_series, assess, codes, session


def output(number, *, family='i3_dynamic', valid=True, classification='manual', active=True):
    return {'path': f'/exam/{number}', 'families': [family], 'classification': classification,
            'active': active, 'valid': valid, 'status': 'passed' if valid else 'failed'}


@pytest.mark.parametrize('extra_valid', [False, True])
def test_extra_active_manual_output_fails_even_when_one_is_valid(extra_valid):
    candidates = [output(401), output(404, valid=extra_valid)]
    before = deepcopy(candidates)
    families, findings = assess_required_manual_families(candidates, ['i3_dynamic'], '/exam')
    assert families[0]['status'] == 'failed' and families[0]['active_manual_count'] == 2
    assert len(findings) == 1 and findings[0].code == 'manual_pet_reconstruction_multiple'
    assert findings[0].severity == 'error' and findings[0].details['observed_count'] == 2
    assert candidates == before


def test_superseded_attempt_does_not_count_but_its_path_is_retained():
    families, findings = assess_required_manual_families(
        [output(401, valid=False, active=False), output(404)], ['i3_dynamic'], '/exam')
    assert not findings and families[0]['status'] == 'passed'
    assert families[0]['active_candidate_paths'] == ['/exam/404']
    assert families[0]['superseded_candidate_paths'] == ['/exam/401']


def test_automatic_extra_does_not_count_as_a_manual_duplicate():
    families, findings = assess_required_manual_families(
        [output(401, classification='automatic'), output(404)], ['i3_dynamic'], '/exam')
    assert not findings and families[0]['status'] == 'passed'
    assert families[0]['active_manual_count'] == 1


def test_unverified_extra_prevents_confirming_an_exact_manual_count():
    families, findings = assess_required_manual_families(
        [output(401, classification='unverified'), output(404)], ['i3_dynamic'], '/exam')
    assert not findings and families[0]['status'] == 'not_assessed'
    assert families[0]['unverified_candidate_paths'] == ['/exam/401']


@pytest.mark.parametrize('required', [('i3_dynamic', 'scan_dynamic'), ('i3_dynamic', 'scan_dynamic', 'static')])
def test_each_tracer_profile_needs_its_own_single_output(required):
    candidates = [output(401 + index, family=family) for index, family in enumerate(required)]
    families, findings = assess_required_manual_families(candidates, required, '/exam')
    assert not findings and all(item['status'] == 'passed' for item in families)
    families, findings = assess_required_manual_families(candidates[:-1], required, '/exam')
    assert families[-1]['status'] == 'failed' and families[-1]['reason'] == 'manual_output_missing'
    assert not findings  # The caller owns the existing missing-profile finding.


def with_reconstruction_evidence(state):
    for unit, records, _ in state.units:
        creation = datetime(2026, 10, 29, 14) + timedelta(minutes=int(unit.label) - 401)
        for record in records:
            frame = (record['ImageIndex'] - 1) // 89
            acquisition = datetime(2026, 10, 29, 12) + timedelta(seconds=300 * frame)
            record.update(FrameOfReferenceUID='1.2.3.99', Rows=256, Columns=256, SliceThickness=1,
                          GE_pet_scan_datetime='20261029120000',
                          SeriesDate='20261029', SeriesTime='120000',
                          InstanceCreationDate=creation.strftime('%Y%m%d'),
                          InstanceCreationTime=creation.strftime('%H%M%S'),
                          AcquisitionDateTime=acquisition.strftime('%Y%m%d%H%M%S'),
                          ActualFrameDuration=300000, GE_pet_frame_duration_s=300)


def test_lifecycle_suppresses_proven_partial_wrong_setting_and_accepts_one_replacement(tmp_path):
    state = session(tmp_path)
    earlier = add_series(state, 401, 'i3_dynamic', indices=range(1, 90), protocol_status='failed')
    add_series(state, 402, 'SCAN_dynamic')
    later = add_series(state, 404, 'i3_dynamic')
    with_reconstruction_evidence(state)
    original = deepcopy(state.findings)

    findings, assessment = assess(state)

    assert findings == [] and assessment['status'] == 'passed'
    candidates = {candidate['series_number']: candidate for candidate in assessment['candidates']}
    assert candidates[401]['active'] is False and candidates[401]['valid'] is False
    assert candidates[404]['active'] is True and candidates[404]['valid'] is True
    family = next(item for item in assessment['exams'][0]['families'] if item['family'] == 'i3_dynamic')
    assert family['active_manual_count'] == 1 and family['valid_candidate_paths'] == [later['path']]
    history = earlier['manual_pet_supersession']
    assert history['details']['suppressed_findings'] == [item.to_dict() for item in original]
    assert history['details']['coverage_evidence']['ordering']['clock'] == 'InstanceCreationDate/InstanceCreationTime'
    assert earlier['numbering']['status'] == 'needs_review' and earlier['pet_protocol']['status'] == 'failed'


def test_lifecycle_keeps_unproven_partial_and_flags_two_active_outputs(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic', indices=range(1, 90))
    add_series(state, 402, 'SCAN_dynamic')
    add_series(state, 404, 'i3_dynamic')
    with_reconstruction_evidence(state)
    state.units[2][1][0]['GE_pet_scan_datetime'] = '20261029120100'

    findings, assessment = assess(state)

    assert codes(findings) == {'pet_index_coverage_incomplete', 'manual_pet_reconstruction_multiple'}
    assert assessment['status'] == 'failed'
    assert all(candidate['active'] for candidate in assessment['candidates'])
