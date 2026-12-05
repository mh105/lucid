"""Check local Flywheel conversion outputs against their local image DICOMs."""
from collections import defaultdict
from contextlib import contextmanager
import gzip
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import shutil
import tempfile

import numpy as np
import pydicom

from .models import finding


def _stem(path):
    name = Path(path).name
    return name[:-7] if name.lower().endswith('.nii.gz') else Path(name).stem


def _pair_key(label):
    path = PurePosixPath(str(label).replace('\\', '/'))
    return str(path.parent), _stem(path)


@contextmanager
def _open_nifti(path, nib, temp_dir):
    # Repeated random access through a gzip proxy repeatedly inflates a large
    # 4D file. Inflate once, check its CRC, then memory-map disposable scratch.
    with tempfile.TemporaryDirectory(prefix='lucid-nifti-', dir=temp_dir or '/tmp') as scratch:
        actual = path
        if path.name.lower().endswith('.gz'):
            actual = Path(scratch) / 'conversion.nii'
            with gzip.open(path, 'rb') as source, actual.open('wb') as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
        image = nib.load(str(actual), mmap=True, keep_file_open=True)
        expected = int(image.dataobj.offset) + math.prod(image.shape) * image.header.get_data_dtype().itemsize
        if actual.stat().st_size < expected:
            raise ValueError('NIfTI voxel payload is truncated.')
        yield image


def _values(value):
    if value is None:
        return ()
    if isinstance(value, (str, int, float)):
        return (str(value),)
    return tuple(str(item) for item in value)


def _sources(records, metadata):
    images = [record for record in records if record.get('is_image')]
    uid = metadata.get('SeriesInstanceUID')
    number = metadata.get('SeriesNumber')
    if uid:
        images = [record for record in images if str(record.get('SeriesInstanceUID')) == str(uid)]
    elif number is not None:
        images = [record for record in images if str(record.get('SeriesNumber')) == str(number)]
    if len({record.get('SeriesInstanceUID') for record in images}) != 1:
        return [], 'The derivative cannot be assigned to one local DICOM series.'
    for key in ('EchoNumber', 'EchoNumbers'):
        if metadata.get(key) is not None:
            requested = _values(metadata[key])
            available = [record for record in images if _values(record.get('EchoNumbers')) == requested]
            if available:
                images = available
    if metadata.get('EchoTime') is not None and any(record.get('EchoTime') is not None for record in images):
        available = [record for record in images if record.get('EchoTime') is not None
                     and np.isclose(float(record['EchoTime']) / 1000, float(metadata['EchoTime']), atol=1e-6)]
        if available:
            images = available
    types = {_values(record.get('ImageType')) for record in images}
    if len(types) > 1:
        requested = _values(metadata.get('ImageType'))
        if requested not in types:
            return [], 'Multiple image types are present and the sidecar does not identify one.'
        images = [record for record in images if _values(record.get('ImageType')) == requested]
    unique = {}
    for record in images:
        uid = record.get('SOPInstanceUID') or record['path']
        previous = unique.get(uid)
        if previous and previous.get('pixel_sha256') != record.get('pixel_sha256'):
            return [], 'Conflicting source pixel data share a SOP Instance UID.'
        unique.setdefault(uid, record)
    return list(unique.values()), None


