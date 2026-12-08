"""The verified linear DelEnc composite has independently prescribed components."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.dicom import inspect_dicom
from lucid.validator import validate_exam
from test_delenc_asl import delenc
from test_validator import codes, series


NAME = '(per del, mean PW, REF) eASL DelEnc 3PLD VasCrush'


def composite(slices=4):
    records = delenc(slices)[:slices * 5]
    timings = [(300, 1700), (2000, 1700), (3700, 1700), (300, 5100), (0, 0)]
    for index, record in enumerate(records):
        inversion, duration = timings[index // slices]
        record.update(SeriesDescription=NAME, StudyInstanceUID='1.2.5253.1',
                      SeriesInstanceUID='1.2.5253.1200', ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'],
                      GE_pulse_sequence='easl_del_bir8_pld', GE_CV4=300, GE_CV5=5100, GE_CV6=3, GE_CV7=1,
                      InversionTime=inversion, GE_label_duration_ms=duration)
        record.pop('GE_asl_technique', None)
        record.pop('GE_asl_technique_description', None)
    return records


def inspect(records):
    return check_completeness(records, '/composite')


@pytest.mark.parametrize('slices', [4, 36])
def test_total_uses_cv6_recipe_not_inherited_raw_total_or_observed_volume_count(slices):
    findings, result = inspect(composite(slices))
    assert findings == [] and result['status'] == 'passed'
    assert result['count_model'] == 'ge_delenc_asl_linear_composite'
    assert result['expected_count'] == slices * (result['delenc_composite_prescription']['delay_count'] + 2)
    assert result['expected_count'] != slices * 6
    assert result['expected_volumes'] == result['observed_volumes'] == 5
    assert [c['kind'] for c in result['expected_component_recipe']] == [
        'per_delay_pw', 'per_delay_pw', 'per_delay_pw', 'full_label_pw', 'reference']


@pytest.mark.parametrize('phase', range(5))
def test_entire_missing_components_keep_the_full_independent_total(phase):
    findings, result = inspect([r for i, r in enumerate(composite()) if i // 4 != phase])
    assert findings and result['status'] != 'passed' and result['expected_count'] == 20
    temporal = next(f for f in findings if f.code == 'temporal_coverage_incomplete')
    assert temporal.details['missing_components'] == [phase + 1]


@pytest.mark.parametrize('phase', range(5))
def test_only_one_surviving_component_cannot_redefine_expected_outputs(phase):
    findings, result = inspect(composite()[phase * 4:(phase + 1) * 4])
    assert result['expected_count'] == 20 and result['observed_volumes'] == 1 and findings


@pytest.mark.parametrize('number', [1, 6, 20])
def test_missing_first_internal_and_terminal_planes_remain_findings(number):
    findings, result = inspect([r for r in composite() if r['InstanceNumber'] != number])
    assert findings and result['status'] != 'passed' and result['expected_count'] == 20
    assert result['incomplete_volumes']
    if number == 6:
        assert 'image_number_gaps' in {f.code for f in findings}


@pytest.mark.parametrize('scope,field,value', [
    ('all', 'GE_CV4', None), ('all', 'GE_CV4', -1), ('all', 'GE_CV4', float('nan')),
    ('all', 'GE_CV5', 0), ('all', 'GE_CV5', float('inf')),
    ('all', 'GE_CV6', None), ('all', 'GE_CV6', 2), ('all', 'GE_CV6', 3.5),
    ('all', 'GE_CV7', 0), ('all', 'GE_CV7', True), ('one', 'GE_CV5', 5000),
    ('all', 'GE_pulse_sequence', None), ('all', 'GE_pulse_sequence', 'other_psd'),
    ('all', 'Manufacturer', 'OTHER VENDOR'), ('all', 'MRAcquisitionType', '2D'),
    ('all', 'ImageType', ['DERIVED', 'PRIMARY', 'OTHER']),
    ('all', 'ImageType', ['ORIGINAL', 'PRIMARY', 'PROJECTION IMAGE']),
    ('all', 'GE_number_of_acquisitions', 5), ('all', 'ImagesInAcquisition', 20),
    ('one', 'GE_locations_in_acquisition', 5), ('all', 'GE_locations_in_acquisition', None),
    ('all', 'GE_num_echoes', 2), ('all', 'EchoNumbers', 2), ('all', 'GE_complex_component', 0),
    ('all', 'NumberOfTemporalPositions', 5), ('all', 'TemporalPositionIdentifier', 2),
    ('one', 'FrameOfReferenceUID', '1.2.999'), ('one', 'StudyInstanceUID', '1.2.999'),
    ('one', 'AcquisitionNumber', 2), ('one', 'EchoTime', 30),
    ('all', 'RepetitionTime', 0), ('one', 'SeriesDescription', 'Other sequence'),
])
def test_unverified_or_mixed_profile_cannot_fall_back_to_a_clean_generic_model(scope, field, value):
    records = composite()
    for record in records if scope == 'all' else records[:1]:
        record[field] = value
    findings, result = inspect(records)
    assert 'delenc_composite_model_unavailable' in {f.code for f in findings}
    assert result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [('InversionTime', 301), ('InversionTime', None),
                                         ('GE_label_duration_ms', 5100), ('GE_label_duration_ms', None)])
def test_one_inconsistent_timing_cannot_clear_component_completeness(field, value):
    records = composite(); records[1][field] = value
    findings, result = inspect(records)
    assert result['expected_count'] == 20 and result['status'] != 'passed'
    assert 'delenc_composite_grouping_unavailable' in {f.code for f in findings}


@pytest.mark.parametrize('component', [3, 4])
def test_full_label_and_reference_components_cannot_be_filled_by_extra_per_delay_pw(component):
    records = composite()
    for record in records[component * 4:(component + 1) * 4]:
        record['InversionTime'] = 300; record['GE_label_duration_ms'] = 1700
    findings, result = inspect(records)
    assert result['expected_count'] == 20 and findings and result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('ImagePositionPatient', [1, 0, 12]), ('ImagePositionPatient', [0, 0, 13]),
    ('ImagePositionPatient', [0, 0, float('nan')]), ('ImageOrientationPatient', [0, 1, 0, -1, 0, 0]),
    ('PixelSpacing', [3, 3]), ('Rows', 8), ('SpacingBetweenSlices', 5), ('SliceThickness', 5),
])
def test_every_component_requires_the_same_regular_numbered_grid(field, value):
    records = composite(); records[-1][field] = value
    findings, result = inspect(records)
    assert result['expected_count'] == 20 and result['status'] != 'passed'
    assert 'delenc_composite_geometry_unavailable' in {f.code for f in findings}


@pytest.mark.parametrize('problem', ['missing_all_terminal_planes_renumbered', 'missing_component_renumbered',
                                  'duplicate_number', 'duplicate_sop', 'zero_number', 'beyond_prescription'])
def test_received_count_or_renumbering_cannot_supply_missing_prescribed_data(problem):
    records = composite()
    if problem == 'missing_all_terminal_planes_renumbered':
        records = [r for r in records if r['InstanceNumber'] % 4]
    elif problem == 'missing_component_renumbered':
        records = records[:4] + records[8:]
    elif problem == 'duplicate_number':
        records[1]['InstanceNumber'] = records[0]['InstanceNumber']
    elif problem == 'duplicate_sop':
        records[1] = deepcopy(records[0])
    elif problem == 'zero_number':
        records[1]['InstanceNumber'] = 0
    else:
        records[-1]['InstanceNumber'] = 21
    if 'renumbered' in problem:
        for number, record in enumerate(records, 1): record['InstanceNumber'] = number
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed' and result['expected_count'] == 20


def write_composite(tmp_path):
    records = composite()
    paths = series(tmp_path/'1200', instances=range(1, 21), expected=4)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for field in ('SeriesDescription', 'Manufacturer', 'MRAcquisitionType', 'ImageType',
                      'ImagesInAcquisition', 'AcquisitionNumber', 'EchoNumbers', 'RepetitionTime', 'EchoTime',
                      'InversionTime', 'PixelSpacing', 'SliceThickness', 'SpacingBetweenSlices',
                      'FrameOfReferenceUID', 'ImagePositionPatient', 'ImageOrientationPatient'):
            setattr(ds, field, record[field])
        for group, creator in ((0x19, 'GEMS_ACQU_01'), (0x25, 'GEMS_SERS_01'), (0x43, 'GEMS_PARM_01')):
            ds.add_new((group, 0x10), 'LO', creator)
        for tag, vr, value in ((0x0019107E, 'SS', 1), (0x0019109C, 'LO', record['GE_pulse_sequence']),
                               (0x001910AB, 'FL', record['GE_CV4']), (0x001910AC, 'FL', record['GE_CV5']),
                               (0x001910AD, 'FL', record['GE_CV6']), (0x001910AE, 'FL', record['GE_CV7']),
                               (0x00251011, 'SS', 6), (0x0043102F, 'SS', 2),
                               (0x004310A5, 'IS', record['GE_label_duration_ms'])):
            ds.add_new(tag, vr, value)
        ds.save_as(path, enforce_file_format=True)
    return paths


def test_current_reader_extracts_private_prescription_before_model_validation(tmp_path):
    paths = write_composite(tmp_path)
    record, _ = inspect_dicom(paths[0], str(paths[0]))
    assert [record[f'GE_CV{n}'] for n in range(4, 8)] == [300, 5100, 3, 1]
    assert record['GE_pulse_sequence'] == 'easl_del_bir8_pld'
    assert record['GE_label_duration_ms'] == 1700 and record['InversionTime'] == 300
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == 20


@pytest.mark.parametrize('group', [0x19, 0x43])
def test_unverified_private_creators_cannot_supply_composite_evidence(tmp_path, group):
    path = write_composite(tmp_path)[0]
    ds = pydicom.dcmread(path); ds[group, 0x10].value = 'UNVERIFIED'; ds.save_as(path, enforce_file_format=True)
    record, _ = inspect_dicom(path, str(path))
    assert 'GE_CV6' not in record if group == 0x19 else 'GE_label_duration_ms' not in record
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] != 'passed'
    assert {'delenc_composite_model_unavailable', 'delenc_composite_grouping_unavailable'} & codes(report)


def test_new_count_model_preserves_pixel_corruption_and_completeness_exclusions(tmp_path):
    path = write_composite(tmp_path)[0]
    ds = pydicom.dcmread(path); ds.PixelData = b'\0\0'; ds.save_as(path, enforce_file_format=True)
    for allowlist in ((), (NAME,)):
        report = validate_exam(tmp_path, layout='server', ignore_completeness=allowlist)
        assert report['status'] == 'failed' and 'pixel_length_mismatch' in codes(report)


def test_raw_six_pass_dimensions_and_findings_remain_independent_of_composite_recipe():
    findings, summary = inspect(delenc())
    assert findings == [] and summary['expected_count'] == 24
    assert summary['count_model'] == 'ge_delenc_asl_six_pass'
