import zipfile

import pytest

from lucid import validate_exam


def raw_archive(path, payload=b'raw events'):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('events.bin', payload)


def codes(report):
    return {item['code'] for item in report['findings']}


@pytest.mark.parametrize('number', range(30001, 30021))
def test_empty_server_replay_series_are_expected_without_reference(tmp_path, number):
    folder = tmp_path / '7021_03072025' / str(number)
    folder.mkdir(parents=True)
    before = folder.stat().st_mtime_ns
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['findings'] == []
    assert report['counts']['expected_empty_replay_folders'] == 1
    assert report['units'][0]['replay'] == {
        'basis': 'server_series_number', 'series_number': number}
    assert folder.stat().st_mtime_ns == before
    assert not list(folder.iterdir())


@pytest.mark.parametrize('label', [
    '30001_REPLAY', '30007_OtherDescription', '30008_REPLAY', '30009', '30010_REPLAY', '30020_REPLAY'])
def test_server_replay_number_with_description_is_allowlisted(tmp_path, label):
    folder = tmp_path / label
    folder.mkdir()
    report = validate_exam(folder, layout='server')
    assert report['status'] == 'passed'
    assert not report['findings']
    assert report['units'][0]['replay']['basis'] == 'server_series_number'


@pytest.mark.parametrize('label', ['30000', '30021', '30021_REPLAY', '300010', '300071', '30001abc'])
def test_neighboring_or_misleading_empty_server_series_still_fail(tmp_path, label):
    folder = tmp_path / label
    folder.mkdir()
    report = validate_exam(folder, layout='server')
    assert report['status'] == 'failed'
    assert 'empty_acquisition' in codes(report)
    assert not report['units'][0].get('replay')


@pytest.mark.parametrize('label', ['30001_REPLAY', '30007', '30008', '30009', '30010', '30020_REPLAY'])
def test_empty_flywheel_acquisition_has_no_number_based_exception(tmp_path, label):
    (tmp_path / 'session' / 'acquisitions' / label).mkdir(parents=True)
    report = validate_exam(tmp_path / 'session', layout='flywheel')
    assert report['status'] == 'failed'
    assert 'empty_acquisition' in codes(report)
    assert not report['units'][0].get('replay')


def test_flywheel_replay_identified_by_valid_rdfs_at_any_series_number(tmp_path):
    session = tmp_path / 'session'
    replay = session / 'acquisitions' / '40001_UnusualNumber'
    raw_archive(replay / 'petRDFS.zip')
    raw_archive(session / 'petLists.zip')
    report = validate_exam(session, layout='flywheel')
    assert report['status'] == 'passed'
    assert not report['findings']
    unit = next(unit for unit in report['units'] if unit['path'] == str(replay))
    assert unit['replay'] == {'basis': 'petRDFS.zip'}


@pytest.mark.parametrize('payload', [b'not a zip', None])
def test_flywheel_raw_filename_alone_cannot_exempt_invalid_payload(tmp_path, payload):
    session = tmp_path / 'session'
    replay = session / 'acquisitions' / '30001_REPLAY'
    replay.mkdir(parents=True)
    if payload is None:
        raw_archive(replay / 'petRDFS.zip', payload=b'')
    else:
        (replay / 'petRDFS.zip').write_bytes(payload)
    raw_archive(session / 'petLists.zip')
    report = validate_exam(session, layout='flywheel')
    assert report['status'] == 'failed'
    assert {'archive_read_error', 'empty_pet_raw_archive'} & codes(report)
    unit = next(unit for unit in report['units'] if unit['path'] == str(replay))
    assert not unit.get('replay')


@pytest.mark.parametrize('number', [30001, 30008, 30009, 30010, 30020])
def test_server_replay_allowlist_does_not_skip_nonempty_corrupt_data(tmp_path, number):
    replay = tmp_path / str(number)
    replay.mkdir()
    (replay / 'I0001.dcm').write_bytes(b'truncated dataset')
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'dicom_read_error' in codes(report)
    assert report['counts']['dicom_files_checked'] == 1


def test_replay_does_not_waive_flywheel_pet_list_retention(tmp_path):
    session = tmp_path / 'session'
    raw_archive(session / 'acquisitions' / '30001_REPLAY' / 'petRDFS.zip')
    report = validate_exam(session, layout='flywheel')
    assert report['status'] == 'failed'
    assert 'missing_pet_lists' in codes(report)
