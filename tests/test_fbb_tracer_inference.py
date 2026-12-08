"""Corroborated FBB inference does not waive explicit tracer metadata."""
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from lucid.manual_pet import _infer_fbb_late
from lucid.models import finding
from test_manual_pet import add_series, assess, codes, session


def late_case(tmp_path, *, elapsed=5416, families=('i3_dynamic', 'SCAN_dynamic'),
              tracer='Other', automatic_static=False):
    state = session(tmp_path)
    for number, family in enumerate(families, 401):
        add_series(state, number, family, tracer=tracer)
    summary = add_series(state, 403, 'STATIC 90-110 MIN', tracer=tracer,
                         recon_protocol='Automatic' if automatic_static else '',
                         protocol_status='not_applicable' if automatic_static else 'passed')
    records = state.units[-1][1]
    injection = datetime(2023, 8, 23, 11, 55)
    scan = injection+timedelta(seconds=3916)
    delay = elapsed-3916
    start = scan+timedelta(seconds=delay, microseconds=596668)
    for record in records:
        record.update(GE_pet_scan_datetime=scan.strftime('%Y%m%d%H%M%S.%f'),
                      GE_pet_acquisition_start=start.strftime('%Y%m%d%H%M%S.%f'),
                      GE_pet_acquisition_delay_s=delay)
        record['RadiopharmaceuticalInformationSequence'] = [{
            'Radiopharmaceutical': tracer,
            'RadiopharmaceuticalCodeSequence': [{'CodeMeaning': tracer,
                'CodeValue': 'UNKNOWN', 'CodingSchemeDesignator': 'UNKNOWN'}],
            'RadiopharmaceuticalStartDateTime': injection.strftime('%Y%m%d%H%M%S.%f'),
            'RadiopharmaceuticalStartTime': injection.strftime('%H%M%S.%f')}]
    return state, records, summary


def all_records(state):
    return [record for _, records, _ in state.units for record in records]


def test_5745_shape_infers_fbb_but_requires_explicit_metadata(tmp_path):
    state, records, _ = late_case(tmp_path)
    before = deepcopy(records)
    findings, assessment = assess(state)
    assert codes(findings) == {'manual_pet_tracer_unavailable'}
    assert len(findings) == 1 and findings[0].severity == 'error'
    assert findings[0].details == {'tracer_names': ['Other'],
                                 'tracer_basis': 'late_static_timing_heuristic', 'inferred_tracer': 'fbb'}
    assert assessment['status'] == 'failed' and assessment['valid_manual_exams'] == []
    exam = assessment['exams'][0]
    assert exam['tracer'] == 'fbb' and exam['tracer_names'] == ['Other']
    assert exam['tracer_basis'] == 'late_static_timing_heuristic'
    assert {family['family'] for family in exam['families']} == {'i3_dynamic', 'scan_dynamic', 'static'}
    assert {family['status'] for family in exam['families']} == {'passed'}
    assert exam['status'] == 'failed' and findings[0].path == exam['exam']
    proof = exam['tracer_inference']['supporting_static_series'][0]
    assert proof['calculated_static_start_after_injection_s'] == 5416
    assert proof['entered_delay_s'] == 1500 and proof['clock_residual_s'] == pytest.approx(.596668)
    assert assessment['informational_notes'][0]['code'] == 'fbb_late_tracer_inferred'
    assert records == before


@pytest.mark.parametrize('elapsed,accepted', [(5400, True), (6000, True),
                                            (5399.999, False), (6000.001, False)])
def test_timing_window_is_inclusive_and_does_not_infer_pi_outside_it(tmp_path, elapsed, accepted):
    state, records, _ = late_case(tmp_path, elapsed=elapsed)
    proof = _infer_fbb_late(all_records(state))
    assert bool(proof) is accepted
    findings, assessment = assess(state)
    assert assessment['exams'][0]['tracer'] == 'fbb'  # Outside: existing weaker description inference.
    assert next(f for f in findings if f.code == 'manual_pet_tracer_unavailable').severity == 'error'
    assert assessment['status'] == 'failed'
    if accepted:
        assert assessment['exams'][0]['tracer_basis'] == 'late_static_timing_heuristic'
    else:
        assert assessment['exams'][0]['tracer_basis'] == 'late_interval_description'


@pytest.mark.parametrize('problem', ['missing_injection', 'bad_injection', 'missing_scan', 'bad_scan',
                                  'missing_output_time', 'bad_output_time', 'negative_delay',
                                  'missing_delay', 'boolean_delay', 'nonfinite_delay',
                                  'clock_disagreement', 'mixed_timezone', 'nonconstant_source',
                                  'missing_other_on_one_image', 'wrong_creator', 'wrong_manufacturer',
                                  'missing_series_uid', 'unsupported_static_description'])
