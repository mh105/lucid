"""Protocol metadata grouping preserves every distinct input and evidence count."""
from collections import Counter
import json

from lucid.pet_protocol import _evidence, _safe, _timestamp, check_pet_protocol
from test_pet_protocol import protocol_records


def test_grouped_evidence_preserves_serialization_counts_and_tie_order():
    values = [None, 0, False, 0.0, -0.0, '0', float('nan'), float('inf'),
              [], (), [1], (1,), {'a': 1, 'b': 2}, {'b': 2, 'a': 1},
              {1: 'first', '1': 'last'}, {'1': 'last', 1: 'first'}]
    records = [{'value': value} for value in values * 2] + [{}]
    counts = Counter(json.dumps(_safe(record.get('value')), sort_keys=True, default=str)
                     for record in records)
    expected = {'values': [{'value': json.loads(value), 'images': count}
                           for value, count in counts.most_common(12)],
                'distinct_values': len(counts), 'missing_images': 3}
    assert _evidence(records, ('value',))['value'] == expected


def test_grouping_preserves_missing_values_and_container_types():
    records = protocol_records(frames=1)
    for record in records:
        record.pop('ReconstructionDiameter')
        record.pop('GE_pet_reconstruction_fov_cm')
    records[0]['ReconstructionDiameter'] = None
    records[1]['RadiopharmaceuticalInformationSequence'] = tuple(
        records[1]['RadiopharmaceuticalInformationSequence'])
    _, assessment = check_pet_protocol(records, '/exam/402')
    checks = {item['id']: item for item in assessment['checks']}
    assert checks['reconstruction_fov_mm']['matching_images'] == 88
    assert checks['reconstruction_fov_mm']['unassessed_images'] == 1
    for key in ('injection_start_time_present', 'injection_start_datetime_present'):
        assert checks[key]['matching_images'] == 88
        assert checks[key]['mismatching_images'] == 1


def test_protocol_caches_do_not_reuse_changed_record_evidence():
    records = protocol_records(frames=1)
    assert check_pet_protocol(records, '/exam/402')[1]['status'] == 'passed'
    records[-1]['GE_pet_subsets'] = 28
    _, assessment = check_pet_protocol(records, '/exam/402')
    check = next(item for item in assessment['checks'] if item['id'] == 'subsets')
    assert check['mismatching_images'] == 1
    assert check['matching_images'] == 88


def test_timestamp_cache_keeps_datetime_and_separate_fields_parsing_distinct():
    value = '20260415123200-0700'
    assert _timestamp({'AcquisitionDateTime': value}).utcoffset().total_seconds() == -25200
    assert _timestamp({'AcquisitionDate': value[:8], 'AcquisitionTime': value[8:]}) is None
