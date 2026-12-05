import json
from pathlib import Path

import nibabel as nib
import numpy as np
import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, MRImageStorage, generate_uid

from lucid.derivatives import validate_derivatives


def make_conversion(folder, *, slices=3, volumes=1, slopes=False):
    folder.mkdir(exist_ok=True)
    series_uid = generate_uid()
    study_uid = generate_uid()
    records = []
    data = np.empty((3, 2, slices, volumes), dtype=np.float32)
    for volume in range(volumes):
        for z in range(slices):
            number = volume * slices + z + 1
            path = folder / f'I{number:04}.dcm'
            meta = FileMetaDataset()
            meta.TransferSyntaxUID = ExplicitVRLittleEndian
            meta.MediaStorageSOPClassUID = MRImageStorage
            meta.MediaStorageSOPInstanceUID = generate_uid()
            image = FileDataset(str(path), {}, file_meta=meta, preamble=b'\0' * 128)
            image.SOPClassUID = MRImageStorage
            image.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
            image.StudyInstanceUID = study_uid
            image.SeriesInstanceUID = series_uid
            image.SeriesNumber = 1
            image.InstanceNumber = number
            image.Modality = 'MR'
            image.Rows, image.Columns = 2, 3
            image.BitsAllocated = image.BitsStored = 16
            image.HighBit = 15
            image.PixelRepresentation = 0
            image.SamplesPerPixel = 1
            image.PhotometricInterpretation = 'MONOCHROME2'
            image.ImagePositionPatient = [0, 0, z]
            image.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
            image.PixelSpacing = [1, 1]
            image.RescaleSlope = .5 + .1 * z if slopes else 1
            image.RescaleIntercept = -2 if slopes else 0
            pixels = np.arange(6, dtype=np.uint16).reshape(2, 3) + 100 * volume + 10 * z
            image.PixelData = pixels.tobytes()
            image.save_as(path, enforce_file_format=True)
            data[:, :, z, volume] = pixels.T * float(image.RescaleSlope) + float(image.RescaleIntercept)
            records.append({
                'local_path': str(path), 'path': str(path), 'is_image': True,
                'SeriesInstanceUID': series_uid, 'SOPInstanceUID': str(image.SOPInstanceUID),
                'SeriesNumber': 1, 'InstanceNumber': number, 'Rows': 2, 'Columns': 3,
                'ImagePositionPatient': [0, 0, z],
                'ImageOrientationPatient': [1, 0, 0, 0, 1, 0], 'PixelSpacing': [1, 1],
            })
    affine = np.diag([-1., -1., 1., 1.])
    image = nib.Nifti1Image(data if volumes > 1 else data[..., 0], affine)
    image.header.set_xyzt_units('mm')
    nifti = folder / 'converted.nii.gz'
    nib.save(image, nifti)
    (folder / 'converted.json').write_text(json.dumps({'SeriesInstanceUID': series_uid, 'SeriesNumber': 1}))
    return records, nifti, data, affine


def codes(findings):
    return {item.code for item in findings}


def save_nifti(path, data, affine):
    image = nib.Nifti1Image(data, affine)
    image.header.set_xyzt_units('mm')
    nib.save(image, path)


def test_correct_conversion_including_slice_specific_pet_scaling(tmp_path):
    records, _, _, _ = make_conversion(tmp_path, volumes=2, slopes=True)
    assert validate_derivatives(tmp_path, records) == []


def test_incomplete_conversion_cannot_repack_slices_into_smaller_volumes(tmp_path):
    records, nifti, data, affine = make_conversion(tmp_path, slices=4, volumes=2)
    # Mimic the historical failure: six available planes from a four-slice
    # spatial grid were packed into two advertised three-slice volumes.
    records = records[:6]
    packed = np.stack([data[:, :, z, v] for v in range(2) for z in range(4)][:6], axis=2)
    wrong = np.stack([packed[:, :, :3], packed[:, :, 3:]], axis=3)
    save_nifti(nifti, wrong, affine)
    result = codes(validate_derivatives(tmp_path, records))
    assert 'DERIVATIVE_GEOMETRY_MISMATCH' in result
    assert 'DERIVATIVE_PIXEL_MISMATCH' in result


def test_pixel_preserving_but_temporally_mixed_volumes_are_detected(tmp_path):
    records, nifti, data, affine = make_conversion(tmp_path, slices=3, volumes=2)
    wrong = data.copy()
    wrong[:, :, 1, :] = data[:, :, 1, ::-1]
    save_nifti(nifti, wrong, affine)
    result = codes(validate_derivatives(tmp_path, records))
    assert 'DERIVATIVE_VOLUME_MIXING' in result
    assert 'DERIVATIVE_PIXEL_MISMATCH' not in result


def test_wrong_pixels_are_detected(tmp_path):
    records, nifti, data, affine = make_conversion(tmp_path)
    wrong = data[..., 0].copy()
    wrong[1, 1, 1] += 8
    save_nifti(nifti, wrong, affine)
    assert 'DERIVATIVE_PIXEL_MISMATCH' in codes(validate_derivatives(tmp_path, records))


