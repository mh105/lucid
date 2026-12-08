"""Derived MR counts need independent source coverage, not received counts."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lucid.completeness import check_completeness
from lucid.models import finding
from lucid.mr_reformats import assess_mr_reformats
from lucid.validator import _exam_checks


def stack(derived=False, number=11):
    count = 5 if derived else 6
    records = []
    for index in range(count):
        records.append({
            'is_image': True, 'path': f'/exam/{number}/I{index+1:04}.dcm',
            'unit_path': f'/exam/{number}', 'SOPInstanceUID': f'1.2.3.{number}.{index+1}',
            'StudyInstanceUID': '1.2.4', 'SeriesInstanceUID': f'1.2.4.{number}',
            'FrameOfReferenceUID': '1.2.5', 'SeriesNumber': number,
            'Modality': 'MR', 'ImageType': ['DERIVED', 'SECONDARY', 'REFORMATTED', 'AVERAGE']
            if derived else ['ORIGINAL', 'PRIMARY', 'OTHER'],
            'SeriesDescription': 'Ax FLAIR' if derived else 'Sag FLAIR',
            'MRAcquisitionType': '3D', 'InstanceNumber': index+1,
            'GE_locations_in_acquisition': 6, 'ImagesInAcquisition': 6,
            'Rows': 8, 'Columns': 8, 'PixelSpacing': [1, 1],
            'ImageOrientationPatient': [1, 0, 0, 0, 1, 0] if derived else [0, 1, 0, 0, 0, -1],
            'ImagePositionPatient': [-1, 0, .5+index*2] if derived else [5-index, 0, 8],
            'SliceThickness': 2 if derived else 1, 'SpacingBetweenSlices': 2 if derived else 1,
            'AcquisitionDate': '20250318', 'AcquisitionTime': '121116',
            'RepetitionTime': 6000, 'EchoTime': 120.678,
        })
    return records


def checked(records):
    findings, summary = check_completeness(records, records[0]['unit_path'])
    return records, findings, summary


def codes(item):
    return {finding.code for finding in item[1]}


def test_complete_orthogonal_reformat_uses_source_fov_instead_of_acquisition_count():
    source, target = checked(stack()), checked(stack(True, 1100))
    assert 'missing_images_at_end' in codes(target)
    assess_mr_reformats([source, target])
    assert not target[1]
    assert target[2]['status'] == 'passed'
    assert target[2]['expected_count'] is None
    assert target[2]['reformat_coverage']['status'] == 'verified'
    assert target[2]['reformat_coverage']['inherited_expected_count'] == 6
    assert target[2]['informational_notes'][-1]['code'] == 'mr_reformat_source_coverage_verified'


@pytest.mark.parametrize('source_present', [False, True])
def test_already_clean_reformat_does_not_acquire_a_new_source_requirement(source_present):
    records = stack(True, 1100)[:-1]
    for record in records:
        record.update(GE_locations_in_acquisition=len(records), ImagesInAcquisition=len(records))
    target = checked(records)
    assert not target[1]
    before = deepcopy(target)
    sources = [checked(stack())] if source_present else []
    assess_mr_reformats([*sources, target])
    assert target == before


def test_unknown_reformat_output_count_keeps_existing_derived_information_policy():
    records = stack(True, 1100)
    for record in records:
        del record['GE_locations_in_acquisition']
    target = checked(records)
    assert not target[1]
    assert target[2]['expected_count'] is None
    before = deepcopy(target)
    assess_mr_reformats([target])
    assert target == before


def test_agreeing_original_and_source_copies_are_allowed():
    target = checked(stack(True, 1100))
    assess_mr_reformats([checked(stack()), checked(stack(number=11000)), target])
    assert not target[1]
    assert len(target[2]['reformat_coverage']['source_series_instance_uids']) == 2


def test_contiguous_numbering_offset_still_requires_full_source_coverage():
    records = stack(True, 1100)
    for record in records:
        record['InstanceNumber'] += 135
    target = checked(records)
    assess_mr_reformats([checked(stack()), target])
    assert not target[1]
    assert target[2]['reformat_coverage']['output_instance_number_range'] == [136, 140]


@pytest.mark.parametrize('missing', [0, -1, 2])
def test_numbering_offsets_do_not_hide_missing_edge_or_interior_planes(missing):
    records = stack(True, 1100)
    records.pop(missing)
    for index, record in enumerate(records, 136):
        record['InstanceNumber'] = index
    target = checked(records)
    assess_mr_reformats([checked(stack()), target])
    assert 'reformat_coverage_unverified' in codes(target)


def test_source_image_timestamps_can_span_one_second_from_the_exact_target_start():
    records = stack()
    records[-1]['AcquisitionTime'] = '121117'
    target = checked(stack(True, 1100))
    assess_mr_reformats([checked(records), target])
    assert not target[1]
    assert target[2]['reformat_coverage']['source_acquisition_times'] == {'1.2.4.11': ['121116', '121117']}


@pytest.mark.parametrize('source_times,target_time', [
    (['121116', '121118'], '121116'),
    (['121116', '121117'], '121117'),
    (['121117'], '121116'),
    (['121116', 'invalid'], '121116'),
    (['121116', None], '121116'),
])
def test_nearby_different_or_unbounded_source_time_does_not_match(source_times, target_time):
    source, target = stack(), stack(True, 1100)
    for index, record in enumerate(source):
        record['AcquisitionTime'] = source_times[index % len(source_times)]
    for record in target:
        record['AcquisitionTime'] = target_time
    item = checked(target)
    assess_mr_reformats([checked(source), item])
    assert 'reformat_coverage_unverified' in codes(item)


@pytest.mark.parametrize('change', ['tail', 'head', 'gap', 'spacing', 'duplicate', 'oblique', 'overlap'])
def test_partial_or_unsupported_reformat_stays_flagged(change):
    records = stack(True, 1100)
    if change == 'tail':
        records.pop()
    elif change == 'head':
        records.pop(0)
    elif change == 'gap':
        records.pop(2)
    elif change == 'spacing':
        records[2]['ImagePositionPatient'][2] += .2
    elif change == 'duplicate':
        records[-1] = deepcopy(records[-2])
    elif change == 'oblique':
        for record in records:
            record['ImageOrientationPatient'] = [1, 0, 0, 0, .8, .6]
    elif change == 'overlap':
        for record in records:
            record['SliceThickness'] = 4
    target = checked(records)
    assess_mr_reformats([checked(stack()), target])
    assert 'reformat_coverage_unverified' in codes(target)
    assert target[2]['status'] in {'failed', 'needs_review'}
    if change == 'gap':
        assert 'image_number_gaps' in codes(target)


@pytest.mark.parametrize('change', ['absent', 'frame', 'study', 'time', 'echo', 'source_tail',
                                    'source_error', 'source_excluded', 'source_false_pass', 'conflict'])
def test_missing_untrusted_or_conflicting_source_does_not_clear_review(change):
    records = stack()
    sources = []
    if change != 'absent':
        if change in {'frame', 'study', 'time', 'echo'}:
            field, value = {'frame': ('FrameOfReferenceUID', '1.9'),
                            'study': ('StudyInstanceUID', '1.9'),
                            'time': ('AcquisitionTime', '121117'), 'echo': ('EchoTime', 30)}[change]
            for record in records:
                record[field] = value
        if change in {'source_tail', 'source_false_pass'}:
            records.pop()
        source = checked(records)
        if change == 'source_error':
            source[1].append(finding('pixel_decode_error', 'error', records[0]['path'], 'bad pixels'))
        if change == 'source_excluded':
            source[2].update(status='excluded', completeness_exclusion={'reason': 'manual'})
        if change == 'source_false_pass':
            source[1].clear()
            source[2]['status'] = 'passed'
        sources.append(source)
        if change == 'conflict':
            conflicting = stack(number=11000)
            for record in conflicting:
                record['Rows'] = 10
            sources.append(checked(conflicting))
    target = checked(stack(True, 1100))
    assess_mr_reformats([*sources, target])
    assert 'reformat_coverage_unverified' in codes(target)
    assert target[2]['status'] == 'needs_review'


def test_original_trailing_stop_remains_unchanged():
    target = checked(stack()[:-1])
    before = deepcopy(target)
    assess_mr_reformats([target])
    assert target == before
    assert 'missing_images_at_end' in codes(target)


def test_contradictory_original_image_type_cannot_receive_the_exception():
    records = stack(True, 1100)
    for record in records:
        record['ImageType'].append('ORIGINAL')
    target = checked(records)
    before = deepcopy(target)
    assess_mr_reformats([checked(stack()), target])
    assert target == before


@pytest.mark.parametrize('exclusion', ['status', 'allowlist_match', 'completeness_exclusion'])
def test_explicit_target_completeness_exclusion_is_respected(exclusion):
    target = checked(stack(True, 1100))
    target[2][exclusion] = 'excluded' if exclusion == 'status' else {'reason': 'manual'}
    before = deepcopy(target)
    assess_mr_reformats([checked(stack()), target])
    assert target == before


def test_tiny_output_spacing_is_explicitly_unsupported():
    records = stack(True, 1100)
    for index, record in enumerate(records):
        record['SpacingBetweenSlices'] = record['SliceThickness'] = .002
        record['ImagePositionPatient'][2] = index*.002
    target = checked(records[:-1])
    before = deepcopy(target)
    assess_mr_reformats([checked(stack()), target])
    assert target == before
    assert target[1]
    assert target[2]['status'] != 'passed'


def test_inconsistent_optional_protocol_names_cannot_match_as_missing():
    source, target = stack(), stack(True, 1100)
    for records in (source, target):
        for index, record in enumerate(records):
            record['ProtocolName'] = 'A' if index % 2 else 'B'
    result = checked(target)
    assess_mr_reformats([checked(source), result])
    assert 'reformat_coverage_unverified' in codes(result)


@pytest.mark.parametrize('where', ['source', 'target'])
def test_external_integrity_finding_blocks_coverage_acceptance(where):
    source, target = checked(stack()), checked(stack(True, 1100))
    item = source if where == 'source' else target
    corruption = finding('embedded_dicom_header', 'error', item[0][0]['path'], 'bad pixels')
    assess_mr_reformats([source, target], [corruption])
    assert 'reformat_coverage_unverified' in codes(target)
    assert corruption.code == 'embedded_dicom_header'


def test_exam_coordinator_applies_reformat_proof_without_changing_other_checks():
    units = []
    for records in (stack(), stack(True, 1100)):
        path = records[0]['unit_path']
        units.append((SimpleNamespace(exam='/exam', path=path, label=path.rsplit('/', 1)[1]),
                      records, SimpleNamespace()))
    findings, series = _exam_checks(units, 'server', {})
    assert not findings
    target = next(item for item in series if item['series_number'] == 1100)
    assert target['numbering']['reformat_coverage']['status'] == 'verified'


@pytest.mark.parametrize('truncate', [False, True])
def test_350_slice_source_and_129_plane_reformats_use_independent_geometry(truncate):
    # Anonymized exam-7049-style grids: the sagittal acquisition has 350
    # positions, while each orthogonal 2 mm reformat spans its 256 mm FOV.
    checked_series = []
    for number in (11, 11000, 1100, 1101):
        derived = number in (1100, 1101)
        count = 129-int(truncate) if derived else 350
        template = stack(derived, number)[0]
        headers = []
        for index in range(count):
            header = deepcopy(template)
            header.update(InstanceNumber=index+1, SOPInstanceUID=f'1.2.3.{number}.{index+1}',
                          Rows=512, Columns=512, PixelSpacing=[.5, .5],
                          GE_locations_in_acquisition=350, ImagesInAcquisition=350,
                          SliceThickness=2 if derived else .99, SpacingBetweenSlices=2 if derived else .5)
            if not derived:
                header['ImagePositionPatient'] = [87.25-index*.5, -128, 128]
            elif number == 1100:
                header['ImagePositionPatient'] = [-128, -128, -127.75+index*2]
            else:
                header['ImagePositionPatient'] = [-128, 127.75-index*2, 128]
                header['ImageOrientationPatient'] = [1, 0, 0, 0, 0, -1]
            headers.append(header)
        checked_series.append(checked(headers))
    assess_mr_reformats(checked_series)
    reformats = [item for item in checked_series if item[0][0]['SeriesNumber'] in (1100, 1101)]
    assert len(reformats) == 2
    for item in reformats:
        assert item[2]['reformat_coverage']['inherited_expected_count'] == 350
        if truncate:
            assert 'reformat_coverage_unverified' in codes(item)
            assert item[2]['status'] == 'needs_review'
        else:
            assert not item[1]
            assert item[2]['reformat_coverage']['status'] == 'verified'
            assert item[2]['reformat_coverage']['output_image_count'] == 129
