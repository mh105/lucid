"""Missing injection datetime already diagnoses dependent static timing uncertainty."""
from copy import deepcopy

import pytest

from lucid.pet_protocol import _protocol_findings, _static_delay_covered_by_injection
from test_pet_protocol import assess, static_records


def missing_injection():
    records = static_records()
    for record in records:
        record['RadiopharmaceuticalInformationSequence'] = [{'Radiopharmaceutical': 'Florbetaben'}]
    return records


def test_missing_injection_consolidates_only_dependent_static_timing_and_keeps_raw_evidence():
    findings, assessment, checks = assess(missing_injection())
    assert [(f.code, f.severity) for f in findings] == [('pet_injection_metadata_missing', 'error')]
    assert assessment['status'] == 'failed'
    assert checks['pre_frame_delay']['status'] == 'not_assessed'
    assert checks['pre_frame_delay']['unassessed_images'] == 89
    assert checks['pre_frame_delay']['evidence']['GE_pet_acquisition_delay_s']['values'] == [
        {'value': 1200.25, 'images': 89}]
    note = assessment['informational_notes'][0]
    assert note['code'] == 'static_delay_unavailable_with_missing_injection_datetime'
    assert note['details'] == {'unavailable_check': 'pre_frame_delay',
                               'reported_failed_check': 'injection_start_datetime_present'}
    before = deepcopy(assessment['checks'])
    assert _static_delay_covered_by_injection(before)
    replay = _protocol_findings('/exam/402', 'static', before)
    assert [f.to_dict() for f in replay] == [f.to_dict() for f in findings]
    assert before == assessment['checks']


def test_missing_datetime_alone_covers_timing_but_missing_time_alone_does_not_block_it():
    records = static_records()
    for record in records:
        del record['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartDateTime']
    findings, _, checks = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing']
    assert [c['id'] for c in findings[0].details['checks']] == ['injection_start_datetime_present']
    assert checks['injection_start_time_present']['status'] == 'passed'
    assert checks['pre_frame_delay']['status'] == 'not_assessed'
    records = static_records()
    for record in records:
        del record['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartTime']
    findings, _, checks = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing']
    assert checks['pre_frame_delay']['status'] == 'passed'


def test_missing_time_does_not_hide_a_malformed_nonblank_datetime():
    records = static_records()
    for record in records:
        record['RadiopharmaceuticalInformationSequence'] = [
            {'RadiopharmaceuticalStartDateTime': 'malformed nonblank datetime'}]
    findings, assessment, checks = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable']
    assert checks['injection_start_datetime_present']['status'] == 'passed'
    assert not assessment.get('informational_notes')


def test_partial_missing_injection_keeps_mixed_timing_uncertainty():
    records = static_records()
    records[-1]['RadiopharmaceuticalInformationSequence'] = [{}]
    findings, assessment, checks = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable']
    assert checks['pre_frame_delay']['matching_images'] == 88
    assert checks['pre_frame_delay']['unassessed_images'] == 1
    assert not assessment.get('informational_notes')


def test_unrelated_unknown_setting_stays_visible_with_missing_injection():
    records = missing_injection()
    del records[-1]['GE_pet_iterations']
    findings, assessment, _ = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable']
    assert [c['id'] for c in findings[1].details['checks']] == ['iterations']
    assert assessment['informational_notes'][0]['code'] == 'static_delay_unavailable_with_missing_injection_datetime'


@pytest.mark.parametrize('field,value', [('GE_pet_acquisition_delay_s', -1),
                                        ('GE_pet_acquisition_delay_s', 1202),
                                        ('GE_pet_acquisition_start', '20260415123202.375')])
def test_missing_injection_does_not_hide_known_delay_or_clock_errors(field, value):
    records = missing_injection()
    records[-1][field] = value
    findings, assessment, checks = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing', 'pet_reconstruction_protocol_mismatch']
    assert checks['pre_frame_delay']['status'] == 'failed'
    assert not assessment.get('informational_notes')


@pytest.mark.parametrize('field,value', [('GE_pet_acquisition_delay_s', None),
                                        ('GE_pet_scan_datetime', 'malformed'),
                                        ('GE_pet_acquisition_start', None)])
def test_missing_injection_does_not_hide_independent_unavailable_clock_evidence(field, value):
    records = missing_injection()
    records[-1][field] = value
    findings, assessment, _ = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable']
    assert not assessment.get('informational_notes')


def test_compatible_aware_clock_offsets_can_consolidate_but_mixed_timezone_context_cannot():
    records = missing_injection()
    for record in records:
        record.update(GE_pet_scan_datetime='20260415121200.125-0700',
                      GE_pet_acquisition_start='20260415193200.375+0000')
    findings, _, _ = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing']
    for record in records:
        record['GE_pet_scan_datetime'] = '20260415121200.125'
    findings, assessment, _ = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable']
    assert not assessment.get('informational_notes')


def test_saved_check_replay_requires_static_profile_and_complete_counters():
    _, assessment, _ = assess(missing_injection())
    checks = deepcopy(assessment['checks'])
    assert [f.code for f in _protocol_findings('/exam/402', 'i3_dynamic', checks)] == [
        'pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable']
    injection = next(c for c in checks if c['id'] == 'injection_start_datetime_present')
    del injection['evidence']['RadiopharmaceuticalStartDateTime']['nonconforming_images']
    assert not _static_delay_covered_by_injection(checks)


def test_mixed_administration_items_are_not_covered_by_aggregate_missing_fields():
    records = static_records()
    for record in records:
        record['RadiopharmaceuticalInformationSequence'].append({})
    findings, assessment, _ = assess(records)
    assert [f.code for f in findings] == ['pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable']
    assert not assessment.get('informational_notes')
