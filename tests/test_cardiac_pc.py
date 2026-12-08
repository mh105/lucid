"""GE FastCINE phase-contrast totals follow prescribed phases and output types."""
from copy import deepcopy

import pydicom
import pytest

from lucid.completeness import check_completeness
from lucid.dicom import inspect_dicom
from lucid.validator import validate_exam
from test_completeness import mr
from test_validator import codes, series


def cardiac_pc(phases=3, description='FastCINE PC 1'):
    records = mr(slices=1, volumes=5 * phases)
    for index, record in enumerate(records):
        record.update(SeriesDescription=description, Manufacturer='GE MEDICAL SYSTEMS',
                      ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'], MRAcquisitionType='2D',
                      CardiacNumberOfImages=phases, GE_cardiac_phase=index // 5 + 1,
                      GE_vas_collapse=(2, 3, 4, 5, 7)[index % 5],
                      ImagesInAcquisition=5 * phases, GE_num_echoes=1,
                      GE_complex_component=0, GE_number_of_acquisitions=1,
                      ScanOptions=['FC', 'PPG', 'SEQ_GEMS', 'VASCPC_GEMS', 'PFF'],
                      Rows=4, Columns=4, PixelSpacing=[.3516, .3516],
                      SliceThickness=3, SpacingBetweenSlices=3,
                      FrameOfReferenceUID='1.2.826.0.1.3680043.8.498.44')
    return records


def inspect(records):
    return check_completeness(records, '/pc')


@pytest.mark.parametrize('description', ['FastCINE PC 1', 'FastCINE PC 2'])
@pytest.mark.parametrize('phases', [3, 10])
def test_complete_cardiac_phase_and_pc_output_grid_passes(description, phases):
    findings, result = inspect(cardiac_pc(phases, description))
    assert findings == []
    assert result['status'] == 'passed'
    assert result['count_model'] == 'ge_cardiac_phase_contrast'
    assert result['expected_count'] == 5 * phases


@pytest.mark.parametrize('missing', ['first', 'interior', 'last', 'phase', 'component'])
def test_missing_images_whole_phase_or_component_remain_findings(missing):
    records = cardiac_pc()
    if missing in {'first', 'interior', 'last'}:
        records.pop({'first': 0, 'interior': 7, 'last': -1}[missing])
    elif missing == 'phase':
        records = [r for r in records if r['GE_cardiac_phase'] != 3]
    else:
        records = [r for r in records if r['GE_vas_collapse'] != 7]
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'
    assert result['expected_count'] == 15


@pytest.mark.parametrize('same_sop', [False, True])
def test_duplicates_cannot_replace_a_missing_phase_component(same_sop):
    records = cardiac_pc()
    if same_sop:
        records[-1] = deepcopy(records[-2])
    else:
        records[-1]['GE_vas_collapse'] = records[-2]['GE_vas_collapse']
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('CardiacNumberOfImages', None), ('CardiacNumberOfImages', 0),
    ('CardiacNumberOfImages', 3.5), ('ImagesInAcquisition', 16),
    ('GE_cardiac_phase', None), ('GE_cardiac_phase', 4),
    ('GE_vas_collapse', None), ('GE_vas_collapse', 8),
    ('GE_locations_in_acquisition', 2), ('GE_num_echoes', 2),
    ('GE_complex_component', 2), ('GE_number_of_acquisitions', 2),
    ('Manufacturer', 'OTHER'), ('MRAcquisitionType', '3D'),
    ('ImageType', ['DERIVED', 'PRIMARY', 'PROJECTION IMAGE']),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY']),
    ('ScanOptions', ['FC']),
])
def test_unsupported_or_inconsistent_dimensions_are_explicit(field, value):
    records = cardiac_pc()
    records[-1][field] = value
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


@pytest.mark.parametrize('field,value', [
    ('ImagePositionPatient', [0, 0, 1]),
    ('ImageOrientationPatient', [0, 1, 0, 1, 0, 0]),
    ('ImagePositionPatient', [0, 0, float('nan')]),
    ('ImagePositionPatient', [0]), ('PixelSpacing', [.3516]),
    ('PixelSpacing', [.4, .4]), ('Rows', 8),
    ('FrameOfReferenceUID', '1.2.3.55'),
])
def test_cardiac_outputs_share_one_physical_image_grid(field, value):
    records = cardiac_pc()
    records[-1][field] = value
    findings, result = inspect(records)
    assert findings and result['status'] != 'passed'


def write_pc(tmp_path):
    records = cardiac_pc()
    paths = series(tmp_path/'005', instances=range(1, len(records)+1), expected=1)
    for path, record in zip(paths, records):
        ds = pydicom.dcmread(path)
        for name in ('SeriesDescription', 'Manufacturer', 'ImageType', 'MRAcquisitionType',
                     'CardiacNumberOfImages', 'ImagesInAcquisition', 'EchoNumbers', 'AcquisitionNumber',
                     'ScanOptions', 'PixelSpacing', 'SliceThickness', 'SpacingBetweenSlices',
                     'FrameOfReferenceUID', 'ImagePositionPatient', 'ImageOrientationPatient'):
            setattr(ds, name, record[name])
        ds.add_new((0x19, 0x10), 'LO', 'GEMS_ACQU_01')
        ds.add_new((0x19, 0x107E), 'SS', 1)
        ds.add_new((0x19, 0x10D7), 'SS', record['GE_cardiac_phase'])
        ds.add_new((0x25, 0x10), 'LO', 'GEMS_SERS_01')
        ds.add_new((0x25, 0x1011), 'SS', 1)
        ds.add_new((0x43, 0x10), 'LO', 'GEMS_PARM_01')
        ds.add_new((0x43, 0x102F), 'SS', 0)
        ds.add_new((0x43, 0x1030), 'SS', record['GE_vas_collapse'])
        ds.save_as(path, enforce_file_format=True)
    return paths


def test_cardiac_model_works_through_production_header_extraction(tmp_path):
    paths = write_pc(tmp_path)
    record, findings = inspect_dicom(paths[0])
    assert findings == []
    assert record['GE_cardiac_phase'] == 1
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['series'][0]['numbering']['expected_count'] == 15
    ds = pydicom.dcmread(paths[0])
    ds[(0x19, 0x10)].value = 'OTHER_VENDOR'
    ds.save_as(paths[0], enforce_file_format=True)
    record, _ = inspect_dicom(paths[0])
    assert 'GE_cardiac_phase' not in record


def test_cardiac_count_model_preserves_pixel_integrity_findings(tmp_path):
    paths = write_pc(tmp_path)
    ds = pydicom.dcmread(paths[0]); ds.PixelData = b'\0\0'
    ds.save_as(paths[0], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'pixel_length_mismatch' in codes(report)
