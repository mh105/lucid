"""Only a complete final dynamic PET frame may be shorter than five minutes."""
import pytest

from lucid.completeness import check_completeness
from test_pet_protocol import assess, protocol_records, static_records


def set_duration(records, frame, seconds):
    for record in records:
        if (record['ImageIndex'] - 1) // 89 == frame:
            record.update(ActualFrameDuration=seconds * 1000, GE_pet_frame_duration_s=seconds)


def shortened(family='scan_dynamic', frames=3, seconds=161):
    records = protocol_records(family, frames=frames)
    set_duration(records, frames - 1, seconds)
    return records


@pytest.mark.parametrize('family', ['scan_dynamic', 'i3_dynamic'])
@pytest.mark.parametrize('frames', [2, 5])
def test_complete_short_final_frame_follows_full_five_minute_frames(family, frames):
    findings, assessment, checks = assess(shortened(family, frames))
    assert findings == []
    assert assessment['status'] == 'passed'
    assert checks['frame_duration']['status'] == 'passed'
    assert checks['observed_slices_per_volume']['frames'][-1]['distinct_planes'] == 89
    assert checks['frame_schedule_contiguous']['status'] == 'passed'
    receipt = checks['frame_duration']['short_terminal_frame']
    assert receipt['frame'] == frames
    assert receipt['duration_s'] == 161
    assert receipt['slices'] == 89
    assert receipt['preceding_full_frames'] == frames - 1
    assert receipt['original_mismatching_images'] == 89
    assert any(note['code'] == 'short_terminal_pet_frame'
               for note in assessment['informational_notes'])
    evidence = checks['frame_duration']['evidence']
    assert {'value': 161000, 'images': 89} in evidence['ActualFrameDuration']['values']
    assert {'value': 161, 'images': 89} in evidence['GE_pet_frame_duration_s']['values']


@pytest.mark.parametrize('missing', ['ActualFrameDuration', 'GE_pet_frame_duration_s'])
def test_one_available_duration_source_can_validate_the_short_terminal_frame(missing):
    records = shortened()
    for record in records:
        del record[missing]
    findings, assessment, checks = assess(records)
    assert findings == [] and assessment['status'] == 'passed'
    assert checks['frame_duration']['short_terminal_frame']['duration_s'] == 161


@pytest.mark.parametrize('frame', [0, 1])
def test_a_short_first_or_internal_frame_is_not_a_terminal_exception(frame):
    records = protocol_records(frames=3)
    set_duration(records, frame, 161)
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


@pytest.mark.parametrize('pattern', ['all_short', 'two_short', 'only_short'])
def test_the_exception_needs_full_frames_before_one_short_final_frame(pattern):
    records = shortened(frames=1 if pattern == 'only_short' else 3)
    if pattern == 'all_short':
        set_duration(records, 0, 161)
        set_duration(records, 1, 161)
    elif pattern == 'two_short':
        set_duration(records, 1, 161)
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


@pytest.mark.parametrize('seconds', [0, -1, 300.1, 301, float('nan'), float('inf')])
def test_nonpositive_invalid_or_long_terminal_duration_is_not_accepted(seconds):
    _, _, checks = assess(shortened(seconds=seconds))
    assert checks['frame_duration']['status'] != 'passed'


def test_zero_duration_cannot_hide_within_the_millisecond_agreement_tolerance():
    records = shortened()
    for record in records[-89:]:
        record.update(ActualFrameDuration=0.5, GE_pet_frame_duration_s=0)
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


@pytest.mark.parametrize('field,value', [('ActualFrameDuration', 160000),
                                        ('GE_pet_frame_duration_s', 160)])
def test_duration_sources_and_every_slice_in_the_final_frame_must_agree(field, value):
    records = shortened()
    records[-1][field] = value
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


@pytest.mark.parametrize('missing_index', [50, 240, 267])
def test_missing_spatial_images_prevent_the_exception_and_remain_completeness_findings(missing_index):
    records = [r for r in shortened() if r['ImageIndex'] != missing_index]
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'
    completeness, summary = check_completeness(records, '/exam/402')
    assert summary['status'] != 'passed'
    assert completeness
    if missing_index != 267:
        assert any(item.severity == 'error' for item in completeness)


@pytest.mark.parametrize('problem', ['geometry', 'sop_identity'])
def test_duplicate_plane_or_object_cannot_fill_the_short_final_frame(problem):
    records = shortened()
    if problem == 'geometry':
        records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient'][:]
    else:
        records[-1]['SOPInstanceUID'] = records[-2]['SOPInstanceUID']
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


@pytest.mark.parametrize('problem', ['missing', 'too_few', 'too_many', 'inconsistent'])
def test_the_declared_final_frame_must_be_established_independently(problem):
    records = shortened()
    if problem == 'missing':
        for record in records:
            del record['NumberOfTimeSlices']
    elif problem == 'inconsistent':
        records[0]['NumberOfTimeSlices'] = 4
    else:
        for record in records:
            record['NumberOfTimeSlices'] = 2 if problem == 'too_few' else 4
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


@pytest.mark.parametrize('missing_frame', [0, 1, 2])
def test_a_missing_whole_frame_cannot_make_an_observed_short_frame_acceptable(missing_frame):
    records = protocol_records(frames=3)
    set_duration(records, 1 if missing_frame == 2 else 2, 161)
    records = [r for r in records if (r['ImageIndex'] - 1) // 89 != missing_frame]
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


@pytest.mark.parametrize('problem', ['missing', 'inconsistent', 'gap'])
def test_temporal_order_and_full_frame_cadence_must_be_verified(problem):
    records = shortened()
    if problem == 'missing':
        del records[-1]['AcquisitionTime']
    elif problem == 'inconsistent':
        records[-1]['AcquisitionTime'] = '124159'
    else:
        for record in records[-89:]:
            record['AcquisitionTime'] = '124159'
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'
    assert checks['frame_schedule_contiguous']['status'] != 'passed'


def test_static_reconstruction_does_not_receive_the_dynamic_terminal_exception():
    records = static_records()
    set_duration(records, 0, 161)
    _, _, checks = assess(records)
    assert checks['frame_duration']['status'] == 'failed'


def test_a_valid_short_final_frame_does_not_clear_other_protocol_mismatches():
    records = shortened()
    records[-1]['GE_pet_iterations'] = 99
    findings, assessment, checks = assess(records)
    assert checks['frame_duration']['status'] == 'passed'
    assert checks['iterations']['status'] == 'failed'
    assert assessment['status'] == 'failed'
    assert any(item.code == 'pet_reconstruction_protocol_mismatch' for item in findings)
