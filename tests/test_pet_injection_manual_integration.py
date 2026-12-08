from pathlib import Path

import pytest

from lucid.inputs import Unit
from lucid.policy import completeness_allowlist
from lucid.validator import _exam_checks
from test_manual_pet import assess, codes, session
from test_pet_protocol import protocol_records


def paired_outputs(tmp_path, field, *, blank=False, wrong_setting=False, missing_image=False):
    state = session(tmp_path)
    exam = str(state.root / '8207_10292026')
    for number, family in ((401, 'i3_dynamic'), (402, 'scan_dynamic')):
        path = Path(exam) / str(number)
        records = protocol_records(family, frames=1)
        for index, record in enumerate(records, 1):
            record['RadiopharmaceuticalInformationSequence'][0]['Radiopharmaceutical'] = 'PI2620'
            record.update(path=str(path / f'I{index:04}.dcm'), unit_path=str(path),
                          StudyInstanceUID='1.2.3', SeriesInstanceUID=f'1.2.3.{number}',
                          SOPInstanceUID=f'1.2.3.{number}.{index}', SeriesNumber=number)
        if family == 'i3_dynamic':
            item = records[-1]['RadiopharmaceuticalInformationSequence'][0]
            if blank:
                item[field] = ''
            else:
                del item[field]
            if wrong_setting:
                records[-1]['GE_pet_z_filter'] = 0
            if missing_image:
                records.pop(10)
        state.units.append((Unit(path, exam, path.name), records, None))
    state.findings, state.series = _exam_checks(state.units, 'server', completeness_allowlist())
    return assess(state)


@pytest.mark.parametrize('field', ['RadiopharmaceuticalStartTime', 'RadiopharmaceuticalStartDateTime'])
@pytest.mark.parametrize('blank', [False, True])
def test_missing_injection_metadata_preserves_image_completeness(tmp_path, field, blank):
    findings, assessment = paired_outputs(tmp_path, field, blank=blank)
    assert codes(findings) == {'pet_injection_metadata_missing'}
    assert [candidate['complete'] for candidate in assessment['candidates']] == [True, True]
    assert [candidate['protocol_status'] for candidate in assessment['candidates']] == ['failed', 'passed']
    assert [candidate['valid'] for candidate in assessment['candidates']] == [False, True]
    assert assessment['status'] == 'failed' and not assessment['valid_manual_exams']
    assert findings[0].details['manual_pet_requirement']['unmet_families'] == ['i3_dynamic']


def test_metadata_and_setting_failures_both_reach_manual_pet_assessment(tmp_path):
    findings, assessment = paired_outputs(tmp_path, 'RadiopharmaceuticalStartTime', wrong_setting=True)
    assert codes(findings) == {'pet_injection_metadata_missing', 'pet_reconstruction_protocol_mismatch'}
    assert [candidate['complete'] for candidate in assessment['candidates']] == [True, True]
    assert assessment['status'] == 'failed' and not assessment['valid_manual_exams']
    assert all(f.details['manual_pet_requirement']['unmet_families'] == ['i3_dynamic'] for f in findings)


def test_metadata_category_keeps_real_missing_image_findings(tmp_path):
    findings, assessment = paired_outputs(tmp_path, 'RadiopharmaceuticalStartTime', missing_image=True)
    assert 'pet_injection_metadata_missing' in codes(findings)
    assert codes(findings) - {'pet_injection_metadata_missing', 'pet_reconstruction_protocol_mismatch'}
    assert assessment['candidates'][0]['complete'] is False
    assert assessment['status'] == 'failed'
