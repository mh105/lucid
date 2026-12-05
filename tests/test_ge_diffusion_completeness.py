"""GE diffusion counts must expose missing whole volumes, including at the ends."""
import pytest

from lucid.completeness import check_completeness
from test_completeness import mr


def diffusion(kind=16, slices=4, volumes=3):
    records = mr(slices=slices, volumes=volumes)
    for record in records:
        volume = (record['InstanceNumber'] - 1) // slices
        record.update(Manufacturer='GE MEDICAL SYSTEMS',
                      SoftwareVersions=['30', 'LX', 'SIGNA_LX1.MR30.1_R02_2332.a'],
                      ImageType=['ORIGINAL', 'PRIMARY', 'OTHER'], MRAcquisitionType='2D',
                      ScanningSequence=['EP', 'SE' if kind == 7 else 'RM'],
                      GE_diffusion_type=kind,
                      GE_diffusion_directions=volumes - 1 if kind == 16 else 0,
                      GE_diffusion_b0_volumes=1 if kind == 16 else 0,
                      GE_vas_collapse=14 if volume == 0 else {16: 16, 2: 4, 7: 15}[kind],
                      ImagesInAcquisition=slices * volumes,
                      GE_images_in_series=slices * volumes)
    return records


def inspect(records):
    findings, summary = check_completeness(records, '/diffusion')
    return findings, summary


@pytest.mark.parametrize('slices', [38, 80])
def test_dti_uses_thirty_directions_plus_three_b0_volumes(slices):
    records = diffusion(slices=slices, volumes=33)
    for record in records:
        volume = (record['InstanceNumber'] - 1) // slices
        record.update(GE_diffusion_directions=30, GE_diffusion_b0_volumes=3,
                      GE_vas_collapse=14 if volume < 3 else 16,
                      GE_images_in_series=slices * 33 + 40)
    findings, summary = inspect(records)
    assert findings == []
    assert summary['expected_count'] == slices * 33
    assert summary['expected_volumes'] == 33
    assert summary['observed_volumes'] == 33
    assert summary['status'] == 'passed'


