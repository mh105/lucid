"""Early-stop exceptions require observed acquisition context, not counts alone."""
from types import SimpleNamespace

import pytest

from lucid.completeness import check_completeness
from lucid.exam_rules import suppress_repeated_early_terminations
from lucid.models import finding
from lucid.validator import _exam_checks
from test_completeness import mr


def run(volumes=2, planned=4, slices=4, number=16, time='120000'):
    records = mr(slices=slices, volumes=volumes, temporal=planned, explicit_temporal=True)
    for record in records:
        record.update(StudyInstanceUID='1.2.3', SeriesInstanceUID=f'1.2.3.{number}', SeriesNumber=number,
                      SeriesDescription='rs-fMRI', ProtocolName='rest protocol', MRAcquisitionType='2D',
                      Manufacturer='GE MEDICAL SYSTEMS', ImageType=['ORIGINAL', 'PRIMARY'],
                      Rows=64, Columns=64, PixelSpacing=[3.75, 3.75], SliceThickness=1,
                      RepetitionTime=3000, EchoTime=30, FlipAngle=80, SpacingBetweenSlices=1,
                      RectilinearPhaseEncodeReordering='LINEAR', InPlanePhaseEncodingDirection='COL',
                      SeriesDate='20261116', SeriesTime=time,
                      unit_path=f'/exam/{number:03d}')
        record['SOPInstanceUID'] += f'.{number}'
    return records


def checked(records):
    findings, summary = check_completeness(records, records[0]['unit_path'])
    return records, findings, summary


def codes(result):
    return {item.code for item in result[1]}


def test_later_matching_repeat_suppresses_only_trailing_volume_count_finding():
    early, later = checked(run()), checked(run(volumes=4, number=17, time='120200'))
    early[1].append(finding('embedded_dicom_header', 'error', '/exam/016/image', 'Corrupted pixels'))
    suppress_repeated_early_terminations([early, later])
    assert codes(early) == {'embedded_dicom_header'}
    note = early[2]['informational_notes'][0]
    assert note['code'] == 'early_termination_repeated'
    assert note['details']['missing_trailing_volume_range'] == [3, 4]
    assert note['details']['repeated_by_series_number'] == 17
    assert early[2]['status'] == 'failed'


@pytest.mark.parametrize('shift', [(0, 0, 100), (40, 0, 0)])
def test_nonlocalizer_repeat_with_different_physical_positions_does_not_replace_early_scan(shift):
    early = checked(run())
    records = run(volumes=4, number=17, time='120200')
    for record in records:
        record['ImagePositionPatient'] = [value + offset for value, offset
                                          in zip(record['ImagePositionPatient'], shift)]
    later = checked(records)
    assert not codes(later)
    suppress_repeated_early_terminations([early, later])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert not early[2].get('informational_notes')


@pytest.mark.parametrize('roundoff', ['uniform', 'alternating'])
def test_nonlocalizer_repeat_position_matching_tolerates_roundoff_and_record_order(roundoff):
    early = checked(run())
    records = run(volumes=4, number=17, time='120200')
    for record in records:
        offsets = [.0005] * 3 if roundoff == 'uniform' else [
            .0005 if record['InstanceNumber'] % 2 else -.0005, 0, 0]
        record['ImagePositionPatient'] = [value + offset for value, offset
                                          in zip(record['ImagePositionPatient'], offsets)]
    later = checked(records[::-1])
    assert not codes(later)
    suppress_repeated_early_terminations([early, later])
    assert not codes(early)
    assert early[2]['informational_notes'][0]['code'] == 'early_termination_repeated'