def test_incomplete_inconsistent_or_unsupported_evidence_cannot_confirm_tracer(tmp_path, problem):
    state, records, _ = late_case(tmp_path)
    first = records[0]
    if problem == 'missing_injection':
        del first['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartDateTime']
    elif problem == 'bad_injection':
        first['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartDateTime'] = '20230823'
    elif problem == 'missing_scan':
        del first['GE_pet_scan_datetime']
    elif problem == 'bad_scan':
        first['GE_pet_scan_datetime'] = 'bad date'
    elif problem == 'missing_output_time':
        del first['GE_pet_acquisition_start']
    elif problem == 'bad_output_time':
        first['GE_pet_acquisition_start'] = '20230823'
    elif problem == 'negative_delay':
        first['GE_pet_acquisition_delay_s'] = -1
    elif problem == 'missing_delay':
        del first['GE_pet_acquisition_delay_s']
    elif problem == 'boolean_delay':
        first['GE_pet_acquisition_delay_s'] = True
    elif problem == 'nonfinite_delay':
        first['GE_pet_acquisition_delay_s'] = float('inf')
    elif problem == 'clock_disagreement':
        for record in records:
            record['GE_pet_acquisition_start'] = '20230823132518.000000'
    elif problem == 'mixed_timezone':
        for record in records:
            record['GE_pet_scan_datetime'] += '+0000'
    elif problem == 'nonconstant_source':
        first['GE_pet_scan_datetime'] = '20230823130017.000000'
        first['GE_pet_acquisition_start'] = '20230823132517.596668'
    elif problem == 'missing_other_on_one_image':
        del first['RadiopharmaceuticalInformationSequence'][0]['Radiopharmaceutical']
    elif problem == 'wrong_creator':
        first['GE_reconstruction_protocol_creator'] = 'UNKNOWN'
    elif problem == 'wrong_manufacturer':
        first['Manufacturer'] = 'SIEMENS'
    elif problem == 'missing_series_uid':
        for record in records:
            del record['SeriesInstanceUID']
    elif problem == 'unsupported_static_description':
        for record in records:
            record['SeriesDescription'] = 'STATIC 90-110 MIN MoCo'
    assert _infer_fbb_late(all_records(state)) is None


def test_compatible_timezone_offsets_and_one_second_clock_tolerance(tmp_path):
    state, records, _ = late_case(tmp_path)
    for record in records:
        record['GE_pet_scan_datetime'] += '+0100'
        record['GE_pet_acquisition_start'] = '20230823132517.000000+0100'
        record['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartDateTime'] += '+0100'
    assert _infer_fbb_late(all_records(state)) is not None
    for record in records:
        record['GE_pet_acquisition_start'] = '20230823132517.000001+0100'
    assert _infer_fbb_late(all_records(state)) is None


@pytest.mark.parametrize('tracer', ['Florbetaben', 'PI2620', 'FDG'])
@pytest.mark.parametrize('field', ['Radiopharmaceutical', 'CodeMeaning'])
def test_explicit_or_other_named_tracer_is_never_overridden(tmp_path, tracer, field):
    state, records, _ = late_case(tmp_path)
    item = ({'Radiopharmaceutical': tracer} if field == 'Radiopharmaceutical' else
            {'Radiopharmaceutical': 'Other', 'RadiopharmaceuticalCodeSequence': [{'CodeMeaning': tracer}]})
    state.units[0][1][0]['RadiopharmaceuticalInformationSequence'] = [item]
    assert _infer_fbb_late(all_records(state)) is None
    findings, assessment = assess(state)
    assert assessment['exams'][0]['tracer_basis'] != 'late_static_timing_heuristic'
    if tracer == 'PI2620':
        assert 'manual_pet_static_prohibited' in codes(findings)


def test_conflicting_explicit_tracers_stay_conflicting(tmp_path):
    state, records, _ = late_case(tmp_path)
    state.units[0][1][0]['RadiopharmaceuticalInformationSequence'] = [{'Radiopharmaceutical': 'Florbetaben'}]
    state.units[1][1][0]['RadiopharmaceuticalInformationSequence'] = [{'Radiopharmaceutical': 'PI2620'}]
    assert _infer_fbb_late(all_records(state)) is None
    findings, assessment = assess(state)
    assert assessment['exams'][0]['tracer'] == 'conflicting'
    assert 'pet_tracer_conflict' in codes(findings)


@pytest.mark.parametrize('families,missing', [(('i3_dynamic',), ['scan_dynamic']),
                                           (('SCAN_dynamic',), ['i3_dynamic']),
                                           ((), ['i3_dynamic', 'scan_dynamic'])])
def test_inference_still_reports_each_missing_dynamic_family(tmp_path, families, missing):
    state, _, _ = late_case(tmp_path, families=families)
    findings, assessment = assess(state)
    assert assessment['exams'][0]['tracer_basis'] == 'late_static_timing_heuristic'
    absent = next(f for f in findings if f.code == 'manual_pet_reconstruction_missing')
    assert absent.details['missing_families'] == missing
    assert next(f for f in findings if f.code == 'manual_pet_tracer_unavailable').severity == 'error'
    assert assessment['status'] == 'failed'


def test_automatic_static_timing_does_not_substitute_for_missing_manual_static(tmp_path):
    state, _, _ = late_case(tmp_path, automatic_static=True)
    findings, assessment = assess(state)
    assert assessment['exams'][0]['tracer_basis'] == 'late_static_timing_heuristic'
    assert next(f for f in findings if f.code == 'manual_pet_reconstruction_missing').details['missing_families'] == ['static']


@pytest.mark.parametrize('problem', ['corruption', 'incomplete', 'wrong_protocol'])
def test_tracer_inference_preserves_existing_output_problems(tmp_path, problem):
    state, _, summary = late_case(tmp_path)
    if problem == 'corruption':
        state.findings.append(finding('embedded_dicom_header', 'error', summary['path']+'/I0001.dcm', 'Corrupt pixels'))
    elif problem == 'incomplete':
        summary['numbering'].update(status='needs_review', unique_dicom_objects=88, coverage_missing_count=1)
        state.findings.append(finding('pet_index_coverage_incomplete', 'review', summary['path'], 'Missing image'))
    else:
        summary['pet_protocol']['status'] = 'failed'
        state.findings.append(finding('pet_reconstruction_protocol_mismatch', 'error', summary['path'], 'Wrong setting'))
    code = state.findings[0].code
    findings, assessment = assess(state)
    assert code in codes(findings) and assessment['status'] == 'failed'
    assert assessment['exams'][0]['tracer_basis'] == 'late_static_timing_heuristic'
