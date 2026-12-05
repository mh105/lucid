"""A GE reverse-polarity b0 reference cannot inherit a full DTI volume count."""
import pytest

from lucid.completeness import check_completeness
from test_ge_diffusion_completeness import diffusion


def reference(volumes=1):
    records = diffusion(slices=4, volumes=33)[:4 * volumes]
    for record in records:
        record.update(SeriesDescription='REV_POL: Ax DTI WB 2.0',
                      RectilinearPhaseEncodeReordering='REVERSE_LINEAR',
                      GE_vas_collapse=14, GE_bvalue=0,
                      GE_diffusion_directions=30, GE_diffusion_b0_volumes=3,
                      ImagesInAcquisition=2680)
    return records


@pytest.mark.parametrize('volumes', [1, 2])
def test_reference_checks_observed_coverage_without_inventing_its_planned_total(volumes):
    findings, summary = check_completeness(reference(volumes), '/1411')
    assert findings == []
    assert summary['count_model'] == 'ge_reverse_polarity_b0_reference'
    assert summary['expected_count'] is None
    assert summary['observed_volumes'] == volumes
    assert summary['planned_count_assessment'] == 'unknown'
    assert summary['informational_notes'][0]['code'] == 'planned_count_unavailable'


@pytest.mark.parametrize('change', [
    {'SeriesDescription': 'Ax DTI WB 2.0'},
    {'RectilinearPhaseEncodeReordering': 'LINEAR'},
    {'GE_bvalue': 1000}, {'GE_bvalue': None},
])
def test_one_surviving_forward_or_unproven_volume_cannot_become_a_reference(change):
    records = reference()
    for record in records:
        record.update(change)
    findings, summary = check_completeness(records, '/014')
    assert summary['expected_count'] == 132
    assert 'temporal_coverage_incomplete' in {item.code for item in findings}


def test_reference_internal_image_holes_are_errors():
    records = [record for record in reference() if record['InstanceNumber'] != 2]
    findings, summary = check_completeness(records, '/1411')
    assert summary['status'] == 'failed'
    assert any(item.code == 'image_number_gaps' and item.severity == 'error' for item in findings)


def test_reference_missing_final_spatial_location_remains_visible():
    findings, summary = check_completeness(reference()[:-1], '/1411')
    assert summary['expected_count'] is None
    assert any(item.code == 'spatial_coverage_incomplete' for item in findings)
