"""Whole missing localizer orientations require a verified complete repeat."""
from copy import deepcopy
from math import sqrt
from types import SimpleNamespace

import pytest

from lucid.exam_rules import suppress_repeated_early_terminations
from lucid.models import finding
from lucid.validator import _exam_checks
from test_exam_rules import checked, codes, run
from test_localizer_repeat_rules import notes, run_localizer


def localizer(number=2, name='HV 3PLoc Reference', tr=846.06, shift=(0, 0, 0), plane_counts=(11, 11, 11)):
    records = run_localizer(number=number, time='120000' if number == 2 else '120200', plane_counts=plane_counts)
    for record in records:
        record.update(SeriesDescription=name, FrameOfReferenceUID='1.2.5197.100',
                      Rows=512, Columns=512, PixelSpacing=[.5859, .5859],
                      SliceThickness=10, SpacingBetweenSlices=10, RepetitionTime=tr, EchoTime=63.024)
        record['ImagePositionPatient'] = [value*10/15+delta
                                         for value, delta in zip(record['ImagePositionPatient'], shift)]
    return records


@pytest.mark.parametrize('name', ['HV 3PLoc Reference', '3-Plane Localizer'])
@pytest.mark.parametrize('missing', ['first', 'middle', 'last', 'last_two'])
def test_missing_whole_orientation_groups_including_consolidated_findings(name, missing):
    records = localizer(name=name)
    retained = {'first': records[11:], 'middle': records[:11]+records[22:],
                'last': records[:22], 'last_two': records[:11]}[missing]
    early, later = checked(retained), checked(localizer(number=3, name=name))
    original_codes = codes(early)
    assert original_codes == {'image_number_gaps' if missing == 'middle' else
                              'spatial_coverage_incomplete' if missing == 'first' else 'missing_images_at_end'}
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert len(notes(early)) == 1
    assert {f['code'] for f in notes(early)[0]['details']['suppressed_findings']} == original_codes


@pytest.mark.parametrize('tr,shift', [(407.232, (-4.1, -21.1, 0)),
                                    (407.232, (0, 0, 0)), (846.06, (-4.1, -21.1, 0))])
def test_5197_hv_reference_accepts_changed_tr_and_uniform_in_plane_translation(tr, shift):
    early, later = checked(localizer()[:11]), checked(localizer(number=3, tr=tr, shift=shift))
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['unique_dicom_objects'] == 11
    proof = notes(early)[0]['details']['localizer']['hv_reference_repeat']
    assert proof['earlier_repetition_time_ms'] == 846.06 and proof['later_repetition_time_ms'] == tr
    assert proof['frame_of_reference_uid'] == '1.2.5197.100'
    group = proof['retained_group_translations'][0]
    assert group['later_minus_earlier_position_mm'] == pytest.approx(shift)
    assert group['through_plane_shift_mm'] == 0 and 0 < group['overlap_fraction'] <= 1


@pytest.mark.parametrize('shared_shift', [(0, -21.1, 0), (0, 0, 0)])
def test_two_retained_hv_orientations_require_one_shared_world_space_translation(shared_shift):
    early = checked(localizer()[:22])
    later = checked(localizer(number=3, tr=407.232, shift=shared_shift))
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    groups = notes(early)[0]['details']['localizer']['hv_reference_repeat']['retained_group_translations']
    assert len(groups) == 2
    assert all(group['later_minus_earlier_position_mm'] == pytest.approx(shared_shift) for group in groups)
    assert all(group['through_plane_shift_mm'] == 0 for group in groups)


def test_individually_in_plane_shifts_in_two_hv_groups_do_not_prove_one_translation():
    early = checked(localizer()[:22])
    records = localizer(number=3, tr=407.232)
    for group, shift in ((records[:11], (-4.1, -21.1, 0)), (records[11:22], (0, -21.1, -4.1))):
        for record in group:
            record['ImagePositionPatient'] = [value+delta for value, delta in zip(record['ImagePositionPatient'], shift)]
    later = checked(records)
    assert later[1] == [] and later[2]['status'] == 'passed'
    suppress_repeated_early_terminations([early, later])
    assert codes(early) == {'missing_images_at_end'} and not notes(early)


@pytest.mark.parametrize('problem', ['no_repeat', 'incomplete_repeat', 'only_one_orientation',
                                  'missing_terminal_slice', 'missing_internal_slice',
                                  'through_plane_shift', 'nonuniform_shift', 'nonoverlapping_fov',
                                  'rotated_planes', 'cropped_matrix', 'changed_fov', 'changed_te',
                                  'changed_thickness', 'changed_protocol', 'changed_study',
                                  'missing_frame_uid', 'changed_frame_uid', 'non_ge_repeat',
                                  'duplicate_early_sop', 'duplicate_later_sop', 'duplicate_later_plane',
                                  'two_plane_repeat', 'nonunit_missing_orientation'])