def test_missing_and_unreadable_derivatives_are_reported(tmp_path):
    records, nifti, _, _ = make_conversion(tmp_path)
    (tmp_path / 'converted.json').unlink()
    assert 'DERIVATIVE_JSON_MISSING' in codes(validate_derivatives(tmp_path, records))
    nifti.write_bytes(b'not a nifti')
    assert 'DERIVATIVE_NIFTI_UNREADABLE' in codes(validate_derivatives(tmp_path, records))
    nifti.unlink()
    assert 'DERIVATIVE_NIFTI_MISSING' in codes(validate_derivatives(tmp_path, records))


def test_unreadable_json_is_reported_even_with_valid_nifti(tmp_path):
    records, _, _, _ = make_conversion(tmp_path)
    (tmp_path / 'converted.json').write_text('{')
    assert 'DERIVATIVE_JSON_UNREADABLE' in codes(validate_derivatives(tmp_path, records))


def test_raw_only_acquisition_does_not_require_conversions(tmp_path):
    assert validate_derivatives(tmp_path, [{'is_image': False}]) == []


def test_ambiguous_series_match_is_not_assessed(tmp_path):
    records, _, _, _ = make_conversion(tmp_path)
    records.append({**records[0], 'SeriesInstanceUID': generate_uid()})
    (tmp_path / 'converted.json').write_text('{}')
    assert 'DERIVATIVE_SOURCE_UNASSESSED' in codes(validate_derivatives(tmp_path, records))


def test_multiframe_mapping_is_explicitly_unassessed(tmp_path):
    records, _, _, _ = make_conversion(tmp_path)
    records[0]['NumberOfFrames'] = 2
    assert 'DERIVATIVE_MULTIFRAME_UNASSESSED' in codes(validate_derivatives(tmp_path, records))


def test_missing_geometry_is_explicitly_unassessed(tmp_path):
    records, _, _, _ = make_conversion(tmp_path)
    del records[0]['ImagePositionPatient']
    assert 'DERIVATIVE_MAPPING_UNASSESSED' in codes(validate_derivatives(tmp_path, records))


def test_recursive_and_explicit_materialized_derivative_paths(tmp_path):
    nested = tmp_path / 'files'
    records, nifti, _, _ = make_conversion(nested)
    assert validate_derivatives(tmp_path, records) == []
    paths = [(nifti, 'archive.zip!converted.nii.gz'),
             (nested / 'converted.json', 'archive.zip!converted.json')]
    assert validate_derivatives(tmp_path / 'does-not-exist', records, derivative_paths=paths) == []


def test_archive_pairs_use_original_names_instead_of_unique_scratch_names(tmp_path):
    records, nifti, _, _ = make_conversion(tmp_path)
    scratch_nifti = tmp_path / '0001.nii.gz'
    scratch_json = tmp_path / '0002.json'
    nifti.rename(scratch_nifti)
    (tmp_path / 'converted.json').rename(scratch_json)
    paths = [(scratch_nifti, 'archive.zip!files/converted.nii.gz'),
             (scratch_json, 'archive.zip!files/converted.json')]
    assert validate_derivatives(tmp_path, records, derivative_paths=paths) == []


def test_gzip_crc_is_checked_even_when_geometry_is_unsupported(tmp_path):
    records, nifti, _, _ = make_conversion(tmp_path)
    records[0]['NumberOfFrames'] = 2
    content = bytearray(nifti.read_bytes())
    content[-8] ^= 255
    nifti.write_bytes(content)
    assert 'DERIVATIVE_NIFTI_UNREADABLE' in codes(validate_derivatives(tmp_path, records))


def test_source_sidecar_series_number_disagreement_is_reported(tmp_path):
    records, _, _, _ = make_conversion(tmp_path)
    path = tmp_path / 'converted.json'
    sidecar = json.loads(path.read_text())
    sidecar['SeriesNumber'] = 99
    path.write_text(json.dumps(sidecar))
    assert 'DERIVATIVE_JSON_MISMATCH' in codes(validate_derivatives(tmp_path, records))


def test_duplicate_archive_jsons_are_all_read(tmp_path):
    records, nifti, _, _ = make_conversion(tmp_path)
    invalid = tmp_path / '0002.json'
    invalid.write_text('{')
    paths = [(nifti, 'archive.zip!converted.nii.gz'),
             (tmp_path / 'converted.json', 'archive.zip!converted.json'),
             (invalid, 'archive.zip!converted.json')]
    result = codes(validate_derivatives(tmp_path, records, derivative_paths=paths))
    assert 'DERIVATIVE_JSON_AMBIGUOUS' in result
    assert 'DERIVATIVE_JSON_UNREADABLE' in result


def test_flipped_nifti_axes_are_supported(tmp_path):
    records, nifti, data, affine = make_conversion(tmp_path)
    flipped_affine = affine.copy()
    flipped_affine[:3, 3] += affine[:3, 0] * 2
    flipped_affine[:3, 0] *= -1
    save_nifti(nifti, data[::-1, :, :, 0], flipped_affine)
    assert validate_derivatives(tmp_path, records) == []