@pytest.mark.parametrize('changed,value', [
    ('ProtocolName', 'another protocol'), ('RepetitionTime', 2000), ('EchoTime', 35),
    ('PixelSpacing', [2, 2]), ('SeriesTime', '115900'), ('StudyInstanceUID', '1.2.4'),
    ('SeriesInstanceUID', '1.2.3.16'), ('ImageType', ['DERIVED', 'PRIMARY']), ('Modality', 'PT'),
    ('FlipAngle', 60), ('SpacingBetweenSlices', 2),
    ('RectilinearPhaseEncodeReordering', 'REVERSE_LINEAR'), ('InPlanePhaseEncodingDirection', 'ROW'),
])
def test_same_description_does_not_hide_unmatched_or_earlier_acquisitions(changed, value):
    early, repeat = checked(run()), run(volumes=4, number=17, time='120200')
    for record in repeat:
        record[changed] = value
    suppress_repeated_early_terminations([early, checked(repeat)])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert not early[2].get('informational_notes')


def test_internal_missing_volume_is_not_mistaken_for_a_trailing_stop():
    records = [record for record in run(volumes=3) if record['TemporalPositionIdentifier'] != 2]
    early, later = checked(records), checked(run(volumes=4, number=17, time='120200'))
    suppress_repeated_early_terminations([early, later])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert not early[2].get('informational_notes')


def test_unexplained_partial_last_volume_is_not_suppressed_by_a_repeat():
    early = checked(run()[:-1])
    suppress_repeated_early_terminations([early, checked(run(volumes=4, number=17, time='120200'))])
    assert 'temporal_coverage_incomplete' in codes(early)
    assert not early[2].get('informational_notes')


def test_exam_coordinator_uses_later_series_context():
    units = []
    for records in (run(), run(volumes=4, number=17, time='120200')):
        number = records[0]['SeriesNumber']
        unit = SimpleNamespace(exam='/exam', path=f'/exam/{number:03d}', label=f'{number:03d}')
        units.append((unit, records, SimpleNamespace()))
    findings, summaries = _exam_checks(units, 'server', {})
    assert not findings
    first = next(item for item in summaries if item['series_number'] == 16)
    assert first['numbering']['status'] == 'passed'
    assert first['numbering']['informational_notes'][0]['code'] == 'early_termination_repeated'


def interleaved_stop(planned=4, received=2, retained_packets=(0, 2)):
    records = run(volumes=received, planned=planned, slices=12)
    # Three simultaneous bands of four positions. The recorded packet timing
    # is 0, 2, 1, 3; the retained packets are a strict acquisition-time prefix.
    timing = {0: '.000', 2: '.100', 1: '.200', 3: '.300'}
    result = []
    for record in records:
        volume = record['TemporalPositionIdentifier']
        plane = (record['InstanceNumber'] - 1) % 12
        packet = plane % 4
        record['GE_multiband_factor'] = 3
        record['AcquisitionTime'] = f'1200{(volume - 1) * 3:02d}' + timing[packet]
        if volume != received or packet in retained_packets:
            result.append(record)
    return result


def test_timed_last_multiband_volume_interleaving_is_informational():
    result = checked(interleaved_stop())
    assert codes(result) == {'temporal_coverage_incomplete'}
    assert result[2]['missing_number_count'] > 0  # Preserve actual numbering evidence.
    note = result[2]['informational_notes'][0]
    assert note['code'] == 'incomplete_multiband_interleaving'
    assert note['details']['multiband_factor'] == 3
    assert note['details']['observed_last_volume_locations'] == 6


def test_multiband_exception_can_cover_partial_final_planned_volume():
    result = checked(interleaved_stop(planned=2))
    assert codes(result) == set()
    assert result[2]['status'] == 'passed'
    assert result[2]['informational_notes'][0]['code'] == 'incomplete_multiband_interleaving'


def test_timed_interleaved_stop_can_include_the_highest_terminal_image_number():
    records = interleaved_stop(planned=2, retained_packets=(3, 1))
    # Actual acquisition starts at the spatially highest packet. Its highest
    # DICOM number does not establish that the last acquisition finished.
    timing = {3: '.000', 1: '.100', 2: '.200', 0: '.300'}
    for record in records:
        volume = record['TemporalPositionIdentifier']
        packet = (record['InstanceNumber'] - 1) % 4
        record['AcquisitionTime'] = f'1200{(volume - 1) * 3:02d}' + timing[packet]
    result = checked(records)
    assert max(record['InstanceNumber'] for record in records) == result[2]['expected_count'] == 24
    assert not codes(result)
    assert result[2]['informational_notes'][0]['code'] == 'incomplete_multiband_interleaving'


