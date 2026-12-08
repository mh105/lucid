"""A declared full SOURCE output total is independent of the additional-b0 field."""
import pytest

from lucid.completeness import check_completeness
from test_ge_diffusion_completeness import diffusion


def source():
    records = diffusion(slices=2, volumes=109)
    for record in records:
        record.update(SeriesDescription='SOURCE: DTI_108_7s_2thick_2space_DL',
                      ImageType=['ORIGINAL', 'PRIMARY', 'DIFFUSION', 'NONE'],
                      GE_num_echoes=1,
                      GE_diffusion_b0_volumes=0,
                      GE_bvalue=0 if record['GE_vas_collapse'] == 14 else 1000)
    return records


def test_source_expected_total_uses_independent_declared_images():
    findings, summary = check_completeness(source(), '/source')
    assert not findings
    assert summary['expected_count'] == 218
    assert summary['expected_volumes'] == 109
    assert summary['count_model'] == 'ge_source_diffusion_declared_output'


@pytest.mark.parametrize('missing', [1, 4, 109])
def test_whole_missing_source_volumes_are_not_hidden(missing):
    records = [r for r in source() if (r['InstanceNumber'] - 1) // 2 + 1 != missing]
    findings, summary = check_completeness(records, '/source')
    assert findings and summary['status'] != 'passed'
    assert summary['expected_count'] == 218


def test_internal_source_image_gap_remains_a_finding():
    records = [r for r in source() if r['InstanceNumber'] != 4]
    findings, summary = check_completeness(records, '/source')
    assert 'image_number_gaps' in {f.code for f in findings}
    assert summary['expected_count'] == 218


@pytest.mark.parametrize('field,value', [
    ('ImagesInAcquisition', None), ('ImagesInAcquisition', 216),
    ('GE_diffusion_directions', 107), ('GE_bvalue', 1000),
    ('SeriesDescription', 'Unverified DTI'),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'DIFFUSION']),
    ('ImageType', ['ORIGINAL', 'DERIVED', 'PRIMARY', 'DIFFUSION', 'PROJECTION IMAGE']),
    ('ImageType', ['DERIVED', 'PROJECTION IMAGE']),
    ('Manufacturer', 'OTHER VENDOR'),
    ('GE_locations_in_acquisition', None),
    ('NumberOfTemporalPositions', 20),
])
def test_zero_b0_header_is_not_a_general_one_b0_exception(field, value):
    records = source()
    for record in records:
        record[field] = value
    findings, summary = check_completeness(records, '/source')
    assert findings and summary['status'] != 'passed'
