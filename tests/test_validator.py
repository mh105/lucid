import shutil

from pydicom.uid import generate_uid

from lucid.validator import validate_exam
from test_dicom import image_file


def series(folder, instances=(1, 2), expected=2, series_uid=None, study_uid=None, modality='MR'):
    folder.mkdir(parents=True, exist_ok=True)
    series_uid, study_uid = series_uid or generate_uid(), study_uid or generate_uid()
    paths = []
    for instance in instances:
        path, ds = image_file(folder, InstanceNumber=instance, SeriesNumber=7,
                              SeriesInstanceUID=series_uid, StudyInstanceUID=study_uid,
                              Modality=modality, ImageOrientationPatient=[1, 0, 0, 0, 1, 0],
                              ImagePositionPatient=[0, 0, instance - 1], PixelSpacing=[1, 1])
        if expected is not None:
            ds.add_new((0x25, 0x10), 'LO', 'GEMS_SERS_01')
            ds.add_new((0x25, 0x1007), 'SL', expected * 4)
            ds.add_new((0x21, 0x10), 'LO', 'GEMS_RELA_01')
            ds.add_new((0x21, 0x104F), 'SS', expected)
        ds.save_as(path, enforce_file_format=True)
        final = folder / f'I{instance:04d}.dcm'
        path.rename(final)
        paths.append(final)
    return paths


def codes(report):
    return {finding['code'] for finding in report['findings']}


def test_complete_server_series_passes(tmp_path):
    series(tmp_path / '007')
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert report['counts']['dicom_files_checked'] == 2
    assert report['series'][0]['numbering']['terminal_image_present'] is True


def test_subject_processing_copy_does_not_change_validation(tmp_path):
    subject = tmp_path / '25-03-07.1_3T1'
    source = subject / '7021_03072025' / '007'
    series(source)
    before = validate_exam(subject, layout='server')
    shutil.copytree(source, subject / 'mri' / 'copied_series')
    (subject / 'mri' / 'testing.data').write_bytes(b'not a DICOM')
    after = validate_exam(subject, layout='server')
    for key in ('counts', 'status', 'findings', 'series', 'manual_pet_assessment', 'exam_count_assessment'):
        assert after[key] == before[key]
    assert after['counts']['dicom_files_checked'] == 2
    assert 'duplicate_sop_instance' not in codes(after)
    assert 'unsupported_file' not in codes(after)


def test_terminal_image_present_with_gaps_is_an_error(tmp_path):
    series(tmp_path / '007', instances=(1, 3), expected=3)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'image_number_gaps' in codes(report)
    assert report['series'][0]['numbering']['terminal_image_present'] is True
    assert report['series'][0]['numbering']['missing_intervals'] == [[2, 2]]


def test_missing_terminal_image_never_automatically_passes(tmp_path):
    series(tmp_path / '007', instances=(1, 2), expected=3)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'needs_review'
    assert 'missing_images_at_end' in codes(report)
    assert 'image_number_gaps' not in codes(report)
    assert report['series'][0]['numbering']['terminal_image_present'] is False


def test_unknown_planned_count_is_explicit(tmp_path):
    series(tmp_path / '007', expected=None)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'not_assessed'
    assert 'planned_count_unavailable' in codes(report)


def test_duplicated_image_cannot_hide_missing_image(tmp_path):
    paths = series(tmp_path / '007', instances=(1,), expected=2)
    shutil.copyfile(paths[0], paths[0].parent / 'extra_copy.dcm')
    report = validate_exam(tmp_path, layout='server')
    assert {'duplicate_sop_instance', 'missing_images_at_end'} <= codes(report)
    assert report['series'][0]['numbering']['unique_instance_numbers'] == 1