def test_terminal_number_plus_nonprefix_missing_multiband_packets_remains_error():
    result = checked(interleaved_stop(planned=2, retained_packets=(3, 1)))
    assert 'image_number_gaps' in codes(result)
    assert result[2]['status'] == 'failed'


def test_multiband_partial_volume_plus_later_repeat_has_no_count_finding():
    early, later = checked(interleaved_stop()), checked(run(volumes=4, slices=12, number=17, time='120200'))
    suppress_repeated_early_terminations([early, later])
    assert not codes(early)
    assert early[2]['status'] == 'passed'
    assert {note['code'] for note in early[2]['informational_notes']} == {
        'incomplete_multiband_interleaving', 'early_termination_repeated'}


@pytest.mark.parametrize('change', ['no_factor', 'factor_one', 'no_timing', 'ambiguous_timing', 'incomplete_band'])
def test_multiband_or_missing_terminal_number_alone_does_not_hide_internal_holes(change):
    records = interleaved_stop()
    for record in records:
        if change == 'no_factor':
            del record['GE_multiband_factor']
        elif change == 'factor_one':
            record['GE_multiband_factor'] = 1
        elif change == 'no_timing':
            del record['AcquisitionTime']
        elif change == 'ambiguous_timing':
            record['AcquisitionTime'] = '120000'
    if change == 'incomplete_band':
        records = [record for record in records if record['InstanceNumber'] != 13]
    result = checked(records)
    assert 'image_number_gaps' in codes(result)
    assert next(item for item in result[1] if item.code == 'image_number_gaps').severity == 'error'
    assert not result[2].get('informational_notes')


def test_nonprefix_multiband_packets_remain_errors():
    result = checked(interleaved_stop(retained_packets=(0, 1)))
    assert 'image_number_gaps' in codes(result)
    assert result[2]['status'] == 'failed'


def test_missing_interleaved_planes_in_an_earlier_volume_remain_errors():
    records = interleaved_stop()
    later = run(volumes=3, slices=12)
    records.extend(record for record in later if record['TemporalPositionIdentifier'] == 3)
    result = checked(records)
    assert 'image_number_gaps' in codes(result)
    assert result[2]['status'] == 'failed'


@pytest.mark.parametrize('field,changed', [('FlipAngle', 60), ('RectilinearPhaseEncodeReordering', 'REVERSE_LINEAR')])
def test_inconsistent_optional_metadata_is_not_equivalent_to_missing_metadata(field, changed):
    early_records, later_records = run(), run(volumes=4, number=17, time='120200')
    early_records[0][field] = later_records[0][field] = changed
    early, later = checked(early_records), checked(later_records)
    suppress_repeated_early_terminations([early, later])
    assert 'temporal_coverage_incomplete' in codes(early)


def ge_diffusion_run(volumes, number=14, time='120000', original=False):
    records = run(volumes=volumes, planned=33, slices=80, number=number, time=time)
    for record in records:
        del record['NumberOfTemporalPositions'], record['TemporalPositionIdentifier']
        record.update(SeriesDescription=('ORIG: ' if original else '') + 'Ax DTI WB 2.0',
                      RepetitionTime=17000, GE_diffusion_type=16, GE_diffusion_directions=30,
                      GE_diffusion_b0_volumes=3, GE_vas_collapse=16, GE_num_echoes=1,
                      SoftwareVersions=['30', 'LX'], AcquisitionTime='131001')
    return records


def interrupted_diffusion(last=7, original=False):
    records = ge_diffusion_run(last, original=original)
    retained = set(range(0, 55, 2)) if last == 7 else set(range(0, 80, 2)) | set(range(1, 35, 2))
    return [record for record in records if (record['InstanceNumber'] - 1) // 80 + 1 < last
            or (record['InstanceNumber'] - 1) % 80 in retained]


