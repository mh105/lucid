"""MR-only folders skip PET requirements only when their inventory is known."""
from pathlib import Path

import pytest
import pydicom

from lucid.exam_inventory import assess_exam_count
from lucid.inputs import Materialized, Unit
from lucid.manual_pet import assess_manual_pet
from lucid.models import finding
from lucid.validator import validate_exam
from test_manual_pet import add_series, assess, pair, session
from test_validator import series


def codes(report):
    return {issue['code'] for issue in report['findings']}


def mr_unit(root, *, exam='8001_01012026', number='001', **record):
    path = root / exam / number
    unit = Unit(path, str(path.parent), number)
    return unit, [{'Modality': 'MR', 'is_image': True, **record}], None


def test_complete_mr_only_dated_subject_has_no_manual_pet_or_exam_count_requirement(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    series(root / '8001_01012026' / '007')
    report = validate_exam(root, layout='server')
    assert report['findings'] == [] and report['status'] == 'passed'
    for name in ('manual_pet_assessment', 'exam_count_assessment'):
        assert report[name]['status'] == 'not_applicable'
        assert report[name]['reason'] == 'mr_only'
        assert report[name]['pet_applicability'][0]['classification'] == 'mr_only'


def test_mr_only_keeps_its_independent_missing_image_error(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    series(root / '8001_01012026' / '007', instances=(1, 3), expected=3)
    report = validate_exam(root, layout='server')
    assert codes(report) == {'image_number_gaps'}
    assert report['status'] == 'failed'
    assert report['series'][0]['numbering']['missing_intervals'] == [[2, 2]]


@pytest.mark.parametrize('empty_exam', [False, True])
def test_empty_unknown_folder_error_carries_dependent_pet_applicability(tmp_path, empty_exam):
    root = tmp_path / '26-01-01.1_3T1'
    series(root / '8001_01012026' / '007')
    empty = root / ('8002_01012026' if empty_exam else '8001_01012026/008')
    empty.mkdir()
    report = validate_exam(root, layout='server')
    assert codes(report) == {'empty_acquisition'}
    assert report['manual_pet_assessment']['status'] == 'not_applicable'
    assert report['exam_count_assessment']['status'] == 'not_assessed'
    for name in ('manual_pet_assessment', 'exam_count_assessment'):
        note, = report[name]['informational_notes']
        assert note['code'] == 'pet_applicability_covered_by_empty_acquisition'
        assert note['details']['classification'] == 'not_assessed'
        assert note['details']['covered_by_empty_acquisition'] == [str(empty)]


def test_wholly_empty_exam_keeps_only_its_empty_folder_error(tmp_path):
    exam = tmp_path / '8001_01012026'
    (exam / '007').mkdir(parents=True)
    report = validate_exam(exam, layout='server')
    assert codes(report) == {'empty_acquisition'}
    assert report['manual_pet_assessment']['status'] == 'not_applicable'
    assert report['manual_pet_assessment']['reason'] == 'covered_by_empty_acquisition'


def test_existing_expected_empty_replay_convention_does_not_make_mr_inventory_unknown(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    series(root / '8001_01012026' / '007')
    (root / '8001_01012026' / '30001').mkdir()
    report = validate_exam(root, layout='server')
    assert report['findings'] == [] and report['status'] == 'passed'
    assert report['counts']['expected_empty_replay_folders'] == 1
    assert report['manual_pet_assessment']['reason'] == 'mr_only'


def test_an_unread_file_prevents_classifying_the_exam_as_mr_only(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    path = root / '8001_01012026' / '007'
    series(path)
    (path / 'unread.data').write_bytes(b'not a DICOM')
    report = validate_exam(root, layout='server')
    assert {'unsupported_file', 'pet_exam_type_unavailable'} <= codes(report)
    assert 'manual_pet_reconstruction_missing' not in codes(report)


def test_failed_unit_missing_from_checked_results_is_still_accounted_for(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    checked = mr_unit(root)
    failed = Unit(root / '8001_01012026' / '002', checked[0].exam, '002')
    issues, manual = assess_manual_pet(root, [checked], [], [], inventory=[checked[0], failed])
    assert [issue.code for issue in issues] == ['pet_exam_type_unavailable']
    assert issues[0].details['uncertain_paths'] == [str(failed.path)]
    assert manual['status'] == 'not_assessed'


@pytest.mark.parametrize('kind', ['lists', 'rdfs', 'raw_dicom'])
def test_pet_raw_evidence_requires_manual_outputs_even_without_pt_images(tmp_path, kind):
    root = tmp_path / '26-01-01.1_3T1'
    checked = mr_unit(root)
    raw = Unit(root / '8001_01012026' / '002', checked[0].exam, '002')
    materialized = Materialized(file_count=1, has_pet_lists=kind == 'lists', has_pet_rdfs=kind == 'rdfs')
    records = [{'Modality': 'GEMS PET RAW', 'is_raw': True}] if kind == 'raw_dicom' else []
    units = [checked, (raw, records, materialized)]
    issues, manual = assess_manual_pet(root, units, [], [])
    assert [issue.code for issue in issues] == ['manual_pet_reconstruction_missing']
    assert manual['pet_applicability'][0]['classification'] == 'pet'
    assert manual['status'] == 'failed'


@pytest.mark.parametrize('modality,is_image', [('CT', True), ('', True), ('MR', False)])
def test_mr_only_requires_positive_mr_image_evidence(tmp_path, modality, is_image):
    root = tmp_path / '26-01-01.1_3T1'
    checked = mr_unit(root, Modality=modality, is_image=is_image)
    issues, manual = assess_manual_pet(root, [checked], [], [])
    assert [issue.code for issue in issues] == ['pet_exam_type_unavailable']
    assert manual['status'] == 'not_assessed'


def test_patient_name_and_mr_attenuation_description_do_not_make_an_mr_exam_pet(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    checked = mr_unit(root, PatientName='PI^240', SeriesDescription='ZTE MRAC 90-110_MIN')
    issues, manual = assess_manual_pet(root, [checked], [], [])
    count_issues, count = assess_exam_count(root, [checked[0]], [checked])
    assert issues == count_issues == []
    assert manual['reason'] == count['reason'] == 'mr_only'


def test_mr_only_sibling_does_not_count_as_an_extra_pet_exam(tmp_path):
    state = session(tmp_path)
    pair(state)
    state.units.append(mr_unit(state.root, exam='8208_10292026', SeriesDescription='ZTE MRAC 90-110_MIN'))
    issues, manual = assess(state)
    count_issues, count = assess_exam_count(state.root, [u for u, _, _ in state.units], state.units)
    assert issues == count_issues == []
    assert manual['status'] == count['status'] == 'passed'
    assert count['observed_exam_count'] == 1 and len(count['mr_only_exams']) == 1


def test_mr_only_sibling_cannot_supply_tracer_for_unknown_pet_exam(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    mr = mr_unit(root, SeriesDescription='ZTE MRAC 90-110_MIN')
    pt = mr_unit(root, exam='8002_01012026', Modality='PT')
    issues, count = assess_exam_count(root, [mr[0], pt[0]], [mr, pt])
    assert [issue.code for issue in issues] == ['exam_count_tracer_unavailable']
    assert count['tracer'] == 'unknown'


def test_known_pet_exam_keeps_requirements_when_another_unit_is_empty(tmp_path):
    state = session(tmp_path)
    add_series(state, 1, 'Static Brain 3D MAC', protocol_status='not_applicable')
    exam = state.units[0][0].exam
    state.units.append((Unit(Path(exam) / '002', exam, '002'), [], Materialized()))
    issues, manual = assess(state)
    assert {issue.code for issue in issues} == {'manual_pet_reconstruction_missing'}
    assert manual['pet_applicability'][0]['classification'] == 'pet'


def test_unknown_extra_exam_keeps_known_pet_requirements_and_makes_count_unassessed(tmp_path):
    state = session(tmp_path)
    add_series(state, 1, 'STATIC')
    empty = Unit(state.root / '8208_10292026', str(state.root / '8208_10292026'), '8208_10292026')
    state.units.append((empty, [], None))
    issues, manual = assess(state)
    assert {issue.code for issue in issues} == {'pet_exam_type_unavailable', 'manual_pet_reconstruction_missing'}
    count_issues, count = assess_exam_count(state.root, [u for u, _, _ in state.units], state.units,
                                          findings=issues)
    assert count_issues == [] and count['status'] == 'not_assessed'
    assert count['reason'] == 'pet_applicability_unavailable'


def test_multiple_uncertain_mr_exams_with_late_markers_do_not_claim_missing_pet(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    checked = [mr_unit(root, exam=exam, SeriesDescription='ZTE MRAC 90-110_MIN')
               for exam in ('8001_01012026', '8002_01012026')]
    checked.extend((Unit(Path(item[0].exam) / '002', item[0].exam, '002'), [], None)
                   for item in checked[:])
    issues, manual = assess_manual_pet(root, checked, [], [])
    assert len(issues) == 2 and {issue.code for issue in issues} == {'pet_exam_type_unavailable'}
    assert manual['status'] == 'not_assessed'


def test_partial_8156_shape_keeps_all_empty_errors_without_additional_pet_findings(tmp_path):
    root = tmp_path / '26-09-25.1_3T1'
    exam = root / '8156_09252026'
    for path in series(exam / '31006'):
        dataset = pydicom.dcmread(path)
        dataset.SeriesDescription = 'ACMap TC=OFF 90-110 min MoCo 1mm3 QC150'
        dataset.save_as(path, enforce_file_format=True)
    for number in ('001', '401', '402', '403'):
        (exam / number).mkdir()
    report = validate_exam(root, layout='server')
    assert len(report['findings']) == 4 and codes(report) == {'empty_acquisition'}
    assert len(report['series']) == 1
    assert report['series'][0]['path'] == str(exam / '31006')
    assert report['manual_pet_assessment']['reason'] == 'covered_by_empty_acquisition'


def test_known_manual_pet_outcomes_are_preserved_with_a_covered_empty_sibling(tmp_path):
    state = session(tmp_path)
    pair(state)
    empty = Unit(state.root / '8208_10292026', str(state.root / '8208_10292026'), '8208_10292026')
    state.units.append((empty, [], Materialized()))
    state.findings.append(finding('empty_acquisition', 'error', empty.path, 'Empty.'))
    issues, manual = assess(state)
    assert {issue.code for issue in issues} == {'empty_acquisition'}
    assert manual['status'] == 'passed' and len(manual['valid_manual_exams']) == 1
    assert all(exam['status'] == 'passed' for exam in manual['exams'])
    count_issues, count = assess_exam_count(state.root, [unit for unit, _, _ in state.units],
                                          state.units, findings=issues)
    assert count_issues == [] and count['status'] == 'not_assessed'
    assert count['reason'] == 'covered_by_empty_acquisition'


@pytest.mark.parametrize('tracer,expected', [('PI2620', 1), ('Florbetaben', 2)])
def test_a_definite_known_pet_exam_excess_is_not_hidden_by_empty_siblings(tmp_path, tracer, expected):
    root = tmp_path / '26-01-01.1_3T1'
    checked = [mr_unit(root, exam=f'{8001 + index}_01012026', Modality='PT',
                       RadiopharmaceuticalInformationSequence=[{'Radiopharmaceutical': tracer}])
               for index in range(expected + 1)]
    empty = Unit(root / '8010_01012026', str(root / '8010_01012026'), '8010_01012026')
    checked.append((empty, [], Materialized()))
    issues, count = assess_exam_count(root, [unit for unit, _, _ in checked], checked,
                                     findings=[finding('empty_acquisition', 'error', empty.path, 'Empty.')])
    assert [issue.code for issue in issues] == ['dated_subject_exam_count']
    assert issues[0].details['observed_exam_count'] == expected + 1
    assert str(empty.path) not in issues[0].details['exams']
    assert count['status'] == 'needs_review' and count['manual_review_required']


def test_unknown_tracer_in_known_pet_is_independent_of_an_empty_sibling(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    pet = mr_unit(root, Modality='PT')
    empty = Unit(root / '8002_01012026', str(root / '8002_01012026'), '8002_01012026')
    checked = [pet, (empty, [], Materialized())]
    issues, count = assess_exam_count(root, [unit for unit, _, _ in checked], checked,
                                     findings=[finding('empty_acquisition', 'error', empty.path, 'Empty.')])
    assert [issue.code for issue in issues] == ['exam_count_tracer_unavailable']
    assert count['tracer'] == 'unknown'


@pytest.mark.parametrize('problem', ['read_error', 'nonempty_unread_unit', 'empty_error_is_review',
                                    'unread_missing_from_results', 'CT', 'unknown_modality', 'nonimage'])
def test_unrelated_or_incomplete_empty_evidence_cannot_cover_other_uncertainty(tmp_path, problem):
    root = tmp_path / '26-01-01.1_3T1'
    checked = mr_unit(root)
    if problem in {'CT', 'unknown_modality', 'nonimage'}:
        checked[1][0].update(Modality='CT' if problem == 'CT' else '' if problem == 'unknown_modality' else 'MR',
                             is_image=problem != 'nonimage')
    empty = Unit(root / '8001_01012026' / '002', checked[0].exam, '002')
    materialized = Materialized(file_count=1 if problem == 'nonempty_unread_unit' else 0)
    inputs = [checked, (empty, [], materialized)]
    inventory = [unit for unit, _, _ in inputs]
    findings = [finding('empty_acquisition', 'review' if problem == 'empty_error_is_review' else 'error',
                        empty.path, 'Empty.')]
    if problem == 'read_error':
        findings.append(finding('dicom_read_error', 'error', empty.path, 'Independent read failure.'))
    elif problem == 'unread_missing_from_results':
        inputs = [checked]
    issues, manual = assess_manual_pet(root, inputs, [], findings, inventory=inventory)
    assert [issue.code for issue in issues] == ['pet_exam_type_unavailable']
    assert 'covered_by_empty_acquisition' not in manual['pet_applicability'][0]