def test_same_uid_with_different_pixels_is_error(tmp_path):
    import pydicom
    paths = series(tmp_path / '007', instances=(1,), expected=1)
    ds = pydicom.dcmread(paths[0])
    ds.PixelData = b'\xff\0' * 16
    ds.save_as(paths[0].parent / 'conflicting_copy.dcm', enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'conflicting_sop_pixels' in codes(report)


def test_equivalent_lossless_encoding_is_duplicate_without_pixel_conflict(tmp_path):
    import pydicom
    from pydicom.uid import RLELossless
    paths = series(tmp_path / '007', instances=(1,), expected=1)
    ds = pydicom.dcmread(paths[0])
    ds.compress(RLELossless, generate_instance_uid=False)
    ds.save_as(paths[0].parent / 'rle_copy.dcm', enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert 'duplicate_sop_instance' in codes(report)
    assert 'conflicting_sop_pixels' not in codes(report)


def test_unavailable_decoder_does_not_establish_pixel_conflict(tmp_path, monkeypatch):
    import pydicom
    from pydicom.uid import RLELossless
    paths = series(tmp_path / '007', instances=(1,), expected=1)
    ds = pydicom.dcmread(paths[0])
    ds.compress(RLELossless, generate_instance_uid=False)
    ds.save_as(paths[0].parent / 'rle_copy.dcm', enforce_file_format=True)
    original = pydicom.dataset.Dataset.pixel_array.fget
    def decode(image):
        if image.file_meta.TransferSyntaxUID == RLELossless:
            raise RuntimeError('Decoder plugins have missing dependencies')
        return original(image)
    monkeypatch.setattr(pydicom.dataset.Dataset, 'pixel_array', property(decode))
    report = validate_exam(tmp_path, layout='server')
    assert {'duplicate_sop_instance', 'pixel_decoding_unavailable'} <= codes(report)
    assert 'conflicting_sop_pixels' not in codes(report)


def test_pet_and_mr_in_one_series_folder_flagged_without_reference(tmp_path):
    import pydicom
    paths = series(tmp_path / '007')
    ds = pydicom.dcmread(paths[1])
    ds.SeriesInstanceUID = generate_uid()
    ds.Modality = 'PT'
    ds.save_as(paths[1], enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert {'mixed_mr_pet_folder', 'mixed_series_folder', 'duplicate_series_number'} <= codes(report)


def test_distinct_series_sharing_number_flagged(tmp_path):
    study_uid = generate_uid()
    series(tmp_path / '007', study_uid=study_uid)
    series(tmp_path / '008', study_uid=study_uid)
    report = validate_exam(tmp_path, layout='server')
    assert 'duplicate_series_number' in codes(report)


def test_same_series_split_across_same_number_folders_is_flagged(tmp_path):
    study_uid, series_uid = generate_uid(), generate_uid()
    series(tmp_path / '007', instances=(1,), study_uid=study_uid, series_uid=series_uid)
    series(tmp_path / '008', instances=(2,), study_uid=study_uid, series_uid=series_uid)
    report = validate_exam(tmp_path, layout='server')
    assert 'duplicate_series_number' in codes(report)


def test_legitimate_per_image_header_variation_passes(tmp_path):
    import pydicom
    paths = series(tmp_path / '007')
    for index, path in enumerate(paths):
        ds = pydicom.dcmread(path)
        ds.RescaleSlope = 0.1 + index * 0.1
        ds.ImagePositionPatient = [0, 0, index]
        ds.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'


def test_empty_non_replay_series_fails(tmp_path):
    (tmp_path / '007').mkdir()
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'failed'
    assert 'empty_acquisition' in codes(report)


def test_allowlisted_replay_empty_series_passes(tmp_path):
    (tmp_path / '30001').mkdir()
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'passed'
    assert not report['findings']


def test_empty_flywheel_acquisition_fails_even_for_replay_number(tmp_path):
    (tmp_path / 'acquisitions' / '30001_REPLAY').mkdir(parents=True)
    report = validate_exam(tmp_path, layout='flywheel')
    assert report['status'] == 'failed'
    assert 'empty_acquisition' in codes(report)


def test_invalid_input_cannot_pass(tmp_path):
    report = validate_exam(tmp_path / 'does_not_exist', layout='server')
    assert report['status'] == 'failed'
    assert 'input_not_directory' in codes(report)
