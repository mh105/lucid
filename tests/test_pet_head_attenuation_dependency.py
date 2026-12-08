"""Wrong HEAD segmentation already diagnoses the linked acquisition uncertainty."""
from copy import deepcopy

import pytest

from lucid.pet_protocol import _protocol_findings
from test_pet_protocol import assess, protocol_records


def atlas_records():
    records = protocol_records()
    for record in records:
        record['GE_pet_mrac_acquisition_types'] = [{'key': 'BED1', 'indicator': 'DEFAULT'}]
        record['GE_pet_mrac_segmentation_types'] = [{'key': 'HEAD', 'indicator': 'ATLAS'}]
    return records


def test_wrong_segmentation_consolidates_linked_acquisition_uncertainty_without_passing_it():
    records = atlas_records()
    findings, assessment, checks = assess(records)
    assert [(f.code, f.severity) for f in findings] == [('pet_reconstruction_protocol_mismatch', 'error')]
    assert assessment['status'] == 'failed'
    assert checks['head_attenuation_segmentation']['mismatching_images'] == len(records)
    acquisition = checks['head_attenuation_acquisition']
    assert acquisition['status'] == 'not_assessed' and acquisition['unassessed_images'] == len(records)
    assert acquisition['evidence']['GE_pet_mrac_acquisition_types']['values'] == [
        {'value': [{'key': 'BED1', 'indicator': 'DEFAULT'}], 'images': len(records)}]
    note = assessment['informational_notes'][0]
    assert note['code'] == 'head_acquisition_unavailable_with_failed_segmentation'
    assert note['details']['reported_failed_check'] == 'head_attenuation_segmentation'
    # Saved checks can be reclassified without dropping or fabricating header evidence.
    saved = deepcopy(assessment['checks'])
    replay = _protocol_findings('/exam/402', assessment['profile'], saved)
    assert [f.to_dict() for f in replay] == [f.to_dict() for f in findings]
    assert saved == assessment['checks']


def test_independent_unknown_setting_remains_visible_with_wrong_segmentation():
    records = atlas_records()
    records[-1].pop('GE_pet_iterations')
    findings, _, _ = assess(records)
    assert [f.code for f in findings] == ['pet_reconstruction_protocol_mismatch', 'pet_reconstruction_protocol_unavailable']
    assert [c['id'] for c in findings[1].details['checks']] == ['iterations']


@pytest.mark.parametrize('segmentation', [[{'key': 'HEAD', 'indicator': 'ZTE'}], None])
def test_mixed_or_unavailable_segmentation_does_not_cover_acquisition(segmentation):
    records = atlas_records()
    records[-1]['GE_pet_mrac_segmentation_types'] = segmentation
    findings, assessment, checks = assess(records)
    assert [f.code for f in findings] == ['pet_reconstruction_protocol_mismatch', 'pet_reconstruction_protocol_unavailable']
    assert [c['id'] for c in findings[1].details['checks']] == ['head_attenuation_acquisition']
    assert not assessment.get('informational_notes')
    assert checks['head_attenuation_acquisition']['status'] == 'not_assessed'


@pytest.mark.parametrize('unrelated_failure', [False, True])
def test_correct_segmentation_does_not_hide_unknown_acquisition(unrelated_failure):
    records = atlas_records()
    for record in records:
        record['GE_pet_mrac_segmentation_types'] = [{'key': 'HEAD', 'indicator': 'ZTE'}]
    if unrelated_failure:
        records[-1]['GE_pet_iterations'] = 999
    findings, assessment, _ = assess(records)
    assert [(f.code, f.severity) for f in findings] == (
        [('pet_reconstruction_protocol_mismatch', 'error')] if unrelated_failure else []) + [
            ('pet_reconstruction_protocol_unavailable', 'not_assessed')]
    assert assessment['status'] == ('failed' if unrelated_failure else 'not_assessed')
    assert not assessment.get('informational_notes')


def test_known_wrong_acquisition_stays_in_error_with_wrong_segmentation():
    records = atlas_records()
    for record in records:
        record['GE_pet_mrac_acquisition_types'] = [{'key': 'HEAD', 'indicator': 'DIXON'}]
    findings, assessment, _ = assess(records)
    assert [(f.code, f.severity) for f in findings] == [('pet_reconstruction_protocol_mismatch', 'error')]
    assert [c['id'] for c in findings[0].details['checks']] == [
        'head_attenuation_acquisition', 'head_attenuation_segmentation']
    assert not assessment.get('informational_notes')


def test_mismatched_saved_image_totals_do_not_suppress_unknown_acquisition():
    _, assessment, checks = assess(atlas_records())
    saved = deepcopy(assessment['checks'])
    next(c for c in saved if c['id'] == 'head_attenuation_segmentation')['mismatching_images'] -= 1
    assert [f.code for f in _protocol_findings('/exam/402', 'scan_dynamic', saved)] == [
        'pet_reconstruction_protocol_mismatch', 'pet_reconstruction_protocol_unavailable']
