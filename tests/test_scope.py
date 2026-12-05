import zipfile

import pydicom
from pydicom.dataset import Dataset
from pydicom.uid import EnhancedMRImageStorage

from lucid import validate_exam
from test_validator import codes, series


def test_raw_acquisition_number_duplicates_are_visible_without_dicom_headers(tmp_path):
    session = tmp_path / 'session'
    for label in ('30501_Static', '30501_Repeated'):
        folder = session / 'acquisitions' / label
        folder.mkdir(parents=True)
        with zipfile.ZipFile(folder / 'petLists.zip', 'w') as archive:
            archive.writestr('events.bin', b'events')
    report = validate_exam(session)
    assert report['layout'] == 'flywheel'
    assert report['status'] == 'needs_review'
    assert 'duplicate_series_number' in codes(report)


def test_single_frame_enhanced_object_does_not_claim_numbering_coverage(tmp_path):
    path = series(tmp_path / '007', instances=(1,), expected=1)[0]
    image = pydicom.dcmread(path)
    image.SOPClassUID = image.file_meta.MediaStorageSOPClassUID = EnhancedMRImageStorage
    image.NumberOfFrames = 1
    image.PerFrameFunctionalGroupsSequence = [Dataset()]
    image.save_as(path, enforce_file_format=True)
    report = validate_exam(tmp_path, layout='server')
    assert report['status'] == 'not_assessed'
    assert 'numbering_multiframe_unsupported' in codes(report)
