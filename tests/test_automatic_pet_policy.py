"""Automatic PET recognition must not silence manual or structural failures."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.dicom import inspect_dicom
from lucid.validator import validate_exam
from test_completeness import pet
from test_validator import codes, series


def automatic_pet():
    records = pet(slices=3, times=2, kind='DYNAMIC')[:3]
    for record in records:
        record.update(Manufacturer='GE MEDICAL SYSTEMS', SeriesDescription='i3_dynamic',
                      GE_reconstruction_protocol='Lab PET protocol')
    return records


def test_automatic_pet_incomplete_frame_is_an_auditable_completeness_exclusion():
    findings, summary = check_completeness(automatic_pet(), '/005')
    assert findings == []
    assert summary['status'] == 'excluded'
    assert summary['expected_count'] == 6
    assert summary['coverage_missing_count'] == 3
    assert summary['completeness_exclusion']['reason'] == 'automatic_pet_reconstruction'
    assert summary['suppressed_completeness_findings'][0]['code'] == 'pet_index_coverage_incomplete'


@pytest.mark.parametrize('change', [
    {'GE_reconstruction_protocol': ''}, {'GE_reconstruction_protocol': None},
    {'GE_reconstruction_protocol': 'Different protocol'},
    {'SeriesDescription': 'Other dynamic PET'}, {'Manufacturer': 'Other scanner'},
])
def test_exclusion_requires_consistent_protocol_metadata_on_every_image(change):
    records = automatic_pet()
    records[-1].update(change)
    findings, summary = check_completeness(records, '/005')
    assert summary['status'] != 'excluded'
    assert 'pet_index_coverage_incomplete' in {item.code for item in findings}


def test_ordinary_protocol_name_does_not_identify_automatic_pet():
    records = automatic_pet()
    for record in records:
        del record['GE_reconstruction_protocol']
        record['ProtocolName'] = 'Lab PET protocol'
    findings, summary = check_completeness(records, '/401')
    assert summary['status'] == 'needs_review'
    assert 'pet_index_coverage_incomplete' in {item.code for item in findings}


def test_automatic_pet_still_reports_duplicate_image_indices():
    records = automatic_pet()
    duplicate = deepcopy(records[0])
    duplicate.update(SOPInstanceUID='1.2.999', path='duplicate.dcm')
    findings, summary = check_completeness(records + [duplicate], '/005')
    assert summary['status'] == 'excluded'
    assert {item.code for item in findings} == {'duplicate_pet_image_index'}


@pytest.mark.parametrize('missing,severity', [(2, 'error'), (6, 'review')])
def test_manual_pet_internal_holes_are_errors_but_a_missing_tail_stays_review(missing, severity):
    records = [record for record in pet(slices=3, times=2, kind='DYNAMIC')
               if record['ImageIndex'] != missing]
    findings, summary = check_completeness(records, '/401')
    assert len(findings) == 1
    assert findings[0].code == 'pet_index_coverage_incomplete'
    assert findings[0].severity == severity
    assert summary['status'] == ('failed' if severity == 'error' else 'needs_review')


def write_automatic_pet(tmp_path, creator='GEMS_PETD_01'):
    paths = series(tmp_path / '005', instances=(1, 2, 3), expected=3, modality='PT')
    for index, path in enumerate(paths, 1):
        ds = pydicom.dcmread(path)
        ds.Manufacturer = 'GE MEDICAL SYSTEMS'
        ds.SeriesDescription = 'i3_dynamic'
        ds.SeriesType = ['DYNAMIC', 'IMAGE']
        ds.NumberOfSlices = 3
        ds.NumberOfTimeSlices = 2
        ds.ImageIndex = index
        ds.add_new((0x09, 0x10), 'LO', creator)
        ds.add_new((0x09, 0x10E4), 'LO', 'Lab PET protocol')
        ds.save_as(path, enforce_file_format=True)
    return paths


@pytest.mark.parametrize('creator,exempt', [('GEMS_PETD_01', True), ('OTHER_VENDOR', False)])
def test_private_recon_protocol_requires_the_ge_creator(tmp_path, creator, exempt):
    paths = write_automatic_pet(tmp_path, creator)
    record, findings = inspect_dicom(paths[0])
    assert ('GE_reconstruction_protocol' in record) == exempt
    report = validate_exam(tmp_path, layout='server')
    assert (report['series'][0]['numbering']['status'] == 'excluded') == exempt
    assert ('pet_index_coverage_incomplete' in codes(report)) != exempt


def test_automatic_pet_does_not_hide_corrupted_pixels_or_duplicate_sops(tmp_path):
    paths = write_automatic_pet(tmp_path)
    ds = pydicom.dcmread(paths[0])
    ds.PixelData = b'\0\0'
    ds.save_as(paths[0], enforce_file_format=True)
    (paths[1].parent / 'copy.dcm').write_bytes(paths[1].read_bytes())
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert {'pixel_length_mismatch', 'duplicate_sop_instance'} <= codes(report)
    assert 'pet_index_coverage_incomplete' not in codes(report)
