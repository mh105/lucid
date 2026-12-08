"""aMRI Anatomy has declared cardiac phases even without a temporal-total tag."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.dicom import inspect_dicom
from lucid.validator import validate_exam
from test_completeness import mr
from test_validator import codes, series


def anatomy(slices=4, phases=3):
    records = mr(slices=slices, volumes=phases, explicit_temporal=True)
    for record in records:
        record.update(SeriesDescription='aMRI - Anatomy', Manufacturer='GE MEDICAL SYSTEMS',
                      MRAcquisitionType='3D', ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'],
                      CardiacNumberOfImages=phases, GE_num_echoes=1, GE_complex_component=0,
                      ImagesInAcquisition=(phases + 1) * slices,
                      GE_images_in_series=(phases + 1) * slices,
                      Rows=4, Columns=4, PixelSpacing=[1.2, 1.2],
                      SpacingBetweenSlices=1.2, SliceThickness=1.2,
                      FrameOfReferenceUID='1.2.826.0.1.3680043.8.498.42')
        record['ImagePositionPatient'][2] *= 1.2
    return records


def inspect(records):
    return check_completeness(records, '/anatomy')


@pytest.mark.parametrize('slices,phases', [(4, 3), (116, 20), (120, 20)])
def test_declared_cardiac_phases_supply_independent_expected_total(slices, phases):
    records = anatomy(slices, phases)
    findings, result = inspect(records)
    assert findings == []
    assert result['status'] == 'passed'
    assert result['expected_count'] == slices * phases
    assert result['expected_temporal_positions'] == phases
    assert result['count_model'] == 'ge_amri_cardiac_phases'
    assert 'CardiacNumberOfImages' in result['expected_count_source'][0]
    assert all('NumberOfTemporalPositions' not in record for record in records)
    assert result['informational_notes'][0]['details']['preview_images'] == slices


@pytest.mark.parametrize('phase', [1, 2, 3])
def test_whole_missing_cardiac_phase_is_not_inferred_from_surviving_volumes(phase):
    records = [r for r in anatomy() if r['TemporalPositionIdentifier'] != phase]
    for index, record in enumerate(records, 1):
        record['InstanceNumber'] = index
    findings, result = inspect(records)
    assert 'temporal_coverage_incomplete' in {finding.code for finding in findings}
    assert result['expected_count'] == 12
    assert result['status'] != 'passed'


def test_one_surviving_phase_cannot_pass_as_a_single_spatial_volume():
    records = [r for r in anatomy() if r['TemporalPositionIdentifier'] == 1]
    findings, result = inspect(records)
    assert findings
    assert result['expected_volumes'] == 3
    assert result['status'] == 'needs_review'


@pytest.mark.parametrize('number', [1, 6, 12])
def test_missing_plane_remains_a_finding(number):
    findings, result = inspect([r for r in anatomy() if r['InstanceNumber'] != number])
    assert findings
    assert result['status'] != 'passed'


def test_equally_shortened_phases_do_not_establish_their_own_spatial_total():
    records = [r for r in anatomy() if r['InstanceNumber'] not in (4, 8, 12)]
    for index, record in enumerate(records, 1):
        record['InstanceNumber'] = index
    findings, result = inspect(records)
    assert findings
    assert result['expected_count'] == 12
    assert result['status'] != 'passed'


@pytest.mark.parametrize('same_sop', [False, True])
def test_duplicate_objects_or_planes_cannot_hide_a_missing_plane(same_sop):
    records = anatomy()
    records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient'][:]
    if same_sop:
        records[-1] = deepcopy(records[-2])
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('scope,value', [('one', None), ('all', None), ('one', 4),
                                        ('all', 0), ('all', 3.5)])
def test_missing_inconsistent_or_invalid_cardiac_count_is_explicit(scope, value):
    records = anatomy()
    for record in records if scope == 'all' else records[:1]:
        record['CardiacNumberOfImages'] = value
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


def test_explicit_temporal_total_must_agree_with_declared_cardiac_phases():
    records = anatomy()
    for record in records:
        record['NumberOfTemporalPositions'] = 4
    findings, result = inspect(records)
    assert any(f.code == 'expected_counts_inconsistent' and f.severity == 'review' for f in findings)
    assert result['status'] == 'needs_review'


@pytest.mark.parametrize('field,value', [
    ('Manufacturer', 'OTHER VENDOR'), ('MRAcquisitionType', '2D'),
    ('ImageType', ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY']), ('GE_complex_component', 2),
    ('EchoNumbers', 2), ('GE_num_echoes', 2), ('TemporalPositionIdentifier', None),
    ('TemporalPositionIdentifier', 4), ('GE_locations_in_acquisition', 3.5),
])
def test_unsupported_profiles_remain_findings(field, value):
    records = anatomy()
    for record in records:
        record[field] = value
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('ImagePositionPatient', [1, 0, 0]), ('ImagePositionPatient', [0, 0, 7.2]),
    ('PixelSpacing', [1.3, 1.3]), ('Rows', 8),
    ('FrameOfReferenceUID', '1.2.826.0.1.3680043.8.498.43'),
    ('ImageOrientationPatient', [0, 1, 0, -1, 0, 0]),
    ('SpacingBetweenSlices', 2), ('SliceThickness', 2),
])
def test_phases_require_one_consistent_physical_grid(field, value):
    records = anatomy()
    records[-1][field] = value
    findings, result = inspect(records)
    assert findings
    assert result['status'] != 'passed'


def test_an_unrelated_mr_series_does_not_inherit_the_amri_count_model():
    records = anatomy()
    for record in records:
        record['SeriesDescription'] = 'Research 3D MR'
    findings, result = inspect(records)
    assert 'planned_count_unavailable' in {finding.code for finding in findings}
    assert result['expected_count'] is None


def write_anatomy(tmp_path):
    records = anatomy()
    paths = series(tmp_path/'1000', instances=range(1, len(records)+1), expected=4)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for key in ('SeriesDescription', 'Manufacturer', 'MRAcquisitionType', 'ImageType',
                    'CardiacNumberOfImages', 'TemporalPositionIdentifier', 'ImagesInAcquisition',
                    'EchoNumbers', 'Rows', 'Columns', 'PixelSpacing', 'SpacingBetweenSlices',
                    'SliceThickness', 'FrameOfReferenceUID', 'ImagePositionPatient', 'ImageOrientationPatient'):
            setattr(ds, key, record[key])
        ds.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        ds.add_new((0x19, 0x107E), 'SS', 1)
        ds.add_new((0x43, 0x10), 'LO', 'GEMS_PARM_01')
        ds.add_new((0x43, 0x102F), 'SS', 0)
        ds.save_as(path, enforce_file_format=True)
    return paths


def test_real_dicom_extraction_and_validator_use_the_cardiac_count(tmp_path):
    paths = write_anatomy(tmp_path)
    record, findings = inspect_dicom(paths[0])
    assert not findings
    assert record['CardiacNumberOfImages'] == 3
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == 12


def test_a_known_cardiac_output_count_does_not_hide_corruption(tmp_path):
    paths = write_anatomy(tmp_path)
    ds = pydicom.dcmread(paths[0])
    ds.PixelData = b'\0\0'
    ds.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
