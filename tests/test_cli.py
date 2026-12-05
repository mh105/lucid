import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

import pytest

from lucid.cli import main, render_text


def test_text_report_accepts_automatic_pet_exclusion_without_allowlist_match():
    report = {'status': 'passed', 'input': '/exam', 'layout': 'server', 'elapsed_seconds': 0,
              'counts': {}, 'findings': [], 'scope': {'limitation': 'Local validation.'},
              'series': [{'path': '/exam/005', 'numbering': {
                  'status': 'excluded', 'exclusion_scope': 'completeness_only',
                  'completeness_exclusion': {'reason': 'automatic_pet_reconstruction'}}}]}
    text = render_text(report)
    assert 'Completeness excluded: /exam/005' in text
    assert 'automatic pet reconstruction' in text


def source_hashes(folder):
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in folder.rglob('*') if path.is_file()}


def test_cli_reports_are_separate_and_sources_remain_unchanged(tmp_path, capsys):
    source = tmp_path / 'subject'
    series = source / '7021_03072025' / '001'
    series.mkdir(parents=True)
    (series / 'I0001.dcm').write_bytes(b'unreadable DICOM')
    before = source_hashes(source)
    report = tmp_path / 'report.json'
    text = tmp_path / 'report.txt'
    exit_code = main(['validate', str(source), '--output', str(report), '--text', str(text)])
    parsed = json.loads(report.read_text())
    assert exit_code == 1
    assert parsed['status'] == 'failed'
    assert parsed['run_status'] == 'completed'
    assert 'failed' in text.read_text()
    assert source_hashes(source) == before
    assert list(source.rglob('*')) == [source / '7021_03072025', series, series / 'I0001.dcm']
    assert 'LUCID' in capsys.readouterr().out


@pytest.mark.parametrize('option', ['--output', '--text', '--temp-dir'])
def test_cli_rejects_report_or_scratch_under_inputs(tmp_path, option):
    source = tmp_path / 'subject'
    source.mkdir()
    target = source / 'new-output'
    if option == '--temp-dir':
        target.mkdir()
    before = set(source.rglob('*'))
    with pytest.raises(SystemExit) as error:
        main(['validate', str(source), option, str(target)])
    assert error.value.code == 2
    assert set(source.rglob('*')) == before


def test_cli_does_not_overwrite_existing_reports(tmp_path):
    source = tmp_path / 'subject'
    source.mkdir()
    report = tmp_path / 'report.json'
    report.write_text('preserve existing evidence')
    with pytest.raises(SystemExit) as error:
        main(['validate', str(source), '--output', str(report)])
    assert error.value.code == 2
    assert report.read_text() == 'preserve existing evidence'


def test_cli_batch_keeps_each_input_status(tmp_path, capsys):
    valid = tmp_path / 'raw-only'
    valid.mkdir()
    with zipfile.ZipFile(valid / 'petLists.zip', 'w') as output:
        output.writestr('events.bin', b'events')
    empty = tmp_path / 'empty'
    empty.mkdir()
    assert main(['validate', str(valid), str(empty), '--layout', 'server']) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'failed'
    assert [item['status'] for item in report['reports']] == ['passed', 'failed']
    assert [item['input'] for item in report['reports']] == [str(valid), str(empty)]


