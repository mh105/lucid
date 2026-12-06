"""Mapping checks for source findings that are not simple series-path rows."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from normalize import normalize_report, normalize_reports


SUBJECT = '/remote/touchdown/pet/2025/25-04-08.1_3T1'
EXAM = SUBJECT + '/7101_04082025'


def sequence(number, uid=None, description=None, exam=EXAM):
    return {'exam': exam, 'path': exam + '/' + number,
            'series_instance_uid': uid or '1.2.3.' + number,
            'series_number': int(number), 'series_description': [description or 'Sequence ' + number]}


def report(series=(), units=None, findings=()):
    if units is None:
        units = [{'path': item['path'], 'exam': item['exam']} for item in series]
    return {'input': SUBJECT, 'lucid_version': '0.2.8', 'run_status': 'completed',
            'counts': {'series': len(series), 'dicom_files_checked': 10},
            'series': list(series), 'units': units, 'findings': list(findings)}


def finding(code, path, details=None):
    return {'code': code, 'path': path, 'severity': 'review',
            'message': code.replace('_', ' '), 'details': details or {}}


def test_pet_protocol_finding_shows_recorded_and_required_method():
    item = sequence('405', description='SCAN_dynamic')
    event = finding('pet_reconstruction_protocol_mismatch', item['path'], {'checks': [
        {'id': 'reconstruction_method', 'expected': 'VPHD', 'evidence': {
            'ReconstructionMethod': {'values': [{'value': 'VPFX', 'images': 712}]}}}]})
    event['severity'] = 'error'
    row, = normalize_report(report([item], findings=[event]))
    assert 'expected "VPHD", recorded ["VPFX"]' in row['finding']
    assert row['series'] == '405'
    assert row['details'] == event['details']


def test_missing_manual_profile_is_named_without_inventing_a_series_folder():
    for family, description in [('scan_dynamic', 'SCAN_dynamic'), ('static', 'STATIC 90-110 MIN')]:
        event = finding('manual_pet_reconstruction_missing', EXAM,
                        {'missing_families': [family]})
        row, = normalize_report(report(findings=[event]))
        assert row['finding'] == f'Missing required manual PET reconstruction: {description}.'
        assert row['mapping_scope'] == 'exam'
        assert row['source_series_path'] == ''


def test_pet_missing_dicom_primary_text_keeps_image_index_evidence():
    item = sequence('402', description='SCAN_dynamic')
    evidence = {'expected_count': 712, 'observed_image_count': 711,
                'missing_index_count': 1, 'missing_index_intervals': [[150, 150]],
                'incomplete_frames': [{'frame': 2, 'expected_locations': 89, 'observed_locations': 88}]}
    event = finding('image_number_gaps', item['path'], {
        'index_field': 'InstanceNumber', 'missing_number_count': 1,
        'missing_intervals': [[118, 118]], 'pet_coverage': evidence})
    event['severity'] = 'error'
    rows = normalize_report(report([item], findings=[event]))
    assert len(rows) == 1
    assert rows[0]['finding'] == 'Missing DICOM images: 1 missing (InstanceNumber 118).'
    assert rows[0]['finding_code'] == 'image_number_gaps'
    assert rows[0]['details']['pet_coverage'] == evidence


def test_real_trial_keeps_five_findings_across_four_sequence_folders():
    root = Path(__file__).resolve().parents[1] / 'reports/first_three_028_20261203_161958'
    if not root.is_dir():
        pytest.skip('Historical local audit reports are not included in the repository.')
    reports = [json.loads(path.read_text()) for path in sorted(root.glob('25-*.json'))]
    assert len(reports) == 3
    normalized = normalize_reports(reports)
    assert normalized['summary']['finding_records'] == normalized['summary']['table_rows'] == 5
    assert normalized['summary']['affected_series_count'] == 4
    assert normalized['summary']['subjects_total'] == 3
    assert normalized['summary']['dicom_files_checked'] == 64288
    corruption = next(row for row in normalized['rows'] if row['finding_code'] == 'embedded_dicom_header')
    assert corruption['exam'] == '7102_04082025'
    assert corruption['series'] == '016'
    assert corruption['file'] == 'I6967.dcm'
    assert corruption['sequence_description'] == 'rs-fMRI 3000/30ms/200 PHASES'
    assert corruption['year'] == '2025'
    assert '6650' in corruption['finding']


def test_duplicate_series_number_covers_both_split_folders_with_one_finding_id():
    first = sequence('007', uid='1.2.3', description='Ax T2')
    other_path = EXAM + '/00007'
    event = finding('duplicate_series_number', EXAM, {
        'series_number': '7', 'series_instance_uids': ['1.2.3'],
        'folders': [first['path'], other_path]})
    data = report([first], units=[{'path': first['path'], 'exam': EXAM},
                                 {'path': other_path, 'exam': EXAM}], findings=[event])
    normalized = normalize_reports([data])
    rows = normalized['rows']
    assert len(rows) == 2
    assert {row['series'] for row in rows} == {'007', '00007'}
    assert {row['sequence_description'] for row in rows} == {'Ax T2'}
    assert len({row['finding_id'] for row in rows}) == 1
    assert len({row['row_id'] for row in rows}) == 2
    assert normalized['summary']['finding_records'] == 1
    assert normalized['summary']['affected_series_count'] == 2


def test_mixed_folder_lists_each_known_participant_without_reaching_other_folders():
    first = sequence('007', uid='1.2.1', description='MR output')
    second = sequence('007', uid='1.2.2', description='PET output')
    elsewhere = sequence('008', uid='1.2.1', description='MR output')
    event = finding('mixed_series_folder', first['path'], {'series_instance_uids': ['1.2.1', '1.2.2']})
    rows = normalize_report(report([first, second, elsewhere], findings=[event]))
    assert len(rows) == 2
    assert {row['sequence_description'] for row in rows} == {'MR output', 'PET output'}
    assert {row['series'] for row in rows} == {'007'}


def test_corrupted_file_in_mixed_folder_does_not_claim_which_uid_is_corrupt():
    first = sequence('007', uid='1.2.1', description='MR output')
    second = sequence('007', uid='1.2.2', description='PET output')
    event = finding('embedded_dicom_header', first['path'] + '/I0010.dcm', {'pixel_byte_offset': 2048})
    rows = normalize_report(report([first, second], findings=[event]))
    assert len(rows) == 1
    assert rows[0]['mapping_scope'] == 'series_folder_ambiguous'
    assert rows[0]['sequence_description'] == 'MR output | PET output'
    assert rows[0]['series_uid'] == '1.2.1 | 1.2.2'
    assert rows[0]['file'] == 'I0010.dcm'


def test_exam_identity_conflict_stays_exam_level_without_exposing_values_in_main_text():
    event = finding('inconsistent_exam_identity', EXAM, {'field': 'PatientName', 'values': ['Alice', 'Bob']})
    rows = normalize_report(report([sequence('001'), sequence('002')], findings=[event]))
    assert len(rows) == 1
    assert rows[0]['series'] == '[Exam-level]'
    assert rows[0]['mapping_scope'] == 'exam'
    assert rows[0]['exam'] == '7101_04082025'
    assert all(name not in rows[0]['finding'] for name in ('Alice', 'Bob'))
    assert rows[0]['details']['field'] == 'PatientName'
    assert rows[0]['details']['distinct_count'] == 2
    assert rows[0]['details']['values_redacted'] is True
    assert 'values' not in rows[0]['details']
    assert event['details']['values'] == ['Alice', 'Bob']


def test_empty_folder_without_dicom_headers_stays_visible():
    path = EXAM + '/009'
    data = report(units=[{'path': path, 'exam': EXAM}], findings=[finding('empty_acquisition', path)])
    rows = normalize_report(data)
    assert len(rows) == 1
    assert rows[0]['series'] == '009'
    assert rows[0]['exam'] == '7101_04082025'
    assert 'Empty folder' in rows[0]['sequence_description']


def test_unreadable_undiscovered_series_can_be_located_from_its_server_path():
    path = EXAM + '/009'
    rows = normalize_report(report(findings=[finding('directory_read_error', path)]))
    assert len(rows) == 1
    assert rows[0]['exam'] == '7101_04082025'
    assert rows[0]['series'] == '009'
    assert rows[0]['mapping_scope'] == 'series_folder'
    assert rows[0]['sequence_description'] == '[Description unavailable]'


def test_operational_failure_retains_one_dated_subject_level_row():
    data = {'input': SUBJECT, 'findings': [finding('audit_execution_failed', SUBJECT)]}
    rows = normalize_report(data, dated_subject='25-04-08.1_3T1', year=2025)
    assert len(rows) == 1
    assert rows[0]['dated_subject'] == '25-04-08.1_3T1'
    assert rows[0]['series'] == '[Not determined]'
    assert rows[0]['mapping_scope'] == 'dated_subject'


@pytest.mark.parametrize('exams', [[], [EXAM], [EXAM, SUBJECT + '/7102_04082025', SUBJECT + '/7103_04082025']])
def test_exam_count_review_names_actual_exams_in_one_subject_row(exams):
    event = finding('dated_subject_exam_count', SUBJECT, {
        'exams': exams, 'expected_exam_count': 2, 'observed_exam_count': len(exams),
        'manual_review_required': True})
    event['severity'] = 'exam'
    direct = {'exam': SUBJECT, 'path': SUBJECT, 'series_number': 7,
              'series_description': ['Direct export'], 'series_instance_uid': '1.2.3'}
    normalized = normalize_reports([report([sequence('001'), direct], findings=[event])])
    row, = normalized['rows']
    assert row['exam'] == (' | '.join(Path(exam).name for exam in exams) or '[No exam folders]')
    assert row['mapping_scope'] == 'dated_subject'
    assert row['source_series_path'] == ''
    assert row['series_uid'] == ''
    assert row['sequence_description'] == '[Dated-subject-level finding]'
    assert row['severity'] == 'exam'
    assert normalized['summary']['finding_records'] == 1
    assert normalized['summary']['affected_series_count'] == 0
    assert normalized['summary']['affected_exams_count'] == len(exams)


def test_duplicate_object_evidence_marks_both_folders_not_only_primary_path():
    first, second = sequence('007'), sequence('008')
    event = finding('duplicate_sop_instance', first['path'], {
        'files': [first['path'] + '/I0001.dcm', second['path'] + '/copy.dcm']})
    normalized = normalize_reports([report([first, second], findings=[event])])
    rows = normalized['rows']
    assert {row['series'] for row in rows} == {'007', '008'}
    assert {row['file'] for row in rows} == {'I0001.dcm', 'copy.dcm'}
    assert normalized['summary']['finding_records_by_severity']['review'] == 1
    assert normalized['summary']['finding_rows_by_severity']['review'] == 2


def test_equal_raw_findings_keep_distinct_record_ids_and_inputs_are_unchanged():
    first = sequence('007')
    event = finding('image_number_gaps', first['path'], {'missing_number_count': 2, 'missing_intervals': [[2, 3]]})
    data = report([first], findings=[event, deepcopy(event)])
    before = deepcopy(data)
    one, two = normalize_report(data)
    assert one['finding_id'] != two['finding_id']
    assert one['finding'].endswith('(2–3).')
    assert normalize_report(data) == [one, two]
    assert data == before


def test_clean_allowlisted_empty_units_do_not_generate_findings():
    data = report(units=[{'path': EXAM + '/30001', 'exam': EXAM}], findings=[])
    assert normalize_report(data) == []


def test_direct_dicom_export_does_not_invent_an_exam_from_the_dated_folder():
    item = {'exam': SUBJECT, 'path': SUBJECT, 'series_number': 7,
            'series_description': ['Direct export'], 'series_instance_uid': '1.2.3'}
    data = report([item], findings=[finding('image_number_gaps', SUBJECT)])
    row = normalize_report(data)[0]
    assert row['exam'] == '[Not determined]'
    assert row['series'] == '7'
    assert row['sequence_description'] == 'Direct export'


def test_presentation_redaction_preserves_raw_evidence_record_identity_and_row_count():
    first = sequence('007')
    event = finding('inconsistent_series_header', first['path'], {
        'field': 'PatientID', 'values': ['ID-one', 'ID-two', 'ID-one'],
        'nested_evidence': {'PatientName': 'Private^Name', 'SOPInstanceUID': '1.2.3.4'}})
    data = report([first], findings=[event])
    original = deepcopy(data)
    rows = normalize_report(data, report_path='reports/2025/exam.json')
    assert len(rows) == 1
    row = rows[0]
    assert row['finding_code'] == 'inconsistent_series_header'
    assert row['details']['field'] == 'PatientID'
    assert row['details']['distinct_count'] == 2
    assert row['details']['nested_evidence']['SOPInstanceUID'] == '1.2.3.4'
    assert row['report_path'] == 'reports/2025/exam.json'
    assert all(secret not in json.dumps(row) for secret in ('ID-one', 'ID-two', 'Private^Name'))
    assert normalize_report(data)[0]['finding_id'] == row['finding_id']
    assert normalize_reports([data])['summary']['finding_records'] == 1
    assert data == original


def test_count_metadata_disagreement_names_both_totals_without_claiming_missing_images():
    first = sequence('007')
    event = finding('expected_counts_inconsistent', first['path'], {
        'prescribed_total': 2640, 'ImagesInAcquisition': 2680})
    data = report([first], findings=[event])
    original = deepcopy(data)
    row = normalize_report(data)[0]
    assert 'ImagesInAcquisition=2680' in row['finding']
    assert 'GE diffusion prescription=2640' in row['finding']
    assert 'missing' not in row['finding'].lower()
    assert row['details'] == event['details']
    assert data == original


def test_temporal_count_text_preserves_expected_and_observed_including_zero():
    first = sequence('007')
    for observed in (1, 0):
        event = finding('temporal_coverage_incomplete', first['path'], {
            'expected_volumes': 33, 'observed_volumes': observed,
            'observed_temporal_identifiers': []})
        data = report([first], findings=[event])
        original = deepcopy(data)
        row = normalize_report(data)[0]
        assert 'expected 33' in row['finding']
        assert f'observed {observed}' in row['finding']
        assert row['details'] == event['details']
        assert data == original


def test_spatial_count_text_reports_number_of_incomplete_stacks():
    first = sequence('007')
    event = finding('spatial_coverage_incomplete', first['path'], {
        'incomplete_volume_count': 2,
        'examples': [{'volume': '18', 'observed_locations': 50, 'expected_locations': 80}]})
    data = report([first], findings=[event])
    row = normalize_report(data)[0]
    assert '2 volumes/stacks affected' in row['finding']
    assert row['details']['examples'] == event['details']['examples']


def test_other_count_conflicts_keep_the_original_message_instead_of_guessing_totals():
    first = sequence('007')
    event = finding('expected_counts_inconsistent', first['path'], {
        'field': 'GE_locations_in_acquisition', 'values': [80, 120]})
    event['message'] = 'GE_locations_in_acquisition is inconsistent within the series.'
    row = normalize_report(report([first], findings=[event]))[0]
    assert row['finding'] == event['message']
    assert row['details'] == event['details']
