"""Each manual PET family needs its own complete, compliant reconstruction."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucid.completeness import check_completeness
from lucid.inputs import Unit
from lucid.manual_pet import assess_manual_pet
from lucid.models import finding
from lucid.policy import pet_dynamic_family, pet_static_family


def session(tmp_path, *, dated=True):
    root = tmp_path / ('26-10-29.1_3T1' if dated else '8207_10292026')
    return SimpleNamespace(root=root, units=[], series=[], findings=[])


def add_series(state, number, description, *, indices=None, recon_protocol='',
               protocol_status='passed', creator='GEMS_PETD_01', exam='8207_10292026',
               standalone=False, tracer='PI2620'):
    """Supply the lifecycle's upstream completeness and protocol assessments.

    The protocol engine is tested separately; these records model 89 slices
    across two frames without writing thousands of unnecessary pixel fixtures.
    """
    exam = state.root / exam if state.root.name.endswith('_3T1') else state.root
    path = exam / f'{number:03}'
    dynamic = pet_dynamic_family(description)
    family = dynamic or pet_static_family(description)
    count = 178 if dynamic else 89
    indices = list(range(1, count + 1)) if indices is None else list(indices)
    records = []
    for index in indices:
        record = {'path': str(path / f'I{index:04}.dcm'), 'unit_path': str(path),
                  'StudyInstanceUID': '1.2.3', 'SeriesInstanceUID': f'1.2.3.{number}',
                  'SOPInstanceUID': f'1.2.3.{number}.{index}', 'SeriesNumber': number,
                  'SeriesDescription': description, 'Modality': 'PT', 'is_image': True,
                  'Manufacturer': 'GE MEDICAL SYSTEMS', 'InstanceNumber': index,
                  'ImageIndex': index, 'NumberOfSlices': 89, 'NumberOfTimeSlices': 2 if dynamic else 1,
                  'SeriesType': ['DYNAMIC' if dynamic else 'STATIC', 'IMAGE'],
                  'GE_reconstruction_protocol_creator': creator,
                  'GE_reconstruction_protocol_present': recon_protocol is not None,
                  'ImageOrientationPatient': [1, 0, 0, 0, 1, 0],
                  'ImagePositionPatient': [0, 0, (index - 1) % 89], 'PixelSpacing': [1, 1]}
        if tracer is not None:
            record['RadiopharmaceuticalInformationSequence'] = [{'Radiopharmaceutical': tracer}]
        if recon_protocol is not None and creator == 'GEMS_PETD_01':
            record['GE_reconstruction_protocol'] = recon_protocol
        records.append(record)
    issues, numbering = check_completeness(records, str(path))
    state.findings.extend(issues)
    summary = {'exam': str(exam), 'path': str(path), 'study_instance_uid': '1.2.3',
               'series_instance_uid': f'1.2.3.{number}', 'series_number': number,
               'series_description': [description], 'image_objects': len(records),
               'numbering': numbering}
    if family and protocol_status is not None:
        summary['pet_protocol'] = {'status': protocol_status}
        if protocol_status in {'failed', 'not_assessed'}:
            state.findings.append(finding(
                'pet_reconstruction_protocol_mismatch' if protocol_status == 'failed'
                else 'pet_reconstruction_protocol_unavailable',
                'error' if protocol_status == 'failed' else 'not_assessed', path,
                'Reconstruction settings mismatch.' if protocol_status == 'failed'
                else 'Reconstruction settings could not be assessed.'))
    state.series.append(summary)
    state.units.append((Unit(path, str(exam), path.name, standalone=standalone), records, None))
    return summary


def assess(state):
    additional, assessment = assess_manual_pet(state.root, state.units, state.series, state.findings)
    return state.findings + additional, assessment


def codes(items):
    return {item.code for item in items}


def pair(state, *, exam='8207_10292026'):
    return (add_series(state, 401, 'i3_dynamic', exam=exam),
            add_series(state, 402, 'SCAN_dynamic', exam=exam))


@pytest.mark.parametrize('prefix', ['', 'e+1 '])
def test_both_compliant_manual_families_satisfy_exactly_one_exam(tmp_path, prefix):
    state = session(tmp_path)
    add_series(state, 401, prefix + 'i3_dynamic')
    add_series(state, 402, prefix + 'SCAN_dynamic')
    add_series(state, 2, 'STATIC 90-110 MIN', recon_protocol='Automatic',
               protocol_status='not_applicable')
    add_series(state, 5, 'i3_dynamic', recon_protocol='Early FBB',
               protocol_status='not_applicable', exam='8206_10292026')
    findings, assessment = assess(state)
    assert findings == []
    assert assessment['status'] == 'passed'
    assert len(assessment['manual_exams']) == len(assessment['valid_manual_exams']) == 1
    assert assessment['required_profiles'] == ['i3_dynamic', 'scan_dynamic']
    assert {family['status'] for family in assessment['exams'][0]['families']} == {'passed'}


@pytest.mark.parametrize('present,missing', [('i3_dynamic', 'scan_dynamic'), ('SCAN_dynamic', 'i3_dynamic')])
def test_one_complete_family_does_not_substitute_for_the_other(tmp_path, present, missing):
    state = session(tmp_path)
    add_series(state, 401, present)
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert findings[0].details['missing_families'] == [missing]
    assert assessment['status'] == 'failed'
    assert len(assessment['complete_manual_exams']) == 1
    assert assessment['valid_manual_exams'] == []


def test_dated_subject_without_min_marker_still_requires_both_families(tmp_path):
    state = session(tmp_path)
    add_series(state, 2, 'STATIC')
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert findings[0].details['missing_families'] == ['i3_dynamic', 'scan_dynamic']
    assert assessment['status'] == 'failed'


@pytest.mark.parametrize('description', ['STATIC 70-110_MIN', 'Static Emission 90-110 min', 'STATIC_MIN'])
def test_min_trigger_requires_manual_families_for_standalone_exam(tmp_path, description):
    state = session(tmp_path, dated=False)
    add_series(state, 2, description)
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert assessment['min_marker_exams'][0]['exam'] == str(state.root)


def test_exam_without_late_marker_is_not_independently_required(tmp_path):
    state = session(tmp_path, dated=False)
    add_series(state, 2, 'Early STATIC')
    findings, assessment = assess(state)
    assert findings == []
    assert assessment['status'] == 'not_applicable'


def test_only_automatic_outputs_do_not_satisfy_either_manual_family(tmp_path):
    state = session(tmp_path)
    for number, name in [(5, 'i3_dynamic'), (6, 'SCAN_dynamic')]:
        add_series(state, number, name, recon_protocol='Automatic', protocol_status='not_applicable',
                   indices=range(1, 90))
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert findings[0].details['missing_families'] == ['i3_dynamic', 'scan_dynamic']
    assert {candidate['classification'] for candidate in assessment['candidates']} == {'automatic'}


@pytest.mark.parametrize('indices', [range(1, 90), [i for i in range(1, 179) if i != 118]])
def test_incomplete_required_family_annotates_existing_error_without_duplicate(tmp_path, indices):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic')
    add_series(state, 402, 'SCAN_dynamic', indices=indices)
    findings, assessment = assess(state)
    assert len(findings) == 1
    assert findings[0].code in {'pet_index_coverage_incomplete', 'image_number_gaps'}
    assert findings[0].severity == 'error'
    assert findings[0].details['manual_pet_requirement']['unmet_families'] == ['scan_dynamic']
    assert assessment['status'] == 'failed'


def test_unproven_extra_partial_keeps_its_review_and_fails_exact_count(tmp_path):
    state = session(tmp_path)
    pair(state)
    add_series(state, 403, 'SCAN_dynamic', indices=range(1, 90))
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_index_coverage_incomplete', 'manual_pet_reconstruction_multiple'}
    partial = next(item for item in findings if item.code == 'pet_index_coverage_incomplete')
    assert partial.severity == 'review' and 'manual_pet_requirement' not in partial.details
    assert assessment['status'] == 'failed'


def test_full_but_wrong_protocol_stays_image_complete_and_does_not_fulfil_family(tmp_path):
    state = session(tmp_path)
    add_series(state, 404, 'i3_dynamic')
    add_series(state, 402, 'SCAN_dynamic', indices=range(1, 90))
    add_series(state, 405, 'SCAN_dynamic', protocol_status='failed')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_index_coverage_incomplete', 'pet_reconstruction_protocol_mismatch',
                              'manual_pet_reconstruction_multiple'}
    assert next(item for item in findings if item.code == 'pet_index_coverage_incomplete').severity == 'review'
    candidate = next(item for item in assessment['candidates'] if item['series_number'] == 405)
    assert candidate['complete'] and not candidate['valid']
    assert candidate['protocol_status'] == 'failed'
    assert assessment['status'] == 'failed' and assessment['valid_manual_exams'] == []
    assert assessment['exams'][0]['missing_families'] == []
    duplicate = next(item for item in findings if item.code == 'manual_pet_reconstruction_multiple')
    assert duplicate.details['family'] == 'scan_dynamic' and duplicate.details['observed_count'] == 2


def test_unavailable_protocol_does_not_turn_present_family_into_absence(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic')
    add_series(state, 402, 'SCAN_dynamic', protocol_status='not_assessed')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_reconstruction_protocol_unavailable'}
    assert assessment['status'] == 'not_assessed'
    assert assessment['candidates'][1]['complete']
    assert not assessment['candidates'][1]['valid']
    assert assessment['exams'][0]['missing_families'] == []


def test_missing_other_family_and_wrong_protocol_are_distinct_findings(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic', protocol_status='failed')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_reconstruction_protocol_mismatch', 'manual_pet_reconstruction_missing'}
    missing = next(item for item in findings if item.code == 'manual_pet_reconstruction_missing')
    assert missing.details['missing_families'] == ['scan_dynamic']
    assert assessment['status'] == 'failed'


def test_duplicate_manual_profiles_and_multiple_manual_exams_are_separate_errors(tmp_path):
    state = session(tmp_path)
    pair(state)
    add_series(state, 403, 'SCAN_dynamic')
    assert codes(assess(state)[0]) == {'manual_pet_reconstruction_multiple'}
    pair(state, exam='8206_10292026')
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_multiple_exams', 'manual_pet_reconstruction_multiple'}
    assert len(assessment['valid_manual_exams']) == 1
    assert assessment['status'] == 'failed'


def test_empty_dated_subject_cannot_pass_manual_requirement(tmp_path):
    findings, assessment = assess(session(tmp_path))
    assert codes(findings) == {'pet_exam_type_unavailable'}
    assert assessment['status'] == 'not_assessed'
    assert assessment['complete_manual_exams'] == assessment['valid_manual_exams'] == []


@pytest.mark.parametrize('creator', [None, 'WRONG_CREATOR'])
@pytest.mark.parametrize('marker', [True, False])
def test_unknown_creator_does_not_classify_blank_protocol_as_manual(tmp_path, creator, marker):
    state = session(tmp_path)
    add_series(state, 402, 'SCAN_dynamic')
    if marker:
        add_series(state, 2, 'STATIC_MIN')
    add_series(state, 401, 'i3_dynamic', creator=creator, protocol_status='not_assessed')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_reconstruction_protocol_unavailable'}
    assert assessment['status'] == 'not_assessed'
    assert assessment['exams'][0]['missing_families'] == []


def test_unknown_planned_total_cannot_establish_complete_manual(tmp_path):
    state = session(tmp_path)
    pair(state)
    summary = state.series[0]
    summary['numbering'].update(status='not_assessed', expected_count=None)
    state.findings.append(finding('planned_count_unavailable', 'not_assessed', summary['path'],
                                  'Expected count is unavailable.'))
    findings, assessment = assess(state)
    assert codes(findings) == {'planned_count_unavailable'}
    assert assessment['status'] == 'not_assessed'


def test_absent_protocol_with_verified_creator_is_unfilled(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic', recon_protocol=None)
    add_series(state, 402, 'SCAN_dynamic')
    findings, assessment = assess(state)
    assert findings == []
    assert assessment['candidates'][0]['protocol_field_counts'] == {'absent': 178}


def test_isolated_acquisition_reports_session_evidence_unavailable(tmp_path):
    state = session(tmp_path, dated=False)
    summary = add_series(state, 401, 'i3_dynamic', standalone=True)
    state.root = Path(summary['path'])
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_session_unavailable'}
    assert assessment['status'] == 'not_assessed'


def test_protocol_assessment_missing_cannot_silently_pass_complete_images(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic')
    add_series(state, 402, 'SCAN_dynamic', protocol_status=None)
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_unverified'}
    assert assessment['status'] == 'not_assessed'


def test_pixel_integrity_failure_blocks_valid_manual_without_duplicate_absence(tmp_path):
    state = session(tmp_path)
    first, _ = pair(state)
    state.findings.append(finding('pixel_length_mismatch', 'error', first['path'] + '/I0001.dcm',
                                  'Pixel data length is inconsistent.'))
    findings, assessment = assess(state)
    assert codes(findings) == {'pixel_length_mismatch'}
    assert not assessment['candidates'][0]['complete']
    assert assessment['status'] == 'failed'


def test_cross_folder_conflicting_sop_invalidates_affected_manual_family(tmp_path):
    state = session(tmp_path)
    first, _ = pair(state)
    conflict = finding('conflicting_sop_pixels', 'error', str(state.root / '8207_10292026/003'),
                       'One SOP has conflicting pixels.', files=[first['path'] + '/I0001.dcm'])
    state.findings.append(conflict)
    findings, assessment = assess(state)
    assert codes(findings) == {'conflicting_sop_pixels'}
    assert conflict.details['manual_pet_requirement']['unmet_families'] == ['i3_dynamic']
    assert assessment['status'] == 'failed'


def test_derivative_error_does_not_reclassify_valid_manual_dicoms(tmp_path):
    state = session(tmp_path)
    first, _ = pair(state)
    derivative = finding('DERIVATIVE_NIFTI_MISSING', 'error', first['path'], 'NIfTI is absent.')
    state.findings.append(derivative)
    findings, assessment = assess(state)
    assert codes(findings) == {'DERIVATIVE_NIFTI_MISSING'}
    assert 'manual_pet_requirement' not in derivative.details
    assert assessment['status'] == 'passed'


def test_unverified_other_exam_leaves_exactly_one_manual_exam_unassessed(tmp_path):
    state = session(tmp_path)
    pair(state)
    add_series(state, 5, 'i3_dynamic', creator=None, protocol_status='not_assessed', exam='8206_10292026')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_reconstruction_protocol_unavailable'}
    assert len(findings) == 1
    assert assessment['status'] == 'not_assessed'
    assert len(assessment['valid_manual_exams']) == 1
    assert assessment['unverified_manual_exams'] == [str(state.root / '8206_10292026')]
    assert findings[0].details['manual_pet_exam_count_requirement']['known_manual_exams'] == [str(state.root / '8207_10292026')]
    assert all(family['status'] == 'passed' for family in assessment['exams'][0]['families'])


@pytest.mark.parametrize('z_mode,expected_status,expected_code', [
    (2, 'passed', None),
    (0, 'failed', 'pet_reconstruction_protocol_mismatch'),
    (None, 'not_assessed', 'pet_reconstruction_protocol_unavailable'),
])
def test_real_protocol_engine_findings_reach_manual_family_assessment(tmp_path, z_mode, expected_status, expected_code):
    from lucid.policy import completeness_allowlist
    from lucid.validator import _exam_checks
    from test_pet_protocol import protocol_records

    state = session(tmp_path)
    exam = str(state.root / '8207_10292026')
    for number, family in [(401, 'i3_dynamic'), (402, 'scan_dynamic')]:
        path = Path(exam) / str(number)
        records = protocol_records(family, frames=1)
        for index, record in enumerate(records, 1):
            record['RadiopharmaceuticalInformationSequence'][0]['Radiopharmaceutical'] = 'PI2620'
            if family == 'i3_dynamic':
                record['GE_pet_z_filter'] = z_mode
            record.update(path=str(path / f'I{index:04}.dcm'), unit_path=str(path),
                          StudyInstanceUID='1.2.3', SeriesInstanceUID=f'1.2.3.{number}',
                          SOPInstanceUID=f'1.2.3.{number}.{index}', SeriesNumber=number)
        state.units.append((Unit(path, exam, path.name), records, None))
    state.findings, state.series = _exam_checks(state.units, 'server', completeness_allowlist())
    findings, assessment = assess(state)
    assert codes(findings) == ({expected_code} if expected_code else set())
    assert 'manual_pet_reconstruction_missing' not in codes(findings)
    assert [candidate['complete'] for candidate in assessment['candidates']] == [True, True]
    assert [candidate['protocol_status'] for candidate in assessment['candidates']] == [expected_status, 'passed']
    assert assessment['status'] == expected_status
    assert assessment['valid_manual_exams'] == ([exam] if expected_status == 'passed' else [])


def test_non_pet_name_match_cannot_supply_an_unverified_manual_family(tmp_path):
    state = session(tmp_path)
    add_series(state, 401, 'i3_dynamic')
    for record in state.units[0][1]:
        record['Modality'] = 'MR'
    findings, assessment = assess(state)
    assert assessment['candidates'] == []
    assert findings == []
    assert assessment['status'] == 'not_applicable' and assessment['reason'] == 'mr_only'


def test_full_exam_without_min_marker_requires_both_families_when_manual_output_exists(tmp_path):
    state = session(tmp_path, dated=False)
    add_series(state, 401, 'i3_dynamic')
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_reconstruction_missing'}
    assert findings[0].details['missing_families'] == ['scan_dynamic']
    assert assessment['scope'] == 'exam' and assessment['status'] == 'failed'
    assert assessment['min_marker_exams'] == []


def test_full_exam_without_min_marker_passes_with_both_manual_families(tmp_path):
    state = session(tmp_path, dated=False)
    pair(state)
    findings, assessment = assess(state)
    assert findings == []
    assert assessment['scope'] == 'exam' and assessment['status'] == 'passed'
    assert assessment['valid_manual_exams'] == [str(state.root)]


def test_early_exam_without_min_and_only_automatic_output_is_not_required(tmp_path):
    state = session(tmp_path, dated=False)
    add_series(state, 5, 'i3_dynamic', recon_protocol='Automatic', protocol_status='not_applicable')
    findings, assessment = assess(state)
    assert findings == []
    assert assessment['status'] == 'not_applicable'
    assert assessment['manual_exams'] == []


def test_early_exam_without_min_and_only_unverified_output_does_not_invent_absence(tmp_path):
    state = session(tmp_path, dated=False)
    add_series(state, 5, 'i3_dynamic', creator=None, protocol_status='not_assessed')
    findings, assessment = assess(state)
    assert codes(findings) == {'pet_reconstruction_protocol_unavailable'}
    assert assessment['status'] == 'not_applicable'
    assert assessment['manual_exams'] == []
