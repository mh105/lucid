from copy import deepcopy

import pytest

from lucid.completeness import check_completeness
from test_completeness import mr


def ge_product_asl(slices=36, nex=3):
    records = mr(slices=slices, volumes=2)
    for index, record in enumerate(records):
        perfusion = index < slices
        record.update(
            Manufacturer='GE MEDICAL SYSTEMS', MRAcquisitionType='3D',
            ImageType=['DERIVED', 'PRIMARY', 'ASL', 'PERFUSION_ASL'] if perfusion
            else ['ORIGINAL', 'PRIMARY', 'ASL'],
            GE_asl_technique='PSEUDOCONTINUOUS' if perfusion else 'CONTINUOUS',
            GE_asl_technique_description='3D pulsed continuous ASL technique' if perfusion
            else '3D continuous ASL technique',
            GE_number_of_acquisitions=2, ImagesInAcquisition=slices * 2,
            NumberOfAverages=nex if perfusion else 1,
        )
    return records


def inspect(records):
    return check_completeness(records, '/series')


@pytest.mark.parametrize('nex', [3, 4])
def test_ge_product_asl_expected_total_uses_two_output_passes_not_nex(nex):
    findings, summary = inspect(ge_product_asl(nex=nex))
    assert findings == []
    assert summary['status'] == 'passed'
    assert summary['expected_count'] == 72
    assert summary['expected_count_source']


@pytest.mark.parametrize('remaining', ['perfusion', 'proton_density'])
def test_ge_product_asl_whole_missing_first_or_last_pass_is_detected(remaining):
    records = ge_product_asl()
    records = records[:36] if remaining == 'perfusion' else records[36:]
    findings, summary = inspect(records)
    assert summary['expected_count'] == 72
    assert summary['status'] == 'needs_review'
    assert any(item.severity == 'review' for item in findings)
    assert summary['missing_number_count'] == 0


def test_two_perfusion_copies_cannot_replace_missing_proton_density_pass():
    records = ge_product_asl()[:36]
    duplicates = deepcopy(records)
    for index, record in enumerate(duplicates, start=37):
        record.update(InstanceNumber=index, SOPInstanceUID=f'1.2.9.{index}',
                      path=f'duplicate{index}.dcm')
    findings, summary = inspect(records + duplicates)
    assert summary['unique_dicom_objects'] == 72
    assert summary['expected_count'] == 72
    assert summary['status'] == 'needs_review'
    assert any(item.severity == 'review' for item in findings)


def test_ge_product_asl_missing_slice_has_one_finding_with_spatial_evidence():
    records = [record for record in ge_product_asl() if record['InstanceNumber'] != 17]
    findings, summary = inspect(records)
    assert summary['expected_count'] == 72
    assert summary['missing_intervals'] == [[17, 17]]
    assert 'image_number_gaps' in {item.code for item in findings}
    assert {item.code for item in findings} == {'image_number_gaps'}
    assert findings[0].details['spatial_coverage']


def test_ge_product_asl_inconsistent_number_of_acquisitions_requires_review():
    records = ge_product_asl()
    records[-1]['GE_number_of_acquisitions'] = 3
    findings, summary = inspect(records)
    assert 'expected_counts_inconsistent' in {item.code for item in findings}
    assert summary['status'] == 'needs_review'


@pytest.mark.parametrize('count', [None, 0, 'invalid', 2.5])
def test_perfusion_only_missing_or_invalid_pass_count_does_not_silently_pass(count):
    records = ge_product_asl()[:36]
    for record in records:
        if count is None:
            del record['GE_number_of_acquisitions']
        else:
            record['GE_number_of_acquisitions'] = count
    findings, summary = inspect(records)
    assert summary['status'] != 'passed'
    assert 'asl_output_model_unavailable' in {item.code for item in findings}


def test_ge_product_asl_inconsistent_spatial_counts_require_review():
    records = ge_product_asl()
    records[-1]['GE_locations_in_acquisition'] = 37
    findings, summary = inspect(records)
    assert 'expected_counts_inconsistent' in {item.code for item in findings}
    assert summary['status'] == 'needs_review'


def test_research_asl_does_not_infer_two_pass_contract_from_observed_volumes():
    records = ge_product_asl()
    for record in records:
        record.update(ImageType=['ORIGINAL', 'PRIMARY', 'ASL'],
                      GE_asl_technique='PULSED',
                      GE_asl_technique_description='Research time-resolved ASL')
    findings, summary = inspect(records)
    assert summary['expected_count'] is None
    assert summary['status'] == 'not_assessed'
    assert any(item.severity == 'not_assessed' for item in findings)


def test_derived_cbf_map_is_not_forced_to_contain_both_source_asl_passes():
    records = ge_product_asl()[:36]
    for record in records:
        record['ImageType'] = ['DERIVED', 'PRIMARY', 'ASL', 'CBF']
    findings, summary = inspect(records)
    assert summary['expected_count'] != 72
    assert findings == []


def test_non_ge_images_do_not_use_ge_product_asl_count_model():
    records = ge_product_asl()
    for record in records:
        record['Manufacturer'] = 'SIEMENS'
    findings, summary = inspect(records)
    assert summary['expected_count'] is None
    assert any(item.severity == 'not_assessed' for item in findings)


def test_missing_asl_semantics_on_one_image_does_not_silently_pass():
    records = ge_product_asl()
    del records[-1]['GE_asl_technique_description']
    findings, summary = inspect(records)
    assert summary['status'] != 'passed'
    assert findings