@pytest.mark.parametrize('kind', [16, 2, 7])
@pytest.mark.parametrize('missing_volume', [0, 1, 2])
def test_missing_whole_first_middle_or_final_volume_is_detected(kind, missing_volume):
    records = diffusion(kind=kind)
    records = [record for record in records
               if (record['InstanceNumber'] - 1) // 4 != missing_volume]
    findings, summary = inspect(records)
    assert summary['expected_count'] == 12
    assert summary['status'] == ('failed' if missing_volume == 1 else 'needs_review')
    assert any(item.severity == 'review' and item.code != 'image_number_gaps' for item in findings)
    if missing_volume == 1:
        assert 'image_number_gaps' in {item.code for item in findings}


@pytest.mark.parametrize('kind', [16, 2, 7])
@pytest.mark.parametrize('remaining_volume', [0, 1])
def test_one_received_volume_does_not_hide_a_declared_second_volume(kind, remaining_volume):
    records = diffusion(kind=kind, volumes=2)
    records = [record for record in records
               if (record['InstanceNumber'] - 1) // 4 == remaining_volume]
    findings, summary = inspect(records)
    assert summary['expected_count'] == 8
    assert summary['status'] == 'needs_review'
    assert any(item.severity == 'review' for item in findings)


@pytest.mark.parametrize('kind', [16, 2, 7])
def test_internal_image_gap_still_requires_review(kind):
    records = [record for record in diffusion(kind=kind) if record['InstanceNumber'] != 6]
    findings, summary = inspect(records)
    assert summary['expected_count'] == 12
    assert summary['missing_intervals'] == [[6, 6]]
    assert {item.code for item in findings} == {'image_number_gaps'}
    assert findings[0].details['spatial_coverage']


@pytest.mark.parametrize('kind', [2, 7])
def test_declared_output_total_is_used_without_private_acquisition_count(kind):
    records = diffusion(kind=kind, volumes=2)
    for record in records:
        record['GE_number_of_acquisitions'] = 1 if kind == 2 else 2
    findings, summary = inspect(records)
    assert findings == []
    assert summary['expected_count'] == 8
    assert summary['expected_volumes'] == 2


@pytest.mark.parametrize('kind', [16, 2, 7])
@pytest.mark.parametrize('identifiers,valid', [((1, 2, 3), True), ((1, 2, 4), False)])
def test_explicit_volume_identifiers_use_the_ge_expected_volume_total(kind, identifiers, valid):
    records = diffusion(kind=kind)
    for record in records:
        volume = (record['InstanceNumber'] - 1) // 4
        record['TemporalPositionIdentifier'] = identifiers[volume]
    findings, summary = inspect(records)
    assert summary['expected_count'] == 12
    assert summary['observed_volumes'] == 3
    if valid:
        assert findings == []
        assert summary['status'] == 'passed'
    else:
        assert 'temporal_coverage_incomplete' in {item.code for item in findings}
        assert summary['status'] == 'failed'


def test_derived_adc_does_not_inherit_thirty_three_raw_volumes():
    records = diffusion(slices=4, volumes=33)[:4]
    for record in records:
        record.update(ImageType=['DERIVED', 'SECONDARY', 'ADC'],
                      GE_diffusion_directions=30, GE_diffusion_b0_volumes=3,
                      GE_vas_collapse=15)
    findings, summary = inspect(records)
    assert findings == []
    assert summary['expected_count'] == 4


@pytest.mark.parametrize('change', [
    {'Manufacturer': 'SIEMENS'},
    {'GE_diffusion_type': 0},
    {'GE_diffusion_type': 99},
    {'GE_vas_collapse': 99},
    {'MRAcquisitionType': '3D'},
])
def test_unrelated_or_unsupported_series_do_not_use_ge_diffusion_count(change):
    records = diffusion(kind=7, volumes=2)
    for record in records:
        record.update(change)
    findings, summary = inspect(records)
    assert summary['expected_count'] is None
    assert summary['status'] == 'not_assessed'
    assert any(item.code == 'planned_count_unavailable' for item in findings)


@pytest.mark.parametrize('field,value', [
    ('GE_diffusion_directions', 3),
    ('GE_diffusion_b0_volumes', 2),
])
def test_dti_conflicting_dimensional_or_acquisition_headers_require_review(field, value):
    records = diffusion()
    records[-1][field] = value
    findings, summary = inspect(records)
    assert summary['status'] == 'needs_review'
    assert any(item.severity == 'review' for item in findings)


@pytest.mark.parametrize('value', [16, None, 'invalid'])
def test_dti_ignores_inherited_images_in_acquisition(value):
    records = diffusion()
    for record in records:
        record['ImagesInAcquisition'] = value
    records[-1]['ImagesInAcquisition'] = 2680
    findings, summary = inspect(records)
    assert findings == []
    assert summary['status'] == 'passed'
    assert summary['expected_count'] == 12


@pytest.mark.parametrize('kind,field', [
    (16, 'GE_diffusion_directions'), (16, 'GE_diffusion_b0_volumes'),
    (2, 'ImagesInAcquisition'), (7, 'ImagesInAcquisition'),
])
@pytest.mark.parametrize('all_images', [False, True])
def test_missing_required_count_metadata_cannot_silently_pass(kind, field, all_images):
    records = diffusion(kind=kind)
    for record in records if all_images else records[:1]:
        del record[field]
    findings, summary = inspect(records)
    assert summary['status'] != 'passed'
    assert any(item.severity in {'review', 'not_assessed'} for item in findings)


@pytest.mark.parametrize('kind,field', [
    (16, 'GE_diffusion_directions'), (16, 'GE_diffusion_b0_volumes'),
    (2, 'ImagesInAcquisition'), (7, 'ImagesInAcquisition'),
])
def test_unknown_ge_total_still_checks_spatial_coverage_of_observed_volumes(kind, field):
    records = diffusion(kind=kind)[:-1]
    del records[0][field]
    findings, summary = inspect(records)
    assert summary['expected_count'] is None
    assert summary['status'] == 'needs_review'
    assert {'planned_count_unavailable', 'spatial_coverage_incomplete'} <= {item.code for item in findings}
    assert summary['incomplete_volumes'][0]['observed_locations'] == 3


@pytest.mark.parametrize('kind', [16, 2, 7])
def test_missing_output_flag_cannot_make_one_surviving_volume_pass(kind):
    records = diffusion(kind=kind, volumes=2)[:4]
    del records[0]['GE_vas_collapse']
    findings, summary = inspect(records)
    assert summary['expected_count'] is None
    assert summary['status'] != 'passed'
    assert any(item.severity == 'not_assessed' for item in findings)


@pytest.mark.parametrize('value', [0, -1, 7, 8.5, 'invalid'])
def test_fallback_requires_a_positive_integral_multiple_of_spatial_count(value):
    records = diffusion(kind=7, volumes=2)
    for record in records:
        record['ImagesInAcquisition'] = value
    findings, summary = inspect(records)
    assert summary['status'] != 'passed'
    assert findings
