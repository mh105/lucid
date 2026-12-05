"""ZTE counts describe exported images, separately from acquisition locations."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_completeness import mr
from test_validator import codes, series


def zte(total=8):
    records = mr(slices=total)
    for record in records:
        record.update(Manufacturer='GE MEDICAL SYSTEMS', MRAcquisitionType='3D',
                      ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'], GE_num_echoes=1,
                      SeriesDescription='ZTE-MRAC HEAD 48CH 1 - Static Emission',
                      ImagesInAcquisition=total, GE_locations_in_acquisition=120,
                      GE_images_in_series=total)
    return records


def inspect(records):
    return check_completeness(records, '/ZTE')


@pytest.mark.parametrize('total', [116, 100])
def test_zte_uses_declared_output_total_not_120_acquisition_locations(total):
    findings, result = inspect(zte(total))
    assert findings == []
    assert result['status'] == 'passed'
    assert result['count_model'] == 'ge_zte_declared_acquisition_output'
    assert result['expected_count'] == result['expected_spatial_locations'] == total
    assert result['declared_spatial_locations'] == 120


@pytest.mark.parametrize('missing', [1, 4, 8])
def test_zte_missing_head_internal_or_tail_image_cannot_pass(missing):
    findings, result = inspect([r for r in zte() if r['InstanceNumber'] != missing])
    assert result['expected_count'] == 8
    assert result['unique_dicom_objects'] == 7
    assert result['status'] == ('failed' if missing == 4 else 'needs_review')
    assert findings
    assert ('image_number_gaps' in {item.code for item in findings}) == (missing == 4)


def test_duplicate_zte_plane_cannot_hide_missing_position_with_same_total():
    records = zte()
    records[1]['ImagePositionPatient'] = records[0]['ImagePositionPatient'][:]
    findings, result = inspect(records)
    assert result['unique_dicom_objects'] == 8
    assert result['unique_instance_numbers'] == 8
    assert result['status'] == 'needs_review'
    assert findings


def test_duplicate_zte_sop_cannot_fill_declared_output_total():
    records = zte()[:-1]
    records.append(deepcopy(records[-1]))
    findings, result = inspect(records)
    assert result['unique_dicom_objects'] == 7
    assert result['status'] == 'needs_review'
    assert findings


@pytest.mark.parametrize('all_images', [False, True])
def test_zte_requires_output_count_on_every_image(all_images):
    records = zte()
    for record in records if all_images else records[:1]:
        del record['ImagesInAcquisition']
    findings, result = inspect(records)
    assert result['status'] != 'passed'
    assert result['expected_count'] is None
    assert findings


@pytest.mark.parametrize('value', [0, -1, 8.5, 'invalid'])
def test_invalid_zte_output_count_is_explicit(value):
    records = zte()
    records[0]['ImagesInAcquisition'] = value
    findings, result = inspect(records)
    assert result['status'] != 'passed'
    assert result['expected_count'] is None
    assert findings


def test_conflicting_zte_totals_are_not_resolved_by_observed_file_count():
    records = zte()
    records[0]['ImagesInAcquisition'] = 9
    findings, result = inspect(records)
    assert 'expected_counts_inconsistent' in {item.code for item in findings}
    assert result['status'] == 'needs_review'
    assert result['expected_count'] is None


@pytest.mark.parametrize('field,value', [
    ('Manufacturer', 'OTHER VENDOR'),
    ('MRAcquisitionType', '2D'),
    ('ImageType', ['DERIVED', 'PRIMARY', 'OTHER']),
    ('EchoNumbers', 2),
    ('GE_num_echoes', 2),
    ('NumberOfTemporalPositions', 2),
])
def test_zte_unverified_output_models_do_not_inherit_this_total(field, value):
    records = zte()
    for record in records:
        record[field] = value
    findings, result = inspect(records)
    assert result['status'] != 'passed'
    assert findings


def test_repeated_zte_volumes_are_not_assumed_to_be_one_spatial_set():
    records = zte()
    second = deepcopy(records)
    for record in second:
        record['SOPInstanceUID'] += '.2'
        record['InstanceNumber'] += 8
    findings, result = inspect(records + second)
    assert result['status'] != 'passed'
    assert findings


def test_other_mr_sequences_do_not_use_the_zte_acquisition_total():
    records = mr(slices=8)
    for record in records:
        record.update(ImagesInAcquisition=120, SeriesDescription='Ax T2')
    findings, result = inspect(records)
    assert findings == []
    assert result['expected_count'] == 8


@pytest.mark.parametrize('field', ['ImagePositionPatient', 'ImageOrientationPatient'])
def test_zte_declared_count_cannot_replace_missing_geometry(field):
    records = zte()
    del records[0][field]
    findings, result = inspect(records)
    assert result['status'] == 'not_assessed'
    assert 'spatial_geometry_unavailable' in {item.code for item in findings}


def test_zte_output_count_does_not_require_the_old_acquisition_location_field():
    records = zte()
    for record in records:
        del record['GE_locations_in_acquisition']
    findings, result = inspect(records)
    assert findings == []
    assert result['expected_count'] == 8


def zte_files(tmp_path):
    paths = series(tmp_path / '009', instances=range(1, 9), expected=120)
    for path, record in zip(paths, zte()):
        image = pydicom.dcmread(path)
        for key in ('Manufacturer', 'MRAcquisitionType', 'ImageType', 'SeriesDescription',
                    'ImagesInAcquisition', 'EchoNumbers'):
            setattr(image, key, record[key])
        image.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        image.add_new((0x19, 0x107e), 'SS', 1)
        image[(0x25, 0x1007)].value = 8
        image.save_as(path, enforce_file_format=True)
    return paths


def test_zte_output_total_works_through_actual_dicom_extraction(tmp_path):
    zte_files(tmp_path)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == 8


def test_zte_output_count_does_not_exempt_pixel_corruption(tmp_path):
    paths = zte_files(tmp_path)
    image = pydicom.dcmread(paths[0])
    image.PixelData = b'\0\0'
    image.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
