"""A partial MR acquisition needs a complete later replacement, never PET."""
from copy import deepcopy
from types import SimpleNamespace

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.exam_rules import suppress_repeated_early_terminations
from lucid.models import finding
from lucid.validator import _exam_checks, validate_exam
from test_completeness import pet
from test_dicom import image_file
from test_exam_rules import checked, codes, interleaved_stop, run
from test_localizer_repeat_rules import run_localizer


def repeat_note(result):
    return next((note for note in result[2].get('informational_notes', [])
                 if note['code'] == 'early_termination_repeated'), None)


def test_two_incomplete_matching_mr_acquisitions_keep_their_findings_and_raise_error():
    early = checked(run(volumes=2))
    later = checked(run(volumes=3, number=17, time='120200'))
    suppress_repeated_early_terminations([early, later])
    for result in (early, later):
        assert 'temporal_coverage_incomplete' in codes(result)
        assert repeat_note(result) is None
    assert any(item.severity == 'error' for result in (early, later) for item in result[1])
    for result in (early, later):
        if any(item.severity == 'error' for item in result[1]):
            assert result[2]['status'] == 'failed'


@pytest.mark.parametrize('reverse_input', [False, True])
def test_later_complete_acquisition_resolves_every_earlier_partial_in_the_chain(reverse_input):
    early = checked(run(volumes=2))
    middle = checked(run(volumes=3, number=17, time='120200'))
    final = checked(run(volumes=4, number=18, time='120400'))
    ordered = [early, middle, final]
    suppress_repeated_early_terminations(ordered[::-1] if reverse_input else ordered)
    for result in (early, middle):
        assert not result[1]
        assert result[2]['status'] == 'passed'
        assert repeat_note(result)['details']['repeated_by_series_number'] == 18
    assert not final[1]


@pytest.mark.parametrize('problem', [
    'missing_last_image', 'missing_middle_image', 'duplicate_spatial_plane',
    'duplicate_sop', 'duplicate_instance', 'nonpositive_instance', 'missing_geometry',
])
def test_a_later_scan_with_unresolved_completeness_problems_cannot_replace_a_partial(problem):
    early = checked(run(volumes=2))
    records = run(volumes=4, number=17, time='120200')
    if problem == 'missing_last_image':
        records.pop()
    elif problem == 'missing_middle_image':
        records.pop(8)
    elif problem == 'duplicate_spatial_plane':
        records[-1]['ImagePositionPatient'] = deepcopy(records[-2]['ImagePositionPatient'])
    elif problem == 'duplicate_sop':
        records[-1]['SOPInstanceUID'] = records[-2]['SOPInstanceUID']
    elif problem == 'duplicate_instance':
        records[-1]['InstanceNumber'] = records[-2]['InstanceNumber']
    elif problem == 'nonpositive_instance':
        records[-1]['InstanceNumber'] = 0
    elif problem == 'missing_geometry':
        for record in records:
            del record['ImagePositionPatient']
    later = checked(records)
    suppress_repeated_early_terminations([early, later])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert repeat_note(early) is None


def test_count_complete_later_series_with_known_integrity_error_is_not_a_valid_replacement():
    early = checked(run(volumes=2))
    later = checked(run(volumes=4, number=17, time='120200'))
    later[1].append(finding('embedded_dicom_header', 'error', '/exam/017/I0001.dcm',
                            'Corrupted pixels'))
    suppress_repeated_early_terminations([early, later])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert repeat_note(early) is None
    assert 'embedded_dicom_header' in codes(later)


@pytest.mark.parametrize('field,value', [
    ('Modality', 'PT'), ('ImageType', ['DERIVED', 'PRIMARY']),
])
def test_ineligible_later_series_cannot_supply_the_required_complete_original_mr(field, value):
    early = checked(run(volumes=2))
    records = run(volumes=4, number=17, time='120200')
    for record in records:
        record[field] = value
    suppress_repeated_early_terminations([early, checked(records)])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert repeat_note(early) is None


@pytest.mark.parametrize('description', ['SCAN_dynamic', 'i3_dynamic'])
def test_complete_later_manual_pet_never_suppresses_the_earlier_partial_review(description):
    results = []
    for number, count, time in ((402, 3, '120000'), (405, 6, '120200')):
        records = pet(slices=3, times=2, kind='DYNAMIC')[:count]
        for record in records:
            record.update(StudyInstanceUID='1.2.3', SeriesInstanceUID=f'1.2.3.{number}',
                          SeriesNumber=number, SeriesDescription=description,
                          Manufacturer='GE MEDICAL SYSTEMS', ImageType=['ORIGINAL', 'PRIMARY'],
                          GE_reconstruction_protocol_creator='GEMS_PETD_01',
                          GE_reconstruction_protocol='', GE_reconstruction_protocol_present=True,
                          SeriesDate='20261116', SeriesTime=time, unit_path=f'/exam/{number}')
            record['SOPInstanceUID'] += f'.{number}'
        issues, summary = check_completeness(records, f'/exam/{number}')
        results.append((records, issues, summary))
    before = [(item.code, item.severity, deepcopy(item.details)) for item in results[0][1]]
    assert before and all(severity == 'review' for _, severity, _ in before)
    assert not results[1][1]
    suppress_repeated_early_terminations(results)
    assert [(item.code, item.severity, item.details) for item in results[0][1]] == before
    assert repeat_note(results[0]) is None


