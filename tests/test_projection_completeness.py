import math

import pydicom
from pydicom.uid import generate_uid
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_completeness import mr
from test_dicom import donor_fragment
from test_validator import codes, series


def projections(count, kind='COLLAPSE'):
    records = mr(slices=count)
    for index, record in enumerate(records):
        record.update(ImageType=['DERIVED', 'PRIMARY', 'PROJECTION IMAGE', kind],
                      GE_locations_in_acquisition=120, ImagesInAcquisition=140,
                      GE_images_in_series=140)
        if kind == 'VASCULAR':
            angle = math.radians(index * 10)
            record['ImageOrientationPatient'] = [1, 0, 0, 0, math.cos(angle), math.sin(angle)]
    return records


@pytest.mark.parametrize('count,kind', [(1, 'COLLAPSE'), (19, 'VASCULAR')])
def test_projection_acquisition_counts_do_not_predict_output_count(count, kind):
    findings, result = check_completeness(projections(count, kind), '/series')
    assert findings == []
    assert result['expected_count'] is None
    assert result['planned_count_assessment'] == 'unknown'
    assert result['unique_dicom_objects'] == count
    assert result['informational_notes'][0]['code'] == 'planned_count_unavailable'


def test_projection_internal_gaps_are_errors():
    records = projections(19, 'VASCULAR')
    findings, result = check_completeness([r for r in records if r['InstanceNumber'] != 10], '/series')
    assert {item.code for item in findings} == {'image_number_gaps'}
    assert result['missing_intervals'] == [[10, 10]]
    assert result['status'] == 'failed'


def test_projection_inconsistent_declared_spatial_counts_still_require_review():
    records = projections(19, 'VASCULAR')
    records[-1]['GE_locations_in_acquisition'] = 121
    findings, result = check_completeness(records, '/series')
    assert {item.code for item in findings} == {'expected_counts_inconsistent'}
    assert findings[0].details['field'] == 'GE_locations_in_acquisition'
    assert result['status'] == 'needs_review'


def test_mixed_original_and_projection_objects_do_not_get_projection_exemption():
    records = projections(2)
    records[0]['ImageType'] = ['ORIGINAL', 'PRIMARY', 'OTHER']
    findings, result = check_completeness(records, '/series')
    assert 'missing_images_at_end' in {item.code for item in findings}
    assert result['expected_count'] == 120
    assert result['status'] == 'needs_review'


def test_ordinary_derived_stack_still_requires_acquisition_spatial_coverage():
    records = mr(slices=1)
    records[0].update(ImageType=['DERIVED', 'PRIMARY', 'OTHER'], GE_locations_in_acquisition=120)
    findings, result = check_completeness(records, '/series')
    assert {item.code for item in findings} == {'missing_images_at_end'}
    assert result['expected_count'] == 120


def test_original_aif_volume_has_120_slices_despite_one_slab_description():
    records = mr(slices=120)
    for record in records:
        record.update(ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'],
                      SeriesDescription='AX 1 SLAB HR AIF', ImagesInAcquisition=140,
                      GE_images_in_series=140)
    findings, result = check_completeness(records, '/series')
    assert findings == []
    assert result['expected_count'] == 120


def projection_file(tmp_path):
    path = series(tmp_path / '200', instances=(1,), expected=120)[0]
    ds = pydicom.dcmread(path)
    ds.ImageType = ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE', 'COLLAPSE']
    ds.save_as(path, enforce_file_format=True)
    return path, ds


@pytest.mark.parametrize('new_sop', [False, True])
def test_duplicate_projection_does_not_become_clean(tmp_path, new_sop):
    path, ds = projection_file(tmp_path)
    if new_sop:
        ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
    ds.save_as(path.parent / 'duplicate.dcm', enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert ('duplicate_instance_number' if new_sop else 'duplicate_sop_instance') in codes(report)
    assert 'spatial_coverage_incomplete' not in codes(report)


def test_embedded_header_in_projection_still_fails(tmp_path):
    path, ds = projection_file(tmp_path)
    fragment = donor_fragment()
    ds.Rows, ds.Columns = 16, 32
    ds.PixelData = fragment + b'\0' * (1024 - len(fragment))
    ds.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'embedded_dicom_header' in codes(report)
    assert 'spatial_coverage_incomplete' not in codes(report)
