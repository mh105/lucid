"""Incomplete localizers require a verified complete repeat, allowing re-centering."""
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
def test_5197_hv_reference_accepts_changed_tr_and_recentered_repeat(tr, shift):
    early, later = checked(localizer()[:11]), checked(localizer(number=3, tr=tr, shift=shift))
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['unique_dicom_objects'] == 11
    proof = notes(early)[0]['details']['localizer']
    assert proof['acquisition_parameter_matching_required'] is False
    assert proof['replacement_expected_locations'] == 33


@pytest.mark.parametrize('shared_shift', [(0, -21.1, 0), (0, 0, 0)])
def test_two_retained_hv_orientations_allow_recentered_repeat(shared_shift):
    early = checked(localizer()[:22])
    later = checked(localizer(number=3, tr=407.232, shift=shared_shift))
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert notes(early)[0]['details']['repeated_by_series_number'] == 3


def test_localizer_orientation_groups_may_be_recentered_independently():
    early = checked(localizer()[:22])
    records = localizer(number=3, tr=407.232)
    for group, shift in ((records[:11], (-4.1, -21.1, 0)), (records[11:22], (0, -21.1, -4.1))):
        for record in group:
            record['ImagePositionPatient'] = [value+delta for value, delta in zip(record['ImagePositionPatient'], shift)]
    later = checked(records)
    assert later[1] == [] and later[2]['status'] == 'passed'
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert len(notes(early)) == 1


@pytest.mark.parametrize('name', ['HV 3PLoc Reference', '3-Plane Localizer'])
@pytest.mark.parametrize('position_change', ['through_plane', 'nonoverlapping_fov', 'one_image'])
def test_localizer_repeat_does_not_require_matching_physical_positions(name, position_change):
    early = checked(localizer(name=name)[:14])
    records = localizer(number=3, name=name)
    if position_change == 'one_image':
        records[1]['ImagePositionPatient'][0] += .1
    else:
        shift = (0, -21.1, 109) if position_change == 'through_plane' else (400, 0, 0)
        for record in records:
            record['ImagePositionPatient'] = [value + delta for value, delta in
                                              zip(record['ImagePositionPatient'], shift)]
    later = checked(records)
    assert later[1] == [] and later[2]['status'] == 'passed'
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == 14
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/003'


@pytest.mark.parametrize('problem,superseded', [
    ('no_repeat', False), ('incomplete_repeat', False), ('only_one_orientation', False),
    ('rotated_planes', True), ('cropped_matrix', True), ('changed_fov', True),
    ('changed_te', True), ('changed_thickness', True), ('changed_protocol', True),
    ('changed_study', False), ('missing_frame_uid', True), ('changed_frame_uid', True),
    ('non_ge_repeat', True), ('duplicate_early_sop', False), ('duplicate_later_sop', False),
    ('duplicate_later_plane', False), ('two_plane_repeat', False),
    ('nonunit_missing_orientation', False),
])
def test_hv_repeat_requires_valid_later_localizer_without_parameter_matching(problem, superseded):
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
    if superseded:
        assert not early[1] and early[2]['status'] == 'passed'
        assert len(notes(early)) == 1
    else:
        assert early[1] == before and early[1]
        assert not notes(early)


@pytest.mark.parametrize('value', [None, 0, -1, float('nan'), float('inf'), True, 'unreadable'])
@pytest.mark.parametrize('side', ['earlier', 'later'])
def test_only_the_later_localizer_needs_positive_finite_tr(value, side):
    left, right = localizer()[:11], localizer(number=3, tr=407.232, shift=(-4.1, -21.1, 0))
    records = left if side == 'earlier' else right
    for record in records:
        record['RepetitionTime'] = value
    early, later = checked(left), checked(right)
    suppress_repeated_early_terminations([early, later])
    if side == 'earlier':
        assert not early[1] and early[2]['status'] == 'passed'
        assert len(notes(early)) == 1
    else:
        assert early[1] and not notes(early)


def test_regular_2026_localizer_allows_changed_tr_in_complete_later_repeat():
    left = localizer(name='3-Plane Localizer')[:11]
    right = localizer(number=3, name='3-Plane Localizer', tr=407.232)
    early, later = checked(left), checked(right)
    suppress_repeated_early_terminations([early, later])
    assert not codes(early) and early[2]['status'] == 'passed'
    assert len(notes(early)) == 1


@pytest.mark.parametrize('value', [None, 0, -1, float('nan'), float('inf'), True, 'unreadable'])
def test_complete_later_localizer_needs_positive_finite_te(value):
    left, right = localizer()[:11], localizer(number=3)
    for record in right:
        record['EchoTime'] = value
    early, later = checked(left), checked(right)
    before = deepcopy(early[1])
    suppress_repeated_early_terminations([early, later])
    assert early[1] == before and early[1]
    assert not notes(early)


@pytest.mark.parametrize('field,value', [('RepetitionTime', 0), ('EchoTime', float('nan'))])
def test_one_invalid_timing_value_prevents_using_later_localizer(field, value):
    early = checked(localizer()[:11])
    records = localizer(number=3)
    records[-1][field] = value
    later = checked(records)
    assert later[2]['status'] == 'passed'
    before = deepcopy(early[1])
    suppress_repeated_early_terminations([early, later])
    assert early[1] == before and not notes(early)


def test_later_localizer_cannot_be_a_count_complete_nonlocalizer():
    early = checked(localizer()[:11])
    records = run(volumes=4, number=17, time='120200')
    for record in records:
        record['StudyInstanceUID'] = '1.2.8032'
    later = checked(records)
    assert later[2]['status'] == 'passed' and later[2]['mode'] == 'multi_volume_mr'
    before = deepcopy(early[1])
    suppress_repeated_early_terminations([early, later])
    assert early[1] == before and not notes(early)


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
