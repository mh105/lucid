"""Blank PET descriptions require a unique profile and a verified replacement."""
from copy import deepcopy
from pathlib import Path

import pytest

from lucid.inputs import Unit
from lucid.manual_pet import assess_manual_pet
from lucid.models import finding
from lucid.pet_protocol import PET_PROTOCOL_PROFILES, check_pet_protocol
from lucid.pet_supersession import CODE, build_reconstruction_evidence
from lucid.policy import completeness_allowlist
from lucid.validator import _exam_checks
from test_pet_protocol import protocol_records, static_records


EXAM = Path('/raw/2026/26-10-02.1_3T1/8169_10022026')


def output(number, family='i3_dynamic', *, blank=False, observed=None):
    path = EXAM / str(number)
    records = protocol_records(family, frames=8)
    if observed is not None:
        records = records[:observed]
    for record in records:
        index = record['ImageIndex']
        record.update(path=str(path / f'I{index}.dcm'), unit_path=str(path),
                      StudyInstanceUID='1.2.3', SeriesInstanceUID=f'1.2.3.{number}',
                      SOPInstanceUID=f'1.2.3.{number}.{index}', SeriesNumber=number,
                      FrameOfReferenceUID='1.2.3.9', SliceThickness=2.78,
                      SeriesDate='20260415', SeriesTime='123158',
                      InstanceCreationDate='20260415', InstanceCreationTime=f'13{number - 400:02d}00',
                      GE_pet_scan_datetime='20260415123158')
        record['RadiopharmaceuticalInformationSequence'][0]['Radiopharmaceutical'] = 'PI2620'
        if blank:
            record['SeriesDescription'] = ''
    return Unit(path, str(EXAM), path.name), records, None


def assess(*units, extra=()):
    findings, series = _exam_checks(units, 'server', completeness_allowlist())
    findings.extend(extra)
    additional, assessment = assess_manual_pet(EXAM, units, series, findings)
    return findings + additional, series, assessment


@pytest.mark.parametrize('family', ['i3_dynamic', 'scan_dynamic', 'static'])
@pytest.mark.parametrize('blank', ['', ' \t', None, 'missing'])
def test_only_one_fully_verified_profile_can_supply_a_blank_description(family, blank):
    records = static_records() if family == 'static' else protocol_records(family)
    for record in records:
        if blank == 'missing':
            del record['SeriesDescription']
        else:
            record['SeriesDescription'] = blank
    original = deepcopy(records)
    findings, protocol = check_pet_protocol(records, '/exam/401')
    assert not findings and protocol['status'] == 'passed'
    assert protocol['profile'] == protocol['profile_inference']['profile'] == family
    assert sum(p['status'] == 'passed' for p in protocol['profile_inference']['candidate_profiles']) == 1
    assert records == original


def test_unnamed_exam8169_shape_is_superseded_without_rewriting_its_description_or_counts():
    early, later, scan = output(401, blank=True, observed=267), output(402), output(403, 'scan_dynamic')
    original = deepcopy(early[1])
    findings, series, assessment = assess(early, later, scan)
    assert not findings and assessment['status'] == 'passed'
    candidate = next(c for c in assessment['candidates'] if c['series_number'] == 401)
    assert candidate['family'] == 'i3_dynamic' and candidate['classification'] == 'manual'
    assert not candidate['active'] and candidate['superseded_by'] == str(EXAM / '402')
    assert candidate['series_description'] == []
    assert candidate['image_objects'] == 267 and candidate['expected_count'] == 712
    history = series[0]['manual_pet_supersession']
    assert history['code'] == CODE and history['details']['profile_inference'] == candidate['profile_inference']
    assert {item['code'] for item in history['details']['suppressed_findings']} == {'pet_index_coverage_incomplete'}
    assert early[1] == original


@pytest.mark.parametrize('problem', ['absent', 'incomplete', 'wrong_settings', 'different_source',
                                    'earlier', 'injection_missing', 'independent_integrity'])
def test_inference_alone_does_not_waive_the_incomplete_reconstruction(problem):
    early, later, scan = output(401, blank=True, observed=267), output(402), output(403, 'scan_dynamic')
    if problem == 'incomplete':
        later = output(402, observed=356)
    elif problem == 'wrong_settings':
        later[1][0]['GE_pet_iterations'] = 4
    elif problem == 'different_source':
        for record in later[1]:
            record['GE_pet_scan_datetime'] = '20260415123157'
    elif problem == 'earlier':
        for record in later[1]:
            record['InstanceCreationTime'] = '130000'
    elif problem == 'injection_missing':
        del early[1][0]['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartTime']
    extra = ([finding('dicom_parse_error', 'error', str(EXAM / '401'), 'Independent integrity failure.')]
             if problem == 'independent_integrity' else [])
    units = [early, scan] if problem == 'absent' else [early, later, scan]
    findings, series, assessment = assess(*units, extra=extra)
    assert any(f.path == str(EXAM / '401') and f.code == 'pet_index_coverage_incomplete' for f in findings)
    assert not series[0].get('manual_pet_supersession')
    assert not assessment.get('informational_notes')


@pytest.mark.parametrize('problem', ['nonblank', 'mixed_names', 'mixed_mode', 'bad_creator',
                                    'missing_setting', 'mixed_setting', 'missing_duration'])
def test_unsupported_or_uncertain_settings_do_not_infer_a_family(problem):
    records = output(401, blank=True, observed=267)[1]
    if problem == 'nonblank':
        for record in records:
            record['SeriesDescription'] = 'Unknown reconstruction'
    elif problem == 'mixed_names':
        records[0]['SeriesDescription'] = 'i3_dynamic'
    elif problem == 'mixed_mode':
        records[0]['GE_reconstruction_protocol'] = 'Automatic'
    elif problem == 'bad_creator':
        records[0]['GE_reconstruction_protocol_creator'] = 'Other creator'
    elif problem == 'missing_setting':
        del records[0]['GE_pet_iterations']
    elif problem == 'mixed_setting':
        records[0]['GE_pet_iterations'] = 4
    elif problem == 'missing_duration':
        for record in records:
            del record['ActualFrameDuration'], record['GE_pet_frame_duration_s']
    _, protocol = check_pet_protocol(records, str(EXAM / '401'))
    assert 'profile_inference' not in protocol
    assert build_reconstruction_evidence(records)['status'] == 'not_assessed'


def test_multiple_passing_profiles_remain_ambiguous(monkeypatch):
    monkeypatch.setitem(PET_PROTOCOL_PROFILES, 'another_dynamic', PET_PROTOCOL_PROFILES['i3_dynamic'])
    _, protocol = check_pet_protocol(output(401, blank=True, observed=267)[1], str(EXAM / '401'))
    assert 'profile_inference' not in protocol
