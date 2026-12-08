from copy import deepcopy

import pytest

from lucid.pet_protocol import _injection_field_evidence, _protocol_findings
from test_pet_protocol import assess, protocol_records


FIELDS = [
    ('RadiopharmaceuticalStartTime', '(0018,1072)', 'injection_start_time_present'),
    ('RadiopharmaceuticalStartDateTime', '(0018,1078)', 'injection_start_datetime_present'),
]


def test_missing_injection_fields_are_not_reported_as_wrong_reconstruction_settings():
    records = protocol_records('i3_dynamic', frames=1)
    _, _, baseline_checks = assess(deepcopy(records))
    for record in records:
        record['RadiopharmaceuticalInformationSequence'] = [{
            'Radiopharmaceutical': 'Florbetaben',
            'RadiopharmaceuticalCodeSequence': [{'CodeMeaning': 'Florbetaben'}]}]
    findings, assessment, checks = assess(records)
    assert [(item.code, item.severity) for item in findings] == [('pet_injection_metadata_missing', 'error')]
    assert findings[0].message == ('Missing PET injection metadata: injection start time (0018,1072), '
                                   'injection start datetime (0018,1078).')
    assert assessment['status'] == 'failed'
    assert all(item == baseline_checks[name] for name, item in checks.items()
               if name not in {field[2] for field in FIELDS})
    for key, tag, name in FIELDS:
        check = checks[name]
        assert set(check['evidence']) == {key}
        evidence = check['evidence'][key]
        assert evidence['tag'] == tag
        assert evidence['values'] == [] and evidence['distinct_values'] == 0
        assert evidence['missing_images'] == evidence['nonconforming_images'] == 89
        assert evidence['blank_images'] == evidence['invalid_type_images'] == 0
        assert check['matching_images'] == check['unassessed_images'] == 0
        assert check['mismatching_images'] == 89
        assert check['expected'] == (f'Nonblank {key} {tag} in '
                                     'RadiopharmaceuticalInformationSequence (0054,0016).')


@pytest.mark.parametrize('sequence', [None, [], {}, 'invalid sequence', [None], [{}]])
def test_unavailable_sequence_or_item_counts_as_missing_child_fields(sequence):
    records = protocol_records(frames=1)
    records[-1]['RadiopharmaceuticalInformationSequence'] = sequence
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_injection_metadata_missing']
    for key, _, name in FIELDS:
        evidence = checks[name]['evidence'][key]
        assert evidence['missing_images'] == evidence['nonconforming_images'] == 1
        assert evidence['blank_images'] == evidence['invalid_type_images'] == 0
        assert evidence['values'][0]['images'] == 88


@pytest.mark.parametrize('field,tag,check_name', FIELDS)
@pytest.mark.parametrize('value', [None, '', ' \t\r\n\0 ', 0, False, []])
def test_blank_and_wrong_type_values_have_separate_field_counts(field, tag, check_name, value):
    records = protocol_records(frames=1)
    records[-1]['RadiopharmaceuticalInformationSequence'][0][field] = value
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_injection_metadata_missing']
    assert [item['id'] for item in findings[0].details['checks']] == [check_name]
    evidence = checks[check_name]['evidence'][field]
    blank = value is None or isinstance(value, str)
    assert evidence['blank_images'] == int(blank)
    assert evidence['invalid_type_images'] == int(not blank)
    assert evidence['missing_images'] == 0 and evidence['nonconforming_images'] == 1
    assert evidence['values'][0]['images'] == 88
    assert checks[check_name]['matching_images'] == 88


def test_multiple_administrations_keep_per_image_failure_counts_and_real_values():
    records = protocol_records(frames=1)
    field, tag, name = FIELDS[0]
    records[-1]['RadiopharmaceuticalInformationSequence'].extend([
        {'Radiopharmaceutical': 'Florbetaben'}, {field: ''}, {field: 123}, {field: '112100.00'}])
    findings, _, checks = assess(records)
    assert findings[0].code == 'pet_injection_metadata_missing'
    evidence = checks[name]['evidence'][field]
    assert evidence['missing_images'] == evidence['blank_images'] == evidence['invalid_type_images'] == 1
    assert evidence['nonconforming_images'] == 1
    assert evidence['values'] == [{'value': '112100.00', 'images': 89}]
    assert checks[name]['mismatching_images'] == 1


def test_nonblank_string_presence_is_not_changed_to_timestamp_format_validation():
    records = protocol_records(frames=1)
    for record in records:
        for field, _, _ in FIELDS:
            record['RadiopharmaceuticalInformationSequence'][0][field] = 'nonblank unparsed text'
    findings, assessment, checks = assess(records)
    assert findings == [] and assessment['status'] == 'passed'
    for key, _, name in FIELDS:
        evidence = checks[name]['evidence'][key]
        assert evidence['nonconforming_images'] == 0
        assert evidence['values'] == [{'value': 'nonblank unparsed text', 'images': 89}]


def test_missing_injection_metadata_and_wrong_settings_remain_two_errors():
    records = protocol_records('i3_dynamic', frames=1)
    del records[-1]['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartTime']
    records[-1]['GE_pet_subsets'] = 16
    findings, assessment, _ = assess(records)
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_injection_metadata_missing', 'error'), ('pet_reconstruction_protocol_mismatch', 'error')]
    assert [item['id'] for item in findings[0].details['checks']] == ['injection_start_time_present']
    assert [item['id'] for item in findings[1].details['checks']] == ['subsets']
    assert assessment['status'] == 'failed'


def test_evidence_and_finding_helpers_are_pure_for_saved_metadata_replay():
    records = protocol_records(frames=1)
    del records[-1]['RadiopharmaceuticalInformationSequence']
    before = deepcopy(records)
    _, assessment, checks = assess(records)
    original_checks = deepcopy(assessment['checks'])
    for key, tag, name in FIELDS:
        assert _injection_field_evidence(records, key, tag) == checks[name]['evidence']
    results = _protocol_findings('/exam/402', assessment['profile'], assessment['checks'])
    assert [item.code for item in results] == ['pet_injection_metadata_missing']
    assert records == before and assessment['checks'] == original_checks
