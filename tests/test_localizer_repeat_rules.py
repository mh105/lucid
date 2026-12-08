"""A complete later localizer can replace incomplete earlier image subsets."""
from copy import deepcopy
from math import sqrt
from types import SimpleNamespace

import pytest

from lucid.exam_rules import suppress_repeated_early_terminations
from lucid.models import finding
from lucid.validator import _exam_checks
from test_exam_rules import checked, codes
from test_localizer_completeness import localizer


def run_localizer(number=1, time='143216', plane_counts=(7, 7, 7)):
    records = localizer(plane_counts)
    for record in records:
        record.update(
            StudyInstanceUID='1.2.8032', SeriesInstanceUID=f'1.2.8032.{number}',
            SeriesNumber=number, ProtocolName='Purdon FBB 022425 CLARIT',
            Manufacturer='GE MEDICAL SYSTEMS', Rows=256, Columns=256,
            PixelSpacing=[.9375, .9375], SliceThickness=10, SpacingBetweenSlices=15,
            RepetitionTime=1026.6, EchoTime=82.799, FlipAngle=90,
            RectilinearPhaseEncodeReordering='LINEAR', InPlanePhaseEncodingDirection='COL',
            SeriesDate='20260721', SeriesTime=time, AcquisitionTime=time,
            unit_path=f'/exam/{number:03d}')
        record['SOPInstanceUID'] = f'1.2.8032.{number}.{record["InstanceNumber"]}'
        record['path'] = f'{record["unit_path"]}/I{record["InstanceNumber"]:04d}.dcm'
        record['ImagePositionPatient'] = [15 * float(v) for v in record['ImagePositionPatient']]
    return records


def notes(result):
    return [item for item in result[2].get('informational_notes', [])
            if item['code'] == 'early_termination_repeated']


def test_8032_shape_missing_whole_first_orientation_is_informational_after_full_repeat():
    early = checked(run_localizer()[7:])
    later = checked(run_localizer(number=2, time='143504'))
    assert early[2]['first_instance'] == 8
    assert early[2]['orientation_group_count'] == 2
    assert codes(early) == {'spatial_coverage_incomplete'}
    suppress_repeated_early_terminations([early, later])
    assert not codes(early)
    assert early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == 14
    assert early[2]['expected_count'] == 21
    assert notes(early)[0]['details']['repeated_by_series_number'] == 2
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/002'


def test_localizer_repeat_does_not_assume_21_images_or_equal_orientation_counts():
    early = checked(run_localizer(plane_counts=(2, 3, 4))[2:])
    later = checked(run_localizer(number=2, time='143504', plane_counts=(2, 3, 4)))
    suppress_repeated_early_terminations([early, later])
    assert not codes(early)
    assert early[2]['expected_count'] == 9
    assert early[2]['unique_dicom_objects'] == 7
    assert len(notes(early)) == 1


@pytest.mark.parametrize('retained', [5, 14, 26])
@pytest.mark.parametrize('name', ['3-Plane Localizer', 'HV 3PLoc Reference'])
def test_terminal_prefix_can_end_within_any_orientation_group(name, retained):
    left = run_localizer(plane_counts=(9, 9, 9))[:retained]
    right = run_localizer(number=2, time='143504', plane_counts=(9, 9, 9))
    for record in left + right:
        record.update(SeriesDescription=name, FrameOfReferenceUID='1.2.5310.100')
    early, later = checked(left), checked(right)
    original = deepcopy(early[1])
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == retained
    assert early[2]['expected_count'] == 27
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/002'
    assert notes(early)[0]['details']['suppressed_findings'] == [
        {'code': f.code, 'details': f.details} for f in original]


def test_5310_terminal_prefix_is_replaced_by_complete_recentered_localizer():
    left = run_localizer(plane_counts=(9, 9, 9))[:14]
    right = run_localizer(number=2, time='143504', plane_counts=(9, 9, 9))
    for record in right:
        record['ImagePositionPatient'] = [value + delta for value, delta in
                                          zip(record['ImagePositionPatient'], (0, -21.1, 109))]
    early, later = checked(left), checked(right)
    assert early[2]['orientation_groups'][0]['observed_spatial_locations'] == 9
    assert early[2]['orientation_groups'][1]['observed_spatial_locations'] == 5
    assert codes(early) == {'missing_images_at_end'}
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert later[1] == [] and later[2]['status'] == 'passed'
    assert len(notes(early)) == 1


