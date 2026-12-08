"""The GE DTI terminal interleaved prefix is an accepted acquisition stop."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lucid import exam_rules
from lucid.models import finding
from lucid.validator import _exam_checks
from test_exam_rules import checked, codes, ge_diffusion_run


COVERAGE = {'image_number_gaps', 'spatial_coverage_incomplete',
            'temporal_coverage_incomplete', 'missing_images_at_end'}


def stopped_diffusion(original=False, received=14, retained=None):
    retained = set(range(0, 74, 2)) if retained is None else set(retained)
    return [record for record in ge_diffusion_run(received, number=18, original=original)
            if (record['InstanceNumber']-1)//80+1 < received
            or (record['InstanceNumber']-1) % 80 in retained]


def stop_note(result):
    return next((note for note in result[2].get('informational_notes', [])
                 if note['code'] == 'early_termination_interleaved'), None)


@pytest.mark.parametrize('original', [False, True])
def test_exam_6517_shape_is_informational_without_a_later_repeat(original):
    result = checked(stopped_diffusion(original))
    assert len(result[0]) == 1077
    assert not result[1]
    assert result[2]['status'] == 'passed'
    assert result[2]['expected_count'] == 2640
    assert result[2]['expected_volumes'] == 33
    assert result[2]['observed_volumes'] == 14
    assert result[2]['missing_number_count'] == 36
    note = stop_note(result)
    assert note['details']['last_observed_volume'] == 14
    assert note['details']['complete_prior_volumes'] == 13
    assert note['details']['observed_last_volume_locations'] == 37
    assert {item['code'] for item in note['details']['suppressed_findings']} == {
        'image_number_gaps', 'spatial_coverage_incomplete', 'temporal_coverage_incomplete'}
    assert 'cause' in note['details']['evidence_scope']
    assert 'required' not in result[2]['interleaved_terminal_volume_candidate']['evidence_scope']


@pytest.mark.parametrize('problem', [
    'earlier_hole', 'missing_volume', 'nonprefix', 'new_plane',
    'duplicate_instance', 'one_terminal_plane', 'missing_geometry',
])
def test_unexplained_missing_or_repeated_images_still_have_coverage_findings(problem):
    records = stopped_diffusion()
    if problem == 'earlier_hole':
        records = [record for record in records if record['InstanceNumber'] != 162]
    elif problem == 'missing_volume':
        records = [record for record in records if not 321 <= record['InstanceNumber'] <= 400]
    elif problem == 'nonprefix':
        records = [record for record in records if record['InstanceNumber'] != 1085]
    elif problem == 'new_plane':
        records[-1]['ImagePositionPatient'] = [0, 0, 1000]
    elif problem == 'duplicate_instance':
        extra = deepcopy(records[-1])
        extra['SOPInstanceUID'] += '.999'
        records.append(extra)
    elif problem == 'one_terminal_plane':
        records = stopped_diffusion(retained={0})
    elif problem == 'missing_geometry':
        del records[-1]['ImagePositionPatient']
    result = checked(records)
    assert result[1]
    assert stop_note(result) is None
    assert result[2]['status'] != 'passed'


@pytest.mark.parametrize('problem', ['other_vendor', 'derived', 'missing_prescription',
                                    'other_diffusion_model', 'explicit_temporal_model'])
def test_policy_is_limited_to_the_prescribed_original_ge_diffusion_model(problem):
    records = stopped_diffusion()
    for record in records:
        if problem == 'other_vendor':
            record['Manufacturer'] = 'SIEMENS'
        elif problem == 'derived':
            record['ImageType'] = ['DERIVED', 'PRIMARY']
        elif problem == 'missing_prescription':
            del record['GE_diffusion_b0_volumes']
        elif problem == 'other_diffusion_model':
            record.update(GE_diffusion_type=7, GE_vas_collapse=14, ImagesInAcquisition=2640)
        elif problem == 'explicit_temporal_model':
            record['NumberOfTemporalPositions'] = 33
    result = checked(records)
    assert codes(result) & COVERAGE
    assert stop_note(result) is None


def test_complete_volume_tail_alone_does_not_gain_the_interleaved_exception():
    result = checked(ge_diffusion_run(13))
    assert 'temporal_coverage_incomplete' in codes(result)
    assert stop_note(result) is None


def test_suppression_preserves_unrelated_integrity_findings(monkeypatch):
    suppress = exam_rules.suppress_interleaved_diffusion_early_stop
    monkeypatch.setattr('lucid.completeness.suppress_interleaved_diffusion_early_stop',
                        lambda findings, summary: None)
    result = checked(stopped_diffusion())
    problem = finding('embedded_dicom_header', 'error', '/exam/018/I0001.dcm', 'Corrupted pixels')
    result[1].append(problem)
    suppress(result[1], result[2])
    assert result[1] == [problem]
    assert problem.severity == 'error'
    assert result[2]['status'] == 'failed'


def test_exam_coordinator_preserves_duplicate_objects_with_an_accepted_stop():
    records = stopped_diffusion()
    records[0].update(file_sha256='same-file', pixel_sha256='same-pixels')
    duplicate = deepcopy(records[0])
    duplicate['path'] = 'copy.dcm'
    records.append(duplicate)
    unit = SimpleNamespace(exam='/exam', path='/exam/018', label='018')
    findings, summaries = _exam_checks([(unit, records, SimpleNamespace())], 'server', {})
    assert 'duplicate_sop_instance' in {item.code for item in findings}
    assert not {item.code for item in findings} & COVERAGE
    assert stop_note((records, findings, summaries[0]['numbering']))