@pytest.mark.parametrize('last,files', [(7, 508), (8, 617)])
@pytest.mark.parametrize('original', [False, True])
def test_real_ge_interleaved_partial_shapes_do_not_need_a_later_repeat(last, files, original):
    early = checked(interrupted_diffusion(last, original))
    assert len(early[0]) == files
    assert not codes(early)
    assert early[2]['interleaved_terminal_volume_candidate']['observed_last_volume_locations'] == files % 80
    later = checked(ge_diffusion_run(33, number=15, time='120300', original=original))
    early[1].append(finding('embedded_dicom_header', 'error', '/exam/014/I1', 'Corrupted pixels'))
    suppress_repeated_early_terminations([early, later])
    assert codes(early) == {'embedded_dicom_header'}
    note = next(note for note in early[2]['informational_notes'] if note['code'] == 'early_termination_interleaved')
    assert note['details']['observed_last_volume_locations'] == files % 80
    assert 'multiband_factor' not in note['details']


@pytest.mark.parametrize('problem', ['middle_hole', 'nonprefix'])
def test_interleaved_diffusion_exception_does_not_hide_unexplained_loss(problem):
    records = interrupted_diffusion()
    later_records = ge_diffusion_run(33, number=15, time='120300')
    if problem == 'middle_hole':
        records = [record for record in records if record['InstanceNumber'] != 162]
    elif problem == 'nonprefix':
        records = [record for record in records if record['InstanceNumber'] != 485]
    early = checked(records)
    suppress_repeated_early_terminations([early, checked(later_records)])
    assert 'image_number_gaps' in codes(early)
    assert early[2]['status'] == 'failed'
    assert not any(note['code'] == 'early_termination_repeated' for note in early[2].get('informational_notes', []))


@pytest.mark.parametrize('repeat', ['absent', 'incomplete', 'protocol_mismatch'])
def test_accepted_interleaved_diffusion_stop_does_not_depend_on_repeat_context(repeat):
    early = checked(interrupted_diffusion())
    records = ge_diffusion_run(20 if repeat == 'incomplete' else 33, number=15, time='120300')
    if repeat == 'protocol_mismatch':
        for record in records:
            record['ProtocolName'] = 'different protocol'
    suppress_repeated_early_terminations([early] + ([] if repeat == 'absent' else [checked(records)]))
    assert not codes(early)
    assert early[2]['informational_notes'][0]['code'] == 'early_termination_interleaved'


def test_explicit_terminal_rpt_marker_is_allowed_when_other_acquisition_parameters_match():
    early, records = checked(run()), run(volumes=4, number=17, time='120300')
    for record in records:
        record['SeriesDescription'] += ' RPT'
    suppress_repeated_early_terminations([early, checked(records)])
    assert not codes(early)
    assert early[2]['informational_notes'][0]['code'] == 'early_termination_repeated'


@pytest.mark.parametrize('problem', ['other_suffix', 'changed_echo_time'])
def test_rpt_matching_does_not_allow_arbitrary_suffixes_or_changed_parameters(problem):
    early, records = checked(run()), run(volumes=4, number=17, time='120300')
    for record in records:
        record['SeriesDescription'] += ' RPT' if problem == 'changed_echo_time' else ' MODIFIED'
        if problem == 'changed_echo_time':
            record['EchoTime'] = 35
    suppress_repeated_early_terminations([early, checked(records)])
    assert 'temporal_coverage_incomplete' in codes(early)


@pytest.mark.parametrize('with_factor', [False, True])
def test_new_spatial_plane_in_last_volume_does_not_crash_or_gain_an_exception(with_factor):
    records = interleaved_stop()
    records[-1]['ImagePositionPatient'] = [0, 0, 1000]
    if not with_factor:
        for record in records:
            del record['GE_multiband_factor']
    result = checked(records)
    assert 'image_number_gaps' in codes(result)
    assert result[2]['status'] == 'failed'
    assert not result[2].get('interleaved_terminal_volume_candidate')
    assert not result[2].get('informational_notes')