@pytest.mark.parametrize('missing_number', [2, 10, 13])
def test_complete_repeat_replaces_prefix_with_internal_missing_images(missing_number):
    left = [r for r in run_localizer(plane_counts=(9, 9, 9))[:14]
            if r['InstanceNumber'] != missing_number]
    early = checked(left)
    before = deepcopy(early[1])
    later = checked(run_localizer(number=2, time='143504', plane_counts=(9, 9, 9)))
    suppress_repeated_early_terminations([early, later])
    assert before and not early[1] and early[2]['status'] == 'passed'
    assert notes(early)[0]['details']['suppressed_findings'] == [
        {'code': f.code, 'details': f.details} for f in before]


def test_6379_partial_last_orientation_is_replaced_by_complete_later_localizer():
    early = checked(run_localizer(time='124812')[14:20])
    later = checked(run_localizer(number=2, time='124927'))
    assert early[2]['first_instance'] == 15 and early[2]['last_instance'] == 20
    assert early[2]['unique_dicom_objects'] == 6 and early[2]['expected_count'] == 21
    assert codes(early) == {'spatial_coverage_incomplete'}
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == 6 and early[2]['expected_count'] == 21
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/002'


@pytest.mark.parametrize('retained', [(1,), (21,), (1, 3, 6, 8, 12, 17, 21), (8, 9, 11, 15, 17, 20)])
@pytest.mark.parametrize('name', ['3-Plane Localizer', 'HV 3PLoc Reference'])
def test_complete_repeat_replaces_arbitrary_partial_localizer_images(name, retained):
    left = [r for r in run_localizer() if r['InstanceNumber'] in retained]
    right = run_localizer(number=2, time='143504')
    for record in left + right:
        record.update(SeriesDescription=name, FrameOfReferenceUID='1.2.6379.100')
    early, later = checked(left[::-1]), checked(right[::-1])
    assert early[1]
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == len(retained)
    assert len(notes(early)) == 1


def test_repeat_orientation_numbering_order_can_differ_from_earlier_localizer():
    left = run_localizer()[14:20]
    right = run_localizer(number=2, time='143504')
    for record in right:
        number = record['InstanceNumber']
        number = number + 7 if number <= 14 else number - 14
        record['InstanceNumber'] = number
        record['SOPInstanceUID'] = f'1.2.8032.2.{number}'
        record['path'] = f'/exam/002/I{number:04d}.dcm'
    early, later = checked(left), checked(right[::-1])
    assert later[1] == [] and later[2]['status'] == 'passed'
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/002'


@pytest.mark.parametrize('mismatch', [None, 'SpacingBetweenSlices', 'InPlanePhaseEncodingDirection'])
def test_6525_localizer_repeat_allows_changed_orientation_parameters(mismatch):
    left, right = run_localizer(number=2), run_localizer(number=3, time='143504')
    for record in left + right:
        group = (record['InstanceNumber'] - 1) // 7
        spacing = (60, 10, 30)[group]
        record.update(SeriesDescription='Station 1', RepetitionTime=795.824, EchoTime=35.575,
                      SpacingBetweenSlices=spacing,
                      InPlanePhaseEncodingDirection=('COL', 'ROW', 'COL')[group])
        record['ImagePositionPatient'] = [value * spacing / 15 for value in record['ImagePositionPatient']]
    left = left[11:14]
    if mismatch:
        for record in right[7:14]:
            record[mismatch] = 11 if mismatch == 'SpacingBetweenSlices' else 'COL'
    early, later = checked(left), checked(right)
    assert codes(early) == {'spatial_coverage_incomplete'}
    assert later[1] == [] and later[2]['status'] == 'passed'
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [] and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == 3 and early[2]['expected_count'] == 21
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/003'


@pytest.mark.parametrize('problem', ['missing_repeat', 'incomplete_repeat', 'corrupt_repeat'])
def test_partial_orientation_prefix_still_requires_clean_complete_repeat(problem):
    early = checked(run_localizer()[:10])
    later = checked(run_localizer(number=2, time='143504')[:-1] if problem == 'incomplete_repeat'
                    else run_localizer(number=2, time='143504'))
    if problem == 'corrupt_repeat':
        later[1].append(finding('embedded_dicom_header', 'error', '/exam/002/I0001.dcm', 'Corrupt pixels'))
    before = deepcopy(early[1])
    suppress_repeated_early_terminations([early] if problem == 'missing_repeat' else [early, later])
    assert early[1] == before and early[1]
    assert not notes(early)


