from lucid.completeness import check_completeness
from test_completeness import mr


def test_zte_label_and_counts_alone_do_not_establish_supported_output_model():
    records = mr(slices=116)
    for record in records:
        record.update(SeriesDescription='ZTE-MRAC HEAD 48CH 1 - Static Emission',
                      GE_locations_in_acquisition=120, GE_images_in_series=116,
                      ImagesInAcquisition=116)
    findings, summary = check_completeness(records, '/ZTE')
    assert {f.code for f in findings} == {'spatial_count_model_unavailable'}
    assert summary['status'] == 'not_assessed'
    assert summary['expected_count'] is None
    assert summary['declared_spatial_locations'] == 120
    assert summary['observed_spatial_locations'] == 116
    assert summary['count_model'] == 'ge_zte_declared_acquisition_output'


def test_zte_missing_internal_number_is_an_error():
    records = mr(slices=3)
    for record in records:
        record.update(SeriesDescription='ZTE-MRAC HEAD 48CH 1', GE_locations_in_acquisition=4)
    findings, summary = check_completeness([records[0], records[2]], '/ZTE')
    assert {f.code for f in findings} == {'spatial_count_model_unavailable', 'image_number_gaps'}
    assert summary['status'] == 'failed'
    assert summary['missing_intervals'] == [[2, 2]]
