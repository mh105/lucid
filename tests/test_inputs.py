import gzip
import hashlib
from pathlib import Path
import warnings
import zipfile

import pytest

from lucid.inputs import Unit, discover_units, materialize_unit


DICOM = b'\0' * 128 + b'DICM' + b'example-pixel-data'


def put(path, data=DICOM):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def archive(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', UserWarning)
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_STORED) as output:
            for name, data in members:
                output.writestr(name, data)
    return path


def codes(result):
    return {item.code for item in result.findings}


def test_server_discovery_keeps_exams_and_empty_sequences(tmp_path):
    subject = tmp_path / '25-03-07.1_3T1'
    put(subject / '7021_03072025' / '001' / 'I0001.dcm')
    (subject / '7021_03072025' / '30001').mkdir()
    put(subject / '7022_03072025' / '001' / 'I0001.dcm')
    layout, units, findings = discover_units(subject)
    assert layout == 'server'
    assert len(units) == 3
    assert len({unit.exam for unit in units}) == 2
    assert {unit.label for unit in units} == {'001', '30001'}
    assert not any(unit.standalone for unit in units)
    assert not findings


@pytest.mark.parametrize('layout', ['auto', 'server'])
@pytest.mark.parametrize('from_year', [False, True])
@pytest.mark.parametrize('folder_name', ['mri', 'old', 'OLD'])
def test_subject_processing_folder_is_not_discovered_or_read(tmp_path, monkeypatch, layout, from_year, folder_name):
    import lucid.inputs as inputs
    subject = tmp_path / '2025' / '25-03-07.1_3T1'
    series = subject / '7021_03072025' / '001'
    image = put(series / 'I0001.dcm')
    processing = subject / folder_name
    archive(processing / 'copy.dicom.zip', [('I0001.img', DICOM)])
    put(processing / 'unknown.data', b'processing input')
    original = inputs._sorted_entries

    def entries(directory):
        assert not Path(directory).is_relative_to(processing)
        return original(directory)

    monkeypatch.setattr(inputs, '_sorted_entries', entries)
    detected, units, findings = discover_units(subject.parent if from_year else subject, layout=layout)
    assert detected == 'server'
    assert all(not unit.path.is_relative_to(processing) for unit in units)
    checked = []
    for unit in units:
        with materialize_unit(unit) as result:
            checked.extend(display for _, display in result.dicom_paths)
            assert not result.findings
    assert checked == [str(image)]
    assert not findings


@pytest.mark.parametrize('folder_name', ['mri', 'old'])
def test_recursive_subject_unit_does_not_materialize_processing_folder(tmp_path, monkeypatch, folder_name):
    import lucid.inputs as inputs
    subject = tmp_path / '25-03-07.1_3T1'
    image = put(subject / 'I0001.dcm')
    processing = subject / folder_name
    put(processing / 'copy.dcm')
    original = inputs._sorted_entries

    def entries(directory):
        assert not Path(directory).is_relative_to(processing)
        return original(directory)

    monkeypatch.setattr(inputs, '_sorted_entries', entries)
    _, units, _ = discover_units(subject, layout='server')
    assert len(units) == 1
    with materialize_unit(units[0]) as result:
        assert [display for _, display in result.dicom_paths] == [str(image)]
        assert result.file_count == 1


@pytest.mark.parametrize('folder_name', ['mri', 'old'])
def test_processing_name_inside_a_real_exam_is_retained(tmp_path, folder_name):
    subject = tmp_path / '25-03-07.1_3T1'
    series = subject / '7021_03072025' / folder_name
    put(series / 'I0001.dcm')
    _, units, findings = discover_units(subject, layout='server')
    assert [unit.path for unit in units] == [series]
    assert not findings


@pytest.mark.parametrize('layout', ['auto', 'flywheel'])
@pytest.mark.parametrize('folder_name', ['mri', 'old'])
def test_flywheel_processing_name_acquisition_is_retained(tmp_path, layout, folder_name):
    session = tmp_path / '25-03-07.1_3T1'
    acquisition = session / 'acquisitions' / folder_name
    archive(acquisition / 'images.dicom.zip', [('I0001.img', DICOM)])
    detected, units, findings = discover_units(session, layout=layout)
    assert detected == 'flywheel'
    assert [unit.path for unit in units] == [acquisition]
    assert not findings


@pytest.mark.parametrize('folder_name', ['mri', 'old'])
def test_explicit_flywheel_layout_retains_processing_name_under_a_dated_session(tmp_path, folder_name):
    session = tmp_path / '25-03-07.1_3T1'
    acquisition = session / folder_name
    archive(acquisition / 'images.dicom.zip', [('I0001.img', DICOM)])
    _, units, findings = discover_units(session, layout='flywheel')
    assert [unit.path for unit in units] == [acquisition]
    assert not findings


def test_flywheel_discovery_and_isolated_acquisition(tmp_path):
    session = tmp_path / 'session'
    image = session / 'acquisitions' / '00901_PET'
    archive(image / '00901.dicom.zip', [('image.img', DICOM)])
    raw = session / 'acquisitions' / '30501_LIST'
    archive(raw / 'petLists.zip', [('events.bin', b'events')])
    layout, units, findings = discover_units(session)
    assert layout == 'flywheel'
    assert {unit.exam for unit in units} == {str(session)}
    assert len(units) == 2
    assert not findings
    _, isolated, _ = discover_units(image)
    assert isolated[0].standalone


