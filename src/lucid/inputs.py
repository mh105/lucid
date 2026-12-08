"""Discover local series and read archives into disposable scratch space."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
import gzip
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import warnings
import zipfile
import zlib

from .models import Finding, finding


DICOM_SUFFIXES = {'.dcm', '.ima', '.img', '.dicom'}
DERIVATIVE_SUFFIXES = {'.json', '.nii', '.bval', '.bvec'}
SIDECAR_SUFFIXES = {'.txt', '.csv', '.tsv', '.xml', '.log', '.pdf', '.png',
                    '.jpg', '.jpeg', '.html', '.md', '.yaml', '.yml'}
HOUSEKEEPING = {'.ds_store', 'thumbs.db', '.directory'}
EXAM_NAME = re.compile(r'^(?:\d+_\d{8}|Exam\d+)$', re.IGNORECASE)
SERIES_NAME = re.compile(r'^\d{1,5}$')
DATED_SUBJECT_NAME = re.compile(r'^\d{2}-\d{2}-\d{2}\.\d+_')
SERVER_IGNORED_EXAM_FOLDERS = {'mri', 'old'}
NESTED_ACQUISITION_NAME = re.compile(r'^\d{1,5}_.+$')


@dataclass
class Unit:
    path: Path
    exam: str
    label: str
    layout: str = 'server'
    standalone: bool = False
    recursive: bool = True


@dataclass
class Materialized:
    dicom_paths: list[tuple[Path, str]] = field(default_factory=list)
    derivative_paths: list[tuple[Path, str]] = field(default_factory=list)
    derivative_folder: Path | None = None
    findings: list[Finding] = field(default_factory=list)
    has_pet_lists: bool = False
    has_pet_rdfs: bool = False
    file_count: int = 0
    archive_count: int = 0


def _exam_for(path):
    for ancestor in (path, *path.parents):
        if EXAM_NAME.fullmatch(ancestor.name):
            return str(ancestor)
        if ancestor.name.lower() == 'acquisitions':
            return str(ancestor.parent)
    return str(path.parent)


def _derivative(path):
    name = path.name.lower()
    return path.suffix.lower() in DERIVATIVE_SUFFIXES or name.endswith('.nii.gz')


def _flywheel_file(path):
    name = path.name.lower()
    return name.endswith('.dicom.zip') or name in {'petlists.zip', 'petrdfs.zip'} or _derivative(path) and (name.endswith('.nii') or name.endswith('.nii.gz'))


def _sorted_entries(directory):
    with os.scandir(directory) as entries:
        return sorted(entries, key=lambda entry: entry.name)


def _source_mode(path):
    try:
        return path.lstat().st_mode
    except OSError:
        # Preserve Path's platform/version-specific handling of failed probes.
        return None


def _ignored_server_folder(path, layout):
    return (layout != 'flywheel' and path.name.lower() in SERVER_IGNORED_EXAM_FOLDERS
            and bool(DATED_SUBJECT_NAME.match(path.parent.name)))


def nested_series_finding(parent, nested_paths, exam):
    return finding('nested_series_folder', 'error', parent,
                   'A sequence/acquisition folder contains nested sequence/acquisition folders.',
                   nested_paths=sorted({str(path) for path in nested_paths}), exam=str(exam))


def _nested_boundary(path, layout):
    if layout == 'flywheel':
        return (path.parent.name.lower() == 'acquisitions'
                or bool(NESTED_ACQUISITION_NAME.fullmatch(path.name)))
    return bool(SERIES_NAME.fullmatch(path.name))


def discover_units(root, layout='auto'):
    """Return the detected layout, acquisition/series folders, and traversal findings.

    ``exam`` identifies an enclosing local exam; ``standalone`` indicates that the
    supplied path itself is one series and cannot prove session-level coverage.
    No directories outside ``root`` are inventoried.
    Server processing folders named ``mri`` or ``old`` directly under a dated subject are ignored.
    """
    root = Path(root).expanduser().absolute()
    if layout not in {'auto', 'server', 'flywheel'}:
        raise ValueError('layout must be auto, server, or flywheel')
    findings, units, nested = [], [], {}
    inferred_flywheel = 'acquisitions' in {p.name.lower() for p in (root, *root.parents)}
    if root.is_symlink():
        findings.append(finding('symlink_not_followed', 'not_assessed', root,
                                'Input symlinks are not followed.'))
        return ('server' if layout == 'auto' else layout), units, findings
    if not root.is_dir():
        findings.append(finding('input_not_directory', 'error', root,
                                'The input must be a readable local directory.'))
        return ('server' if layout == 'auto' else layout), units, findings

    def walk(directory, enclosing_series=None):
        nonlocal inferred_flywheel
        if directory != root and os.path.islink(directory):
            findings.append(finding('symlink_not_followed', 'not_assessed', directory,
                                    'Source symlinks are not followed.'))
            return
        try:
            entries = _sorted_entries(directory)
        except OSError as error:
            findings.append(finding('directory_read_error', 'error', directory,
                                    'Could not list the directory.', error=str(error)))
            return
        children, files = [], []
        for entry in entries:
            if entry.name.lower() in HOUSEKEEPING:
                continue
            path = Path(entry.path)
            mode = _source_mode(path)
            if (stat.S_ISLNK(mode) if mode is not None else path.is_symlink()):
                findings.append(finding('symlink_not_followed', 'not_assessed', path,
                                        'Source symlinks are not followed.'))
            elif (stat.S_ISDIR(mode) if mode is not None else path.is_dir()):
                if not _ignored_server_folder(path, layout):
                    children.append(path)
            elif (stat.S_ISREG(mode) if mode is not None else path.is_file()):
                files.append(path)
            else:
                findings.append(finding('special_file_not_read', 'not_assessed', path,
                                        'This filesystem entry is not a regular file.'))
        inferred_flywheel |= directory.name.lower() == 'acquisitions' or any(_flywheel_file(p) for p in files)
        # Acquisitions may contain a nested "files" or "dicom" directory.
        acquisition = directory.parent.name.lower() == 'acquisitions'
        series = bool(SERIES_NAME.fullmatch(directory.name)) and not any(
            DATED_SUBJECT_NAME.match(child.name) for child in children)
        selected = 'flywheel' if layout == 'flywheel' or layout == 'auto' and inferred_flywheel else 'server'
        if EXAM_NAME.fullmatch(directory.name) or DATED_SUBJECT_NAME.match(directory.name):
            enclosing_series = None
        boundary = (acquisition or series) if selected == 'server' else acquisition or (
            enclosing_series is not None and _nested_boundary(directory, selected))
        if enclosing_series is not None and boundary:
            nested.setdefault(enclosing_series, set()).add(directory)
        enclosing_series = directory if boundary else enclosing_series
        image_files = any(p.suffix.lower() in DICOM_SUFFIXES or p.name.lower().endswith(('.zip', '.gz', '.nii')) for p in files)
        data_files = image_files or any(not _derivative(p) and p.suffix.lower() not in SIDECAR_SUFFIXES for p in files)
        has_unit_children = any(child.name.lower() == 'acquisitions' or SERIES_NAME.fullmatch(child.name) or EXAM_NAME.fullmatch(child.name) for child in children)
        if (acquisition or series or data_files or not children) and not has_unit_children:
            standalone = directory == root and (acquisition or series or bool(files))
            units.append(Unit(directory, _exam_for(directory), directory.name,
                              standalone=standalone))
            return
        for child in children:
            walk(child, enclosing_series)
        # Files at a container level must still be accounted for, without
        # recursing over its already-discovered series a second time.
        if files and data_files:
            units.append(Unit(directory, str(directory) if has_unit_children and not (series or acquisition) else _exam_for(directory), directory.name,
                              recursive=False))

    walk(root)
    detected = ('flywheel' if inferred_flywheel else 'server') if layout == 'auto' else layout
    for unit in units:
        unit.layout = detected
    findings.extend(nested_series_finding(parent, children, _exam_for(parent))
                    for parent, children in nested.items())
    return detected, units, findings


def _looks_dicom(path):
    if path.suffix.lower() in DICOM_SUFFIXES:
        return True
    with path.open('rb') as source:
        prefix = source.read(132)
    if prefix[128:132] == b'DICM':
        return True
    # Some valid DICOM datasets lack a Part-10 preamble. Probe only plausible
    # initial tag groups, and require actual image identity attributes.
    if prefix[:2] not in {b'\x02\x00', b'\x08\x00', b'\x00\x02', b'\x00\x08'}:
        return False
    import pydicom
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            dataset = pydicom.dcmread(path, force=True, stop_before_pixels=True,
                                      specific_tags=['SOPClassUID', 'SeriesInstanceUID'])
        return bool(getattr(dataset, 'SOPClassUID', '') and getattr(dataset, 'SeriesInstanceUID', ''))
    except Exception:
        return False


def _unsafe_member(name):
    normalized = name.replace('\\', '/')
    path = PurePosixPath(normalized)
    return path.is_absolute() or '..' in path.parts or bool(re.match(r'^[A-Za-z]:', normalized))


@contextmanager
def materialize_unit(unit, temp_dir=None):
    """Yield local DICOM paths while any archive extracts remain available.

    Members receive unique scratch filenames, so archive filenames never select
    write destinations and duplicate names cannot overwrite one another. Named
    PET raw archives are CRC checked by streaming rather than expanded to disk.
    """
    result = Materialized(derivative_folder=unit.path)
    scratch_parent = Path(temp_dir).expanduser().resolve() if temp_dir else None
    if scratch_parent and (scratch_parent == unit.path.resolve() or unit.path.resolve() in scratch_parent.parents):
        result.findings.append(finding('scratch_inside_input', 'error', unit.path,
                                       'Scratch space must be outside the source acquisition.'))
        yield result
        return
    with tempfile.TemporaryDirectory(prefix='lucid-', dir=scratch_parent) as temporary:
        scratch = Path(temporary)
        next_number = 0

        def temp_path(name):
            nonlocal next_number
            next_number += 1
            suffix = ''.join(Path(name).suffixes)[-40:]
            return scratch / f'{next_number:08d}{suffix}'

        def read_error(display, error, code='archive_read_error'):
            result.findings.append(finding(code, 'error', display,
                                           'Could not completely read or decompress this input.',
                                           error_type=type(error).__name__, error=str(error)))

        def raw_archive(path, display, kind):
            result.archive_count += 1
            payloads = []
            try:
                with zipfile.ZipFile(path) as archive:
                    members = [member for member in archive.infolist() if not member.is_dir()]
                    duplicates = [name for name, count in Counter(m.filename for m in members).items() if count > 1]
                    if duplicates:
                        result.findings.append(finding('duplicate_archive_member', 'review', display,
                                                       'Archive contains repeated member names.', members=duplicates))
                    for member in members:
                        if _unsafe_member(member.filename):
                            result.findings.append(finding('unsafe_archive_member', 'error', display,
                                                           'Archive contains an unsafe member name.', member=member.filename))
                            continue
                        if stat.S_ISLNK(member.external_attr >> 16):
                            result.findings.append(finding('symlink_not_followed', 'not_assessed', display + '!' + member.filename,
                                                           'Archive symlinks are not followed.'))
                            continue
                        with archive.open(member) as source:
                            while source.read(1024 * 1024):
                                pass
                        member_path = Path(member.filename)
                        if member.file_size and member_path.suffix.lower() not in SIDECAR_SUFFIXES | {'.json'} and member_path.name.lower() not in HOUSEKEEPING:
                            payloads.append(member.filename)
                if not payloads:
                    result.findings.append(finding('empty_pet_raw_archive', 'error', display,
                                                   'PET raw archive has no nonempty data payload.'))
                elif kind == 'lists':
                    result.has_pet_lists = True
                else:
                    result.has_pet_rdfs = True
            except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as error:
                read_error(display, error)

        def consume(path, display, depth=0, original_name=None):
            name = (original_name or path.name).lower()
            if name in HOUSEKEEPING:
                return
            if name in {'petlists.zip', 'petrdfs.zip'}:
                raw_archive(path, display, 'lists' if name == 'petlists.zip' else 'rdfs')
                return
            if name.endswith('.zip'):
                result.archive_count += 1
                if depth >= 8:
                    result.findings.append(finding('archive_nesting_not_assessed', 'not_assessed', display,
                                                   'Archive nesting exceeds the supported depth.'))
                    return
                try:
                    with zipfile.ZipFile(path) as archive:
                        members = [member for member in archive.infolist() if not member.is_dir()]
                        if not members:
                            result.findings.append(finding('empty_archive', 'error', display,
                                                           'Archive contains no files.'))
                        duplicates = [name for name, count in Counter(m.filename for m in members).items() if count > 1]
                        if duplicates:
                            result.findings.append(finding('duplicate_archive_member', 'review', display,
                                                           'Archive contains repeated member names; all copies are checked.', members=duplicates))
                        for member in members:
                            member_display = display + '!' + member.filename
                            if _unsafe_member(member.filename):
                                result.findings.append(finding('unsafe_archive_member', 'error', member_display,
                                                               'Unsafe archive member name was not extracted.'))
                                continue
                            if stat.S_ISLNK(member.external_attr >> 16):
                                result.findings.append(finding('symlink_not_followed', 'not_assessed', member_display,
                                                               'Archive symlinks are not followed.'))
                                continue
                            extracted = temp_path(member.filename)
                            try:
                                with archive.open(member) as source, extracted.open('wb') as destination:
                                    shutil.copyfileobj(source, destination, 1024 * 1024)
                                consume(extracted, member_display, depth + 1,
                                        Path(member.filename.replace('\\', '/')).name)
                            except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as error:
                                read_error(member_display, error)
                except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as error:
                    read_error(display, error)
                return
            if name.endswith('.gz') and not name.endswith('.nii.gz'):
                result.archive_count += 1
                extracted = temp_path(name[:-3])
                try:
                    with gzip.open(path, 'rb') as source, extracted.open('wb') as destination:
                        shutil.copyfileobj(source, destination, 1024 * 1024)
                    consume(extracted, display + '!gunzip', depth + 1, name[:-3])
                except (OSError, ValueError, EOFError, zlib.error) as error:
                    read_error(display, error)
                return
            if _derivative(Path(name)):
                result.derivative_paths.append((path, display))
                return
            try:
                if _looks_dicom(path):
                    result.dicom_paths.append((path, display))
                elif Path(name).suffix in SIDECAR_SUFFIXES or name == 'dicomdir':
                    pass
                else:
                    result.findings.append(finding('unsupported_file', 'not_assessed', display,
                                                   'File is not a recognized DICOM, derivative, or metadata sidecar.'))
            except OSError as error:
                read_error(display, error, 'file_read_error')

        def on_error(error):
            result.findings.append(finding('directory_read_error', 'error', error.filename or unit.path,
                                           'Could not traverse the input directory.', error=str(error)))

        nested = {}
        directories = [(unit.path, False, None if unit.path.name.lower() == 'acquisitions' else unit.path)]
        while directories:
            directory, child_directory, enclosing_series = directories.pop()
            if EXAM_NAME.fullmatch(directory.name) or DATED_SUBJECT_NAME.match(directory.name):
                enclosing_series = None
            # As in os.walk(followlinks=False), recheck a child before descent.
            if child_directory and os.path.islink(directory):
                continue
            try:
                entries = _sorted_entries(directory)
            except OSError as error:
                on_error(error)
                continue
            children, files = [], []
            for entry in entries:
                try:
                    is_directory = entry.is_dir()
                except OSError:
                    is_directory = False  # os.walk also treats this as a file.
                (children if is_directory else files).append(entry)
            retained = []
            for entry in children if unit.recursive else ():
                path = Path(entry.path)
                if _ignored_server_folder(path, unit.layout):
                    continue
                if path.is_symlink():
                    result.findings.append(finding('symlink_not_followed', 'not_assessed', path,
                                                   'Source symlinks are not followed.'))
                else:
                    retained.append(path)
                    if enclosing_series is not None and _nested_boundary(path, unit.layout):
                        nested.setdefault(enclosing_series, set()).add(path)
            for entry in files:
                if entry.name.lower() in HOUSEKEEPING:
                    continue
                path = Path(entry.path)
                mode = _source_mode(path)
                if (stat.S_ISLNK(mode) if mode is not None else path.is_symlink()):
                    result.findings.append(finding('symlink_not_followed', 'not_assessed', path,
                                                   'Source symlinks are not followed.'))
                    continue
                if not (stat.S_ISREG(mode) if mode is not None else path.is_file()):
                    result.findings.append(finding('special_file_not_read', 'not_assessed', path,
                                                   'This filesystem entry is not a regular file.'))
                    continue
                result.file_count += 1
                consume(path, str(path))
            directories.extend((path, True, path if _nested_boundary(path, unit.layout) else enclosing_series)
                               for path in reversed(retained))
        result.findings.extend(nested_series_finding(parent, children, _exam_for(parent))
                               for parent, children in nested.items())
        yield result
