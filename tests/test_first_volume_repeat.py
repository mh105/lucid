"""A first-volume diffusion fragment needs a clean matching later acquisition."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lucid.exam_rules import suppress_repeated_early_terminations
from lucid.models import finding
from lucid.validator import _exam_checks
from test_exam_rules import checked, codes
from test_multiband_terminal_prefix import packet_stop


def fragment_and_repeat(*, packets=9, retained=None, planned=5, descending=False, first_parity=0):
    early = packet_stop(packets=packets, received=1, planned=planned,
                        retained_packets=retained, descending=descending, first_parity=first_parity)
    later = packet_stop(packets=packets, received=planned, planned=planned,
                        retained_packets=range(packets))
    for records, number, time in ((early, 13, '120000'), (later, 14, '120200')):
        for record in records:
            record.update(SeriesDescription='Research diffusion' + (' RPT' if number == 14 else ''),
                          SeriesNumber=number, SeriesInstanceUID=f'1.2.3.{number}',
                          FrameOfReferenceUID='1.2.3.4', SeriesTime=time,
                          unit_path=f'/exam/{number:03d}')
            record['SOPInstanceUID'] += f'.{number}'
    return early, later


def repeat_note(result):
    return next((note for note in result[2].get('informational_notes', [])
                 if note['code'] == 'early_termination_repeated'), None)


@pytest.mark.parametrize('retained_count', [6, 11, 2])
def test_first_partial_b0_shapes_pass_only_with_a_complete_later_repeat(retained_count):
    early_records, later_records = fragment_and_repeat(
        packets=21, retained=range(0, 2 * retained_count, 2), planned=121)
    early, later = checked(early_records[::-1]), checked(later_records[::-1])
    assert early[1] and repeat_note(early) is None
    before = deepcopy(early[2])
    suppress_repeated_early_terminations([later, early])
    assert not early[1] and early[2]['status'] == 'passed'
    note = repeat_note(early)
    assert note['details']['repeated_by_path'] == '/exam/014'
    candidate = note['details']['interleaved_terminal_volume']
    assert candidate['first_volume_fragment']
    assert candidate['complete_prior_volumes'] == 0
    assert candidate['retained_acquisition_packets'] == retained_count
    for field, value in before.items():
        if field not in {'status', 'informational_notes'}:
            assert early[2][field] == value
    assert early[2]['unique_dicom_objects'] == 3 * retained_count
    assert early[2]['expected_count'] == 7623
    assert early[2]['observed_volumes'] == 1


def test_first_fragment_remains_a_finding_without_the_later_repeat():
    records, _ = fragment_and_repeat()
    early = checked(records)
    suppress_repeated_early_terminations([early])
    assert early[1] and early[2]['status'] == 'failed'
    assert repeat_note(early) is None


@pytest.mark.parametrize('descending,first_parity', [(False, 0), (False, 1), (True, 0), (True, 1)])
def test_the_later_grid_supports_all_packet_prefix_directions(descending, first_parity):
    early_records, later_records = fragment_and_repeat(
        packets=11, descending=descending, first_parity=first_parity)
    early = checked(early_records[::-1])
    suppress_repeated_early_terminations([early, checked(later_records[::-1])])
    assert not early[1]
    candidate = repeat_note(early)['details']['interleaved_terminal_volume']
    assert candidate['candidate_slice_order'] == ('descending' if descending else 'ascending')
    assert candidate['first_parity'] == first_parity


def test_standard_multiband_metadata_and_a_changed_receive_coil_are_supported():
    early_records, later_records = fragment_and_repeat()
    for record in later_records:
        record['ParallelReductionFactorOutOfPlane'] = record.pop('GE_multiband_factor')
        record['ReceiveCoilName'] = '48HAP+14PA'
    early = checked(early_records)
    suppress_repeated_early_terminations([early, checked(later_records)])
    assert not early[1] and repeat_note(early)


def test_coarse_later_export_clocks_do_not_determine_the_earlier_fragment_order():
    early_records, later_records = fragment_and_repeat(
        packets=21, retained=range(0, 22, 2), planned=121)
    for record in later_records:
        number = record['InstanceNumber']
        record['AcquisitionTime'] = f'1326{25 if number == 1 else 26 + (number - 2) // 2000:02d}'
    assert len({record['AcquisitionTime'] for record in later_records[:63]}) == 2
    early = checked(early_records)
    suppress_repeated_early_terminations([early, checked(later_records)])
    assert not early[1] and repeat_note(early)


@pytest.mark.parametrize('problem', [
    'broken_packet', 'nonprefix', 'duplicate_sop', 'duplicate_instance', 'shared_sop',
    'changed_plane_mapping', 'shifted_plane', 'changed_bvalue', 'changed_gradient',
    'mixed_bvalue', 'mixed_gradient', 'missing_factor', 'conflicting_factor',
    'invalid_factor', 'changed_prescription', 'contradictory_total',
    'derived', 'other_vendor', 'missing_geometry', 'not_first_volume',
])
def test_first_fragment_exception_preserves_unexplained_loss_and_invalid_evidence(problem):
    early_records, later_records = fragment_and_repeat(
        retained=(0, 2, 6, 8) if problem == 'nonprefix' else None)
    if problem == 'broken_packet':
        early_records.pop()
    elif problem == 'duplicate_sop':
        early_records.append(deepcopy(early_records[-1]))
    elif problem == 'duplicate_instance':
        record = deepcopy(early_records[-1])
        record['SOPInstanceUID'] += '.999'
        early_records.append(record)
    elif problem == 'shared_sop':
        early_records[0]['SOPInstanceUID'] = later_records[0]['SOPInstanceUID']
    elif problem == 'changed_plane_mapping':
        early_records[0]['ImagePositionPatient'], early_records[1]['ImagePositionPatient'] = (
            early_records[1]['ImagePositionPatient'], early_records[0]['ImagePositionPatient'])
    elif problem == 'shifted_plane':
        early_records[0]['ImagePositionPatient'][2] += .1
    elif problem in {'changed_bvalue', 'changed_gradient', 'missing_factor', 'conflicting_factor',
                     'invalid_factor', 'changed_prescription', 'derived', 'other_vendor',
                     'missing_geometry', 'not_first_volume'}:
        for record in early_records:
            if problem == 'changed_bvalue':
                record['GE_bvalue'] = 1000
            elif problem == 'changed_gradient':
                record['GE_gradient'] = [0, 1, 0]
            elif problem == 'missing_factor':
                del record['GE_multiband_factor']
            elif problem == 'conflicting_factor':
                record['ParallelReductionFactorOutOfPlane'] = 2
            elif problem == 'invalid_factor':
                record['GE_multiband_factor'] = 3.5
            elif problem == 'changed_prescription':
                record.update(GE_diffusion_directions=3, GE_diffusion_b0_volumes=2)
            elif problem == 'derived':
                record['ImageType'] = ['DERIVED', 'PRIMARY']
            elif problem == 'other_vendor':
                record['Manufacturer'] = 'SIEMENS'
            elif problem == 'missing_geometry':
                del record['ImagePositionPatient']
            else:
                record['InstanceNumber'] += 27
    elif problem == 'mixed_bvalue':
        early_records[0]['GE_bvalue'] = 1000
    elif problem == 'mixed_gradient':
        early_records[0]['GE_gradient'] = [0, 1, 0]
    else:
        early_records[0]['GE_images_in_series'] += 27
    early, later = checked(early_records), checked(later_records)
    suppress_repeated_early_terminations([early, later])
    assert early[1] and repeat_note(early) is None


@pytest.mark.parametrize('field,value', [
    ('ProtocolName', 'different protocol'), ('SeriesDescription', 'different diffusion'),
    ('StudyInstanceUID', '1.2.999'), ('SeriesInstanceUID', '1.2.3.13'),
    ('FrameOfReferenceUID', '1.2.888'), ('FrameOfReferenceUID', ''),
    ('SeriesTime', None), ('SeriesDate', None),
    ('SeriesTime', '115900'), ('RepetitionTime', 4000), ('EchoTime', 80),
    ('PixelSpacing', [2, 2]), ('RectilinearPhaseEncodeReordering', 'REVERSE_LINEAR'),
    ('InPlanePhaseEncodingDirection', 'ROW'), ('GE_multiband_factor', 1),
    ('ImageType', ['DERIVED', 'PRIMARY']),
])
def test_changed_or_earlier_later_output_does_not_replace_the_first_fragment(field, value):
    early_records, later_records = fragment_and_repeat()
    for record in later_records:
        record[field] = value
    early = checked(early_records)
    suppress_repeated_early_terminations([early, checked(later_records)])
    assert early[1] and repeat_note(early) is None


@pytest.mark.parametrize('problem', ['incomplete', 'integrity', 'related_integrity',
                                     'changed_prescription', 'changed_first_bvalue',
                                     'changed_first_gradient'])
def test_replacement_requires_complete_clean_matching_diffusion_evidence(problem):
    early_records, later_records = fragment_and_repeat()
    if problem == 'incomplete':
        later_records.pop()
    elif problem == 'changed_prescription':
        for record in later_records:
            record.update(GE_diffusion_directions=3, GE_diffusion_b0_volumes=2)
    elif problem.startswith('changed_first_'):
        for record in later_records[:27]:
            record['GE_bvalue' if problem.endswith('bvalue') else 'GE_gradient'] = (
                1000 if problem.endswith('bvalue') else [0, 1, 0])
    early, later = checked(early_records), checked(later_records)
    blocker = finding('embedded_dicom_header', 'error', '/exam/014/I0001.dcm', 'Corrupted pixels')
    if problem == 'integrity':
        later[1].append(blocker)
    suppress_repeated_early_terminations(
        [early, later], [blocker] if problem == 'related_integrity' else [])
    assert early[1] and repeat_note(early) is None


def test_independent_finding_on_the_earlier_fragment_is_preserved():
    early_records, later_records = fragment_and_repeat()
    early, later = checked(early_records), checked(later_records)
    blocker = finding('embedded_dicom_header', 'error', '/exam/013/I0001.dcm', 'Corrupted pixels')
    early[1].append(blocker)
    suppress_repeated_early_terminations([early, later])
    assert early[1] == [blocker] and early[2]['status'] == 'failed'
    assert repeat_note(early)


def test_missing_earlier_series_clock_does_not_fall_back_to_series_number():
    early_records, later_records = fragment_and_repeat()
    for record in early_records:
        del record['SeriesTime']
    early = checked(early_records)
    suppress_repeated_early_terminations([early, checked(later_records)])
    assert early[1] and repeat_note(early) is None


def test_broken_fragment_and_incomplete_repeat_leave_findings_unchanged():
    early_records, later_records = fragment_and_repeat()
    early_records.pop()
    later_records.pop()
    early, later = checked(early_records), checked(later_records)
    before = [[deepcopy(item.to_dict()) for item in result[1]] for result in (early, later)]
    suppress_repeated_early_terminations([early, later])
    assert [[item.to_dict() for item in result[1]] for result in (early, later)] == before
    assert repeat_note(early) is None


def test_distributed_missing_planes_across_volumes_are_not_a_first_fragment():
    _, records = fragment_and_repeat()
    damaged = [record for record in records if (record['InstanceNumber'] - 1) % 27 not in {0, 2, 9, 11, 18, 20}]
    for record in damaged:
        record.update(SeriesNumber=13, SeriesInstanceUID='1.2.3.13', SeriesTime='120000')
        record['SOPInstanceUID'] += '.damaged'
    _, later_records = fragment_and_repeat()
    early = checked(damaged)
    suppress_repeated_early_terminations([early, checked(later_records)])
    assert early[1] and repeat_note(early) is None


def test_exam_coordinator_recognizes_the_first_fragment_repeat():
    groups = []
    for records in fragment_and_repeat():
        groups.append((SimpleNamespace(exam='/exam', path=records[0]['unit_path'],
                                      label=str(records[0]['SeriesNumber'])), records, SimpleNamespace()))
    findings, summaries = _exam_checks(groups, 'server', {})
    assert not findings
    earlier = next(summary for summary in summaries if summary['series_number'] == 13)
    assert earlier['numbering']['informational_notes'][0]['code'] == 'early_termination_repeated'
