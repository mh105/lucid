"""Verified original 3D reconstruction dimensions must remain independent of received files."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_mrac_completeness import mrac, write_mrac


def interpolated(description='AX 1 SLAB HR AIF', acquired=4):
    records = mrac(acquired=acquired)
    for index, record in enumerate(records):
        record.update(SeriesDescription=description, ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'],
                      ImagesInAcquisition=acquired * 2 if description == 'Sag CUBE T2' else 132,
                      SpacingBetweenSlices=.6, SliceThickness=1.2,
                      ImagePositionPatient=[0, 0, index * .6])
    return records


def inspect(records):
    return check_completeness(records, '/original')


@pytest.mark.parametrize('description', ['Sag CUBE T2', 'AX 1 SLAB HR AIF',
                                         'AX 1 SLAB HR AIF Neck', 'AX 1 SLAB HR AIF PET'])
@pytest.mark.parametrize('acquired', [4, 56])
def test_confirmed_profiles_check_twice_the_acquired_planes(description, acquired):
    findings, summary = inspect(interpolated(description, acquired))
    assert not findings
    assert summary['status'] == 'passed'
    assert summary['count_model'] == 'ge_2x_reconstructed_spatial_output'
    assert summary['expected_count'] == acquired * 2


@pytest.mark.parametrize('number', [1, 4, 8])
def test_missing_original_reconstructed_planes_stay_flagged(number):
    records = [record for record in interpolated() if record['InstanceNumber'] != number]
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 8


def test_only_the_acquisition_count_surviving_does_not_pass():
    findings, summary = inspect(interpolated()[:4])
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 8


def test_ordinary_120_plane_aif_retains_its_original_spatial_count():
    records = interpolated(acquired=120)[:120]
    for record in records:
        record['SliceThickness'] = record['SpacingBetweenSlices']
    findings, summary = inspect(records)
    assert not findings
    assert summary['expected_count'] == 120
    assert summary.get('count_model') != 'ge_2x_reconstructed_spatial_output'


def test_partial_interpolation_metadata_cannot_make_a_shortened_output_generic():
    records = interpolated()[:4]
    del records[0]['SpacingBetweenSlices']
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 8


@pytest.mark.parametrize('planes,family_total', [(112, 132), (120, 140)])
def test_already_reconstructed_aif_locations_are_not_doubled_again(planes, family_total):
    records = interpolated(acquired=planes // 2)
    for record in records:
        record.update(GE_locations_in_acquisition=planes, ImagesInAcquisition=family_total)
    findings, summary = inspect(records)
    assert not findings
    assert summary['status'] == 'passed'
    assert summary['expected_count'] == planes
    assert summary.get('count_model') != 'ge_2x_reconstructed_spatial_output'


@pytest.mark.parametrize('missing', [0, -1])
def test_missing_already_reconstructed_aif_planes_remain_flagged(missing):
    records = interpolated(acquired=56)
    for record in records:
        record.update(GE_locations_in_acquisition=112, ImagesInAcquisition=132)
    records.pop(missing)
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 112


def test_half_missing_acquisition_count_aif_does_not_look_like_the_other_schema():
    findings, summary = inspect(interpolated(acquired=56)[:56])
    assert findings
    assert summary['status'] != 'passed'
    assert summary['expected_count'] == 112
    assert summary['count_model'] == 'ge_2x_reconstructed_spatial_output'


@pytest.mark.parametrize('field,value', [
    ('GE_locations_in_acquisition', None), ('GE_locations_in_acquisition', 4.5),
    ('ImageType', ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY', 'OTHER']),
    ('MRAcquisitionType', '2D'), ('Manufacturer', 'OTHER VENDOR'),
    ('GE_num_echoes', 2), ('EchoNumbers', 2), ('GE_complex_component', 1),
    ('NumberOfTemporalPositions', 2), ('TemporalPositionIdentifier', 2),
    ('SpacingBetweenSlices', 1.2), ('SliceThickness', .6),
    ('FrameOfReferenceUID', None), ('RepetitionTime', 0),
])
def test_unsupported_profiles_do_not_fall_through_as_clean_originals(field, value):
    records = interpolated()
    for record in records:
        record[field] = value
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'


@pytest.mark.parametrize('problem', ['mixed_name', 'different_acquisition', 'duplicate_sop',
                                    'duplicate_plane', 'shifted_plane', 'echo_time', 'frame'])
def test_inconsistent_or_duplicate_reconstruction_inputs_stay_flagged(problem):
    records = interpolated()
    if problem == 'mixed_name':
        records[-1]['SeriesDescription'] = 'Other scan'
    elif problem == 'different_acquisition':
        records[-1]['AcquisitionNumber'] = 2
    elif problem == 'duplicate_sop':
        records[-1] = deepcopy(records[-2])
    elif problem == 'duplicate_plane':
        records[-1]['ImagePositionPatient'] = records[-2]['ImagePositionPatient'][:]
    elif problem == 'shifted_plane':
        records[-1]['ImagePositionPatient'][0] = 1
    elif problem == 'echo_time':
        records[-1]['EchoTime'] = 2
    else:
        records[-1]['FrameOfReferenceUID'] = '1.2.3.8'
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'


def test_aif_projection_family_total_does_not_prescribe_the_original_image_count():
    records = interpolated()
    assert records[0]['ImagesInAcquisition'] == 132
    findings, summary = inspect(records)
    assert not findings
    assert summary['expected_count'] == 8


def test_sag_cube_requires_its_independently_declared_reconstructed_total():
    records = interpolated('Sag CUBE T2')
    for record in records:
        record['ImagesInAcquisition'] = 4
    findings, summary = inspect(records)
    assert findings
    assert summary['status'] != 'passed'


def test_same_geometry_with_an_unrecognized_name_does_not_acquire_a_new_count_model():
    records = interpolated()
    for record in records:
        record['SeriesDescription'] = 'Other original volume'
    findings, summary = inspect(records)
    assert findings
    assert summary['expected_count'] == 4
    assert summary.get('count_model') != 'ge_2x_reconstructed_spatial_output'


def test_interpolated_original_profile_works_through_dicom_extraction(tmp_path):
    paths = write_mrac(tmp_path, 'water')
    for path, record in zip(paths, interpolated()):
        ds = pydicom.dcmread(path)
        for field in ('SeriesDescription', 'ImageType', 'ImagesInAcquisition',
                      'SpacingBetweenSlices', 'SliceThickness', 'ImagePositionPatient'):
            setattr(ds, field, record[field])
        ds.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['count_model'] == 'ge_2x_reconstructed_spatial_output'