def _plane_geometry(record, inverse, shape):
    position = np.asarray(record['ImagePositionPatient'], dtype=float)
    orientation = np.asarray(record['ImageOrientationPatient'], dtype=float)
    spacing = np.asarray(record['PixelSpacing'], dtype=float)
    if position.shape != (3,) or orientation.shape != (6,) or spacing.shape != (2,):
        raise ValueError('Invalid DICOM position, orientation, or spacing dimensions.')
    flip_lps = np.array([-1, -1, 1])
    origin = inverse[:3, :3] @ (position * flip_lps) + inverse[:3, 3]
    row_step = inverse[:3, :3] @ (orientation[3:] * spacing[0] * flip_lps)
    column_step = inverse[:3, :3] @ (orientation[:3] * spacing[1] * flip_lps)
    row_axis, column_axis = int(np.argmax(abs(row_step))), int(np.argmax(abs(column_step)))
    if row_axis == column_axis:
        raise ValueError('DICOM row and column directions do not map to separate NIfTI axes.')
    for step, axis in ((row_step, row_axis), (column_step, column_axis)):
        expected = np.zeros(3)
        expected[axis] = np.sign(step[axis])
        if not np.allclose(step, expected, atol=1e-3, rtol=0):
            return None, 'The conversion is not a voxel-preserving axis permutation.'
    plane_axis = next(axis for axis in range(3) if axis not in (row_axis, column_axis))
    if not np.all(np.isfinite(origin)) or not np.allclose(origin, np.round(origin), atol=.02, rtol=0):
        raise ValueError('DICOM pixel centres do not align with the NIfTI voxel grid.')
    for axis, count, step in ((row_axis, int(record['Rows']), row_step),
                              (column_axis, int(record['Columns']), column_step)):
        start = 0 if step[axis] > 0 else shape[axis] - 1
        if count != shape[axis] or abs(origin[axis] - start) > .02:
            raise ValueError('The NIfTI in-plane field of view differs from the DICOM image.')
    index = int(round(origin[plane_axis]))
    if not 0 <= index < shape[plane_axis]:
        raise ValueError('A source DICOM plane lies outside the NIfTI spatial extent.')
    return (plane_axis, index, row_axis, column_axis, row_step[row_axis] < 0,
            column_step[column_axis] < 0), None


def _orient(array, geometry):
    _, _, row_axis, column_axis, reverse_rows, reverse_columns = geometry
    if reverse_rows:
        array = array[::-1, :]
    if reverse_columns:
        array = array[:, ::-1]
    return array if row_axis < column_axis else array.T