def test_cli_unknown_input_file_cannot_pass(tmp_path, capsys):
    (tmp_path / 'unknown.blob').write_bytes(b'unknown data')
    assert main(['validate', str(tmp_path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert {'unsupported_file', 'no_dicom_or_pet_payload'} <= {item['code'] for item in report['findings']}


def test_cli_unreadable_directory_cannot_pass(tmp_path, monkeypatch, capsys):
    original = os.scandir

    def unreadable(path):
        if not isinstance(path, int) and Path(path) == tmp_path:
            raise PermissionError('simulated unreadable exam')
        return original(path)

    monkeypatch.setattr(os, 'scandir', unreadable)
    assert main(['validate', str(tmp_path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['counts']['units'] == 0
    assert report['findings'][0]['code'] == 'directory_read_error'


def test_cli_symlink_input_with_no_units_is_unassessed(tmp_path, capsys):
    actual = tmp_path / 'actual'
    actual.mkdir()
    link = tmp_path / 'linked'
    link.symlink_to(actual, target_is_directory=True)
    assert main(['validate', str(link)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'not_assessed'
    assert report['counts']['units'] == 0


def test_python_module_entry_point_is_available():
    completed = subprocess.run([sys.executable, '-m', 'lucid', '--version'],
                               capture_output=True, text=True, check=True)
    assert completed.stdout.startswith('LUCID ')


@pytest.mark.parametrize('conflicting', [False, True])
def test_cli_detects_repeated_sop_objects_across_exam_folders(tmp_path, capsys, conflicting):
    import pydicom
    from test_validator import series

    original_exam = tmp_path / '7021_03072025'
    copied_exam = tmp_path / '7022_03072025'
    originals = series(original_exam / '007')
    shutil.copytree(original_exam, copied_exam)
    copied_image = copied_exam / '007' / originals[0].name
    if conflicting:
        dataset = pydicom.dcmread(copied_image)
        dataset.PixelData = b'\x07\0' * (len(dataset.PixelData) // 2)
        dataset.save_as(copied_image, enforce_file_format=True)
    assert main(['validate', str(tmp_path), '--layout', 'server']) == 1
    report = json.loads(capsys.readouterr().out)
    expected_code = 'conflicting_sop_pixels' if conflicting else 'duplicate_sop_instance'
    matching = [item for item in report['findings'] if item['code'] == expected_code
                and str(originals[0]) in item['details']['files']]
    assert len(matching) == 1
    assert set(matching[0]['details']['files']) == {str(originals[0]), str(copied_image)}
    assert report['counts']['dicom_files_checked'] == 4


def test_cli_missing_modality_cannot_silently_skip_pet_and_mixing_checks(tmp_path, capsys):
    import pydicom
    from test_validator import series

    for path in series(tmp_path / '007'):
        dataset = pydicom.dcmread(path)
        del dataset.Modality
        dataset.save_as(path, enforce_file_format=True)
    assert main(['validate', str(tmp_path), '--layout', 'server']) in {1, 2}
    report = json.loads(capsys.readouterr().out)
    assert report['status'] != 'passed'
    assert any('modality' in json.dumps(item).lower() for item in report['findings'])


@pytest.mark.parametrize('isolated', [False, True])
def test_cli_rdfs_archive_alone_establishes_pet_but_not_list_retention(tmp_path, capsys, isolated):
    session = tmp_path / 'session'
    acquisition = session / 'acquisitions' / '30001_REPLAY'
    acquisition.mkdir(parents=True)
    with zipfile.ZipFile(acquisition / 'petRDFS.zip', 'w') as archive:
        archive.writestr('events.bin', b'raw-events')
    assert main(['validate', str(acquisition if isolated else session)]) == (2 if isolated else 1)
    report = json.loads(capsys.readouterr().out)
    code = 'pet_list_session_unavailable' if isolated else 'missing_pet_lists'
    assert code in {item['code'] for item in report['findings']}


def test_cli_rejects_implicit_system_scratch_inside_input(tmp_path, monkeypatch):
    from test_validator import series

    source = tmp_path / 'subject'
    series(source / '007')
    before = source_hashes(source)
    paths_before = set(source.rglob('*'))
    modified_before = source.stat().st_mtime_ns
    monkeypatch.setattr(tempfile, 'tempdir', str(source))
    assert main(['validate', str(source)]) in {2, 3}
    assert source_hashes(source) == before
    assert set(source.rglob('*')) == paths_before
    assert source.stat().st_mtime_ns == modified_before