@pytest.mark.parametrize('partial_orientation', [False, True])
def test_complete_repeat_preserves_corruption_in_short_localizer(partial_orientation):
    early = checked(run_localizer()[:10] if partial_orientation else run_localizer()[7:])
    early[1].append(finding('embedded_dicom_header', 'error', '/exam/001/I0008.dcm', 'Corrupt pixels'))
    suppress_repeated_early_terminations([early, checked(run_localizer(number=2, time='143504'))])
    assert codes(early) == {'embedded_dicom_header'}
    assert early[2]['status'] == 'failed'
    assert len(notes(early)) == 1


@pytest.mark.parametrize('missing_number', [12, 21])
def test_missing_image_within_a_retained_orientation_is_superseded_by_repeat(missing_number):
    early = checked([r for r in run_localizer()[7:] if r['InstanceNumber'] != missing_number])
    suppress_repeated_early_terminations([early, checked(run_localizer(number=2, time='143504'))])
    assert not codes(early) and early[2]['status'] == 'passed'
    assert len(notes(early)) == 1


@pytest.mark.parametrize('problem,superseded', [
    ('no_repeat', False), ('incomplete_repeat', False), ('partial_repeat_groups', False),
    ('earlier_time', False), ('wrong_study', False), ('same_series_uid', False),
    ('wrong_protocol', True), ('changed_tr', True), ('changed_te', True),
    ('changed_spacing', True), ('changed_thickness', True), ('changed_matrix', True),
    ('rotated_planes', True), ('duplicate_early_sop', False), ('duplicate_early_plane', False),
    ('duplicate_repeat_sop', False), ('duplicate_repeat_plane', False),
    ('inconsistent_metadata', True), ('missing_expected_count', False), ('derived_repeat', False),
])
def test_localizer_repeat_needs_valid_later_data_without_parameter_matching(problem, superseded):
    left = run_localizer()[7:]
    right = run_localizer(number=2, time='143504')
    changes = {
        'earlier_time': ('SeriesTime', '143000'), 'wrong_study': ('StudyInstanceUID', '1.2.999'),
        'same_series_uid': ('SeriesInstanceUID', '1.2.8032.1'),
        'wrong_protocol': ('ProtocolName', 'another protocol'), 'changed_tr': ('RepetitionTime', 900),
        'changed_te': ('EchoTime', 60), 'changed_spacing': ('PixelSpacing', [1, 1]),
        'changed_thickness': ('SliceThickness', 5), 'changed_matrix': ('Rows', 128),
        'derived_repeat': ('ImageType', ['DERIVED', 'PRIMARY', 'OTHER']),
    }
    if problem in changes:
        key, value = changes[problem]
        for record in right:
            record[key] = value
    elif problem == 'incomplete_repeat':
        right.pop()
    elif problem == 'partial_repeat_groups':
        right = right[7:]
    elif problem == 'rotated_planes':
        def rotated(vector):
            x, y, z = vector
            return [(x - y) / sqrt(2), (x + y) / sqrt(2), z]
        for record in right:
            direction = record['ImageOrientationPatient']
            record['ImageOrientationPatient'] = rotated(direction[:3]) + rotated(direction[3:])
            record['ImagePositionPatient'] = rotated(record['ImagePositionPatient'])
    elif problem == 'duplicate_early_sop':
        left.append(deepcopy(left[-1]))
    elif problem == 'duplicate_early_plane':
        left[1]['ImagePositionPatient'] = left[0]['ImagePositionPatient'][:]
    elif problem == 'duplicate_repeat_sop':
        right[1]['SOPInstanceUID'] = right[0]['SOPInstanceUID']
    elif problem == 'duplicate_repeat_plane':
        right[1]['ImagePositionPatient'] = right[0]['ImagePositionPatient'][:]
    elif problem == 'inconsistent_metadata':
        right[7]['EchoTime'] = 60
    elif problem == 'missing_expected_count':
        for record in right:
            del record['GE_locations_in_acquisition']
    early = checked(left)
    suppress_repeated_early_terminations([early] + ([] if problem == 'no_repeat' else [checked(right)]))
    if superseded:
        assert not codes(early) and early[2]['status'] == 'passed'
        assert len(notes(early)) == 1
    else:
        assert 'spatial_coverage_incomplete' in codes(early)
        assert not notes(early)


