"""Only a source- and coverage-matched corrected PET output can replace one."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from lucid.models import finding
from lucid.pet_supersession import (CODE, build_reconstruction_evidence,
                                   suppress_superseded_manual_pet)


EXAM = '/raw/2023/23-06-28.1_3T1/5653_06282023'


def reconstruction(number, *, declared=2, observed=None, valid=False, family='i3_dynamic'):
    observed = list(range(1, declared*89+1)) if observed is None else list(observed)
    path, uid = f'{EXAM}/{number:03}', f'1.2.3.{number}'
    seconds = 1200 if family == 'static' else 300
    description = {'i3_dynamic': 'i3_dynamic', 'scan_dynamic': 'SCAN_dynamic',
                   'static': 'STATIC 90-110 MIN'}[family]
    creation = datetime(2023, 6, 28, 14) + timedelta(minutes=number-401)
    records = []
    for index in observed:
        frame, plane = divmod(index-1, 89)
        start = datetime(2023, 6, 28, 12) + timedelta(seconds=frame*seconds)
        records.append({'is_image': True, 'Modality': 'PT', 'Manufacturer': 'GE MEDICAL SYSTEMS',
                        'GE_reconstruction_protocol_creator': 'GEMS_PETD_01',
                        'GE_reconstruction_protocol': '', 'StudyInstanceUID': '1.2.3',
                        'SeriesInstanceUID': uid, 'SOPInstanceUID': uid+f'.{index}',
                        'FrameOfReferenceUID': '1.2.3.9', 'SeriesDescription': description,
                        'SeriesDate': creation.strftime('%Y%m%d'), 'SeriesTime': creation.strftime('%H%M%S'),
                        'InstanceCreationDate': creation.strftime('%Y%m%d'),
                        'InstanceCreationTime': (creation+timedelta(seconds=1)).strftime('%H%M%S'),
                        'GE_pet_scan_datetime': '20230628120000',
                        'GE_pet_acquisition_delay_s': 0,
                        'NumberOfSlices': 89, 'NumberOfTimeSlices': declared, 'ImageIndex': index,
                        'Rows': 256, 'Columns': 256, 'PixelSpacing': [1.171875, 1.171875],
                        'SliceThickness': 2.78, 'ImageOrientationPatient': [1, 0, 0, 0, 1, 0],
                        'ImagePositionPatient': [0, 0, plane*2.78],
                        'AcquisitionDateTime': start.strftime('%Y%m%d%H%M%S'),
                        'ActualFrameDuration': seconds*1000, 'GE_pet_frame_duration_s': seconds})
    candidate = {'exam': EXAM, 'path': path, 'series_number': number, 'series_instance_uid': uid,
                 'classification': 'manual', 'family': family, 'families': [family],
                 'valid': valid, 'complete': len(observed) == declared*89,
                 'protocol_status': 'passed' if valid else 'failed', 'active': True,
                 'image_objects': len(records), 'expected_count': declared*89}
    summary = {'path': path, 'study_instance_uid': '1.2.3', 'series_instance_uid': uid,
               'numbering': {'status': 'passed' if candidate['complete'] else 'needs_review',
                             'expected_count': declared*89},
               'pet_protocol': {'status': candidate['protocol_status']}}
    issues = [] if valid else [finding('pet_reconstruction_protocol_mismatch', 'error', path,
                                     'Iterations differ.', checks=[{'id': 'iterations', 'expected': 3, 'observed': 4}])]
    if not candidate['complete']:
        issues.insert(0, finding('pet_index_coverage_incomplete', 'review', path,
                                 'PET coverage is incomplete.', missing_index_count=declared*89-len(observed)))
    return candidate, summary, records, issues


def apply(*outputs):
    candidates = [output[0] for output in outputs]
    series = [output[1] for output in outputs]
    issues = [item for output in outputs for item in output[3]]
    evidence = {output[0]['path']: build_reconstruction_evidence(output[2]) for output in outputs}
    notes = suppress_superseded_manual_pet(candidates, series, issues, evidence)
    return notes, issues, evidence


def test_exam5653_partial_wrong_iteration_output_is_preserved_as_superseded_history():
    early = reconstruction(401, declared=8, observed=range(1, 268))
    later = reconstruction(404, declared=8, valid=True)
    numbering, protocol, original_issues = deepcopy(early[1]['numbering']), deepcopy(early[1]['pet_protocol']), deepcopy(early[3])

    notes, issues, evidence = apply(early, later)

    assert issues == [] and len(notes) == 1 and notes[0]['code'] == CODE
    assert early[0]['active'] is False and early[0]['superseded_by'] == later[0]['path']
    assert notes[0]['details']['suppressed_findings'] == [item.to_dict() for item in original_issues]
    assert notes[0]['details']['replacement_series_number'] == 404
    assert early[1]['numbering'] == numbering and early[1]['pet_protocol'] == protocol
    assert early[1]['manual_pet_supersession'] == notes[0]
    assert evidence[early[0]['path']]['status'] == 'assessed'
    assert later[0]['active'] is True and later[0]['valid'] is True
    json.dumps({'notes': notes, 'evidence': evidence}, allow_nan=False)


@pytest.mark.parametrize('family', ['i3_dynamic', 'scan_dynamic', 'static'])
def test_complete_wrong_parameter_output_can_be_replaced(family):
    frames = 1 if family == 'static' else 2
    early = reconstruction(401, declared=frames, family=family)
    later = reconstruction(404, declared=frames, family=family, valid=True)
    notes, issues, _ = apply(early, later)
    assert len(notes) == 1 and not issues


def test_internal_image_gap_can_be_covered_by_the_corrected_full_output():
    early = reconstruction(401, observed=[index for index in range(1, 179) if index != 20])
    early[3][0].code = 'image_number_gaps'
    notes, issues, _ = apply(early, reconstruction(404, valid=True))
    assert len(notes) == 1 and not issues


def test_larger_later_declared_plan_covers_the_entire_earlier_plan():
    early = reconstruction(401, declared=8, observed=range(1, 90))
    notes, issues, _ = apply(early, reconstruction(404, declared=9, valid=True))
    coverage = notes[0]['details']['coverage_evidence']
    assert coverage['earlier_declared_frames'] == 8 and coverage['replacement_declared_frames'] == 9
    assert not issues


@pytest.mark.parametrize('problem', ['cadence', 'nonterminal_duration'])
def test_added_replacement_frames_must_also_have_valid_time_metadata(problem):
    early = reconstruction(401, declared=2, observed=range(1, 90))
    later = reconstruction(404, declared=3, valid=True)
    for record in later[2]:
        if problem == 'cadence' and record['ImageIndex'] > 178:
            record['AcquisitionDateTime'] = '20230628122000'
        if problem == 'nonterminal_duration' and 90 <= record['ImageIndex'] <= 178:
            record.update(ActualFrameDuration=200000, GE_pet_frame_duration_s=200)
    notes, issues, _ = apply(early, later)
    assert not notes and issues


@pytest.mark.parametrize('family', ['i3_dynamic', 'static'])
def test_one_frame_replacement_cannot_claim_the_dynamic_terminal_duration_exception(family):
    early = reconstruction(401, declared=1, family=family)
    later = reconstruction(404, declared=1, family=family, valid=True)
    for output in (early, later):
        for record in output[2]: record.update(ActualFrameDuration=60000, GE_pet_frame_duration_s=60)
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def test_duplicate_observed_planes_do_not_supply_an_earlier_valid_grid():
    early, later = reconstruction(401), reconstruction(404, valid=True)
    early[2][0]['ImagePositionPatient'] = early[2][1]['ImagePositionPatient']
    notes, issues, _ = apply(early, later)
    assert not notes and issues


@pytest.mark.parametrize('field,value', [
    ('StudyInstanceUID', '1.9'), ('FrameOfReferenceUID', '1.8'),
    ('GE_pet_scan_datetime', '20230628120100'), ('SliceThickness', 3),
    ('Rows', 128), ('PixelSpacing', [2, 2]),
    ('SeriesDate', '20230627'), ('SeriesTime', '135959'),
])
def test_different_source_grid_or_earlier_reconstruction_is_not_a_replacement(field, value):
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    for record in later[2]: record[field] = value
    notes, issues, _ = apply(early, later)
    assert notes == [] and issues == early[3]


def test_series_number_does_not_establish_later_reconstruction_order():
    early, later = reconstruction(404, observed=range(1, 90)), reconstruction(401, valid=True)
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def test_a_lower_numbered_output_can_be_the_proven_later_reconstruction():
    early, later = reconstruction(404, observed=range(1, 90)), reconstruction(401, valid=True)
    for record in later[2]: record.update(SeriesTime='150000', InstanceCreationTime='150001')
    notes, issues, _ = apply(early, later)
    assert len(notes) == 1 and not issues and early[0]['superseded_by'].endswith('/401')


@pytest.mark.parametrize('field', ['FrameOfReferenceUID', 'GE_pet_scan_datetime', 'ImagePositionPatient',
                                  'ImageOrientationPatient', 'PixelSpacing', 'SliceThickness',
                                  'SOPInstanceUID', 'AcquisitionDateTime'])
def test_missing_independent_evidence_keeps_the_original_findings(field):
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    later[2][0].pop(field)
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def test_creation_clock_fallback_requires_full_nonoverlapping_ranges():
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    for output in (early, later):
        for record in output[2]: record['SeriesTime'] = '120000'
    notes, issues, _ = apply(early, later)
    assert not issues and notes[0]['details']['coverage_evidence']['ordering']['clock'].startswith('InstanceCreation')


def test_creation_clock_fallback_can_replace_missing_series_clocks():
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    for output in (early, later):
        for record in output[2]: record.pop('SeriesTime')
    notes, issues, _ = apply(early, later)
    assert len(notes) == 1 and not issues


def test_identical_inherited_creation_clocks_do_not_contradict_strict_series_order():
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    for record in later[2]: record['InstanceCreationTime'] = early[2][0]['InstanceCreationTime']
    notes, issues, _ = apply(early, later)
    assert len(notes) == 1 and not issues


@pytest.mark.parametrize('problem', ['missing', 'overlap', 'contradictory_series'])
def test_creation_clock_does_not_guess_ambiguous_or_contradictory_order(problem):
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    for output in (early, later):
        for record in output[2]: record['SeriesTime'] = '120000'
    if problem == 'missing': later[2][0].pop('InstanceCreationTime')
    if problem == 'overlap': later[2][0]['InstanceCreationTime'] = '135959'
    if problem == 'contradictory_series':
        for record in later[2]: record['SeriesTime'] = '115959'
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def test_creation_order_cannot_contradict_a_later_series_clock():
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    for record in later[2]: record['InstanceCreationTime'] = '135959'
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def test_equal_naive_source_and_frame_clocks_cannot_hide_a_changed_utc_offset():
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    for record in early[2]: record['TimezoneOffsetFromUTC'] = '-0800'
    for record in later[2]:
        record.update(TimezoneOffsetFromUTC='-0700', SeriesTime='160000', InstanceCreationTime='160001')
    notes, issues, _ = apply(early, later)
    assert not notes and issues


@pytest.mark.parametrize('offset', ['wrong', '+2500', '-0800'])
def test_invalid_or_mixed_utc_offsets_do_not_establish_evidence(offset):
    output = reconstruction(401)
    output[2][0]['TimezoneOffsetFromUTC'] = offset
    assert build_reconstruction_evidence(output[2])['status'] == 'not_assessed'


@pytest.mark.parametrize('path', [EXAM, '/raw/2023/23-06-28.1_3T1'])
def test_exam_or_ancestor_identity_conflict_blocks_supersession(path):
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    conflict = finding('inconsistent_exam_identity', 'review', path, 'Conflicting study identities.')
    early[3].append(conflict)
    notes, issues, _ = apply(early, later)
    assert not notes and conflict in issues


@pytest.mark.parametrize('check', ['injection_start_time_present', 'injection_start_datetime_present'])
def test_historical_combined_protocol_finding_with_injection_metadata_is_preserved(check):
    early, later = reconstruction(401), reconstruction(404, valid=True)
    early[3][0].details['checks'].append({'id': check, 'status': 'failed'})
    notes, issues, _ = apply(early, later)
    assert not notes and issues == early[3]


@pytest.mark.parametrize('code', ['embedded_dicom_header', 'conflicting_sop_pixels', 'duplicate_sop_instance',
                                 'mixed_series_folder', 'patient_identity_mismatch',
                                 'pet_injection_metadata_missing', 'pet_reconstruction_protocol_unavailable'])
@pytest.mark.parametrize('location', ['early', 'later'])
def test_independent_integrity_or_unavailable_evidence_cannot_be_suppressed(code, location):
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    output = early if location == 'early' else later
    output[3].append(finding(code, 'error', output[0]['path']+'/I1.dcm', 'Independent problem.'))
    notes, issues, _ = apply(early, later)
    assert not notes and any(item.code == code for item in issues)


@pytest.mark.parametrize('changed', ['early', 'later'])
def test_pi_static_prohibition_is_never_superseded(changed):
    early = reconstruction(401, declared=1, family='static')
    later = reconstruction(404, declared=1, family='static', valid=True)
    (early if changed == 'early' else later)[0]['prohibited'] = True
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def test_two_valid_outputs_are_both_retained_for_the_exact_one_check():
    early, later = reconstruction(401, valid=True), reconstruction(404, valid=True)
    notes, issues, _ = apply(early, later)
    assert not notes and not issues and early[0]['active'] is later[0]['active'] is True


def test_two_possible_valid_replacements_remain_active_even_when_a_bad_output_is_superseded():
    early = reconstruction(401, observed=range(1, 90))
    a, b = reconstruction(404, valid=True), reconstruction(405, valid=True)
    notes, issues, _ = apply(early, a, b)
    assert len(notes) == 1 and not issues and early[0]['active'] is False
    assert a[0]['active'] is True and b[0]['active'] is True


@pytest.mark.parametrize('problem', ['different_exam', 'different_profile', 'automatic', 'incomplete',
                                    'protocol_failed', 'wrong_count', 'wrong_series_uid', 'wrong_study_uid'])
def test_the_replacement_must_be_a_valid_matching_manual_candidate(problem):
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    if problem == 'different_exam': later[0]['exam'] = '/another/exam'
    if problem == 'different_profile': later[0]['family'] = 'scan_dynamic'
    if problem == 'automatic': later[0]['classification'] = 'automatic'
    if problem == 'incomplete': later[0]['complete'] = False
    if problem == 'protocol_failed': later[0]['protocol_status'] = 'failed'
    if problem == 'wrong_count': later[0]['image_objects'] -= 1
    if problem == 'wrong_series_uid': later[0]['series_instance_uid'] = '1.99'
    if problem == 'wrong_study_uid': later[1]['study_instance_uid'] = '1.98'
    notes, issues, _ = apply(early, later)
    assert not notes and issues


@pytest.mark.parametrize('problem', ['start', 'longer_duration', 'shorter_plan', 'missing_grid', 'duplicate_plane'])
def test_replacement_must_cover_planned_and_observed_time_and_space(problem):
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    if problem == 'start':
        for record in later[2]:
            start = datetime.strptime(record['AcquisitionDateTime'], '%Y%m%d%H%M%S')+timedelta(minutes=5)
            record['AcquisitionDateTime'] = start.strftime('%Y%m%d%H%M%S')
    if problem == 'longer_duration':
        for record in early[2]: record.update(ActualFrameDuration=400000, GE_pet_frame_duration_s=400)
    if problem == 'shorter_plan': later = reconstruction(404, declared=1, valid=True)
    if problem == 'missing_grid': early = reconstruction(401, observed=range(1, 80))
    if problem == 'duplicate_plane': later[2][-1]['ImagePositionPatient'] = later[2][-2]['ImagePositionPatient']
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def shortened_reconstruction(*, observed_frames=2, period=5):
    output = reconstruction(401, declared=observed_frames)
    for record in output[2]:
        frame = (record['ImageIndex']-1)//89
        start = datetime(2023, 6, 28, 12)+timedelta(seconds=period*frame)
        record.update(AcquisitionDateTime=start.strftime('%Y%m%d%H%M%S'),
                      ActualFrameDuration=period*1000, GE_pet_frame_duration_s=period)
    output[3][0].details['checks'] = [{'id': 'frame_duration', 'status': 'failed'}]
    return output


@pytest.mark.parametrize('observed_frames,period', [(1, 5), (2, 5), (1, 200)])
def test_uniform_shorter_period_can_be_corrected_when_all_time_windows_are_covered(observed_frames, period):
    early = shortened_reconstruction(observed_frames=observed_frames, period=period)
    notes, issues, _ = apply(early, reconstruction(404, declared=8, valid=True))
    correction = notes[0]['details']['coverage_evidence']['frame_duration_correction']
    assert not issues and early[0]['active'] is False
    assert correction['earlier_duration_s'] == period and correction['replacement_duration_s'] == 300
    assert len(correction['observed_intervals_covered']) == observed_frames
    assert correction['corrected_declared_window_end'] == (
        datetime(2023, 6, 28, 12)+timedelta(seconds=300*observed_frames)).isoformat()


@pytest.mark.parametrize('problem', ['shifted_start', 'reverse_clock', 'different_source',
                                    'longer_period', 'irregular_cadence', 'nonzero_delay',
                                    'missing_delay', 'delay_finding', 'uncovered_corrected_tail'])
def test_shorter_period_correction_cannot_waive_unproven_source_or_time_coverage(problem):
    early = shortened_reconstruction(observed_frames=3, period=5)
    later = reconstruction(404, declared=8, valid=True)
    if problem == 'shifted_start':
        for record in early[2]:
            start = datetime.strptime(record['AcquisitionDateTime'], '%Y%m%d%H%M%S')+timedelta(seconds=1)
            record['AcquisitionDateTime'] = start.strftime('%Y%m%d%H%M%S')
    if problem == 'reverse_clock':
        for record in later[2]: record.update(SeriesTime='135959', InstanceCreationTime='135959')
    if problem == 'different_source':
        for record in later[2]: record['GE_pet_scan_datetime'] = '20230628120100'
    if problem == 'longer_period': early = shortened_reconstruction(observed_frames=3, period=400)
    if problem == 'irregular_cadence':
        for record in early[2]:
            if record['ImageIndex'] > 178: record['AcquisitionDateTime'] = '20230628120012'
    if problem == 'nonzero_delay':
        for record in early[2]: record['GE_pet_acquisition_delay_s'] = 1
    if problem == 'missing_delay': early[2][0].pop('GE_pet_acquisition_delay_s')
    if problem == 'delay_finding': early[3][0].details['checks'].append({'id': 'pre_frame_delay', 'status': 'failed'})
    if problem == 'uncovered_corrected_tail':
        later = reconstruction(404, declared=3, valid=True)
        for record in later[2]:
            if record['ImageIndex'] > 178: record.update(ActualFrameDuration=60000, GE_pet_frame_duration_s=60)
    notes, issues, _ = apply(early, later)
    assert not notes and issues


def test_corrected_matrix_can_keep_the_same_physical_field_of_view():
    early, later = reconstruction(401), reconstruction(404, valid=True)
    for record in early[2]:
        record.update(Rows=128, Columns=128, PixelSpacing=[2.34375, 2.34375])
        record['ImagePositionPatient'][0] = record['ImagePositionPatient'][1] = .5859375
    notes, issues, _ = apply(early, later)
    assert len(notes) == 1 and not issues


def test_reapplication_is_idempotent_and_never_rewrites_original_assessments():
    early, later = reconstruction(401, observed=range(1, 90)), reconstruction(404, valid=True)
    notes, issues, evidence = apply(early, later)
    snapshot = deepcopy((early[0], early[1], later[0], later[1], issues))
    assert suppress_superseded_manual_pet([early[0], later[0]], [early[1], later[1]], issues, evidence) == []
    assert (early[0], early[1], later[0], later[1], issues) == snapshot
    assert len(notes) == 1