def test_attached_archive_does_not_collapse_or_duplicate_child_series(tmp_path):
    session = tmp_path / 'session'
    archive(session / 'petLists.zip', [('events.bin', b'events')])
    archive(session / 'acquisitions' / '001_MR' / 'images.dicom.zip', [('image.img', DICOM)])
    _, units, _ = discover_units(session)
    assert len(units) == 2
    assert {unit.exam for unit in units} == {str(session)}
    total_dicoms = 0
    for unit in units:
        with materialize_unit(unit) as result:
            total_dicoms += len(result.dicom_paths)
    assert total_dicoms == 1


def test_archived_gzip_dicom_and_derivatives_survive_until_context_exit(tmp_path):
    folder = tmp_path / '001_MR'
    archive(folder / 'images.dicom.zip', [
        ('nested/image.img.gz', gzip.compress(DICOM)),
        ('result.nii.gz', b'compressed-nifti'),
        ('result.json', b'{"SeriesNumber":1}'),
        ('extensionless', DICOM),
    ])
    put(folder / 'outside.json', b'{}')
    before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.iterdir()}
    with materialize_unit(Unit(folder, str(tmp_path), folder.name)) as result:
        assert len(result.dicom_paths) == 2
        assert all(path.read_bytes() == DICOM for path, _ in result.dicom_paths)
        assert len(result.derivative_paths) == 3
        extracted = result.dicom_paths[0][0]
        assert 'images.dicom.zip!' in result.dicom_paths[0][1]
        assert not result.findings
    assert not extracted.exists()
    after = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.iterdir()}
    assert after == before


def test_duplicate_member_names_preserve_both_objects(tmp_path):
    archive(tmp_path / 'images.zip', [('I0001.img', DICOM), ('I0001.img', DICOM + b'other')])
    with materialize_unit(Unit(tmp_path, str(tmp_path.parent), tmp_path.name)) as result:
        assert 'duplicate_archive_member' in codes(result)
        assert len(result.dicom_paths) == 2
        assert result.dicom_paths[0][0] != result.dicom_paths[1][0]
        assert result.dicom_paths[0][0].read_bytes() != result.dicom_paths[1][0].read_bytes()


def test_unsafe_member_is_flagged_and_never_written_outside_scratch(tmp_path):
    folder = tmp_path / 'input'
    archive(folder / 'images.zip', [('../escaped.img', DICOM), ('ok.img', DICOM)])
    with materialize_unit(Unit(folder, str(tmp_path), folder.name)) as result:
        assert 'unsafe_archive_member' in codes(result)
        assert len(result.dicom_paths) == 1
    assert not (tmp_path / 'escaped.img').exists()
    assert list(folder.iterdir()) == [folder / 'images.zip']


@pytest.mark.parametrize('raw', [False, True])
def test_crc_failure_is_reported_without_claiming_valid_payload(tmp_path, raw):
    filename = 'petLists.zip' if raw else 'images.zip'
    path = archive(tmp_path / filename, [('events.bin' if raw else 'I0001.img', DICOM)])
    content = path.read_bytes()
    at = content.index(DICOM)
    path.write_bytes(content[:at] + b'x' + content[at + 1:])
    with materialize_unit(Unit(tmp_path, str(tmp_path.parent), tmp_path.name)) as result:
        assert 'archive_read_error' in codes(result)
        assert not result.has_pet_lists
        assert not result.dicom_paths


def test_truncated_gzip_is_an_error(tmp_path):
    put(tmp_path / 'I0001.img.gz', gzip.compress(DICOM)[:-6])
    with materialize_unit(Unit(tmp_path, str(tmp_path.parent), tmp_path.name)) as result:
        assert 'archive_read_error' in codes(result)
        assert not result.dicom_paths


def test_pet_archives_require_nonempty_data_not_only_metadata(tmp_path):
    archive(tmp_path / 'petLists.zip', [('events.bin', b'events')])
    archive(tmp_path / 'petRDFS.zip', [('readme.txt', b'notes')])
    with materialize_unit(Unit(tmp_path, str(tmp_path.parent), tmp_path.name)) as result:
        assert result.has_pet_lists
        assert not result.has_pet_rdfs
        assert 'empty_pet_raw_archive' in codes(result)
        assert not result.dicom_paths


def test_unknown_and_symlink_files_are_not_silently_excluded(tmp_path):
    put(tmp_path / 'unknown.data', b'not a DICOM')
    put(tmp_path / 'I0001.dcm')
    (tmp_path / 'linked.dcm').symlink_to(tmp_path / 'I0001.dcm')
    with materialize_unit(Unit(tmp_path, str(tmp_path.parent), tmp_path.name)) as result:
        assert codes(result) == {'unsupported_file', 'symlink_not_followed'}
        assert len(result.dicom_paths) == 1


def test_source_directory_cannot_be_scratch_parent(tmp_path):
    with materialize_unit(Unit(tmp_path, str(tmp_path.parent), tmp_path.name), temp_dir=tmp_path) as result:
        assert codes(result) == {'scratch_inside_input'}
    assert not list(tmp_path.iterdir())


def test_empty_and_broken_archives_are_errors(tmp_path):
    archive(tmp_path / 'empty.zip', [])
    put(tmp_path / 'broken.zip', b'not a zip')
    with materialize_unit(Unit(tmp_path, str(tmp_path.parent), tmp_path.name)) as result:
        assert {'empty_archive', 'archive_read_error'} <= codes(result)


def test_extensionless_dicom_is_checked_alongside_child_series(tmp_path):
    exam = tmp_path / '7021_03072025'
    put(exam / 'standalone-image', DICOM)
    put(exam / '001' / 'I0001.dcm', DICOM)
    _, units, _ = discover_units(exam)
    assert len(units) == 2
    checked = []
    for unit in units:
        with materialize_unit(unit) as result:
            checked.extend(display for _, display in result.dicom_paths)
    assert len(checked) == 2
    assert str(exam / 'standalone-image') in checked