def test_6525_first_station_is_replaced_despite_changed_tr_and_te():
    left = run_localizer(plane_counts=(5, 6, 10))[11:18]
    right = run_localizer(number=3, time='143504', plane_counts=(5, 6, 10))
    for record in left:
        record.update(SeriesDescription='Station 1', RepetitionTime=776.912, EchoTime=35.718)
    for record in right:
        record.update(SeriesDescription='Station 1', RepetitionTime=795.824, EchoTime=35.575)
    early, later = checked(left), checked(right)
    assert codes(early) == {'spatial_coverage_incomplete'}
    suppress_repeated_early_terminations([early, later])
    assert not codes(early) and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == 7 and early[2]['expected_count'] == 21
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/003'


def test_localizer_repeat_can_change_name_and_prescribed_location_total():
    left = run_localizer(plane_counts=(5, 6, 10))[11:18]
    right = run_localizer(number=3, time='143504', plane_counts=(9, 9, 9))
    for record in left:
        record.update(SeriesDescription='Station 1', ProtocolName='original setup')
    for record in right:
        record.update(SeriesDescription='HV 3PLoc Reference', ProtocolName='revised setup',
                      FrameOfReferenceUID='1.2.6525.new', Rows=512, Columns=512,
                      PixelSpacing=[1.25, 1.25], SliceThickness=5, RepetitionTime=500, EchoTime=30)
    early, later = checked(left), checked(right)
    assert early[2]['expected_count'] == 21 and later[2]['expected_count'] == 27
    assert not later[1]
    suppress_repeated_early_terminations([early, later])
    assert not codes(early) and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == 7 and early[2]['expected_count'] == 21
    assert notes(early)[0]['details']['repeated_by_path'] == '/exam/003'


@pytest.mark.parametrize('field', ['RepetitionTime', 'EchoTime'])
def test_recognized_incomplete_localizer_does_not_need_earlier_parameters(field):
    left = run_localizer()[14:20]
    for record in left:
        del record[field]
    early, later = checked(left), checked(run_localizer(number=2, time='143504'))
    assert early[2]['mode'] == 'localizer_mr'
    assert early[1]
    suppress_repeated_early_terminations([early, later])
    assert not codes(early) and early[2]['status'] == 'passed'
    assert early[2]['unique_dicom_objects'] == 6
    assert len(notes(early)) == 1


def test_localizer_repeat_preserves_independently_unavailable_earlier_geometry():
    left = run_localizer()[14:20]
    for record in left:
        del record['ImageOrientationPatient']
    early, later = checked(left), checked(run_localizer(number=2, time='143504'))
    assert early[2]['mode'] == 'localizer_mr'
    assert codes(early) == {'spatial_geometry_unavailable'}
    before = deepcopy(early[1])
    suppress_repeated_early_terminations([early, later])
    assert early[1] == before and early[2]['status'] == 'not_assessed'
    assert not notes(early)


def test_exam_coordinator_applies_localizer_repeat_context():
    units = []
    for records in (run_localizer()[7:], run_localizer(number=2, time='143504')):
        number = records[0]['SeriesNumber']
        unit = SimpleNamespace(exam='/exam', path=f'/exam/{number:03d}', label=f'{number:03d}')
        units.append((unit, records, SimpleNamespace()))
    findings, summaries = _exam_checks(units, 'server', {})
    assert not findings
    first = next(item for item in summaries if item['series_number'] == 1)
    assert first['numbering']['status'] == 'passed'
    assert first['numbering']['informational_notes'][0]['code'] == 'early_termination_repeated'


def test_exam_coordinator_does_not_use_another_exam_localizer_even_with_same_study_uid():
    units = []
    for exam, records in (('/exam_a', run_localizer()[7:]),
                          ('/exam_b', run_localizer(number=2, time='143504'))):
        number = records[0]['SeriesNumber']
        path = f'{exam}/{number:03d}'
        for record in records:
            record['unit_path'] = path
            record['path'] = f'{path}/I{record["InstanceNumber"]:04d}.dcm'
        unit = SimpleNamespace(exam=exam, path=path, label=f'{number:03d}')
        units.append((unit, records, SimpleNamespace()))
    findings, summaries = _exam_checks(units, 'server', {})
    assert any(item.code == 'spatial_coverage_incomplete' for item in findings)
    early = next(item for item in summaries if item['exam'] == '/exam_a')
    assert early['numbering']['status'] == 'needs_review'
    assert not early['numbering'].get('informational_notes')
