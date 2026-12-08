"""Manual reconstruction settings are independent of declared file counts."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from lucid.pet_protocol import check_pet_protocol
from lucid.policy import pet_static_family


def protocol_records(family='scan_dynamic', frames=2, start=None):
    scan = family == 'scan_dynamic'
    matrix, fov = (192, 256.0) if scan else (256, 300.0)
    base = {'is_image': True, 'Modality': 'PT', 'Manufacturer': 'GE MEDICAL SYSTEMS',
            'SoftwareVersions': 'SIGNA_LX1.MP1.3_R03_138',
            'SeriesDescription': 'SCAN_dynamic' if scan else 'i3_dynamic',
            'GE_reconstruction_protocol_creator': 'GEMS_PETD_01',
            'GE_reconstruction_protocol_present': True, 'GE_reconstruction_protocol': '',
            'ReconstructionMethod': 'VPHD' if scan else 'VPFX-S',
            'Rows': matrix, 'Columns': matrix, 'ReconstructionDiameter': fov,
            'PixelSpacing': [fov / matrix] * 2, 'GE_pet_reconstruction_fov_cm': fov / 10,
            'GE_pet_iterations': 4 if scan else 3, 'GE_pet_subsets': 16 if scan else 28,
            'GE_pet_post_filter': 0 if scan else 1, 'GE_pet_post_filter_parameter': 0 if scan else 4,
            'GE_pet_z_filter': 0 if scan else 2, 'GE_pet_z_filter_parameter': 0 if scan else 4,
            'GE_pet_3d_filter': 0, 'GE_pet_3d_filter_cutoff': 0, 'GE_pet_3d_filter_order': 0,
            'AttenuationCorrectionMethod': 'measured,, 0.000000 cm-1, attenuation smooth',
            'CorrectedImage': ['DECY', 'ATTN', 'SCAT', 'DTIM', 'RANSNG', 'DCAL', 'SLSENS', 'NORM'],
            'GE_pet_truncation_completion': 'NO', 'GE_pet_truncation_completion_vr': 'CS',
            'GE_pet_mrac_acquisition_types': [{'key': 'HEAD', 'indicator': 'ZTEAC'}],
            'GE_pet_mrac_segmentation_types': [{'key': 'HEAD', 'indicator': 'ZTE'}],
            'RadiopharmaceuticalInformationSequence': [
                {'RadiopharmaceuticalStartTime': '112100.00',
                 'RadiopharmaceuticalStartDateTime': '20260415112100.00'}],
            'SeriesType': ['DYNAMIC', 'IMAGE'], 'NumberOfSlices': 89, 'NumberOfTimeSlices': frames,
            'ActualFrameDuration': 300000, 'GE_pet_frame_duration_s': 300,
            'GE_pet_acquisition_delay_s': 0, 'GE_pet_mrac_shift_left_mm': 0,
            'GE_pet_mrac_shift_posterior_mm': 0, 'GE_pet_mrac_shift_superior_mm': 0,
            'Units': 'BQML', 'DoseCalibrationFactor': .002,
            'GE_pet_wellcounter_calibration_uid': '1.2.3.4', 'GE_pet_normalization_calibration_uid': '1.2.3.5',
            'RandomsCorrectionMethod': 'SING', 'ScatterCorrectionMethod': 'Model Based',
            'ImageOrientationPatient': [1, 0, 0, 0, 1, 0]}
    result = []
    start = start or datetime(2026, 4, 15, 12, 31, 58)
    for frame in range(frames):
        time = start + timedelta(seconds=300 * frame)
        for plane in range(89):
            index = frame * 89 + plane + 1
            result.append({**deepcopy(base), 'path': f'/exam/402/I{index:04}.dcm',
                           'ImageIndex': index, 'InstanceNumber': index,
                           'SOPInstanceUID': f'1.2.3.6.{index}',
                           'ImagePositionPatient': [0, 0, plane * 2.78],
                           'AcquisitionDate': time.strftime('%Y%m%d'),
                           'AcquisitionTime': time.strftime('%H%M%S'),
                           'FrameReferenceTime': frame * 300000})
    return result


def assess(records):
    findings, assessment = check_pet_protocol(records, '/exam/402')
    return findings, assessment, {item['id']: item for item in assessment['checks']}


def changed(key, value, *, family='scan_dynamic'):
    records = protocol_records(family)
    for record in records:
        record[key] = deepcopy(value)
    return records


def static_records(description='STATIC 90-110 MIN'):
    records = protocol_records('i3_dynamic', frames=1)
    for record in records:
        del record['NumberOfTimeSlices']
        record['RadiopharmaceuticalInformationSequence'][0].update(
            RadiopharmaceuticalStartTime='110100.00',
            RadiopharmaceuticalStartDateTime='20260415110100.00')
        record.update(SeriesDescription=description, SeriesType=['STATIC', 'IMAGE'],
                      ActualFrameDuration=1200000, GE_pet_frame_duration_s=1200,
                      GE_pet_acquisition_delay_s=1200.25,
                      GE_pet_scan_datetime='20260415121200.125',
                      GE_pet_acquisition_start='20260415123200.375',
                      AcquisitionDateTime='20260415123200.375')
    return records


@pytest.mark.parametrize('description', ['STATIC 90-110 MIN', 'STATIC 90-110',
                                       'e+1 STATIC 90-110 MIN', ' static_90-110_min '])
def test_valid_manual_static_uses_one_twenty_minute_volume_and_variable_delay(description):
    assert pet_static_family(description) == 'static'
    findings, assessment, checks = assess(static_records(description))
    assert findings == [] and assessment['status'] == 'passed'
    assert assessment['profile'] == 'static'
    assert checks['reconstruction_method']['expected'] == 'VPFX-S'
    assert checks['static_noncardiac']['status'] == checks['observed_static_volumes']['status'] == 'passed'
    assert checks['static_volume_count']['status'] == 'not_applicable'
    assert 'NumberOfTimeSlices is absent' in checks['static_volume_count']['reason']
    assert checks['frame_duration']['status'] == checks['pre_frame_delay']['status'] == 'passed'
    assert checks['observed_slices_per_volume']['frames'][0]['distinct_planes'] == 89
    assert checks['frame_schedule_contiguous']['status'] == 'not_applicable'
    assert any('REDCap' in limitation for limitation in assessment['limitations'])


@pytest.mark.parametrize('description', ['STATIC 70-110 MIN', 'STATIC 90-110 MIN MoCo',
                                       'STATIC 90-110 MIN extra', 'STATIC90-110MIN'])
def test_other_static_descriptions_are_not_manual_protocol_targets(description):
    assert pet_static_family(description) is None
    findings, assessment, _ = assess(static_records(description))
    assert findings == [] and assessment['status'] == 'not_applicable'


@pytest.mark.parametrize('key,value,check', [
    ('ReconstructionMethod', 'VPFX', 'reconstruction_method'),
    ('Rows', 192, 'matrix'),
    ('ReconstructionDiameter', 256, 'reconstruction_fov_mm'),
    ('GE_pet_iterations', 4, 'iterations'),
    ('GE_pet_subsets', 16, 'subsets'),
    ('GE_pet_post_filter', 0, 'post_filter_mode'),
    ('GE_pet_post_filter_parameter', 0, 'post_filter_parameter'),
    ('GE_pet_z_filter', 0, 'z_filter'),
    ('GE_pet_z_filter_parameter', 0, 'z_filter'),
    ('NumberOfSlices', 88, 'declared_slices_per_volume'),
    ('NumberOfTimeSlices', 2, 'static_volume_count'),
    ('SeriesType', ['DYNAMIC', 'IMAGE'], 'static_noncardiac'),
    ('NumberOfRRIntervals', 2, 'static_noncardiac'),
    ('ActualFrameDuration', 300000, 'frame_duration'),
    ('GE_pet_frame_duration_s', 300, 'frame_duration'),
    ('GE_pet_acquisition_delay_s', -1, 'pre_frame_delay'),
    ('GE_pet_acquisition_delay_s', 1202, 'pre_frame_delay'),
    ('GE_pet_acquisition_start', '20260415123202.375', 'pre_frame_delay'),
    ('GE_pet_scan_datetime', '20260415121158.125', 'pre_frame_delay'),
])
def test_wrong_static_setting_on_one_image_is_a_protocol_error(key, value, check):
    records = static_records()
    if key == 'NumberOfTimeSlices':
        for record in records:
            record[key] = 1
    records[-1][key] = value
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'failed'
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_reconstruction_protocol_mismatch', 'error')]
    assert checks[check]['mismatching_images'] == 1
    assert checks[check]['matching_images'] == len(records) - 1


def test_static_optional_volume_declaration_is_verified_when_present():
    records = static_records()
    for record in records:
        record['NumberOfTimeSlices'] = 1
    findings, assessment, checks = assess(records)
    assert findings == [] and assessment['status'] == 'passed'
    assert checks['static_volume_count']['status'] == 'passed'
    assert checks['static_volume_count']['matching_images'] == 89


def test_static_mixed_present_and_missing_volume_declarations_remain_visible():
    records = static_records()
    for record in records[:-1]:
        record['NumberOfTimeSlices'] = 1
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['static_volume_count']['matching_images'] == 88
    assert checks['static_volume_count']['unassessed_images'] == 1


@pytest.mark.parametrize('key,value', [
    (key, value)
    for key in ['GE_pet_acquisition_delay_s', 'GE_pet_acquisition_start', 'GE_pet_scan_datetime']
    for value in [None, 'unreadable', 'missing']
] + [
    (key, value)
    for key in ['GE_pet_acquisition_start', 'GE_pet_scan_datetime']
    for value in ['202604151101', '2026041511', '20260415110100.']
])
def test_static_delay_needs_readable_delay_and_both_source_timestamps(key, value):
    records = static_records()
    if value == 'missing':
        del records[-1][key]
    else:
        records[-1][key] = value
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['pre_frame_delay']['unassessed_images'] == 1


@pytest.mark.parametrize('injection,scan,start,delay', [
    ('20260415224900', '20260415235900.125', '20260416001900.375', 1200.25),
    ('20260415110100-0700', '20260415121200.125-0700', '20260415133200.375-0600', 1200.25),
    ('20260415110100', '20260415121200.125', '20260415123200.375', 1199.25),
    ('20260415110100', '20260415121200.125', '20260415123200.375', 1201.25),
])
def test_static_delay_handles_midnight_offsets_and_one_second_tolerance(injection, scan, start, delay):
    records = static_records()
    for record in records:
        record.update(GE_pet_scan_datetime=scan, GE_pet_acquisition_start=start,
                      GE_pet_acquisition_delay_s=delay)
        record['RadiopharmaceuticalInformationSequence'][0].update(
            RadiopharmaceuticalStartDateTime=injection,
            RadiopharmaceuticalStartTime=injection[8:14])
    findings, assessment, checks = assess(records)
    assert findings == [] and assessment['status'] == 'passed'
    assert checks['pre_frame_delay']['status'] == 'passed'


def test_static_delay_mixed_timezone_evidence_is_unassessed():
    records = static_records()
    records[-1]['GE_pet_scan_datetime'] += '-0700'
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['pre_frame_delay']['unassessed_images'] == 1


@pytest.mark.parametrize('source_seconds,delay,status', [
    (70 * 60, 20 * 60, 'passed'),
    (90 * 60, 0, 'passed'),
    (70 * 60, 0, 'failed'),
    (40 * 60, 50 * 60, 'passed'),
    (30 * 60, 50 * 60, 'failed'),
    (70 * 60, 20 * 60 - .001, 'failed'),
    (70 * 60, 20 * 60 + .001, 'passed'),
    (80 * 60, 10 * 60, 'passed'),
    (90 * 60, 60 * 60, 'passed'),
    (100 * 60, -1, 'failed'),
])
def test_static_delay_targets_at_least_ninety_minutes_after_injection(source_seconds, delay, status):
    records = static_records()
    scan = datetime(2026, 4, 15, 12, 12)
    injection = scan - timedelta(seconds=source_seconds)
    targets = records if status == 'passed' else records[-1:]
    for record in targets:
        record.update(GE_pet_acquisition_delay_s=delay,
                      GE_pet_scan_datetime=scan.strftime('%Y%m%d%H%M%S.%f'),
                      GE_pet_acquisition_start=(scan + timedelta(seconds=delay)).strftime('%Y%m%d%H%M%S.%f'))
        record['RadiopharmaceuticalInformationSequence'][0].update(
            RadiopharmaceuticalStartDateTime=injection.strftime('%Y%m%d%H%M%S.%f'),
            RadiopharmaceuticalStartTime=injection.strftime('%H%M%S.%f'))
    findings, assessment, checks = assess(records)
    assert assessment['status'] == status
    if status == 'passed':
        assert findings == []
    else:
        assert [(item.code, item.severity) for item in findings] == [
            ('pet_reconstruction_protocol_mismatch', 'error')]
        assert [item['id'] for item in findings[0].details['checks']] == ['pre_frame_delay']
        assert checks['pre_frame_delay']['mismatching_images'] == 1


@pytest.mark.parametrize('delay', [900, 1500, 3000])
def test_static_post_injection_window_still_requires_clock_agreement(delay):
    records = static_records()
    scan = datetime(2026, 4, 15, 12, 12)
    for record in records:
        record.update(GE_pet_acquisition_delay_s=delay,
                      GE_pet_scan_datetime=scan.strftime('%Y%m%d%H%M%S'),
                      GE_pet_acquisition_start=(scan + timedelta(seconds=delay + 2)).strftime('%Y%m%d%H%M%S'))
        record['RadiopharmaceuticalInformationSequence'][0].update(
            RadiopharmaceuticalStartDateTime='20260415104200',
            RadiopharmaceuticalStartTime='104200')
    findings, _, checks = assess(records)
    assert checks['pre_frame_delay']['status'] == 'failed'
    assert [item['id'] for item in findings[0].details['checks']] == ['pre_frame_delay']


def test_static_injection_time_on_each_image_changes_the_timing_assessment():
    records = static_records()
    records[-1]['RadiopharmaceuticalInformationSequence'][0].update(
        RadiopharmaceuticalStartDateTime='20260415110300',
        RadiopharmaceuticalStartTime='110300')
    findings, _, checks = assess(records)
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_reconstruction_protocol_mismatch', 'error')]
    assert checks['pre_frame_delay']['mismatching_images'] == 1
    assert checks['pre_frame_delay']['matching_images'] == 88


@pytest.mark.parametrize('injection', [None, '', 'unreadable', 'missing', '202604151101', '2026041511'])
def test_static_delay_needs_a_readable_dated_injection_anchor(injection):
    records = static_records()
    item = records[-1]['RadiopharmaceuticalInformationSequence'][0]
    if injection == 'missing':
        del item['RadiopharmaceuticalStartDateTime']
    else:
        item['RadiopharmaceuticalStartDateTime'] = injection
    findings, _, checks = assess(records)
    assert any(item.code == 'pet_reconstruction_protocol_unavailable' for item in findings)
    assert checks['pre_frame_delay']['unassessed_images'] == 1
    assert checks['pre_frame_delay']['matching_images'] == 88


def test_static_delay_cannot_choose_between_distinct_recorded_injections():
    records = static_records()
    records[-1]['RadiopharmaceuticalInformationSequence'].append({
        'RadiopharmaceuticalStartDateTime': '20260415110300',
        'RadiopharmaceuticalStartTime': '110300'})
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['pre_frame_delay']['unassessed_images'] == 1


def test_static_delay_accepts_repeated_unambiguous_injection_timestamp():
    records = static_records()
    records[-1]['RadiopharmaceuticalInformationSequence'] *= 2
    assert assess(records)[0] == []


def test_static_delay_cannot_mix_aware_injection_and_naive_source_clocks():
    records = static_records()
    records[-1]['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartDateTime'] += '-0700'
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['pre_frame_delay']['unassessed_images'] == 1


@pytest.mark.parametrize('missing', ['ActualFrameDuration', 'GE_pet_frame_duration_s'])
def test_either_static_duration_source_can_establish_twenty_minutes(missing):
    records = static_records()
    for record in records:
        del record[missing]
    findings, assessment, checks = assess(records)
    assert findings == [] and assessment['status'] == 'passed'
    assert checks['frame_duration']['status'] == 'passed'


def test_static_cannot_contain_a_second_observed_volume():
    records = static_records()
    for record in deepcopy(records):
        record['ImageIndex'] += 89
        record['InstanceNumber'] += 89
        records.append(record)
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'failed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_mismatch']
    assert checks['observed_static_volumes']['status'] == 'failed'
    assert checks['frame_schedule_contiguous']['status'] == 'not_applicable'


def test_automatic_static_excludes_manual_protocol_and_completeness_checks():
    from lucid.completeness import check_completeness

    records = [record for record in static_records() if record['ImageIndex'] != 45]
    for record in records:
        record['GE_reconstruction_protocol'] = 'Automatic protocol'
    findings, assessment, checks = assess(records)
    assert findings == [] and assessment['status'] == 'not_applicable' and checks == {}
    assert assessment['reason'] == 'automatic_pet_reconstruction'
    findings, summary = check_completeness(records, '/exam/402')
    assert findings == [] and summary['status'] == 'excluded'
    assert summary['expected_count'] == 89 and summary['coverage_missing_count'] == 1
    assert summary['completeness_exclusion']['reason'] == 'automatic_pet_reconstruction'
    assert summary['suppressed_completeness_findings'][0]['code'] == 'pet_index_coverage_incomplete'


@pytest.mark.parametrize('field,value', [('GE_reconstruction_protocol_creator', 'UNKNOWN'),
                                       ('GE_reconstruction_protocol', ''),
                                       ('GE_reconstruction_protocol', 'Different protocol')])
def test_automatic_static_requires_verified_uniform_populated_protocol(field, value):
    records = static_records()
    for record in records:
        record['GE_reconstruction_protocol'] = 'Automatic protocol'
    records[-1][field] = value
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert list(checks) == ['manual_classification']


@pytest.mark.parametrize('frames', [1, 2, 5, 8, 9])
def test_valid_scan_has_no_fixed_eight_frame_requirement(frames):
    findings, assessment, checks = assess(protocol_records(frames=frames))
    assert findings == []
    assert assessment['status'] == 'passed'
    assert checks['z_filter']['expected'] == {'mode': 'None', 'flag': 0, 'ratio': 0.0}
    assert checks['observed_slices_per_volume']['status'] == 'passed'
    assert len(checks['observed_slices_per_volume']['frames']) == frames


def test_i3_approved_post_filter_and_standard_z_filter_pairs_pass():
    findings, assessment, checks = assess(protocol_records('i3_dynamic'))
    assert findings == []
    assert assessment['status'] == 'passed'
    assert checks['z_filter']['status'] == 'passed'
    assert checks['z_filter']['expected'] == {'mode': 'Standard', 'flag': 2, 'ratio': 4.0}
    assert not any('enum mapping' in item for item in assessment['limitations'])
    assert checks['post_filter_mode']['status'] == checks['post_filter_parameter']['status'] == 'passed'


@pytest.mark.parametrize('family,key,value,check', [
    ('i3_dynamic', 'GE_pet_post_filter', value, 'post_filter_mode')
    for value in (0, 2, 99, -1, .5, 1.000001)
] + [
    ('i3_dynamic', 'GE_pet_post_filter_parameter', 3.0, 'post_filter_parameter'),
    ('i3_dynamic', 'GE_pet_z_filter', 2.000001, 'z_filter'),
    ('i3_dynamic', 'GE_pet_z_filter_parameter', 6.0, 'z_filter'),
    ('scan_dynamic', 'GE_pet_post_filter', .000001, 'post_filter_mode'),
    ('scan_dynamic', 'GE_pet_post_filter_parameter', 3.0, 'post_filter_parameter'),
    ('scan_dynamic', 'GE_pet_z_filter', .000001, 'z_filter'),
    ('scan_dynamic', 'GE_pet_z_filter_parameter', 4.0, 'z_filter'),
])
def test_one_image_with_wrong_filter_setting_is_an_aggregated_error(family, key, value, check):
    records = protocol_records(family)
    records[-1][key] = value
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'failed'
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_reconstruction_protocol_mismatch', 'error')]
    assert [item['id'] for item in findings[0].details['checks']] == [check]
    assert checks[check]['mismatching_images'] == 1
    assert checks[check]['matching_images'] == len(records) - 1


@pytest.mark.parametrize('family', ['scan_dynamic', 'i3_dynamic'])
@pytest.mark.parametrize('key,check', [('GE_pet_post_filter', 'post_filter_mode'),
                                    ('GE_pet_post_filter_parameter', 'post_filter_parameter'),
                                    ('GE_pet_z_filter', 'z_filter'),
                                    ('GE_pet_z_filter_parameter', 'z_filter')])
@pytest.mark.parametrize('value', [None, 'unreadable', 'missing'])
def test_filter_metadata_missing_or_unreadable_on_one_image_stays_unassessed(family, key, check, value):
    records = protocol_records(family)
    if value == 'missing':
        del records[-1][key]
    else:
        records[-1][key] = value
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_reconstruction_protocol_unavailable', 'not_assessed')]
    assert checks[check]['unassessed_images'] == 1
    assert checks[check]['mismatching_images'] == 0
    assert checks[check]['matching_images'] == len(records) - 1


@pytest.mark.parametrize('key,value', [('GE_pet_z_filter', 0), ('GE_pet_z_filter', 1),
                                     ('GE_pet_z_filter', 3), ('GE_pet_z_filter_parameter', 0),
                                     ('GE_pet_z_filter_parameter', 3.0)])
def test_i3_wrong_z_filter_mode_or_parameter_is_a_protocol_error(key, value):
    findings, assessment, checks = assess(changed(key, value, family='i3_dynamic'))
    assert assessment['status'] == 'failed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_mismatch']
    assert [item['id'] for item in findings[0].details['checks']] == ['z_filter']
    assert checks['z_filter']['status'] == 'failed'


@pytest.mark.parametrize('key', ['GE_pet_z_filter', 'GE_pet_z_filter_parameter'])
@pytest.mark.parametrize('value', [None, 'unreadable'])
def test_i3_unreadable_z_filter_metadata_remains_unassessed(key, value):
    records = protocol_records('i3_dynamic')
    records[-1][key] = value
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['z_filter']['unassessed_images'] == 1
    assert checks['z_filter']['mismatching_images'] == 0


@pytest.mark.parametrize('key', ['GE_pet_z_filter', 'GE_pet_z_filter_parameter'])
def test_i3_both_z_filter_fields_are_required_on_every_image(key):
    records = protocol_records('i3_dynamic')
    del records[-1][key]
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['z_filter']['matching_images'] == len(records) - 1
    assert checks['z_filter']['unassessed_images'] == 1


def test_scan_approved_method_is_vphd_and_vpfx_is_a_mismatch():
    findings, assessment, checks = assess(protocol_records())
    assert findings == [] and assessment['status'] == 'passed'
    assert checks['reconstruction_method']['expected'] == 'VPHD'
    findings, _, checks = assess(changed('ReconstructionMethod', 'VPFX'))
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_mismatch']
    assert checks['reconstruction_method']['status'] == 'failed'


@pytest.mark.parametrize('family', ['i3_dynamic', 'static', 'scan_dynamic'])
@pytest.mark.parametrize('one_image', [True, False])
@pytest.mark.parametrize('method', ['VPFXS', ' vpfxs '])
def test_confirmed_vpfxs_alias_keeps_original_evidence_and_profile_requirements(family, one_image, method):
    records = static_records() if family == 'static' else protocol_records(family, frames=1)
    targets = records[-1:] if one_image else records
    for record in targets:
        record['ReconstructionMethod'] = method
    findings, assessment, checks = assess(records)
    check = checks['reconstruction_method']
    scan = family == 'scan_dynamic'
    assert assessment['status'] == ('failed' if scan else 'passed')
    assert [(item.code, item.severity) for item in findings] == (
        [('pet_reconstruction_protocol_mismatch', 'error')] if scan else [])
    assert check['expected'] == ('VPHD' if scan else 'VPFX-S')
    assert check['matching_images'] == (len(records) - len(targets) if scan else len(records))
    assert check['mismatching_images'] == (len(targets) if scan else 0)
    assert check['unassessed_images'] == 0
    evidence = check['evidence']['ReconstructionMethod']
    expected_values = {method: len(targets)}
    if one_image:
        expected_values['VPHD' if scan else 'VPFX-S'] = len(records) - 1
    assert {item['value']: item['images'] for item in evidence['values']} == expected_values
    assert evidence['distinct_values'] == len(expected_values)
    assert evidence['missing_images'] == 0
    assert all(record['ReconstructionMethod'] == method for record in targets)


@pytest.mark.parametrize('family', ['i3_dynamic', 'static', 'scan_dynamic'])
@pytest.mark.parametrize('method', ['VPFX_S', 'VPFX S', 'VPFXSS'])
def test_near_method_spellings_remain_unassessed(family, method):
    records = static_records() if family == 'static' else protocol_records(family, frames=1)
    records[-1]['ReconstructionMethod'] = method
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_reconstruction_protocol_unavailable', 'not_assessed')]
    check = checks['reconstruction_method']
    assert check['matching_images'] == len(records) - 1
    assert check['mismatching_images'] == 0
    assert check['unassessed_images'] == 1


@pytest.mark.parametrize('family', ['i3_dynamic', 'static', 'scan_dynamic'])
def test_vpfx_without_sharpir_remains_a_method_mismatch(family):
    records = static_records() if family == 'static' else protocol_records(family, frames=1)
    records[-1]['ReconstructionMethod'] = 'VPFX'
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'failed'
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_reconstruction_protocol_mismatch', 'error')]
    assert checks['reconstruction_method']['mismatching_images'] == 1
    assert checks['reconstruction_method']['unassessed_images'] == 0


@pytest.mark.parametrize('family', ['i3_dynamic', 'static'])
def test_vpfxs_alias_keeps_missing_injection_fields_and_other_protocol_findings(family):
    records = static_records() if family == 'static' else protocol_records(family, frames=1)
    for record in records:
        record['ReconstructionMethod'] = 'VPFXS'
    injection = records[-1]['RadiopharmaceuticalInformationSequence'][0]
    del injection['RadiopharmaceuticalStartTime']
    del injection['RadiopharmaceuticalStartDateTime']
    records[-1]['GE_pet_subsets'] = 16
    records[-2]['GE_pet_z_filter'] = None
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'failed'
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_injection_metadata_missing', 'error'),
        ('pet_reconstruction_protocol_mismatch', 'error'),
        ('pet_reconstruction_protocol_unavailable', 'not_assessed')]
    assert {item['id'] for item in findings[0].details['checks']} == {
        'injection_start_time_present', 'injection_start_datetime_present'}
    assert {item['id'] for item in findings[1].details['checks']} == {'subsets'}
    expected_unassessed = {'z_filter', 'pre_frame_delay'} if family == 'static' else {'z_filter'}
    assert {item['id'] for item in findings[2].details['checks']} == expected_unassessed
    assert checks['reconstruction_method']['status'] == 'passed'


@pytest.mark.parametrize('family,expected', [('scan_dynamic', 'VPHD'), ('i3_dynamic', 'VPFX-S')])
@pytest.mark.parametrize('one_image', [True, False])
def test_vphd_s_is_a_known_protocol_error(family, expected, one_image):
    records = protocol_records(family, frames=1)
    mismatches = records[-1:] if one_image else records
    for record in mismatches:
        record['ReconstructionMethod'] = 'VPHD-S'
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'failed'
    assert [(item.code, item.severity) for item in findings] == [
        ('pet_reconstruction_protocol_mismatch', 'error')]
    assert [item['id'] for item in findings[0].details['checks']] == ['reconstruction_method']
    assert checks['reconstruction_method']['expected'] == expected
    assert checks['reconstruction_method']['mismatching_images'] == len(mismatches)
    assert checks['reconstruction_method']['matching_images'] == len(records) - len(mismatches)
    assert checks['reconstruction_method']['unassessed_images'] == 0


@pytest.mark.parametrize('key,value,check', [
    ('ReconstructionMethod', 'VPFX', 'reconstruction_method'),
    ('Rows', 256, 'matrix'),
    ('Columns', 256, 'matrix'),
    ('ReconstructionDiameter', 300, 'reconstruction_fov_mm'),
    ('GE_pet_reconstruction_fov_cm', 30, 'reconstruction_fov_mm'),
    ('PixelSpacing', [1.2, 1.2], 'reconstruction_fov_mm'),
    ('GE_pet_iterations', 3, 'iterations'),
    ('GE_pet_subsets', 28, 'subsets'),
    ('NumberOfSlices', 88, 'declared_slices_per_volume'),
    ('GE_pet_post_filter_parameter', 4, 'post_filter_parameter'),
    ('GE_pet_post_filter', 1, 'post_filter_mode'),
    ('GE_pet_z_filter', 2, 'z_filter'),
    ('GE_pet_3d_filter', 1, 'cardiac_3d_filter'),
    ('AttenuationCorrectionMethod', 'none', 'measured_attenuation'),
    ('GE_pet_truncation_completion', 'YES', 'truncation_completion'),
    ('GE_pet_mrac_acquisition_types', [{'key': 'HEAD', 'indicator': 'DIXON'}], 'head_attenuation_acquisition'),
    ('GE_pet_mrac_segmentation_types', [{'key': 'HEAD', 'indicator': 'ATLAS'}], 'head_attenuation_segmentation'),
    ('SeriesType', ['GATED', 'IMAGE'], 'dynamic_noncardiac'),
    ('NumberOfRRIntervals', 2, 'dynamic_noncardiac'),
    ('ActualFrameDuration', 240000, 'frame_duration'),
    ('GE_pet_frame_duration_s', 240, 'frame_duration'),
    ('GE_pet_acquisition_delay_s', 300, 'pre_frame_delay'),
    ('GE_pet_mrac_shift_left_mm', 1, 'mrac_shift'),
    ('GE_pet_mrac_shift_posterior_mm', 1, 'mrac_shift'),
    ('GE_pet_mrac_shift_superior_mm', 1, 'mrac_shift'),
    ('Units', 'CNTS', 'activity_calibration'),
    ('DoseCalibrationFactor', 0, 'activity_calibration'),
    ('RandomsCorrectionMethod', 'DLYD', 'randoms_correction'),
    ('ScatterCorrectionMethod', 'NONE', 'scatter_correction'),
])
def test_wrong_prescriptions_are_one_aggregated_protocol_error(key, value, check):
    findings, assessment, checks = assess(changed(key, value))
    assert assessment['status'] == 'failed'
    assert checks[check]['status'] == 'failed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_mismatch']


@pytest.mark.parametrize('family', ['scan_dynamic', 'i3_dynamic'])
@pytest.mark.parametrize('tracer', ['FBB', 'PI'])
@pytest.mark.parametrize('delay,status', [(0, 'passed'), (1, 'failed'), (300, 'failed'),
                                       ('missing', 'not_assessed')])
def test_both_dynamic_families_require_zero_delay_for_both_tracers(family, tracer, delay, status):
    records = protocol_records(family, frames=1)
    for record in records:
        record['PatientName'] = f'{tracer}^1234'
        record['RadiopharmaceuticalInformationSequence'][0]['Radiopharmaceutical'] = (
            'Florbetaben' if tracer == 'FBB' else '[18F]PI-2620')
    if delay == 'missing':
        del records[-1]['GE_pet_acquisition_delay_s']
    else:
        records[-1]['GE_pet_acquisition_delay_s'] = delay
    findings, assessment, checks = assess(records)
    assert assessment['status'] == checks['pre_frame_delay']['status'] == status
    if status == 'passed':
        assert findings == []
        assert checks['pre_frame_delay']['matching_images'] == 89
    else:
        severity = 'error' if status == 'failed' else 'not_assessed'
        code = 'pet_reconstruction_protocol_mismatch' if status == 'failed' else 'pet_reconstruction_protocol_unavailable'
        assert [(item.code, item.severity) for item in findings] == [(code, severity)]
        assert [item['id'] for item in findings[0].details['checks']] == ['pre_frame_delay']
        assert checks['pre_frame_delay']['matching_images'] == 88
        count = 'mismatching_images' if status == 'failed' else 'unassessed_images'
        assert checks['pre_frame_delay'][count] == 1


@pytest.mark.parametrize('flag,check', [('ATTN', 'measured_attenuation'), ('DCAL', 'activity_calibration'),
                                    ('NORM', 'normalization'), ('RANSNG', 'randoms_correction'),
                                    ('SCAT', 'scatter_correction'), ('DTIM', 'deadtime_correction')])
def test_disabled_default_corrections_are_detected(flag, check):
    records = protocol_records()
    for record in records:
        record['CorrectedImage'].remove(flag)
    findings, _, checks = assess(records)
    assert len(findings) == 1 and checks[check]['status'] == 'failed'


@pytest.mark.parametrize('flags', [[''], [None], [123], ['', None], [' \0 '], []])
def test_empty_or_invalid_correction_entries_are_unassessed(flags):
    findings, assessment, checks = assess(changed('CorrectedImage', flags))
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    for name in ('measured_attenuation', 'activity_calibration', 'normalization',
                 'randoms_correction', 'scatter_correction', 'deadtime_correction'):
        assert checks[name]['status'] == 'not_assessed'


def test_partial_correction_list_preserves_known_flags_and_unknown_absences():
    findings, _, checks = assess(changed('CorrectedImage', ['ATTN', None]))
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['measured_attenuation']['status'] == 'passed'
    for name in ('activity_calibration', 'normalization', 'randoms_correction',
                 'scatter_correction', 'deadtime_correction'):
        assert checks[name]['status'] == 'not_assessed'


@pytest.mark.parametrize('alias', ['RAN', 'RANSNG'])
def test_present_randoms_alias_passes_even_when_other_entries_are_unknown(alias):
    _, _, checks = assess(changed('CorrectedImage', [alias, None]))
    assert checks['randoms_correction']['status'] == 'passed'


@pytest.mark.parametrize('key,check', [('GE_pet_iterations', 'iterations'), ('NumberOfSlices', 'declared_slices_per_volume'),
                                   ('GE_pet_wellcounter_calibration_uid', 'activity_calibration'),
                                   ('GE_pet_normalization_calibration_uid', 'normalization'),
                                   ('GE_pet_mrac_acquisition_types', 'head_attenuation_acquisition')])
def test_missing_metadata_is_unassessed_not_a_prescription_error(key, check):
    records = protocol_records()
    del records[-1][key]
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks[check]['status'] == 'not_assessed'


def test_every_image_is_checked_and_float_rounding_is_tolerated():
    records = protocol_records()
    for record in records:
        record['GE_pet_reconstruction_fov_cm'] = 25.600000381469727
    assert assess(records)[0] == []
    records[-1]['GE_pet_iterations'] = 3
    findings, _, checks = assess(records)
    assert len(findings) == 1
    assert checks['iterations']['mismatching_images'] == 1
    assert checks['iterations']['matching_images'] == len(records) - 1


@pytest.mark.parametrize('family', ['scan_dynamic', 'i3_dynamic'])
@pytest.mark.parametrize('field,check', [
    ('RadiopharmaceuticalStartTime', 'injection_start_time_present'),
    ('RadiopharmaceuticalStartDateTime', 'injection_start_datetime_present'),
])
@pytest.mark.parametrize('value', [None, '', ' \t\0 '])
def test_manual_injection_timestamps_must_be_nonblank_on_every_image(family, field, check, value):
    records = protocol_records(family, frames=1)
    records[-1]['RadiopharmaceuticalInformationSequence'][0][field] = value
    findings, assessment, checks = assess(records)
    errors = [item for item in findings if item.severity == 'error']
    assert assessment['status'] == 'failed'
    assert len(errors) == 1 and errors[0].code == 'pet_injection_metadata_missing'
    assert [item['id'] for item in errors[0].details['checks']] == [check]
    assert checks[check]['mismatching_images'] == 1
    assert checks[check]['matching_images'] == len(records) - 1


@pytest.mark.parametrize('family', ['scan_dynamic', 'i3_dynamic'])
def test_one_missing_injection_field_is_not_replaced_by_the_other(family):
    records = protocol_records(family, frames=1)
    del records[-1]['RadiopharmaceuticalInformationSequence'][0]['RadiopharmaceuticalStartTime']
    _, _, checks = assess(records)
    assert checks['injection_start_time_present']['status'] == 'failed'
    assert checks['injection_start_datetime_present']['status'] == 'passed'


@pytest.mark.parametrize('sequence', [None, [], [{}], 'invalid sequence'])
def test_missing_injection_sequence_flags_both_required_fields(sequence):
    records = protocol_records(frames=1)
    if sequence is None:
        del records[-1]['RadiopharmaceuticalInformationSequence']
    else:
        records[-1]['RadiopharmaceuticalInformationSequence'] = sequence
    # These fields belong inside the sequence; top-level values do not fill it.
    records[-1]['RadiopharmaceuticalStartTime'] = '112100.00'
    records[-1]['RadiopharmaceuticalStartDateTime'] = '20260415112100.00'
    findings, _, checks = assess(records)
    assert len(findings) == 1 and findings[0].severity == 'error'
    assert {item['id'] for item in findings[0].details['checks']} == {
        'injection_start_time_present', 'injection_start_datetime_present'}
    assert checks['injection_start_time_present']['mismatching_images'] == 1


def test_each_recorded_administration_needs_both_injection_fields():
    records = protocol_records(frames=1)
    records[-1]['RadiopharmaceuticalInformationSequence'].append(
        {'RadiopharmaceuticalStartTime': '113100.00'})
    _, _, checks = assess(records)
    assert checks['injection_start_time_present']['status'] == 'passed'
    assert checks['injection_start_datetime_present']['status'] == 'failed'


def test_automatic_reconstructions_do_not_require_manual_injection_fields():
    records = changed('GE_reconstruction_protocol', 'Automatic')
    for record in records:
        del record['RadiopharmaceuticalInformationSequence']
    findings, assessment, checks = assess(records)
    assert findings == [] and assessment['reason'] == 'automatic_pet_reconstruction'
    assert checks == {}


@pytest.mark.parametrize('missing', ['ActualFrameDuration', 'GE_pet_frame_duration_s'])
def test_either_frame_duration_source_can_establish_five_minutes(missing):
    records = protocol_records()
    for record in records:
        del record[missing]
    assert assess(records)[0] == []


@pytest.mark.parametrize('missing', ['ReconstructionDiameter', 'GE_pet_reconstruction_fov_cm', 'PixelSpacing'])
def test_fov_uses_available_sources_without_requiring_redundant_metadata(missing):
    records = protocol_records()
    for record in records:
        del record[missing]
    assert assess(records)[0] == []


def test_no_double_protocol_finding_for_a_missing_image_or_whole_frame():
    records = protocol_records(frames=3)
    records = [record for record in records if record['ImageIndex'] != 20 and not 90 <= record['ImageIndex'] <= 178]
    findings, assessment, checks = assess(records)
    assert findings == []
    assert assessment['status'] == 'passed'
    assert checks['observed_slices_per_volume']['frames'][0]['status'] == 'not_applicable'


def test_complete_indices_with_duplicate_physical_plane_are_wrong():
    records = protocol_records(frames=1)
    records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient']
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_mismatch']
    assert checks['observed_slices_per_volume']['status'] == 'failed'
    assert checks['observed_slices_per_volume']['frames'][0]['distinct_planes'] == 88


def test_acquisition_gap_is_detected_and_midnight_is_handled():
    records = protocol_records(start=datetime(2026, 4, 15, 23, 58))
    assert assess(records)[0] == []
    for record in records[89:]:
        record['AcquisitionTime'] = '000400'
    _, _, checks = assess(records)
    assert checks['frame_schedule_contiguous']['status'] == 'failed'


def test_acquisition_datetime_offsets_and_midnight_are_supported():
    records = protocol_records(start=datetime(2026, 4, 15, 23, 58))
    for record in records:
        record['AcquisitionDateTime'] = record['AcquisitionDate'] + record['AcquisitionTime'] + '.125+0530'
    assert assess(records)[0] == []


def test_mixed_aware_and_naive_timestamps_are_unassessed_instead_of_crashing():
    records = protocol_records()
    for record in records:
        record['AcquisitionDateTime'] = (record['AcquisitionDate'] + record['AcquisitionTime']
                                         + ('+0530' if record['ImageIndex'] <= 89 else ''))
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['frame_schedule_contiguous']['status'] == 'not_assessed'


def test_missing_frame_timestamps_are_visible():
    records = protocol_records()
    for record in records[89:]:
        del record['AcquisitionTime']
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['frame_schedule_contiguous']['status'] == 'not_assessed'


def test_an_internally_complete_88_slice_prescription_still_fails():
    records = protocol_records(frames=1)[:88]
    for record in records:
        record['NumberOfSlices'] = 88
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_mismatch']
    assert checks['declared_slices_per_volume']['status'] == 'failed'


def test_nonintegral_slice_count_is_not_accepted_by_float_tolerance():
    findings, _, checks = assess(changed('NumberOfSlices', 89.000001))
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['declared_slices_per_volume']['status'] == 'not_assessed'


@pytest.mark.parametrize('family', ['scan_dynamic', 'i3_dynamic'])
@pytest.mark.parametrize('method', ['UNDOCUMENTED_GE_METHOD', None, '', 'missing'])
def test_unknown_method_is_unassessed_rather_than_guessed_as_a_human_error(family, method):
    records = changed('ReconstructionMethod', method, family=family)
    if method == 'missing':
        for record in records:
            del record['ReconstructionMethod']
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['reconstruction_method']['status'] == 'not_assessed'


def test_unknown_numeric_truncation_enum_is_not_guessed():
    records = changed('GE_pet_truncation_completion', 0)
    for record in records:
        record['GE_pet_truncation_completion_vr'] = 'UL'
    findings, _, checks = assess(records)
    assert [item.code for item in findings] == ['pet_reconstruction_protocol_unavailable']
    assert checks['truncation_completion']['status'] == 'not_assessed'


def test_nan_evidence_is_json_serializable_without_nan_literals():
    records = changed('GE_pet_iterations', float('nan'))
    findings, assessment, checks = assess(records)
    assert checks['iterations']['status'] == 'not_assessed'
    json.dumps({'findings': [item.to_dict() for item in findings], 'assessment': assessment}, allow_nan=False)


def test_automatic_outputs_are_exempt_but_wrong_creator_is_not():
    records = changed('GE_reconstruction_protocol', 'PI2620 automatic')
    findings, assessment, _ = assess(records)
    assert findings == [] and assessment['status'] == 'not_applicable'
    assert assessment['reason'] == 'automatic_pet_reconstruction'
    records[0]['GE_reconstruction_protocol_creator'] = 'OTHER_CREATOR'
    findings, assessment, _ = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert findings[0].code == 'pet_reconstruction_protocol_unavailable'


def test_mixed_manual_automatic_metadata_is_unverified():
    records = protocol_records()
    records[0]['GE_reconstruction_protocol'] = 'Automatic'
    findings, assessment, checks = assess(records)
    assert assessment['status'] == 'not_assessed'
    assert list(checks) == ['manual_classification']


@pytest.mark.parametrize('description', ['i3_dynamic', 'SCAN_dynamic', 'e+1 SCAN_dynamic'])
def test_mr_named_like_pet_is_not_assessed_as_pet(description):
    records = changed('Modality', 'MR')
    records[0]['SeriesDescription'] = description
    assert assess(records)[0] == []


def test_unsupported_multiframe_does_not_fake_a_clean_protocol():
    findings, assessment, checks = assess(changed('NumberOfFrames', 89))
    assert assessment['status'] == 'not_assessed'
    assert list(checks) == ['classic_single_frame']


def test_scaling_variation_and_calibration_identity_are_not_frozen_to_example():
    records = protocol_records()
    for index, record in enumerate(records):
        record['RescaleSlope'] = .05 + index / 100
        record['GE_pet_wellcounter_calibration_uid'] = '1.2.30.400'
        record['GE_pet_normalization_calibration_uid'] = '1.2.30.500'
    assert assess(records)[0] == []