def test_hv_allowance_does_not_hide_unverified_or_mismatched_acquisitions(problem):
    left = localizer()[:11]
    right = localizer(number=3, tr=407.232, shift=(-4.1, -21.1, 0))
    changes = {'cropped_matrix': ('Rows', 256), 'changed_fov': ('PixelSpacing', [.6, .6]),
               'changed_te': ('EchoTime', 60), 'changed_thickness': ('SliceThickness', 5),
               'changed_protocol': ('ProtocolName', 'other protocol'),
               'changed_study': ('StudyInstanceUID', '1.2.999'),
               'changed_frame_uid': ('FrameOfReferenceUID', '1.2.999'),
               'non_ge_repeat': ('Manufacturer', 'SIEMENS')}
    if problem == 'incomplete_repeat':
        right.pop()
    elif problem == 'only_one_orientation':
        right = right[:11]
    elif problem == 'two_plane_repeat':
        left = localizer(plane_counts=(11, 11))[:11]
        right = localizer(number=3, tr=407.232, shift=(-4.1, -21.1, 0), plane_counts=(11, 11))
    elif problem == 'missing_terminal_slice':
        left.pop()
    elif problem == 'missing_internal_slice':
        left.pop(5)
    elif problem == 'through_plane_shift':
        for record in right:
            record['ImagePositionPatient'][2] += .1
    elif problem == 'nonuniform_shift':
        right[1]['ImagePositionPatient'][0] += .1
    elif problem == 'nonoverlapping_fov':
        for record in right:
            record['ImagePositionPatient'][0] += 400
    elif problem == 'rotated_planes':
        def rotate(vector):
            x, y, z = vector
            return [(x-y)/sqrt(2), (x+y)/sqrt(2), z]
        for record in right:
            orientation = record['ImageOrientationPatient']
            record['ImageOrientationPatient'] = rotate(orientation[:3])+rotate(orientation[3:])
            record['ImagePositionPatient'] = rotate(record['ImagePositionPatient'])
    elif problem == 'missing_frame_uid':
        for record in left+right:
            del record['FrameOfReferenceUID']
    elif problem == 'duplicate_early_sop':
        left.append(deepcopy(left[-1]))
    elif problem == 'duplicate_later_sop':
        right[1]['SOPInstanceUID'] = right[0]['SOPInstanceUID']
    elif problem == 'duplicate_later_plane':
        right[1]['ImagePositionPatient'] = right[0]['ImagePositionPatient'][:]
    elif problem == 'nonunit_missing_orientation':
        for record in right[11:22]:
            orientation = record['ImageOrientationPatient']
            record['ImageOrientationPatient'] = [value*.5 for value in orientation[:3]]+[value*2 for value in orientation[3:]]
    elif problem in changes:
        key, value = changes[problem]
        for record in right:
            record[key] = value
    early, later = checked(left), checked(right)
    before = deepcopy(early[1])
    suppress_repeated_early_terminations([early] if problem == 'no_repeat' else [early, later])
    assert early[1] == before and early[1]
    assert not notes(early)


@pytest.mark.parametrize('value', [None, 0, -1, float('nan'), float('inf'), True, 'unreadable'])
@pytest.mark.parametrize('side', ['earlier', 'later'])
def test_hv_tr_exception_needs_positive_finite_tr_on_every_image(value, side):
    left, right = localizer()[:11], localizer(number=3, tr=407.232, shift=(-4.1, -21.1, 0))
    records = left if side == 'earlier' else right
    for record in records:
        record['RepetitionTime'] = value
    early, later = checked(left), checked(right)
    suppress_repeated_early_terminations([early, later])
    assert early[1] and not notes(early)


@pytest.mark.parametrize('change', ['tr', 'position'])
def test_regular_2026_localizer_keeps_strict_tr_and_position_matching(change):
    left = localizer(name='3-Plane Localizer')[:11]
    right = localizer(number=3, name='3-Plane Localizer', tr=407.232 if change == 'tr' else 846.06,
                      shift=(-4.1, -21.1, 0) if change == 'position' else (0, 0, 0))
    early, later = checked(left), checked(right)
    suppress_repeated_early_terminations([early, later])
    assert codes(early) == {'missing_images_at_end'} and not notes(early)


@pytest.mark.parametrize('location', ['later_series', 'later_file', 'earlier_file'])
def test_corruption_is_never_removed_or_used_as_complete_repeat(location):
    early = checked(localizer()[:11])
    later = checked(localizer(number=3, tr=407.232, shift=(-4.1, -21.1, 0)))
    integrity = finding('embedded_dicom_header', 'error', '/exam/003/I0001.dcm', 'Corrupt pixels')
    blockers = []
    if location == 'later_series':
        later[1].append(integrity)
    elif location == 'later_file':
        blockers.append(integrity)
    else:
        early[1].append(finding('embedded_dicom_header', 'error', '/exam/002/I0001.dcm', 'Corrupt pixels'))
    suppress_repeated_early_terminations([early, later], blockers)
    if location == 'earlier_file':
        assert codes(early) == {'embedded_dicom_header'} and early[2]['status'] == 'failed'
    else:
        assert codes(early) == {'missing_images_at_end'} and not notes(early)


def test_nonlocalizer_diffusion_still_requires_matching_tr():
    left, right = run(), run(volumes=4, number=17, time='120200')
    for record in left+right:
        record['SeriesDescription'] = 'Ax DTI'
    for record in right:
        record['RepetitionTime'] = 2000
    early, later = checked(left), checked(right)
    suppress_repeated_early_terminations([early, later])
    assert 'temporal_coverage_incomplete' in codes(early) and not notes(early)


def test_exam_coordinator_accepts_hv_prefix_and_keeps_original_counts():
    units = []
    for records in (localizer()[:11], localizer(number=3, tr=407.232, shift=(-4.1, -21.1, 0))):
        number = records[0]['SeriesNumber']
        unit = SimpleNamespace(exam='/exam', path=f'/exam/{number:03d}', label=f'{number:03d}')
        units.append((unit, records, SimpleNamespace()))
    findings, summaries = _exam_checks(units, 'server', {})
    assert findings == []
    early = next(series for series in summaries if series['series_number'] == 2)
    assert early['image_objects'] == early['numbering']['unique_dicom_objects'] == 11
    assert early['numbering']['expected_count'] == 33 and early['numbering']['status'] == 'passed'
