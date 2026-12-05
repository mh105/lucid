"""Filesystem scan optimizations retain traversal and exclusion behavior."""
import os
from pathlib import Path

import pytest

from lucid import inputs
from test_inputs import put


def unit(folder, recursive=True):
    return inputs.Unit(folder, str(folder.parent), folder.name, recursive=recursive)


def test_materialization_keeps_directory_symlink_findings_and_file_order(tmp_path):
    source = tmp_path / 'source'
    put(source / 'z.dcm')
    put(source / 'b_child' / '2.dcm')
    put(source / 'a_child' / '1.dcm')
    (source / 'z_linked_directory').symlink_to(source / 'a_child', target_is_directory=True)
    (source / 'a_broken_link').symlink_to(source / 'absent')
    os.mkfifo(source / 'fifo')
    with inputs.materialize_unit(unit(source)) as result:
        assert [Path(display).relative_to(source).as_posix() for _, display in result.dicom_paths] == [
            'z.dcm', 'a_child/1.dcm', 'b_child/2.dcm']
        assert [(item.code, Path(item.path).name) for item in result.findings] == [
            ('symlink_not_followed', 'z_linked_directory'),
            ('symlink_not_followed', 'a_broken_link'),
            ('special_file_not_read', 'fifo')]
        assert result.file_count == 3


def test_nonrecursive_materialization_does_not_revisit_container_children(tmp_path):
    source = tmp_path / 'source'
    put(source / 'root.dcm')
    put(source / 'child' / 'nested.dcm')
    (source / 'directory_link').symlink_to(source / 'child', target_is_directory=True)
    with inputs.materialize_unit(unit(source, recursive=False)) as result:
        assert [Path(display).name for _, display in result.dicom_paths] == ['root.dcm']
        assert not result.findings
        assert result.file_count == 1


@pytest.mark.parametrize('stage', ['discovery', 'materialization'])
def test_unreadable_scan_keeps_explicit_traversal_error(tmp_path, monkeypatch, stage):
    source = tmp_path / 'source'
    source.mkdir()
    original = os.scandir

    def unreadable(path):
        if not isinstance(path, int) and Path(path) == source:
            raise PermissionError(13, 'simulated unreadable directory', str(source))
        return original(path)

    monkeypatch.setattr(os, 'scandir', unreadable)
    if stage == 'discovery':
        _, units, findings = inputs.discover_units(source)
        assert not units
    else:
        with inputs.materialize_unit(unit(source)) as result:
            findings = result.findings
            assert result.file_count == 0
    assert len(findings) == 1
    assert findings[0].code == 'directory_read_error'
    assert findings[0].path == str(source)
    assert findings[0].severity == 'error'


def test_child_replaced_with_symlink_after_scan_is_not_followed(tmp_path, monkeypatch):
    source, outside = tmp_path / 'source', tmp_path / 'outside'
    put(source / 'root.dcm')
    put(outside / 'excluded.dcm')
    child = source / 'child'
    child.mkdir()
    original = inputs._looks_dicom

    def replace_child(path):
        child.rmdir()
        child.symlink_to(outside, target_is_directory=True)
        return original(path)

    monkeypatch.setattr(inputs, '_looks_dicom', replace_child)
    with inputs.materialize_unit(unit(source)) as result:
        assert [display for _, display in result.dicom_paths] == [str(source / 'root.dcm')]
        assert not result.findings


@pytest.mark.parametrize('replacement,code', [
    ('symlink', 'symlink_not_followed'),
    ('fifo', 'special_file_not_read'),
    ('directory', 'special_file_not_read'),
])
def test_file_replaced_after_scan_is_rechecked_before_consuming(tmp_path, monkeypatch, replacement, code):
    source, outside = tmp_path / 'source', tmp_path / 'outside.dcm'
    first = put(source / 'a.dcm')
    changed = put(source / 'b.dcm')
    put(outside)
    original = inputs._looks_dicom

    def replace_next(path):
        assert path == first  # The replaced path must never reach consumption.
        changed.unlink()
        if replacement == 'symlink':
            changed.symlink_to(outside)
        elif replacement == 'fifo':
            os.mkfifo(changed)
        else:
            changed.mkdir()
        return original(path)

    monkeypatch.setattr(inputs, '_looks_dicom', replace_next)
    with inputs.materialize_unit(unit(source)) as result:
        assert [display for _, display in result.dicom_paths] == [str(first)]
        assert [(item.code, item.path) for item in result.findings] == [(code, str(changed))]
        assert result.file_count == 1


@pytest.mark.parametrize('when', ['after_scan', 'before_descent'])
def test_discovery_rechecks_directory_replaced_with_symlink(tmp_path, monkeypatch, when):
    source, outside = tmp_path / 'source', tmp_path / 'outside'
    first, changed = source / 'a', source / 'b'
    first.mkdir(parents=True)
    changed.mkdir()
    put(outside / '001' / 'excluded.dcm')
    original = inputs._sorted_entries

    def replace_directory(path):
        entries = original(path)
        if path == (source if when == 'after_scan' else first):
            changed.rmdir()
            changed.symlink_to(outside, target_is_directory=True)
        return entries

    monkeypatch.setattr(inputs, '_sorted_entries', replace_directory)
    _, units, findings = inputs.discover_units(source)
    assert [(item.code, item.path) for item in findings] == [('symlink_not_followed', str(changed))]
    assert not any(Path(item.path).is_relative_to(changed) for item in units)


@pytest.mark.skipif(os.geteuid() == 0, reason='Permission revocation requires an unprivileged process.')
def test_discovery_reports_parent_permission_revoked_before_child_descent(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    first, inaccessible = source / 'a', source / 'b'
    first.mkdir(parents=True)
    inaccessible.mkdir()
    original_mode = source.stat().st_mode
    original = inputs._sorted_entries

    def revoke_permissions(path):
        entries = original(path)
        if path == first:
            source.chmod(0)
        return entries

    monkeypatch.setattr(inputs, '_sorted_entries', revoke_permissions)
    try:
        _, _, findings = inputs.discover_units(source)
        assert [(item.code, item.path, item.severity) for item in findings] == [
            ('directory_read_error', str(inaccessible), 'error')]
    finally:
        source.chmod(original_mode)
