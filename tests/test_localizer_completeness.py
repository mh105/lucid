"""Localizer totals must respect separate physical orientation groups."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_completeness import mr
from test_dicom import donor_fragment
from test_validator import codes, series


@pytest.fixture(params=['3-Plane Localizer', 'HV 3PLoc Reference', '3Plane Loc SSFSE', 'Station 1'])
def description(request):
    return request.param


def localizer(plane_counts=(7, 7, 7), description='3-Plane Localizer'):
    records = mr(slices=sum(plane_counts))
    orientations = ([1, 0, 0, 0, 1, 0], [0, 1, 0, 0, 0, 1], [1, 0, 0, 0, 0, 1])
    index = 0
    for axis, count in enumerate(plane_counts):
        for location in range(count):
            position = [0, 0, 0]
            position[(2, 0, 1)[axis]] = location
            records[index].update(
                SeriesDescription=description, MRAcquisitionType='2D',
                ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'], GE_num_echoes=1,
                ImagesInAcquisition=sum(plane_counts), GE_images_in_series=sum(plane_counts),
                ImagePositionPatient=position, ImageOrientationPatient=orientations[axis][:])
            index += 1
    return records


def inspect(records):
    return check_completeness(records, '/localizer')


@pytest.mark.parametrize('plane_counts', [(7, 7, 7), (11, 11, 11), (10, 10, 15), (10, 6, 5), (2, 3, 4)])
def test_localizer_checks_header_total_across_orientation_groups(plane_counts, description):
    findings, result = inspect(localizer(plane_counts, description))
    assert findings == []
    assert result['status'] == 'passed'
    assert result['mode'] == 'localizer_mr'
    assert result['expected_count'] == sum(plane_counts)
    assert result['unique_dicom_objects'] == sum(plane_counts)
    assert result['orientation_group_count'] == 3


@pytest.mark.parametrize('name', ['  3_plane LOCALIZER  ', '  HV_3PLOC-reference  '])
def test_localizer_description_matching_normalizes_case_and_separators(name):
    records = localizer()
    for record in records:
        record['SeriesDescription'] = name
    findings, result = inspect(records)
    assert findings == []
    assert result['mode'] == 'localizer_mr'


@pytest.mark.parametrize('missing_number', [1, 11, 21])
def test_missing_localizer_image_is_detected_even_without_an_internal_gap(missing_number, description):
    records = [record for record in localizer(description=description) if record['InstanceNumber'] != missing_number]
    findings, result = inspect(records)
    assert result['status'] == ('failed' if missing_number == 11 else 'needs_review')
    assert result['expected_count'] == 21
    assert result['unique_dicom_objects'] == 20
    assert findings
    observed_codes = {finding.code for finding in findings}
    assert ('image_number_gaps' in observed_codes) == (missing_number == 11)


def test_entire_missing_orientation_cannot_pass_from_remaining_geometry(description):
    findings, result = inspect(localizer(description=description)[7:])
    assert result['status'] == 'needs_review'
    assert result['expected_count'] == 21
    assert result['unique_dicom_objects'] == 14
    assert findings


def test_repeated_plane_with_distinct_sop_cannot_hide_a_missing_localizer_plane(description):
    records = localizer(description=description)
    records[1]['ImagePositionPatient'] = records[0]['ImagePositionPatient'][:]
    findings, result = inspect(records)
    assert result['unique_dicom_objects'] == 21
    assert result['unique_instance_numbers'] == 21
    assert result['status'] == 'needs_review'
    assert findings


def test_duplicate_sop_cannot_supply_missing_localizer_object(description):
    records = localizer(description=description)[:-1]
    records.append(deepcopy(records[-1]))
    findings, result = inspect(records)
    assert result['unique_dicom_objects'] == 20
    assert result['status'] == 'needs_review'
    assert findings


@pytest.mark.parametrize('missing_on_all', [False, True])
def test_missing_declared_localizer_count_is_explicit(missing_on_all, description):
    records = localizer(description=description)
    for record in records if missing_on_all else records[:1]:
        del record['GE_locations_in_acquisition']
    findings, result = inspect(records)
    assert result['status'] != 'passed'
    assert findings


def test_conflicting_localizer_counts_remain_review_findings(description):
    records = localizer(description=description)
    records[0]['GE_locations_in_acquisition'] = 24
    findings, result = inspect(records)
    assert 'expected_counts_inconsistent' in {finding.code for finding in findings}
    assert result['status'] == 'needs_review'


@pytest.mark.parametrize('field,value', [
    ('ImagePositionPatient', None),
    ('ImagePositionPatient', [0, 0, float('nan')]),
    ('ImageOrientationPatient', [0, 0, 0, 0, 0, 0]),
])
def test_bad_localizer_geometry_is_not_a_clean_count(field, value, description):
    records = localizer(description=description)
    records[0][field] = value
    findings, result = inspect(records)
    assert result['status'] != 'passed'
    assert findings


@pytest.mark.parametrize('dimension', ['echo', 'temporal_total', 'temporal_identifier'])
def test_multidimensional_localizer_is_not_assumed_to_be_one_spatial_set(dimension, description):
    records = localizer(description=description)
    if dimension == 'echo':
        records[0]['EchoNumbers'] = 2
    elif dimension == 'temporal_total':
        for record in records:
            record['NumberOfTemporalPositions'] = 2
    else:
        for index, record in enumerate(records):
            record['TemporalPositionIdentifier'] = 1 if index < 7 else 2
    findings, result = inspect(records)
    assert result['status'] != 'passed'
    assert findings


@pytest.mark.parametrize('field,value', [
    ('MRAcquisitionType', '3D'),
    ('ImageType', ['DERIVED', 'PRIMARY', 'OTHER']),
    ('GE_num_echoes', 2),
])
def test_unverified_localizer_output_model_stays_unassessed(field, value, description):
    records = localizer(description=description)
    for record in records:
        record[field] = value
    findings, result = inspect(records)
    assert result['status'] == 'not_assessed'
    assert 'localizer_model_unavailable' in {finding.code for finding in findings}


@pytest.mark.parametrize('other_description', ['Ax T2', 'HV 3PLoc Reference'])
def test_description_alone_does_not_cover_a_mixed_localizer_series(other_description):
    records = localizer()
    records[0]['SeriesDescription'] = other_description
    findings, result = inspect(records)
    assert result['mode'] != 'localizer_mr'
    assert result['status'] != 'passed'
    assert findings


def localizer_files(tmp_path, description='3-Plane Localizer'):
    records = localizer(description=description)
    paths = series(tmp_path / '001', instances=range(1, 22), expected=21)
    for path, record in zip(paths, records):
        image = pydicom.dcmread(path)
        for key in ('SeriesDescription', 'MRAcquisitionType', 'ImageType', 'EchoNumbers',
                    'ImagesInAcquisition', 'ImagePositionPatient', 'ImageOrientationPatient'):
            setattr(image, key, record[key])
        image[(0x25, 0x1007)].value = 21
        image.save_as(path, enforce_file_format=True)
    return paths


def test_real_dicom_localizer_passes_through_header_extraction(tmp_path, description):
    localizer_files(tmp_path, description)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    result = report['series'][0]['numbering']
    assert result['mode'] == 'localizer_mr'
    assert result['expected_count'] == 21
    assert result['orientation_group_count'] == 3


def test_private_multiecho_count_is_extracted_before_localizer_validation(tmp_path, description):
    for path in localizer_files(tmp_path, description):
        image = pydicom.dcmread(path)
        image.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        image.add_new((0x19, 0x107E), 'SS', 2)
        image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'not_assessed'
    assert 'localizer_model_unavailable' in codes(report)
    assert report['series'][0]['numbering']['expected_count'] is None


def test_localizer_duplicate_file_is_still_flagged(tmp_path, description):
    paths = localizer_files(tmp_path, description)
    (paths[0].parent / 'copy.dcm').write_bytes(paths[0].read_bytes())
    report = validate_exam(tmp_path, layout='server')
    assert 'duplicate_sop_instance' in codes(report)
    assert report['status'] != 'passed'


def test_localizer_embedded_header_is_still_corruption(tmp_path, description):
    paths = localizer_files(tmp_path, description)
    image = pydicom.dcmread(paths[0])
    fragment = donor_fragment()
    image.Rows, image.Columns = 16, 32
    image.PixelData = fragment + b'\0' * (1024 - len(fragment))
    image.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert 'embedded_dicom_header' in codes(report)
    assert report['status'] == 'failed'
