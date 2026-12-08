"""Derived CBF maps do not contain both passes of their parent ASL output."""
import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.validator import validate_exam
from test_ge_asl_completeness import ge_product_asl
from test_ge_count_metadata import write_records
from test_validator import codes


def cbf(name='(CBF) eASL LLLD PLD4 LD3'):
    records = ge_product_asl(slices=4)[:4]
    for record in records:
        record.update(SeriesDescription=name, GE_num_echoes=1,
                      GE_complex_component=2, AcquisitionNumber=2)
    return records


@pytest.mark.parametrize('name', ['(CBF) eASL LLLD PLD4 LD3', '(Color CBF) eASL LLLD PLD4 LD3'])
def test_cbf_single_map_uses_spatial_total_not_inherited_two_pass_total(name):
    findings, summary = check_completeness(cbf(name), '/map')
    assert not findings
    assert summary['status'] == 'passed'
    assert summary['expected_count'] == 4
    assert summary['count_model'] == 'ge_derived_asl_cbf_map'


@pytest.mark.parametrize('missing', [1, 2, 4])
def test_cbf_missing_planes_remain_findings(missing):
    records = [r for r in cbf() if r['InstanceNumber'] != missing]
    findings, summary = check_completeness(records, '/map')
    assert findings and summary['status'] != 'passed'
    assert summary['expected_count'] == 4


@pytest.mark.parametrize('field,value', [
    ('Manufacturer', 'OTHER VENDOR'),
    ('ImageType', ['DERIVED', 'PROJECTION IMAGE']),
    ('ImageType', ['ORIGINAL', 'PRIMARY', 'ASL']),
    ('GE_asl_technique', 'OTHER'),
    ('GE_number_of_acquisitions', 1),
    ('AcquisitionNumber', 1),
    ('GE_complex_component', 0),
    ('ImagesInAcquisition', None),
    ('GE_locations_in_acquisition', None),
    ('NumberOfTemporalPositions', 2),
])
def test_cbf_name_does_not_bypass_unsupported_profile_checks(field, value):
    records = cbf()
    for record in records:
        record[field] = value
    findings, summary = check_completeness(records, '/map')
    assert findings and summary['status'] != 'passed'


def test_explicit_temporal_header_cannot_bypass_cbf_profile_validation():
    records = cbf()
    for record in records:
        record.update(NumberOfTemporalPositions=1, GE_asl_technique='OTHER')
    findings, summary = check_completeness(records, '/map')
    assert any(f.code == 'asl_output_model_unavailable' for f in findings)
    assert summary['status'] != 'passed'


def test_a_valid_explicit_single_timepoint_preserves_single_map_output_count():
    records = cbf()
    for record in records:
        record['NumberOfTemporalPositions'] = 1
    findings, summary = check_completeness(records, '/map')
    assert not findings and summary['expected_count'] == 4


@pytest.mark.parametrize('name', ['(CBF) eASL LLLD PLD4 LD3', '(Color CBF) eASL LLLD PLD4 LD3'])
def test_original_tagged_legacy_maps_retain_their_spatial_count_model(name):
    records = cbf(name)
    for record in records:
        record['ImageType'] = ['ORIGINAL', 'PRIMARY', 'OTHER']
        del record['GE_asl_technique']
        del record['GE_asl_technique_description']
    findings, summary = check_completeness(records, '/legacy-map')
    assert not findings and summary['expected_count'] == 4
    assert summary.get('count_model') != 'ge_derived_asl_cbf_map'


def test_derived_legacy_map_without_private_dimensions_remains_explicitly_unknown():
    records = cbf()
    for record in records:
        for field in list(record):
            if field.startswith('GE_'):
                del record[field]
    findings, summary = check_completeness(records, '/legacy-map')
    assert not findings
    assert summary['expected_count'] is None
    assert summary['planned_count_assessment'] == 'unknown'


@pytest.mark.parametrize('corrupt', [False, True])
def test_cbf_profile_works_through_header_extraction_without_hiding_corruption(tmp_path, corrupt):
    records = cbf()
    paths = write_records(tmp_path, records)
    for path in paths:
        ds = pydicom.dcmread(path)
        ds.SeriesDescription = records[0]['SeriesDescription']
        ds.AcquisitionNumber = 2
        ds.add_new((0x19, 0x107E), 'SS', 1)
        ds.add_new((0x43, 0x102F), 'SS', 2)
        if corrupt and path == paths[0]:
            ds.PixelData = b'\0\0'
        ds.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['series'][0]['numbering']['expected_count'] == 4
    assert report['status'] == ('failed' if corrupt else 'passed')
    if corrupt:
        assert 'pixel_length_mismatch' in codes(report)