def _temporal_groups(records, geometries):
    if len(records) <= len({geometry[1] for geometry in geometries}):
        return [0] * len(records)
    for key in ('TemporalPositionIdentifier', 'AcquisitionNumber'):
        values = [record.get(key) for record in records]
        if all(value is not None for value in values) and len(set(map(str, values))) > 1:
            return list(map(str, values))
    # Only infer numbered volumes when every observed number follows the same
    # repeating spatial pattern. Missing source images do not close the gaps.
    slices = len({geometry[1] for geometry in geometries})
    offsets = {}
    numbers = []
    for record, geometry in zip(records, geometries):
        try:
            number = int(record['InstanceNumber'])
        except (KeyError, TypeError, ValueError):
            break
        if number < 1:
            break
        offset = (number - 1) % slices
        if offset in offsets and offsets[offset] != geometry[1]:
            break
        offsets[offset] = geometry[1]
        numbers.append(number)
    else:
        if len(offsets) == slices and len(set(offsets.values())) == slices:
            return [(number - 1) // slices for number in numbers]
    keys = []
    for record in records:
        bvalue = record.get('DiffusionBValue')
        if bvalue is None:
            bvalue = record.get('GE_bvalue')
        gradient = record.get('GE_gradient')
        keys.append((bvalue, tuple(gradient) if gradient is not None else None))
    if all(key[0] is not None for key in keys) and len(set(keys)) > 1:
        return keys
    return None


def _compare(image, records, display):
    findings = []
    if len(image.shape) not in (3, 4):
        return [finding('DERIVATIVE_MAPPING_UNASSESSED', 'not_assessed', display,
                        'Only scalar 3D and 4D NIfTI conversions are supported.', shape=list(image.shape))]
    if image.header.get_data_dtype().kind not in 'iuf':
        return [finding('DERIVATIVE_MAPPING_UNASSESSED', 'not_assessed', display,
                        'Complex, colour, and structured NIfTI pixel encodings are not yet supported.')]
    if any(int(record.get('NumberOfFrames') or 1) != 1 or
           record.get('has_per_frame_functional_groups') or record.get('ConcatenationUID') for record in records):
        return [finding('DERIVATIVE_MULTIFRAME_UNASSESSED', 'not_assessed', display,
                        'Multi-frame DICOM to NIfTI mapping is not yet supported.')]
    affine = np.asarray(image.affine, dtype=float).copy()
    units = image.header.get_xyzt_units()[0]
    if units not in ('mm', 'meter', 'micron'):
        return [finding('DERIVATIVE_UNITS_UNASSESSED', 'not_assessed', display,
                        'NIfTI spatial units are unspecified; physical geometry cannot be verified.')]
    affine[:3] *= {'mm': 1, 'meter': 1000, 'micron': .001}[units]
    try:
        if not np.all(np.isfinite(affine)):
            raise ValueError('Nonfinite affine.')
        inverse = np.linalg.inv(affine)
    except (ValueError, np.linalg.LinAlgError) as error:
        return [finding('DERIVATIVE_AFFINE_INVALID', 'error', display,
                        'NIfTI affine is invalid.', reason=str(error))]
    mapped, unavailable, mismatches = [], [], []
    for record in records:
        try:
            geometry, unsupported = _plane_geometry(record, inverse, image.shape)
            if unsupported:
                unavailable.append({'source': record['path'], 'reason': unsupported})
            else:
                mapped.append((record, geometry))
        except KeyError as error:
            unavailable.append({'source': record['path'], 'missing': str(error)})
        except (ValueError, TypeError, IndexError) as error:
            mismatches.append({'source': record['path'], 'reason': str(error)})
    if unavailable:
        findings.append(finding('DERIVATIVE_MAPPING_UNASSESSED', 'not_assessed', display,
                                'Some source images cannot be mapped to the NIfTI voxel grid.',
                                count=len(unavailable), examples=unavailable[:10]))
    if mismatches:
        findings.append(finding('DERIVATIVE_GEOMETRY_MISMATCH', 'error', display,
                                'Source DICOM geometry disagrees with the NIfTI geometry.',
                                count=len(mismatches), examples=mismatches[:10]))
    if not mapped:
        return findings
    axes = {geometry[0] for _, geometry in mapped}
    if len(axes) != 1:
        return findings + [finding('DERIVATIVE_MAPPING_UNASSESSED', 'not_assessed', display,
                                   'Source planes do not share a single NIfTI slice axis.')]
    plane_axis = next(iter(axes))
    volumes = image.shape[3] if len(image.shape) == 4 else 1
    plane_count = image.shape[plane_axis] * volumes
    if plane_count != len(records):
        findings.append(finding('DERIVATIVE_PLANE_COUNT_MISMATCH', 'error', display,
                                'NIfTI plane count differs from the unique local source-image count.',
                                nifti_planes=plane_count, dicom_images=len(records)))
    groups = _temporal_groups([record for record, _ in mapped], [geometry for _, geometry in mapped])
    if volumes > 1 and groups is None:
        findings.append(finding('DERIVATIVE_TEMPORAL_GROUPING_UNASSESSED', 'not_assessed', display,
                                'Source metadata do not establish temporal or diffusion volume grouping.'))
    by_slice = defaultdict(list)
    for index, (record, geometry) in enumerate(mapped):
        by_slice[geometry[1]].append((index, record, geometry))
    volume_groups = defaultdict(set)
    pixel_errors, decode_errors, ambiguous = [], [], 0
    # Retain at most one spatial position across time, rather than a whole
    # diffusion series. ArrayProxy slicing applies the NIfTI scaling.
    for z in range(image.shape[plane_axis]):
        candidates = []
        for index, record, geometry in by_slice[z]:
            try:
                dataset = pydicom.dcmread(record['local_path'])
                pixels = np.asarray(dataset.pixel_array, dtype=np.float64)
                if pixels.ndim != 2:
                    raise ValueError('Source is not a scalar single-frame image.')
                pixels = pixels * float(getattr(dataset, 'RescaleSlope', 1))
                pixels += float(getattr(dataset, 'RescaleIntercept', 0))
                pixels = _orient(pixels, geometry)
                digest = hashlib.sha256(np.asarray(pixels, dtype='<f4').tobytes()).digest()
                candidates.append((index, pixels, digest))
            except Exception as error:
                decode_errors.append({'source': record['path'], 'reason': str(error)})
        for volume in range(volumes):
            selector = [slice(None)] * 3
            selector[plane_axis] = z
            if len(image.shape) == 4:
                selector.append(volume)
            try:
                plane = np.asarray(image.dataobj[tuple(selector)], dtype=np.float64)
            except Exception as error:
                return findings + [finding('DERIVATIVE_NIFTI_UNREADABLE', 'error', display,
                                           'NIfTI voxel data cannot be read.', reason=str(error))]
            digest = hashlib.sha256(np.asarray(plane, dtype='<f4').tobytes()).digest()
            matches = [i for i, (_, source, fingerprint) in enumerate(candidates)
                       if fingerprint == digest and source.shape == plane.shape
                       and np.allclose(source, plane, rtol=1e-4, atol=1e-6)]
            if not matches:
                matches = [i for i, (_, source, _) in enumerate(candidates)
                           if source.shape == plane.shape and np.allclose(source, plane, rtol=1e-4, atol=1e-6)]
            if not matches:
                if not decode_errors and not unavailable:
                    pixel_errors.append({'slice': z, 'volume': volume})
                continue
            match_groups = {groups[candidates[i][0]] for i in matches} if groups is not None else set()
            if len(match_groups) == 1:
                volume_groups[volume].update(match_groups)
            elif len(match_groups) > 1:
                ambiguous += 1
            candidates.pop(matches[0])
        if candidates and not unavailable and not decode_errors:
            pixel_errors.extend({'source': mapped[index][0]['path']} for index, _, _ in candidates)
    if decode_errors:
        findings.append(finding('DERIVATIVE_SOURCE_DECODE_UNASSESSED', 'not_assessed', display,
                                'Source pixels could not be decoded for derivative comparison.',
                                count=len(decode_errors), examples=decode_errors[:10]))
    if pixel_errors:
        findings.append(finding('DERIVATIVE_PIXEL_MISMATCH', 'error', display,
                                'NIfTI planes do not preserve local DICOM pixels, scaling, or placement.',
                                count=len(pixel_errors), examples=pixel_errors[:10]))
    mixed = sorted(volume for volume, keys in volume_groups.items() if len(keys) > 1)
    if mixed:
        findings.append(finding('DERIVATIVE_VOLUME_MIXING', 'error', display,
                                'NIfTI volumes combine images from different source volumes or diffusion encodings.',
                                volumes_zero_based=mixed))
    if ambiguous:
        findings.append(finding('DERIVATIVE_TEMPORAL_MAPPING_UNASSESSED', 'not_assessed', display,
                                'Identical source planes make some volume assignments ambiguous.', count=ambiguous))
    return findings


def validate_derivatives(folder, records, *, display_path=None, derivative_paths=None, temp_dir=None):
    """Validate direct NIfTI/JSON conversions, using only files in this input.

    ``derivative_paths`` may supply ordinary and temporarily extracted files as
    ``(actual_path, display_path)`` pairs. Source DICOM ``local_path`` values must
    remain readable until this function returns. Inputs are never modified.
    """
    folder = Path(folder)
    display = str(display_path or folder)
    findings = []
    if derivative_paths is None:
        try:
            paths = [(path, str(path)) for path in folder.rglob('*') if path.is_file() and not path.is_symlink()]
        except OSError as error:
            return [finding('DERIVATIVE_TRAVERSAL_ERROR', 'error', display,
                            'Derivative folder cannot be traversed.', reason=str(error))]
    else:
        paths = [(Path(actual), str(label)) for actual, label in derivative_paths]
    niftis = [(path, label) for path, label in paths if path.name.lower().endswith(('.nii', '.nii.gz'))]
    jsons, metadata = {}, {}
    for path, label in paths:
        if path.suffix.lower() != '.json':
            continue
        key = _pair_key(label)
        if key in jsons:
            findings.append(finding('DERIVATIVE_JSON_AMBIGUOUS', 'review', label,
                                    'Multiple JSON files claim the same derivative sidecar name.'))
        jsons.setdefault(key, (path, label))
        try:
            content = json.loads(path.read_text(encoding='utf-8'))
            metadata.setdefault(key, content)
        except (OSError, ValueError, UnicodeError) as error:
            findings.append(finding('DERIVATIVE_JSON_UNREADABLE', 'error', label,
                                    'JSON file cannot be read.', reason=str(error)))
    image_records = [record for record in records if record.get('is_image')]
    if not niftis and image_records:
        findings.append(finding('DERIVATIVE_NIFTI_MISSING', 'error', display,
                                'An image acquisition has no local NIfTI conversion.'))
    covered = set()
    try:
        import nibabel as nib
    except ImportError:
        if niftis:
            findings.append(finding('DERIVATIVE_DEPENDENCY_MISSING', 'not_assessed', display,
                                    'Install nibabel to validate NIfTI files.'))
        return findings
    for path, label in niftis:
        key = _pair_key(label)
        sidecar = metadata.get(key)
        if key not in jsons:
            findings.append(finding('DERIVATIVE_JSON_MISSING', 'error', label,
                                    'NIfTI conversion has no matching JSON sidecar.'))
        elif sidecar is not None and not isinstance(sidecar, dict):
            findings.append(finding('DERIVATIVE_JSON_INVALID', 'error', jsons[key][1],
                                    'A NIfTI JSON sidecar must contain an object.'))
            sidecar = None
        try:
            with _open_nifti(path, nib, temp_dir) as image:
                if not isinstance(image, (nib.Nifti1Image, nib.Nifti2Image)):
                    findings.append(finding('DERIVATIVE_MAPPING_UNASSESSED', 'not_assessed', label,
                                            'This derivative is not a scalar NIfTI image.'))
                    continue
                try:
                    sources, reason = _sources(image_records, sidecar or {})
                except (ValueError, TypeError) as error:
                    sources, reason = [], f'Invalid JSON source-identification metadata: {error}'
                if reason:
                    findings.append(finding('DERIVATIVE_SOURCE_UNASSESSED', 'not_assessed', label, reason))
                    continue
                covered.update(record.get('SeriesInstanceUID') for record in sources)
                if sidecar:
                    for field in ('SeriesNumber', 'Modality'):
                        values = {str(record[field]) for record in sources if record.get(field) is not None}
                        if sidecar.get(field) is not None and values and str(sidecar[field]) not in values:
                            findings.append(finding('DERIVATIVE_JSON_MISMATCH', 'error', jsons[key][1],
                                                    f'JSON {field} disagrees with the local source DICOMs.',
                                                    field=field, json_value=sidecar[field], source_values=sorted(values)))
                findings.extend(_compare(image, sources, label))
        except (OSError, ValueError, EOFError, KeyError, nib.filebasedimages.ImageFileError) as error:
            findings.append(finding('DERIVATIVE_NIFTI_UNREADABLE', 'error', label,
                                    'NIfTI file cannot be read.', reason=str(error)))
    uncovered = {record.get('SeriesInstanceUID') for record in image_records} - covered
    if niftis and uncovered:
        findings.append(finding('DERIVATIVE_SERIES_UNCOVERED', 'review', display,
                                'Some local image series have no identifiable NIfTI conversion.',
                                series_uids=sorted(str(uid) for uid in uncovered)))
    return findings
