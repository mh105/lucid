"""A complete later localizer can replace whole missing orientation groups."""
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


def test_complete_repeat_preserves_corruption_in_short_localizer():
    early = checked(run_localizer()[7:])
    early[1].append(finding('embedded_dicom_header', 'error', '/exam/001/I0008.dcm', 'Corrupt pixels'))
    suppress_repeated_early_terminations([early, checked(run_localizer(number=2, time='143504'))])
    assert codes(early) == {'embedded_dicom_header'}
    assert early[2]['status'] == 'failed'
    assert len(notes(early)) == 1


@pytest.mark.parametrize('missing_number', [12, 21])
def test_missing_image_within_a_retained_orientation_is_not_explained_by_repeat(missing_number):
    early = checked([r for r in run_localizer()[7:] if r['InstanceNumber'] != missing_number])
    suppress_repeated_early_terminations([early, checked(run_localizer(number=2, time='143504'))])
    assert 'spatial_coverage_incomplete' in codes(early)
    assert not notes(early)


@pytest.mark.parametrize('problem', [
    'no_repeat', 'incomplete_repeat', 'partial_repeat_groups', 'earlier_time', 'wrong_study',
    'same_series_uid', 'wrong_protocol', 'changed_tr', 'changed_te', 'changed_spacing',
    'changed_thickness', 'changed_matrix', 'rotated_planes', 'changed_plane_position',
    'duplicate_early_sop', 'duplicate_early_plane', 'duplicate_repeat_sop',
    'duplicate_repeat_plane', 'inconsistent_metadata', 'missing_expected_count', 'derived_repeat',
])
def test_unverified_or_unmatched_localizer_repeat_does_not_hide_missing_planes(problem):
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
    elif problem == 'changed_plane_position':
        right[7]['ImagePositionPatient'][0] += 5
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
    assert 'spatial_coverage_incomplete' in codes(early)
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
