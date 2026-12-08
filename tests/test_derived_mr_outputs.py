"""Explicit MIP and pasted localizer outputs retain independent image grids."""
import math

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import _series_checks, validate_exam
from test_completeness import mr
from test_validator import codes, series


def outputs(kind='mip', count=5):
    records = mr(slices=count)
    for index, record in enumerate(records):
        angle = math.radians(index * 10)
        record.update(Rows=4, Columns=4, PixelSpacing=[1 + index * .00001] * 2,
                      ImagePositionPatient=[0, 0, 0], GE_locations_in_acquisition=21,
                      ImagesInAcquisition=21, Manufacturer='GE MEDICAL SYSTEMS')
        if kind == 'mip':
            record.update(ImageType=['DERIVED', 'SECONDARY', 'PJN', 'MIP'],
                          SeriesDescription='Processed Images' if index == 0 else 'Projection Images',
                          ImageOrientationPatient=[math.cos(angle), math.sin(angle), 0, 0, 0, -1])
        else:
            record.update(ImageType=['DERIVED', 'PRIMARY', 'PASTED', 'WBLOCALIZER'],
                          SeriesDescription='WBL Pasted Series', PixelSpacing=[1, 1])
    return records


@pytest.mark.parametrize('kind,count', [('mip', 61), ('pasted', 5)])
def test_explicit_derived_output_does_not_inherit_acquisition_plane_count(kind, count):
    findings, result = _series_checks(outputs(kind, count), '/derived', [])
    assert findings == []
    assert result['status'] == 'passed'
    assert result['expected_count'] is None
    assert result['expected_spatial_locations'] is None
    assert result['declared_spatial_locations'] == 21
    assert result['planned_count_assessment'] == 'unknown'
    assert result['derived_output_type'] == ('rotating_mip' if kind == 'mip' else 'pasted_wb_localizer')


@pytest.mark.parametrize('kind', ['mip', 'pasted'])
def test_internal_numbering_gaps_remain_errors(kind):
    records = [r for r in outputs(kind) if r['InstanceNumber'] != 3]
    findings, result = check_completeness(records, '/derived')
    assert 'image_number_gaps' in {finding.code for finding in findings}
    assert result['status'] == 'failed'


@pytest.mark.parametrize('kind', ['mip', 'pasted'])
@pytest.mark.parametrize('image_type', [None, ['DERIVED', 'PRIMARY', 'OTHER'], ['ORIGINAL', 'PRIMARY', 'OTHER']])
def test_a_description_alone_does_not_select_the_derived_output_model(kind, image_type):
    records = outputs(kind)
    for record in records:
        record['ImageType'] = image_type
    findings, result = check_completeness(records, '/derived')
    assert findings
    assert 'derived_output_type' not in result


@pytest.mark.parametrize('kind', ['mip', 'pasted'])
def test_contradictory_original_image_type_does_not_get_the_new_model(kind):
    records = outputs(kind)
    for record in records:
        record['ImageType'].append('ORIGINAL')
    findings, result = check_completeness(records, '/derived')
    assert findings
    assert 'derived_output_type' not in result


@pytest.mark.parametrize('kind', ['mip', 'pasted'])
@pytest.mark.parametrize('field,value', [('PixelSpacing', [0, 1]), ('PixelSpacing', [float('nan'), 1]),
                                        ('ImageOrientationPatient', [0, 0, 0, 0, 0, 0]),
                                        ('ImagePositionPatient', [0, 0, float('nan')]), ('Rows', 0)])
def test_invalid_per_image_geometry_remains_a_finding(kind, field, value):
    records = outputs(kind)
    records[-1][field] = value
    findings, result = check_completeness(records, '/derived')
    assert 'spatial_geometry_unavailable' in {finding.code for finding in findings}
    assert result['status'] == 'not_assessed'


def test_mip_profile_only_waives_uniform_spacing_not_other_consistency_checks():
    records = outputs()
    records[-1]['Rows'] = 8
    findings, result = _series_checks(records, '/derived', [])
    assert any(f.code == 'varying_image_geometry' and f.details['field'] == 'Rows' for f in findings)
    assert result['planned_count_assessment'] == 'unknown'


def test_mixed_ordinary_images_cannot_waive_spacing_consistency():
    records = outputs()
    records[-1]['ImageType'] = ['DERIVED', 'PRIMARY', 'OTHER']
    findings, _ = _series_checks(records, '/derived', [])
    assert any(f.code == 'varying_image_geometry' and f.details['field'] == 'PixelSpacing' for f in findings)


def test_inconsistent_inherited_counts_remain_review_findings():
    records = outputs('pasted')
    records[-1]['GE_locations_in_acquisition'] = 22
    findings, result = check_completeness(records, '/derived')
    assert 'expected_counts_inconsistent' in {finding.code for finding in findings}
    assert result['status'] == 'needs_review'


def write_outputs(tmp_path, kind):
    records = outputs(kind, 3)
    paths = series(tmp_path/'350', instances=(1, 2, 3), expected=21)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for key in ('SeriesDescription', 'ImageType', 'ImagePositionPatient', 'ImageOrientationPatient', 'PixelSpacing'):
            setattr(ds, key, record[key])
        ds.save_as(path, enforce_file_format=True)
    return paths


@pytest.mark.parametrize('kind', ['mip', 'pasted'])
def test_real_dicom_validation_uses_explicit_derived_model(tmp_path, kind):
    write_outputs(tmp_path, kind)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['planned_count_assessment'] == 'unknown'


@pytest.mark.parametrize('kind', ['mip', 'pasted'])
def test_derived_output_does_not_hide_pixel_corruption(tmp_path, kind):
    paths = write_outputs(tmp_path, kind)
    ds = pydicom.dcmread(paths[0])
    ds.PixelData = b'\0\0'
    ds.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)


@pytest.mark.parametrize('kind', ['mip', 'pasted'])
def test_duplicate_sop_identity_stays_flagged(tmp_path, kind):
    paths = write_outputs(tmp_path, kind)
    (paths[0].parent/'copy.dcm').write_bytes(paths[0].read_bytes())
    report = validate_exam(tmp_path, layout='server')
    assert 'duplicate_sop_instance' in codes(report)
