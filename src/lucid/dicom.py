"""Read-only DICOM structure, pixel and embedded-header checks.

The embedded-header detector follows the bounded tag walk used in the Lucas
corruption investigation. A bare DICM byte coincidence is deliberately ignored.
"""
import hashlib
from functools import lru_cache
import io
import math
from pathlib import Path
import struct
import warnings

import pydicom
from pydicom.datadict import tag_for_keyword
from pydicom.errors import InvalidDicomError
from pydicom.multival import MultiValue
from pydicom.pixels.utils import get_expected_length
from pydicom.tag import Tag
from pydicom.uid import UID
from pydicom.valuerep import EXPLICIT_VR_LENGTH_32, STANDARD_VR

from .models import finding
from .fast_reader import read_dicom
from .metadata_cache import metadata_value


FIELDS = (
    'StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID', 'SOPClassUID',
    'SeriesNumber', 'SeriesDescription', 'InstanceNumber', 'Modality', 'PatientID', 'PatientName',
    'StudyID', 'StudyDate', 'Rows', 'Columns', 'ImagePositionPatient',
    'ImageOrientationPatient', 'PixelSpacing', 'SliceThickness',
    'SpacingBetweenSlices', 'NumberOfFrames', 'NumberOfSlices',
    'NumberOfTimeSlices', 'ImagesInAcquisition', 'AcquisitionNumber',
    'EchoNumbers', 'EchoTime', 'RepetitionTime', 'InversionTime', 'FlipAngle', 'InPlanePhaseEncodingDirection',
    'TemporalPositionIdentifier',
    'NumberOfTemporalPositions', 'CardiacNumberOfImages', 'MRAcquisitionType', 'ImageType', 'PhotometricInterpretation',
    'PixelRepresentation', 'BitsAllocated', 'BitsStored', 'HighBit',
    'SamplesPerPixel', 'RescaleSlope', 'RescaleIntercept', 'RescaleType',
    'Units', 'DiffusionBValue', 'AcquisitionTime', 'ContentTime', 'AcquisitionDateTime',
    'ProtocolName', 'SequenceName', 'ScanOptions', 'ReceiveCoilName', 'SeriesDate', 'SeriesTime', 'AcquisitionDate',
    'ContentDate', 'InstanceCreationDate', 'InstanceCreationTime', 'TimezoneOffsetFromUTC',
    'RectilinearPhaseEncodeReordering', 'ParallelReductionFactorOutOfPlane',
    'SeriesType', 'ImageIndex', 'NumberOfRRIntervals', 'NumberOfTimeSlots', 'FrameReferenceTime',
    'ConcatenationUID', 'InConcatenationNumber', 'Manufacturer', 'SoftwareVersions',
    'ReconstructionMethod', 'ReconstructionDiameter', 'ActualFrameDuration',
    'AttenuationCorrectionMethod', 'RandomsCorrectionMethod', 'ScatterCorrectionMethod',
    'CorrectedImage', 'DecayCorrection', 'DoseCalibrationFactor', 'DeadTimeFactor',
    'DecayFactor', 'FrameOfReferenceUID', 'ConvolutionKernel',
)
FIELD_TAGS = tuple((field, Tag(tag_for_keyword(field))) for field in FIELDS)
META_VR = {0: 'UL', 1: 'OB', 2: 'UI', 3: 'UI', 0x10: 'UI', 0x12: 'UI'}
IDENTITY_TAGS = {(8, 0x16): 'SOPClassUID', (8, 0x18): 'SOPInstanceUID',
                 (0x20, 0x0D): 'StudyInstanceUID', (0x20, 0x0E): 'SeriesInstanceUID'}
RAW_SOP_CLASSES = {'1.2.840.113619.4.30', '1.2.840.113619.4.120'}
BUFFERED_READ_LIMIT = 8 * 1024 * 1024


def _valid_uid(value):
    return bool(value) and _valid_uid_text(str(value))


@lru_cache(maxsize=4096)
def _valid_uid_text(value):
    # Study, series, class and transfer-syntax identifiers recur on every image.
    # Keep this bounded because SOP instance identifiers are generally unique.
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return UID(value).is_valid