def test_interleaved_partial_volume_still_requires_a_complete_repeat():
    early = checked(interleaved_stop())
    later = checked(run(volumes=3, planned=4, slices=12, number=17, time='120200'))
    suppress_repeated_early_terminations([early, later])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert repeat_note(early) is None


def coordinator_records(kind):
    if kind == 'localizer':
        early = run_localizer()[7:]
        later = run_localizer(number=2, time='143504')
        expected_code = 'spatial_coverage_incomplete'
    else:
        early = run(volumes=2)
        later = run(volumes=4, number=17, time='120200')
        expected_code = 'temporal_coverage_incomplete'
    for record in early + later:
        record['path'] = f'{record["unit_path"]}/I{record["InstanceNumber"]:04}.dcm'
    return early, later, expected_code


def units_for(groups):
    return [(SimpleNamespace(exam='/exam', path=records[0]['unit_path'],
                             label=f'{records[0]["SeriesNumber"]:03}'),
             records, SimpleNamespace()) for records in groups]


@pytest.mark.parametrize('kind', ['multivolume', 'localizer'])
def test_coordinator_external_file_corruption_blocks_a_count_complete_replacement(kind):
    early, later, expected_code = coordinator_records(kind)
    problem = finding('pixel_length_mismatch', 'error', later[0]['path'], 'Truncated pixels')
    findings, summaries = _exam_checks(units_for([early, later]), 'server', {},
                                      input_findings=[problem])
    assert expected_code in {item.code for item in findings}
    first = next(item for item in summaries if item['series_number'] == early[0]['SeriesNumber'])
    assert not any(note['code'] == 'early_termination_repeated'
                   for note in first['numbering'].get('informational_notes', []))
    assert problem.code == 'pixel_length_mismatch' and problem.severity == 'error'


@pytest.mark.parametrize('kind', ['multivolume', 'localizer'])
def test_coordinator_sop_conflict_anchored_in_earlier_folder_also_blocks_later_replacement(kind):
    early, later, expected_code = coordinator_records(kind)
    later[0]['SOPInstanceUID'] = early[0]['SOPInstanceUID']
    early[0]['decoded_pixel_sha256'] = 'earlier-pixels'
    later[0]['decoded_pixel_sha256'] = 'different-later-pixels'
    findings, summaries = _exam_checks(units_for([early, later]), 'server', {})
    conflict = next(item for item in findings if item.code == 'conflicting_sop_pixels')
    assert conflict.path == early[0]['unit_path']
    assert later[0]['path'] in conflict.details['files']
    assert expected_code in {item.code for item in findings}
    first = next(item for item in summaries if item['series_number'] == early[0]['SeriesNumber'])
    assert not any(note['code'] == 'early_termination_repeated'
                   for note in first['numbering'].get('informational_notes', []))


def test_actual_dicom_corruption_in_later_scan_prevents_early_tail_suppression(tmp_path):
    paths = []
    fields = ('StudyInstanceUID', 'SeriesInstanceUID', 'SeriesNumber', 'SeriesDescription',
              'ProtocolName', 'MRAcquisitionType', 'Manufacturer', 'ImageType',
              'InstanceNumber', 'NumberOfTemporalPositions', 'TemporalPositionIdentifier',
              'ImageOrientationPatient', 'ImagePositionPatient', 'PixelSpacing',
              'SliceThickness', 'RepetitionTime', 'EchoTime', 'FlipAngle', 'SpacingBetweenSlices',
              'RectilinearPhaseEncodeReordering', 'InPlanePhaseEncodingDirection',
              'SeriesDate', 'SeriesTime', 'AcquisitionNumber', 'EchoNumbers')
    for records in (run(volumes=2), run(volumes=4, number=17, time='120200')):
        folder = tmp_path / f'{records[0]["SeriesNumber"]:03}'
        folder.mkdir()
        for record in records:
            path, image = image_file(folder, **{key: record[key] for key in fields if key in record})
            image.add_new((0x21, 0x10), 'LO', 'GEMS_RELA_01')
            image.add_new((0x21, 0x104F), 'SS', 4)
            image.save_as(path, enforce_file_format=True)
            final = folder / f'I{record["InstanceNumber"]:04}.dcm'
            path.rename(final)
            paths.append(final)
    clean = validate_exam(tmp_path, layout='server')
    assert clean['findings'] == []
    first = next(s for s in clean['series'] if s['series_number'] == 16)
    assert any(note['code'] == 'early_termination_repeated'
               for note in first['numbering']['informational_notes'])
    image = pydicom.dcmread(paths[-1])
    image.PixelData = b'\0\0'
    image.save_as(paths[-1], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert {'pixel_length_mismatch', 'temporal_coverage_incomplete'} <= {
        item['code'] for item in report['findings']}
    first = next(s for s in report['series'] if s['series_number'] == 16)
    assert not any(note['code'] == 'early_termination_repeated'
                   for note in first['numbering'].get('informational_notes', []))
