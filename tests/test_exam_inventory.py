"""Total exam counts are a manual-review rule independent of manual PET outputs."""
import json

import pytest

from lucid import cli
from lucid.exam_inventory import assess_exam_count, check_exam_count
from lucid.inputs import Unit, discover_units
from lucid.models import finding
from lucid.validator import _status


def exams(root, count):
    return [str(root / f'{8001 + index}_01012026') for index in range(count)]


@pytest.mark.parametrize('tracer,count', [('fbb', 2), ('pi2620', 1)])
def test_expected_exam_counts_pass(tmp_path, tracer, count):
    root = tmp_path / '26-01-01.1_3T1'
    issues, assessment = check_exam_count(root, exams(root, count), tracer)
    assert issues == []
    assert assessment['status'] == 'passed'
    assert assessment['observed_exam_count'] == assessment['expected_exam_count'] == count
    assert assessment['manual_review_required'] is False


@pytest.mark.parametrize('tracer,count,expected', [
    ('fbb', 0, 2), ('fbb', 1, 2), ('fbb', 3, 2), ('pi2620', 0, 1), ('pi2620', 2, 1),
])
def test_count_deviations_require_manual_review_without_exemptions(tmp_path, tracer, count, expected):
    root = tmp_path / '26-01-01.1_3T1'
    issues, assessment = check_exam_count(root, exams(root, count), tracer)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.code == 'dated_subject_exam_count' and issue.severity == 'exam'
    assert issue.path == str(root)
    assert issue.details['exams'] == exams(root, count)
    assert issue.details['expected_exam_count'] == expected
    assert issue.details['observed_exam_count'] == count
    assert issue.details['manual_review_required'] is True
    assert assessment['status'] == _status(issues) == 'needs_review'


def test_empty_discovered_exam_leaves_pet_exam_count_unassessed(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    early, late = [root / name for name in ('8001_01012026', '8002_01012026')]
    early.mkdir(parents=True)
    (late / '401').mkdir(parents=True)
    (late / '402').mkdir()
    _, units, _ = discover_units(root, layout='server')
    records = [{'Modality': 'PT', 'is_image': True,
                'RadiopharmaceuticalInformationSequence': [{'Radiopharmaceutical': 'Florbetaben'}]}]
    issues, assessment = assess_exam_count(root, units, [(units[-1], records, None)])
    assert [(issue.code, issue.path) for issue in issues] == [('pet_exam_type_unavailable', str(early))]
    assert assessment['status'] == 'not_assessed'
    assert assessment['exams'] == [str(early), str(late)]
    assert assessment['observed_exam_count'] == 2


def test_only_recognized_direct_exam_paths_are_counted(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    paths = [*exams(root, 2), exams(root, 2)[0], str(root / 'notes'),
             str(root / 'backup' / '8003_01012026')]
    issues, assessment = check_exam_count(root, paths, 'fbb')
    assert issues == []
    assert assessment['exams'] == exams(root, 2)


@pytest.mark.parametrize('name', ['8001_01012026', '401'])
def test_single_exam_or_isolated_acquisition_does_not_assert_subject_count(tmp_path, name):
    root = tmp_path / name
    issues, assessment = check_exam_count(root, [], 'fbb')
    assert issues == []
    assert assessment['status'] == 'not_applicable'


@pytest.mark.parametrize('names,tracer', [([], 'unknown'), (['Florbetaben', 'PI2620'], 'conflicting')])
def test_unknown_or_conflicting_metadata_never_guesses_from_count_or_patient_name(tmp_path, names, tracer):
    root = tmp_path / '26-01-01.1_3T1'
    unit = Unit(root / '8001_01012026' / '001', exams(root, 1)[0], '001')
    records = [{'PatientName': 'FBB^1234', 'Modality': 'PT', 'is_image': True,
                'RadiopharmaceuticalInformationSequence': [{'Radiopharmaceutical': name} for name in names]}]
    if tracer == 'conflicting':
        records[0]['SeriesDescription'] = 'STATIC 90-110 MIN'
    issues, assessment = assess_exam_count(root, [unit], [(unit, records, None)])
    assert [item.code for item in issues] == ['exam_count_tracer_unavailable']
    assert issues[0].severity == 'not_assessed'
    assert assessment['tracer'] == tracer
    assert assessment['expected_exam_count'] is None
    assert assessment['status'] == 'not_assessed'


def test_isolated_acquisition_cannot_assert_exam_count_even_with_dated_label(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    unit = Unit(root, str(root.parent / '8001_01012026'), root.name, standalone=True)
    record = {'RadiopharmaceuticalInformationSequence': [{'Radiopharmaceutical': 'Florbetaben'}]}
    issues, assessment = assess_exam_count(root, [unit], [(unit, [record], None)])
    assert issues == []
    assert assessment['scope'] == 'acquisition' and assessment['status'] == 'not_applicable'


@pytest.mark.parametrize('description', ['STATIC 70-110 MIN', 'ZTE MRAC 90-110_MIN'])
def test_late_window_fallback_identifies_fbb_without_using_exam_count(tmp_path, description):
    root = tmp_path / '26-01-01.1_3T1'
    unit = Unit(root / '8001_01012026' / '001', exams(root, 1)[0], '001')
    records = [{'Modality': 'PT', 'is_image': True}, {'Modality': 'MR', 'is_image': True,
                                                    'SeriesDescription': description}]
    issues, assessment = assess_exam_count(root, [unit], [(unit, records, None)])
    assert issues[0].severity == 'exam'
    assert assessment['tracer'] == 'fbb'
    assert assessment['tracer_basis'] == 'late_interval_description'
    assert assessment['expected_exam_count'] == 2


def test_explicit_pi_tracer_overrides_a_copied_late_fbb_description(tmp_path):
    root = tmp_path / '26-01-01.1_3T1'
    unit = Unit(root / '8001_01012026' / '001', exams(root, 1)[0], '001')
    record = {'SeriesDescription': 'STATIC 90-110 MIN', 'Modality': 'PT', 'is_image': True,
              'RadiopharmaceuticalInformationSequence': [{'RadiopharmaceuticalCodeSequence': [
                  {'CodeMeaning': 'PI2620'}]}]}
    issues, assessment = assess_exam_count(root, [unit], [(unit, [record], None)])
    assert issues == []
    assert assessment['tracer'] == 'pi2620'
    assert assessment['tracer_basis'] == 'radiopharmaceutical_metadata'


def test_error_still_takes_precedence_over_exam_review():
    assert _status([finding('count', 'exam', '/subject', 'Review'),
                    finding('corrupt', 'error', '/subject/001', 'Corrupt')]) == 'failed'


def test_cli_exam_review_has_nonzero_exit_and_preserves_severity(tmp_path, monkeypatch, capsys):
    report = {'status': 'needs_review', 'input': str(tmp_path), 'layout': 'server',
              'elapsed_seconds': 0, 'counts': {}, 'series': [],
              'findings': [finding('dated_subject_exam_count', 'exam', tmp_path, 'Review').to_dict()],
              'scope': {'limitation': 'Local validation.'}}
    monkeypatch.setattr(cli, 'validate_exam', lambda *args, **kwargs: report)
    assert cli.main(['validate', str(tmp_path)]) == 1
    rendered = json.loads(capsys.readouterr().out)
    assert rendered['findings'][0]['severity'] == 'exam'