def _json_value(value):
    if value is None:
        return None
    if isinstance(value, (MultiValue, list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, (int, float)):
        return value if not isinstance(value, float) or math.isfinite(value) else str(value)
    return str(value)


def _element(data, at, little=True, implicit=False):
    endian = '<' if little else '>'
    if at + 8 > len(data):
        raise ValueError('truncated element header')
    group, element = struct.unpack_from(endian + 'HH', data, at)
    if implicit:
        return group, element, None, struct.unpack_from(endian + 'I', data, at + 4)[0], at + 8
    vr = data[at + 4:at + 6].decode('ascii', errors='replace')
    if vr not in STANDARD_VR:
        raise ValueError('invalid value representation')
    if vr in EXPLICIT_VR_LENGTH_32:
        if at + 12 > len(data) or data[at + 6:at + 8] != b'\0\0':
            raise ValueError('invalid long element header')
        return group, element, vr, struct.unpack_from(endian + 'I', data, at + 8)[0], at + 12
    return group, element, vr, struct.unpack_from(endian + 'H', data, at + 6)[0], at + 8


def _meta(data, at):
    values, entries, errors = {}, [], []
    previous, declared_end = -1, None
    while at + 2 <= len(data) and data[at:at + 2] == b'\x02\0':
        try:
            _, tag, vr, length, start = _element(data, at)
        except ValueError as error:
            errors.append(str(error))
            break
        # A parsed, plausible file-meta element constitutes structure; two
        # coincidental group bytes alone do not.
        if vr == 'UN' or length == 0xFFFFFFFF or length % 2:
            errors.append('invalid file-meta length or VR')
            break
        entries.append({'tag': f'0002,{tag:04X}', 'VR': vr, 'length': length})
        if tag <= previous or (tag in META_VR and vr != META_VR[tag]):
            errors.append('unordered file meta or incorrect VR')
        previous = tag
        if start + length > len(data):
            errors.append('truncated file-meta value')
            break
        raw = data[start:start + length]
        if vr == 'UI':
            value = raw.rstrip(b'\0 ').decode('ascii', errors='replace')
            if not _valid_uid(value):
                errors.append('invalid file-meta UID')
        elif tag == 0 and length == 4:
            value = struct.unpack('<I', raw)[0]
            declared_end = start + 4 + value
        else:
            value = raw
        values[tag] = value
        at = start + length
    version = values.get(1, b'')
    complete = (not errors and all(tag in values for tag in META_VR)
                and declared_end == at and isinstance(version, bytes)
                and len(version) == 2 and bool(version[1] & 1))
    return values, at, entries, errors, complete


def _body_identifiers(data, at, syntax):
    """Walk the early donor dataset without losing IDs to later truncation."""
    identifiers = {}
    if str(syntax) == '1.2.840.10008.1.2.1.99':
        return identifiers
    while at < len(data):
        try:
            group, tag, vr, length, start = _element(
                data, at, syntax.is_little_endian, syntax.is_implicit_VR)
        except (ValueError, AttributeError):
            break
        if vr == 'SQ' or length == 0xFFFFFFFF or start + length > len(data):
            break
        if (group, tag) in IDENTITY_TAGS and (vr == 'UI' or vr is None):
            value = data[start:start + length].rstrip(b'\0 ').decode('ascii', errors='replace')
            if _valid_uid(value):
                identifiers[IDENTITY_TAGS[group, tag]] = value
        at = start + length
        if 'SOPClassUID' in identifiers and 'SOPInstanceUID' in identifiers:
            break
    return identifiers


def _nearby_identity(data, at):
    """Require a complete tagged identifier, not just UID-looking text."""
    region = data[max(0, at - 256):at + 65536]
    prefixes = {struct.pack(endian + 'HH', group, tag): endian
                for group, tag in IDENTITY_TAGS for endian in ('<', '>')}
    start = region.find(b'UI', 4)
    while start >= 0:
        endian = prefixes.get(region[start - 4:start])
        if endian is not None and start + 4 <= len(region):
            length = struct.unpack_from(endian + 'H', region, start + 2)[0]
            raw = region[start + 4:start + 4 + length]
            if 0 < length <= 64 and length % 2 == 0 and len(raw) == length:
                if _valid_uid(raw.rstrip(b'\0 ').decode('ascii', errors='replace')):
                    return True
        start = region.find(b'UI', start + 2)
    return False


def embedded_headers(pixels):
    """Return only structurally supported candidates; bare signatures vanish."""
    candidates, at = [], pixels.find(b'DICM')
    while at >= 0:
        # Bound each probe: no candidate requires retaining the rest of an image.
        probe = pixels[at:at + 1024 * 1024]
        values, body_at, entries, errors, complete = _meta(probe, 4)
        if entries or _nearby_identity(pixels, at):
            candidate = {'pixel_byte_offset': at, 'classification': 'partial_header',
                         'meta_elements': entries, 'meta_errors': errors}
            if complete:
                syntax = UID(values[0x10])
                candidate['transfer_syntax_uid'] = str(syntax)
                if syntax.is_transfer_syntax:
                    identifiers = _body_identifiers(probe, body_at, syntax)
                    candidate['donor_identifiers'] = identifiers
                    if (identifiers.get('SOPClassUID') == values[2]
                            and identifiers.get('SOPInstanceUID') == values[3]):
                        candidate['classification'] = 'confirmed_header'
            candidates.append(candidate)
        at = pixels.find(b'DICM', at + 4)
    return candidates


def _hash_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _private_block(ds, group, creator, metadata_cache=None):
    # Decode all creator slots, in tag order, just as private_creators does.
    # Looking up their fixed range avoids repeatedly slicing the entire dataset.
    start = group << 16
    tags = [tag for tag in range(start + 0x10, start + 0x100) if tag in ds._dict]
    for tag in tags:
        element = ds._dict[tag]
        if element.is_raw and element.value is None:
            # Dataset slicing reads deferred creators before converting other
            # slots. Preserve that warning order, including the report's limit.
            return ds.private_block(group, creator) if creator in ds.private_creators(group) else None
    creators = [(tag, metadata_cache.value(ds, tag) if metadata_cache is not None else ds[tag].value)
                for tag in tags]
    element = next((tag & 0xFFFF for tag, value in creators if value == creator), None)
    if element is None:
        return None
    key = (group, creator)
    if key not in ds._private_blocks:
        ds._private_blocks[key] = pydicom.dataset.PrivateBlock(key, ds, element)
    return ds._private_blocks[key]


def _private_metadata(ds, record, metadata_cache=None):
    elements = ds._dict

    def value(tag):
        if not isinstance(tag, int):
            tag = (tag[0] << 16) | tag[1]
        element = elements.get(tag)
        if element is None:
            return None
        if element.is_raw and metadata_cache is not None:
            return metadata_cache.value(ds, tag)
        return (ds[tag] if element.is_raw else element).value

    if str(record.get('Modality', '')).upper() == 'PT':
        creator = 'GEMS_PETD_01'
        block = _private_block(ds, 0x09, creator, metadata_cache)
        protocol_tag = block.get_tag(0xE4) if block else (0x09, 0x10E4)
        record['GE_reconstruction_protocol_creator'] = creator if block else _json_value(value((0x09, 0x10)))
        record['GE_reconstruction_protocol_present'] = protocol_tag in ds
        if block:
            if value(protocol_tag) is not None:
                record['GE_reconstruction_protocol'] = _json_value(value(protocol_tag))
            for name, offset in {
                'iterations': 0xB2, 'subsets': 0xB3, 'reconstruction_fov_cm': 0xB4,
                'post_filter': 0xBA, 'post_filter_parameter': 0xBB,
                'z_filter': 0xDB, 'z_filter_parameter': 0xDC,
                '3d_filter': 0xEA, '3d_filter_cutoff': 0xEB, '3d_filter_order': 0xEC,
                'scan_datetime': 0x0D, 'acquisition_start': 0x6C,
                'acquisition_delay_s': 0x6B, 'frame_duration_s': 0x6D,
                'mrac_shift_left_mm': 0xE5, 'mrac_shift_posterior_mm': 0xE6,
                'mrac_shift_superior_mm': 0xE7, 'wellcounter_calibration_uid': 0x96,
                'normalization_calibration_uid': 0x98, 'regularization_method': 0xBC,
                'regularization_parameter': 0xBD,
            }.items():
                raw = value(block.get_tag(offset))
                if raw is not None:
                    record['GE_pet_' + name] = _json_value(raw)
        block = _private_block(ds, 0x23, creator, metadata_cache)
        record['GE_pet_creator_group_0023'] = creator if block else _json_value(value((0x23, 0x10)))
        if block:
            tag = block.get_tag(0x31)
            if tag in ds:
                record['GE_pet_truncation_completion'] = _json_value(ds[tag].value) if ds[tag].value is not None else None
                record['GE_pet_truncation_completion_vr'] = ds[tag].VR
            for name, sequence, key_offset, indicator_offset in (
                ('mrac_acquisition_types', 0x40, 0x41, 0x42),
                ('mrac_segmentation_types', 0x58, 0x59, 0x5A),
            ):
                element = ds.get(block.get_tag(sequence))
                if element is None or element.VR != 'SQ' or element.value is None:
                    continue
                items = element.value
                decoded = []
                for item in items:
                    child = _private_block(item, 0x23, creator, metadata_cache)
                    if child is None:
                        continue
                    fields = {}
                    for field, offset in (('key', key_offset), ('indicator', indicator_offset)):
                        raw = item.get(child.get_tag(offset))
                        fields[field] = _json_value(raw.value) if raw is not None and raw.value is not None else None
                    decoded.append(fields)
                if decoded or not items:
                    record['GE_pet_' + name] = decoded
    elif value((0x09, 0x10)) == 'GEMS_PETD_01' and value((0x09, 0x10E4)) is not None:
        record['GE_reconstruction_protocol'] = _json_value(value((0x09, 0x10E4)))
    if value((0x43, 0x10)) == 'GEMS_PARM_01' and value((0x43, 0x10B6)) is not None:
        # GE's multiband LO array puts the factor in its first component,
        # matching dcm2niix's kMultiBandGE interpretation.
        raw = value((0x43, 0x10B6))
        first = raw[0] if isinstance(raw, (list, tuple, MultiValue)) and raw else str(raw).split('\\')[0]
        try:
            factor = float(first)
            if math.isfinite(factor) and factor >= 1 and factor.is_integer():
                record['GE_multiband_factor'] = int(factor)
        except (TypeError, ValueError):
            pass

    # Checked against the original GE headers. LocationsInAcquisition is a
    # spatial count and must not be mistaken for the planned image total.
    if value((0x25, 0x10)) == 'GEMS_SERS_01' and value((0x25, 0x1007)) is not None:
        record['GE_images_in_series'] = _json_value(value((0x25, 0x1007)))
    if value((0x21, 0x10)) == 'GEMS_RELA_01' and value((0x21, 0x104F)) is not None:
        record['GE_locations_in_acquisition'] = _json_value(value((0x21, 0x104F)))
    if value((0x19, 0x10)) == 'GEMS_ACQU_01' and value((0x19, 0x10F2)) is not None:
        record['GE_fast_phases'] = _json_value(value((0x19, 0x10F2)))
    if value((0x19, 0x10)) == 'GEMS_ACQU_01' and value((0x19, 0x107E)) is not None:
        record['GE_num_echoes'] = _json_value(value((0x19, 0x107E)))
    # GE complex-image components, diffusion prescriptions and ASL output passes.
    # Tag meanings follow dcm2niix console/nii_dicom.cpp and GE/README.md.
    for creator, group, fields in (
        ('GEMS_ACQU_01', 0x19, {'GE_diffusion_b0_volumes': 0x10DF, 'GE_diffusion_directions': 0x10E0,
                               'GE_cardiac_phase': 0x10D7, 'GE_pulse_sequence': 0x109C,
                               'GE_CV4': 0x10AB, 'GE_CV5': 0x10AC,
                               'GE_CV6': 0x10AD, 'GE_CV7': 0x10AE}),
        ('GEMS_RELA_01', 0x21, {'GE_diffusion_type': 0x105A}),
        ('GEMS_SERS_01', 0x25, {'GE_number_of_acquisitions': 0x1011}),
        ('GEMS_PARM_01', 0x43, {'GE_complex_component': 0x102F,
                               'GE_vas_collapse': 0x1030, 'GE_asl_technique': 0x10A3,
                               'GE_asl_technique_description': 0x10A4, 'GE_label_duration_ms': 0x10A5}),
    ):
        if value((group, 0x10)) == creator:
            for name, element in fields.items():
                if value((group, element)) is not None:
                    record[name] = _json_value(value((group, element)))
    if value((0x43, 0x10)) == 'GEMS_PARM_01' and value((0x43, 0x1039)) is not None:
        bvalues = value((0x43, 0x1039))
        try:
            record['GE_bvalue'] = float(bvalues[0] if isinstance(bvalues, (list, MultiValue)) else bvalues) % 1e9
        except (TypeError, ValueError):
            pass
    gradient_tags = [(0x19, tag) for tag in (0x10BB, 0x10BC, 0x10BD)]
    if value((0x19, 0x10)) == 'GEMS_ACQU_01' and all(tag in ds for tag in gradient_tags):
        try:
            record['GE_gradient'] = [float(value(tag)) for tag in gradient_tags]
        except (TypeError, ValueError):
            pass


def inspect_dicom(path, display_path=None, *, metadata_cache=None):
    """Inspect one materialized DICOM and return JSON-safe metadata/findings."""
    path = Path(path)
    display_path = str(display_path or path)
    findings = []
    record = {'path': display_path, 'local_path': str(path), 'is_image': False,
              'expected_count': None, 'expected_count_source': None}
    try:
        before = path.stat()
        if before.st_size == 0:
            return None, [finding('empty_file', 'error', display_path, 'DICOM file is empty.')]
        # Ordinary image objects fit comfortably in a bounded read. Parsing their
        # buffer avoids thousands of file seeks/tells and a second read for SHA256.
        # Large multiframe/raw objects retain deferred, file-backed reads.
        source = io.BytesIO(path.read_bytes()) if before.st_size <= BUFFERED_READ_LIMIT else path
        with warnings.catch_warnings(record=True) as notices:
            warnings.simplefilter('always')
            try:
                ds = read_dicom(source, defer_size=1024 * 1024)
            except InvalidDicomError:
                if isinstance(source, io.BytesIO):
                    source.seek(0)
                ds = read_dicom(source, force=True, defer_size=1024 * 1024)
                if not (_valid_uid(getattr(ds, 'SOPClassUID', ''))
                        and _valid_uid(getattr(ds, 'SOPInstanceUID', ''))):
                    raise InvalidDicomError('No recognizable DICOM identifiers or Part-10 file header.')
            syntax_value = str(getattr(ds.file_meta, 'TransferSyntaxUID', ''))
            # The file offsets for a deflated dataset refer to its inflated
            # stream, so comparing those with compressed file size is invalid.
            if syntax_value != '1.2.840.10008.1.2.1.99':
                # Inspect the stored raw elements directly: converting or reading
                # deferred values is unnecessary for their declared file extent.
                for tag, element in ds._dict.items():
                    if (getattr(element, 'is_raw', False) and element.length != 0xFFFFFFFF
                            and element.value_tell + element.length > before.st_size):
                        findings.append(finding('truncated_dicom_value', 'error', display_path,
                                                'Declared DICOM value extends beyond the file.',
                                                tag=str(tag), declared_bytes=element.length,
                                                available_bytes=max(0, before.st_size - element.value_tell)))
            if metadata_cache is None:
                record.update({field: _json_value(metadata_value(ds, tag) if tag in (0x00181020, 0x0008103E) else ds[tag].value)
                               for field, tag in FIELD_TAGS if tag in ds._dict})
            else:
                record.update(metadata_cache.fields(ds, FIELD_TAGS, _json_value))
            record['has_per_frame_functional_groups'] = 'PerFrameFunctionalGroupsSequence' in ds
            record['file_sha256'] = (hashlib.sha256(source.getbuffer()).hexdigest()
                                     if isinstance(source, io.BytesIO) else _hash_file(path))
            record['size'] = before.st_size
            record['transfer_syntax_uid'] = syntax_value
            _private_metadata(ds, record, metadata_cache)
            modality = str(getattr(ds, 'Modality', '')).upper()
            if modality == 'PT':
                sequence = ds.get((0x54, 0x16))
                if sequence is not None and sequence.VR == 'SQ':
                    information = []
                    for item in sequence.value or []:
                        values = {field: _json_value(item.get(field)) for field in (
                            'RadiopharmaceuticalStartTime', 'RadiopharmaceuticalStartDateTime',
                            'Radiopharmaceutical') if field in item}
                        codes = item.get((0x54, 0x304))
                        if codes is not None and codes.VR == 'SQ':
                            values['RadiopharmaceuticalCodeSequence'] = [
                                {field: _json_value(code.get(field)) for field in (
                                    'CodeMeaning', 'CodeValue', 'CodingSchemeDesignator') if field in code}
                                for code in codes.value or []]
                        information.append(values)
                    record['RadiopharmaceuticalInformationSequence'] = information
            sop_class = str(getattr(ds, 'SOPClassUID', ''))
            record['is_raw'] = sop_class in RAW_SOP_CLASSES or modality.startswith('GEMS PET')
            if not str(getattr(ds, 'Modality', '') or '').strip():
                findings.append(finding('missing_modality', 'error', display_path,
                                        'Modality is missing or empty; modality-dependent checks cannot be completed.'))
            for field in ('SOPClassUID', 'SOPInstanceUID', 'StudyInstanceUID', 'SeriesInstanceUID'):
                if not _valid_uid(record.get(field, '')):
                    findings.append(finding('invalid_dicom_identifier', 'error', display_path,
                                            'Required DICOM identifier is missing or invalid.', field=field))
            pixel_tag = next((tag for tag in (0x7FE00010, 0x7FE00008, 0x7FE00009) if tag in ds), None)
            if pixel_tag is None:
                if not record['is_raw']:
                    findings.append(finding('missing_pixel_data', 'error', display_path,
                                            'Image dataset has no PixelData; it is not a recognized PET raw object.'))
            else:
                record['is_image'] = True
                pixels = ds[pixel_tag].value
                record['pixel_sha256'] = hashlib.sha256(pixels).hexdigest()
                record['pixel_bytes'] = len(pixels)
                record['pixel_element'] = str(ds[pixel_tag].tag)
                candidates = embedded_headers(pixels)
                for candidate in candidates:
                    confirmed = candidate['classification'] == 'confirmed_header'
                    findings.append(finding('embedded_dicom_header' if confirmed else 'partial_embedded_header',
                                            'error' if confirmed else 'review', display_path,
                                            'Coherent DICOM header found inside PixelData.' if confirmed else
                                            'Partial DICOM header structure found inside PixelData.',
                                            location='stored_pixel_data', **candidate))
                try:
                    syntax = UID(syntax_value)
                    compressed = syntax.is_compressed
                    record['compressed'] = compressed
                except ValueError:
                    compressed = None
                if compressed is False:
                    try:
                        expected = get_expected_length(ds)
                        record['expected_pixel_bytes'] = expected
                        if len(pixels) not in {expected, expected + expected % 2}:
                            findings.append(finding('pixel_length_mismatch', 'error', display_path,
                                                    'PixelData length disagrees with image dimensions and encoding.',
                                                    actual_bytes=len(pixels), expected_bytes=expected))
                    except (AttributeError, TypeError, ValueError) as error:
                        findings.append(finding('invalid_pixel_metadata', 'error', display_path,
                                                'Cannot establish expected pixel length.', error=str(error)))
                if compressed is None:
                    findings.append(finding('unsupported_transfer_syntax', 'not_assessed', display_path,
                                            'Pixel decoding requires a recognized transfer syntax.',
                                            transfer_syntax_uid=syntax_value))
                else:
                    try:
                        array = ds.pixel_array
                        canonical = array.astype(array.dtype.newbyteorder('<'), copy=False)
                        # Hash contiguous samples through their buffer without a
                        # second image-sized allocation. Preserve C order otherwise.
                        samples = canonical if canonical.flags.c_contiguous else canonical.tobytes()
                        record['decoded_pixel_sha256'] = hashlib.sha256(samples).hexdigest()
                        record['decoded_shape'] = list(array.shape)
                        if compressed:
                            for candidate in embedded_headers(array.tobytes()):
                                confirmed = candidate['classification'] == 'confirmed_header'
                                findings.append(finding('embedded_dicom_header' if confirmed else 'partial_embedded_header',
                                                        'error' if confirmed else 'review', display_path,
                                                        'DICOM header structure found in decoded pixel samples.',
                                                        location='decoded_pixel_data', **candidate))
                    except (ImportError, NotImplementedError, RuntimeError) as error:
                        message = str(error)
                        unsupported = (isinstance(error, (ImportError, NotImplementedError))
                                       or 'dependencies' in message.lower() or 'plugins' in message.lower())
                        findings.append(finding('pixel_decoding_unavailable' if unsupported else 'pixel_decode_error',
                                                'not_assessed' if unsupported else 'error', display_path,
                                                'Pixel decoding was unavailable.' if unsupported else 'Pixel decoding failed.',
                                                error=message))
                    except Exception as error:
                        findings.append(finding('pixel_decode_error', 'error', display_path,
                                                'Pixel decoding failed.', error=str(error)))
            if notices:
                findings.append(finding('dicom_parser_warning', 'review', display_path,
                                        'DICOM reader emitted warnings.',
                                        warnings=list(dict.fromkeys(str(item.message) for item in notices))[:10]))
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            findings.append(finding('file_changed_during_validation', 'not_assessed', display_path,
                                    'File changed while validation was running.'))
    except Exception as error:
        findings.append(finding('dicom_read_error', 'error', display_path,
                                'Cannot read the DICOM dataset.', error_type=type(error).__name__, error=str(error)))
        if 'SOPInstanceUID' not in record:
            return None, findings
    return record, findings
