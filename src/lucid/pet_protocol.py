"""Verify the lab's prescribed manual PET reconstruction settings."""
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache
import json
import math
import re

from .completeness import _geometry
from .models import finding
from .policy import automatic_pet_completeness_exemption, pet_dynamic_family, pet_static_family


PET_PROTOCOL_PROFILES = {
    'scan_dynamic': {'method': 'VPHD', 'matrix': 192, 'fov_mm': 256.0,
                     'iterations': 4, 'subsets': 16, 'post_filter_parameter': 0.0,
                     'z_filter': 'NONE'},
    'i3_dynamic': {'method': 'VPFX-S', 'matrix': 256, 'fov_mm': 300.0,
                   'iterations': 3, 'subsets': 28, 'post_filter_parameter': 4.0,
                   'z_filter': 'STANDARD'},
    'static': {'method': 'VPFX-S', 'matrix': 256, 'fov_mm': 300.0,
               'iterations': 3, 'subsets': 28, 'post_filter_parameter': 4.0,
               'z_filter': 'STANDARD'},
}

LIMITATIONS = [
    'The intended full source late-phase interval cannot be established from the reconstruction\'s own declared frame count alone.',
    'Output metadata cannot establish console button order, Replay selection, the GUI phase-group count or selection of the non-MOCO input LST.',
    'Calibration identifiers and applied corrections do not establish the GUI Default-versus-Others choice, calibration-file validity or calibration quality.',
    'Recorded ZTE attenuation settings do not establish correct attenuation-map segmentation, source-image selection or anatomical alignment.',
]

_INJECTION_FIELDS = {
    'injection_start_time_present': ('RadiopharmaceuticalStartTime', '(0018,1072)', 'injection start time'),
    'injection_start_datetime_present': ('RadiopharmaceuticalStartDateTime', '(0018,1078)', 'injection start datetime'),
}


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _text(value):
    return value.strip().upper() if isinstance(value, str) and value.strip() else None


def _same(value, expected, tolerance=1e-4):
    number = _number(value)
    return None if number is None else math.isclose(number, expected, rel_tol=1e-6, abs_tol=tolerance)


def _integer_same(value, expected):
    number = _number(value)
    return None if number is None or not number.is_integer() else number == expected


def _code_same(value, expected):
    number = _number(value)
    return None if number is None else number == expected


def _safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    return value


def _value_key(value):
    """Keep predicate inputs distinct even when their JSON evidence is equal."""
    kind = type(value)
    if kind in (str, int, bool, type(None)):
        return kind, value
    if kind is float:
        return kind, value.hex()
    if kind in (list, tuple):
        return kind, tuple(_value_key(item) for item in value)
    if kind is dict:
        return kind, tuple((_value_key(key), _value_key(item)) for key, item in value.items())
    return kind, id(value)


def _evidence(records, fields, cache=None):
    cache = {} if cache is None else cache
    result = {}
    for key in fields:
        if key not in cache:
            groups, identifiers, missing = {}, [], 0
            for record in records:
                value = record.get(key)
                signature = (key in record, _value_key(value))
                if signature not in groups:
                    groups[signature] = [len(groups), value, 0]
                group = groups[signature]
                group[2] += 1
                identifiers.append(group[0])
                missing += value is None
            values = Counter()
            for _, value, count in groups.values():
                values[json.dumps(_safe(value), sort_keys=True, default=str)] += count
            cache[key] = (identifiers, {
                'values': [{'value': json.loads(value), 'images': count}
                           for value, count in values.most_common(12)],
                'distinct_values': len(values), 'missing_images': missing})
        result[key] = cache[key][1]
    return result


def _injection_field_evidence(records, key, tag):
    """Count each child's failures per image, retaining only actual text values.

    Missing, blank and invalid-type counts can overlap across sequence items;
    ``nonconforming_images`` counts each failing image once.
    """
    counts, values = Counter(), Counter()
    for record in records:
        items = record.get('RadiopharmaceuticalInformationSequence')
        failures, recorded = set(), set()
        if not isinstance(items, list) or not items:
            failures.add('missing')
        else:
            for item in items:
                if not isinstance(item, dict) or key not in item:
                    failures.add('missing')
                elif item[key] is None or isinstance(item[key], str) and not item[key].strip(' \t\r\n\0'):
                    failures.add('blank')
                elif not isinstance(item[key], str):
                    failures.add('invalid_type')
                else:
                    recorded.add(item[key])
        counts.update(failures)
        counts['nonconforming'] += bool(failures)
        values.update(sorted(recorded))
    return {key: {'tag': tag,
                  'required_location': 'RadiopharmaceuticalInformationSequence (0054,0016) item',
                  'values': [{'value': value, 'images': count} for value, count in values.most_common(12)],
                  'distinct_values': len(values), 'total_images': len(records),
                  'missing_images': counts['missing'], 'blank_images': counts['blank'],
                  'invalid_type_images': counts['invalid_type'],
                  'nonconforming_images': counts['nonconforming']}}


def _head_acquisition_covered_by_segmentation(checks):
    """Consolidate only linked uncertainty after a definitive whole-series failure."""
    acquisition = next((item for item in checks if item['id'] == 'head_attenuation_acquisition'), None)
    segmentation = next((item for item in checks if item['id'] == 'head_attenuation_segmentation'), None)
    if not acquisition or not segmentation:
        return False
    images = segmentation.get('mismatching_images', 0)
    return (acquisition['status'] == 'not_assessed' and acquisition.get('unassessed_images', 0) > 0
            and segmentation['status'] == 'failed' and images > 0
            and segmentation.get('matching_images', 0) == segmentation.get('unassessed_images', 0) == 0
            and sum(acquisition.get(key, 0) for key in ('matching_images', 'mismatching_images', 'unassessed_images')) == images)


def _static_delay_covered_by_injection(checks):
    """Consolidate timing uncertainty only when its injection anchor is missing."""
    timing = next((item for item in checks if item['id'] == 'pre_frame_delay'), None)
    injection = next((item for item in checks if item['id'] == 'injection_start_datetime_present'), None)
    if not timing or not injection:
        return False
    images = timing.get('unassessed_images', 0)
    anchor = injection.get('evidence', {}).get('RadiopharmaceuticalStartDateTime', {})
    if (timing['status'] != 'not_assessed' or images <= 0
            or timing.get('matching_images') != 0 or timing.get('mismatching_images') != 0
            or injection['status'] != 'failed' or injection.get('mismatching_images') != images
            or injection.get('matching_images') != 0 or injection.get('unassessed_images') != 0
            or anchor.get('total_images') != images or anchor.get('nonconforming_images') != images
            or anchor.get('values') != []):
        return False
    values = []
    for field in ('GE_pet_acquisition_delay_s', 'GE_pet_scan_datetime', 'GE_pet_acquisition_start'):
        evidence = timing.get('evidence', {}).get(field, {})
        observed = evidence.get('values', [])
        if (evidence.get('distinct_values') != 1 or evidence.get('missing_images') != 0
                or len(observed) != 1 or observed[0].get('images') != images):
            return False
        values.append(observed[0].get('value'))
    delay, scan, start = _number(values[0]), _full_timestamp(values[1]), _full_timestamp(values[2])
    return (delay is not None and delay >= 0 and scan is not None and start is not None
            and (scan.utcoffset() is None) == (start.utcoffset() is None)
            and math.isclose((start - scan).total_seconds(), delay, rel_tol=0, abs_tol=1))


def _protocol_findings(path, profile, checks):
    """Separate metadata and setting failures, retaining independent uncertainty."""
    injection = [item for item in checks if item['status'] == 'failed' and item['id'] in _INJECTION_FIELDS]
    failed = [item for item in checks if item['status'] == 'failed' and item['id'] not in _INJECTION_FIELDS]
    acquisition_covered = _head_acquisition_covered_by_segmentation(checks)
    delay_covered = profile == 'static' and _static_delay_covered_by_injection(checks)
    unavailable = [item for item in checks if item['status'] == 'not_assessed'
                   and not (acquisition_covered and item['id'] == 'head_attenuation_acquisition')
                   and not (delay_covered and item['id'] == 'pre_frame_delay')]
    result = []
    if injection:
        fields = [_INJECTION_FIELDS[item['id']] for item in injection]
        result.append(finding('pet_injection_metadata_missing', 'error', path,
                              'Missing PET injection metadata: '
                              + ', '.join(f'{label} {tag}' for _, tag, label in fields) + '.',
                              profile=profile, checks=injection))
    if failed:
        result.append(finding('pet_reconstruction_protocol_mismatch', 'error', path,
                              'Manual PET reconstruction settings differ from the required protocol: '
                              + ', '.join(item['id'].replace('_', ' ') for item in failed) + '.',
                              profile=profile, checks=failed))
    if unavailable:
        result.append(finding('pet_reconstruction_protocol_unavailable', 'not_assessed', path,
                              'Required manual PET reconstruction settings could not be established: '
                              + ', '.join(item['id'].replace('_', ' ') for item in unavailable) + '.',
                              profile=profile, checks=unavailable))
    return result


def _combine(values):
    return False if False in values else None if None in values else True


def _flags(record):
    value = record.get('CorrectedImage')
    if isinstance(value, str):
        value = value.split('\\')
    if not isinstance(value, (tuple, list)) or not value:
        return None
    flags = {_text(item.strip(' \t\r\n\0')) if isinstance(item, str) else None for item in value}
    return flags if flags - {None} else None


def _correction(record, flag):
    flags = _flags(record)
    requested = {flag} if isinstance(flag, str) else flag
    if flags is None:
        return None
    return True if flags & requested else None if None in flags else False


@lru_cache(maxsize=512)
def _parse_timestamp(value, allow_offset=False):
    suffix = '%z' if allow_offset and len(value) >= 19 and value[-5] in '+-' and value[-4:].isdigit() else ''
    try:
        return datetime.strptime(value, ('%Y%m%d%H%M%S.%f' if '.' in value else '%Y%m%d%H%M%S') + suffix)
    except ValueError:
        return None


def _timestamp(record):
    value = record.get('AcquisitionDateTime')
    if value:
        return _parse_timestamp(str(value), True)
    date, time = record.get('AcquisitionDate'), record.get('AcquisitionTime')
    if not date or not time:
        return None
    return _parse_timestamp(str(date) + str(time))


def _full_timestamp(value):
    if not isinstance(value, str) or re.fullmatch(r'[0-9]{14}(?:\.[0-9]{1,6})?(?:[+-][0-9]{4})?', value) is None:
        return None
    return _parse_timestamp(value, True)


def _injection_timestamp(record):
    items = record.get('RadiopharmaceuticalInformationSequence')
    if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
        return None
    timestamps = [_full_timestamp(item.get('RadiopharmaceuticalStartDateTime')) for item in items]
    first = timestamps[0]
    return first if first is not None and all(value == first for value in timestamps) else None


def _frame_groups(images):
    slices = {_number(record.get('NumberOfSlices')) for record in images}
    if len(slices) != 1 or None in slices:
        return None
    slices = next(iter(slices))
    indices = [_number(record.get('ImageIndex')) for record in images]
    if (slices != 89 or any(index is None or index < 1 or not index.is_integer()
                                                  for index in indices)
            or len(set(indices)) != len(indices)):
        return None
    groups = defaultdict(list)
    for record, index in zip(images, indices):
        groups[int(index - 1) // int(slices)].append(record)
    return int(slices), groups


def check_pet_protocol(records, path):
    """Infer a blank manual description only from one fully verified profile."""
    images = [record for record in records if record.get('is_image')]
    if not images or not all(
            (record.get('SeriesDescription') is None
             or isinstance(record.get('SeriesDescription'), str)
             and not record['SeriesDescription'].strip())
            and _text(record.get('Modality')) == 'PT'
            and str(record.get('Manufacturer', '')).upper().startswith('GE ')
            and record.get('GE_reconstruction_protocol_creator') == 'GEMS_PETD_01'
            and (record.get('GE_reconstruction_protocol') is None
                 or isinstance(record.get('GE_reconstruction_protocol'), str)
                 and not record['GE_reconstruction_protocol'].strip()) for record in images):
        return _check_pet_protocol(records, path)
    matches, profiles = [], []
    for family in PET_PROTOCOL_PROFILES:
        findings, assessment = _check_pet_protocol(records, path, family=family)
        profiles.append({'profile': family, 'status': assessment['status'],
                         'nonpassing_checks': [check['id'] for check in assessment['checks']
                                               if check['status'] not in {'passed', 'not_applicable'}]})
        if not findings and assessment['status'] == 'passed':
            matches.append(assessment)
    if len(matches) != 1:
        return _check_pet_protocol(records, path)
    assessment, = matches
    assessment['profile_inference'] = {
        'basis': 'unique_supported_profile_from_reconstruction_settings',
        'profile': assessment['profile'],
        'original_series_description': _evidence(images, ('SeriesDescription',))['SeriesDescription'],
        'candidate_profiles': profiles}
    return [], assessment


def _check_pet_protocol(records, path, *, family=None):
    """Return protocol findings and an explicit per-setting assessment.

    Completeness remains a separate check. A missing image does not become a
    second protocol error just because its spatial plane is absent.
    """
    images = [record for record in records if record.get('is_image')]
    assessment = {'status': 'not_applicable', 'profile': None, 'checks': [], 'limitations': []}
    descriptions = {str(record.get('SeriesDescription', '')) for record in images}
    names = {pet_dynamic_family(name) or pet_static_family(name) for name in descriptions}
    if family is not None:
        names = {family}
    if not images or not names & PET_PROTOCOL_PROFILES.keys() or not any(
            _text(record.get('Modality')) == 'PT' for record in images):
        return [], assessment
    assessment['limitations'] = list(LIMITATIONS)
    checks = assessment['checks']
    evidence_cache = {}

    def check(name, expected, fields, predicate):
        evidence = _evidence(images, fields, evidence_cache)
        identifiers = [evidence_cache[key][0] for key in fields]
        groups = {}
        for index, record in enumerate(images):
            signature = tuple(values[index] for values in identifiers)
            if signature not in groups:
                groups[signature] = [record, 0]
            groups[signature][1] += 1
        counts = Counter()
        for record, count in groups.values():
            counts[predicate(record)] += count
        status = 'failed' if counts[False] else 'not_assessed' if counts[None] else 'passed'
        item = {'id': name, 'status': status, 'expected': expected,
                'matching_images': counts[True],
                'mismatching_images': counts[False],
                'unassessed_images': counts[None],
                'evidence': evidence}
        checks.append(item)
        return item

    verified = all(_text(record.get('Modality')) == 'PT'
                   and str(record.get('Manufacturer', '')).upper().startswith('GE ')
                   and record.get('GE_reconstruction_protocol_creator') == 'GEMS_PETD_01' for record in images)
    empty_protocol = all(record.get('GE_reconstruction_protocol') is None
                         or isinstance(record.get('GE_reconstruction_protocol'), str)
                         and not record['GE_reconstruction_protocol'].strip() for record in images)
    static_protocols = [record.get('GE_reconstruction_protocol') for record in images] if names == {'static'} else []
    automatic_static = (bool(static_protocols)
                        and all(isinstance(value, str) and value.strip() for value in static_protocols)
                        and len({value.strip() for value in static_protocols}) == 1)
    if verified and (automatic_pet_completeness_exemption(images) or automatic_static):
        assessment['reason'] = 'automatic_pet_reconstruction'
        assessment['limitations'] = []
        return [], assessment
    if not verified or not empty_protocol or len(names) != 1 or None in names:
        checks.append({'id': 'manual_classification', 'status': 'not_assessed',
                       'expected': 'One supported GE PT reconstruction family with a verified private creator and unfilled reconstruction protocol.',
                       'evidence': _evidence(images, ('Modality', 'Manufacturer', 'SeriesDescription',
                                                     'GE_reconstruction_protocol_creator', 'GE_reconstruction_protocol'))})
    elif any(_number(record.get('NumberOfFrames', 1)) != 1 or record.get('has_per_frame_functional_groups')
             or record.get('ConcatenationUID') for record in images):
        checks.append({'id': 'classic_single_frame', 'status': 'not_assessed',
                       'expected': 'Supported classic single-frame PET objects.',
                       'evidence': _evidence(images, ('NumberOfFrames', 'ConcatenationUID'))})
    else:
        family = next(iter(names))
        is_static = family == 'static'
        frame_seconds = 1200 if is_static else 300
        assessment['profile'] = family
        profile = PET_PROTOCOL_PROFILES[family]
        assessment['expected_settings'] = {**profile, 'slices_per_volume': 89,
                                          'frame_duration_s': frame_seconds,
                                          'pre_frame_delay_s': 'Nonnegative; source PET start plus delay is at least 90 minutes after recorded injection.' if is_static else 0}
        if is_static:
            assessment['expected_settings']['volumes'] = 1
            assessment['limitations'].append(
                'Post-injection timing uses the recorded DICOM injection datetime; its accuracy is not independently confirmed against REDCap. The static start has a 90-minute minimum with no upper cutoff.')

        def injection_present(record, key):
            items = record.get('RadiopharmaceuticalInformationSequence')
            return (isinstance(items, list) and bool(items)
                    and all(isinstance(item, dict) and isinstance(item.get(key), str)
                            and bool(item[key].strip(' \t\r\n\0')) for item in items))

        for name, (key, tag, _) in _INJECTION_FIELDS.items():
            item = check(name, f'Nonblank {key} {tag} in RadiopharmaceuticalInformationSequence (0054,0016).',
                         ('RadiopharmaceuticalInformationSequence',),
                         lambda r, k=key: injection_present(r, k))
            item['evidence'] = _injection_field_evidence(images, key, tag)

        def reconstruction_method(record):
            method = _text(record.get('ReconstructionMethod'))
            if method == 'VPFXS':
                method = 'VPFX-S'
            return None if method not in {'VPFX', 'VPFX-S', 'VPHD', 'VPHD-S'} else method == profile['method']

        check('reconstruction_method', profile['method'], ('ReconstructionMethod',), reconstruction_method)
        check('matrix', [profile['matrix']] * 2, ('Rows', 'Columns'),
              lambda r: _combine([_integer_same(r.get(key), profile['matrix']) for key in ('Rows', 'Columns')]))

        def fov(record):
            values = []
            for key, scale in (('ReconstructionDiameter', 1), ('GE_pet_reconstruction_fov_cm', 10)):
                if key in record:
                    number = _number(record[key])
                    values.append(None if number is None else _same(number * scale, profile['fov_mm'], .02))
            spacing = record.get('PixelSpacing')
            if spacing is not None:
                if not isinstance(spacing, (tuple, list)) or len(spacing) != 2:
                    values.append(None)
                else:
                    for key, step in zip(('Rows', 'Columns'), spacing):
                        number, step = _number(record.get(key)), _number(step)
                        values.append(None if number is None or step is None
                                      else _same(number * step, profile['fov_mm'], .02))
            return _combine(values) if values else None

        check('reconstruction_fov_mm', profile['fov_mm'],
              ('ReconstructionDiameter', 'GE_pet_reconstruction_fov_cm', 'Rows', 'Columns', 'PixelSpacing'), fov)
        for name, key, expected in (
                ('iterations', 'GE_pet_iterations', profile['iterations']),
                ('subsets', 'GE_pet_subsets', profile['subsets']),
                ('declared_slices_per_volume', 'NumberOfSlices', 89)):
            check(name, expected, (key,), lambda r, k=key, e=expected: _integer_same(r.get(k), e))
        check('post_filter_parameter', profile['post_filter_parameter'], ('GE_pet_post_filter_parameter',),
              lambda r: _same(r.get('GE_pet_post_filter_parameter'), profile['post_filter_parameter']))

        if family == 'scan_dynamic':
            check('post_filter_mode', 'Disabled (code 0)', ('GE_pet_post_filter',),
                  lambda r: _code_same(r.get('GE_pet_post_filter'), 0))
            check('z_filter', {'mode': 'None', 'flag': 0, 'ratio': 0.0},
                  ('GE_pet_z_filter', 'GE_pet_z_filter_parameter'),
                  lambda r: _combine([_code_same(r.get('GE_pet_z_filter'), 0),
                                      _same(r.get('GE_pet_z_filter_parameter'), 0)]))
        else:
            check('post_filter_mode', 'Enabled (code 1)', ('GE_pet_post_filter',),
                  lambda r: _code_same(r.get('GE_pet_post_filter'), 1))
            check('z_filter', {'mode': 'Standard', 'flag': 2, 'ratio': 4.0},
                  ('GE_pet_z_filter', 'GE_pet_z_filter_parameter'),
                  lambda r: _combine([_code_same(r.get('GE_pet_z_filter'), 2),
                                      _same(r.get('GE_pet_z_filter_parameter'), 4.0)]))
        check('cardiac_3d_filter', 'None', ('GE_pet_3d_filter', 'GE_pet_3d_filter_cutoff', 'GE_pet_3d_filter_order'),
              lambda r: _combine([_same(r.get(key), 0) for key in (
                  'GE_pet_3d_filter', 'GE_pet_3d_filter_cutoff', 'GE_pet_3d_filter_order')]))
        check('measured_attenuation', 'Measured attenuation correction applied.',
              ('AttenuationCorrectionMethod', 'CorrectedImage'),
              lambda r: _combine([None if not _text(r.get('AttenuationCorrectionMethod')) else
                                  _text(r['AttenuationCorrectionMethod']).startswith('MEASURED'), _correction(r, 'ATTN')]))
        check('truncation_completion', 'Off / NO',
              ('GE_pet_truncation_completion', 'GE_pet_truncation_completion_vr'),
              lambda r: None if _text(r.get('GE_pet_truncation_completion_vr')) != 'CS'
              or _text(r.get('GE_pet_truncation_completion')) not in {'NO', 'YES'}
              else _text(r['GE_pet_truncation_completion']) == 'NO')

        def head(record, key, expected):
            values = record.get(key)
            if not isinstance(values, list):
                return None
            selected = [_text(item.get('indicator')) for item in values
                        if isinstance(item, dict) and _text(item.get('key')) == 'HEAD']
            return None if not selected or None in selected else all(value == expected for value in selected)

        for name, key, expected in (
                ('head_attenuation_acquisition', 'GE_pet_mrac_acquisition_types', 'ZTEAC'),
                ('head_attenuation_segmentation', 'GE_pet_mrac_segmentation_types', 'ZTE')):
            check(name, {'HEAD': expected}, (key,), lambda r, k=key, e=expected: head(r, k, e))

        expected_type = 'STATIC' if is_static else 'DYNAMIC'

        def noncardiac(record):
            kind = record.get('SeriesType')
            if isinstance(kind, str):
                kind = kind.split('\\')
            if not isinstance(kind, (list, tuple)) or not kind or not _text(kind[0]):
                return None
            values = [_text(kind[0]) == expected_type]
            for key in ('NumberOfRRIntervals', 'NumberOfTimeSlots'):
                if key in record:
                    number = _number(record[key])
                    values.append(None if number is None else number in (0, 1))
            return _combine(values)

        check('static_noncardiac' if is_static else 'dynamic_noncardiac',
              expected_type + ' output without multiple gating bins.',
              ('SeriesType', 'NumberOfRRIntervals', 'NumberOfTimeSlots'), noncardiac)
        if is_static:
            if any('NumberOfTimeSlices' in record for record in images):
                check('static_volume_count', 1, ('NumberOfTimeSlices',),
                      lambda r: _integer_same(r.get('NumberOfTimeSlices'), 1))
            else:
                checks.append({'id': 'static_volume_count', 'expected': 1, 'status': 'not_applicable',
                               'reason': 'NumberOfTimeSlices is absent from all static images; single-volume coverage is assessed using STATIC type, ImageIndex and observed 89-plane geometry.'})

        def duration(record, seconds=frame_seconds):
            values = []
            for key, expected, tolerance in (('ActualFrameDuration', seconds * 1000, 1),
                                              ('GE_pet_frame_duration_s', seconds, .001)):
                if key in record:
                    values.append(_same(record[key], expected, tolerance))
            return _combine(values) if values else None

        duration_check = check('frame_duration', f'{frame_seconds} seconds / {frame_seconds * 1000} milliseconds.',
                               ('ActualFrameDuration', 'GE_pet_frame_duration_s'), duration)
        if is_static:
            def source_delay(record):
                delay = _number(record.get('GE_pet_acquisition_delay_s'))
                scan = _full_timestamp(record.get('GE_pet_scan_datetime'))
                start = _full_timestamp(record.get('GE_pet_acquisition_start'))
                injection = _injection_timestamp(record)
                seconds = ((start - scan).total_seconds()
                           if start is not None and scan is not None
                           and (start.utcoffset() is None) == (scan.utcoffset() is None) else None)
                source_after_injection = ((scan - injection).total_seconds()
                                          if scan is not None and injection is not None
                                          and (scan.utcoffset() is None) == (injection.utcoffset() is None) else None)
                return _combine([None if delay is None else delay >= 0,
                                 None if delay is None or source_after_injection is None
                                 else source_after_injection + delay >= 5400,
                                 None if delay is None or seconds is None
                                 else math.isclose(delay, seconds, rel_tol=0, abs_tol=1)])

            check('pre_frame_delay', 'Source PET start minus recorded injection datetime plus nonnegative GE delay is at least 5400 seconds (90 minutes); delay agrees with acquisition start minus source scan time within one second.',
                  ('GE_pet_acquisition_delay_s', 'GE_pet_acquisition_start', 'GE_pet_scan_datetime',
                   'RadiopharmaceuticalInformationSequence'), source_delay)
        else:
            check('pre_frame_delay', 'Recorded GE acquisition delay is zero.', ('GE_pet_acquisition_delay_s',),
                  lambda r: _same(r.get('GE_pet_acquisition_delay_s'), 0, .001))
        check('mrac_shift', [0.0, 0.0, 0.0],
              ('GE_pet_mrac_shift_left_mm', 'GE_pet_mrac_shift_posterior_mm', 'GE_pet_mrac_shift_superior_mm'),
              lambda r: _combine([_same(r.get(key), 0, .001) for key in (
                  'GE_pet_mrac_shift_left_mm', 'GE_pet_mrac_shift_posterior_mm', 'GE_pet_mrac_shift_superior_mm')]))

        def calibration(record):
            values = [_correction(record, 'DCAL'), None if _text(record.get('Units')) is None else _text(record['Units']) == 'BQML',
                      True if _text(record.get('GE_pet_wellcounter_calibration_uid')) else None]
            if 'DoseCalibrationFactor' in record:
                number = _number(record['DoseCalibrationFactor'])
                values.append(None if number is None else number > 0)
            return _combine(values)

        check('activity_calibration', 'Activity-calibrated BQML output and an identified well-counter calibration.',
              ('CorrectedImage', 'Units', 'DoseCalibrationFactor', 'GE_pet_wellcounter_calibration_uid'), calibration)
        check('normalization', 'Normalization applied with an identified calibration.',
              ('CorrectedImage', 'GE_pet_normalization_calibration_uid'),
              lambda r: _combine([_correction(r, 'NORM'), True if _text(r.get('GE_pet_normalization_calibration_uid')) else None]))

        def randoms(record):
            method = _text(record.get('RandomsCorrectionMethod'))
            return _combine([_correction(record, {'RAN', 'RANSNG'}),
                             None if method is None else method in {'SING', 'SINGLES'}])

        check('randoms_correction', 'Singles randoms correction applied.', ('CorrectedImage', 'RandomsCorrectionMethod'), randoms)
        check('scatter_correction', 'On', ('CorrectedImage', 'ScatterCorrectionMethod'),
              lambda r: _combine([_correction(r, 'SCAT'),
                                  _text(r.get('ScatterCorrectionMethod')) not in {'NONE', 'OFF'}]))
        check('deadtime_correction', 'On', ('CorrectedImage', 'DeadTimeFactor'),
              lambda r: _correction(r, 'DTIM'))

        grouped = _frame_groups(images)
        geometry = {'id': 'observed_slices_per_volume', 'expected': 89, 'frames': [], 'status': 'not_applicable'}
        continuity = {'id': 'frame_schedule_contiguous', 'expected': 'Adjacent observed frames have contiguous acquisition intervals.',
                      'status': 'not_applicable', 'frames': []}
        if grouped is None:
            geometry['reason'] = continuity['reason'] = 'A valid 89-slice image-index grouping is unavailable; declared prescription and index completeness are assessed separately.'
        else:
            slices, groups = grouped
            complete_frames, frame_times = [], {}
            for frame, group in sorted(groups.items()):
                indices = {int(float(record['ImageIndex'])) for record in group}
                full = indices == set(range(frame * slices + 1, (frame + 1) * slices + 1))
                if full:
                    locations, centres, error = _geometry(group)
                    status = ('not_assessed' if error else 'failed' if len(centres) != 89
                              or len(set(locations)) != len(group) else 'passed')
                    complete_frames.append(status)
                    geometry['frames'].append({'frame': frame + 1, 'status': status,
                                                'distinct_planes': len(centres) if centres is not None else None,
                                                **({'reason': error} if error else {})})
                else:
                    geometry['frames'].append({'frame': frame + 1, 'status': 'not_applicable',
                                                'reason': 'Missing images are assessed by the existing completeness check.'})
                if not is_static:
                    starts = {_timestamp(record) for record in group}
                    if None in starts or len(starts) != 1:
                        frame_times[frame] = None
                    else:
                        frame_times[frame] = next(iter(starts))
            geometry['status'] = ('failed' if 'failed' in complete_frames else 'not_assessed' if 'not_assessed' in complete_frames
                                  else 'passed' if complete_frames else 'not_applicable')
            pairs = []
            for frame in sorted(frame_times):
                if frame - 1 not in frame_times:
                    continue  # A missing whole frame is already a completeness finding.
                previous, current = frame_times[frame - 1], frame_times[frame]
                seconds = ((current - previous).total_seconds()
                           if previous is not None and current is not None
                           and (previous.utcoffset() is None) == (current.utcoffset() is None) else None)
                status = 'not_assessed' if seconds is None else 'passed' if math.isclose(seconds, 300, abs_tol=.01) else 'failed'
                pairs.append(status)
                continuity['frames'].append({'frame': frame + 1, 'status': status, 'start_difference_s': seconds})
            continuity['status'] = ('failed' if 'failed' in pairs else 'not_assessed' if 'not_assessed' in pairs
                                    else 'passed' if pairs else 'not_applicable')
            if not pairs:
                continuity['reason'] = 'No adjacent observed temporal frames are available to compare.'
        if is_static:
            checks.append({'id': 'observed_static_volumes', 'expected': 1,
                           'observed_volumes': len(grouped[1]) if grouped is not None else None,
                           'status': 'not_applicable' if grouped is None else 'passed' if len(grouped[1]) == 1 else 'failed'})
            continuity['reason'] = 'Static reconstruction integrates one volume; temporal frame cadence is not applicable.'
        checks.extend((geometry, continuity))

        if not is_static and grouped is not None and duration_check['status'] == 'failed':
            declared = {_number(record.get('NumberOfTimeSlices')) for record in images}
            frames = next(iter(declared)) if len(declared) == 1 else None
            uids = [record.get('SOPInstanceUID') for record in images]
            if (frames is not None and frames.is_integer() and frames >= 2
                    and sorted(groups) == list(range(int(frames)))
                    and all(item['status'] == 'passed' for item in geometry['frames'])
                    and continuity['status'] == 'passed'
                    and all(uids) and len(set(uids)) == len(images)):
                terminal = groups[int(frames) - 1]
                milliseconds = _number(terminal[0].get('ActualFrameDuration'))
                seconds = milliseconds / 1000 if milliseconds is not None else _number(
                    terminal[0].get('GE_pet_frame_duration_s'))
                _, planes, error = _geometry(images)
                if (seconds is not None and 0 < seconds < 300 and not error and len(planes) == 89
                        and all(duration(record) is True for frame, group in groups.items()
                                if frame < frames - 1 for record in group)
                        and all(duration(record, seconds) is True for record in terminal)
                        and all(_number(record[key]) > 0 for record in terminal
                                for key in ('ActualFrameDuration', 'GE_pet_frame_duration_s') if key in record)):
                    receipt = {'frame': int(frames), 'duration_s': seconds, 'slices': 89,
                               'preceding_full_frames': int(frames) - 1,
                               'original_mismatching_images': duration_check['mismatching_images']}
                    duration_check.update(status='passed', matching_images=len(images), mismatching_images=0,
                                          short_terminal_frame=receipt)
                    assessment.setdefault('informational_notes', []).append({
                        'code': 'short_terminal_pet_frame',
                        'message': 'A spatially complete shorter final PET frame follows complete 300-second frames and is accepted under the terminal-frame policy.',
                        'details': receipt})

    if _head_acquisition_covered_by_segmentation(checks):
        assessment.setdefault('informational_notes', []).append({
            'code': 'head_acquisition_unavailable_with_failed_segmentation',
            'message': 'The unavailable HEAD acquisition setting remains in the per-setting evidence; '
                       'no additional finding is emitted because HEAD segmentation is incorrect in every image.',
            'details': {'unavailable_check': 'head_attenuation_acquisition',
                        'reported_failed_check': 'head_attenuation_segmentation'}})
    if assessment['profile'] == 'static' and _static_delay_covered_by_injection(checks):
        assessment.setdefault('informational_notes', []).append({
            'code': 'static_delay_unavailable_with_missing_injection_datetime',
            'message': 'The unavailable post-injection timing remains in the per-setting evidence; '
                       'no additional finding is emitted because the required injection datetime is already reported missing or invalid.',
            'details': {'unavailable_check': 'pre_frame_delay',
                        'reported_failed_check': 'injection_start_datetime_present'}})
    failed = [item for item in checks if item['status'] == 'failed']
    unavailable = [item for item in checks if item['status'] == 'not_assessed']
    assessment['status'] = 'failed' if failed else 'not_assessed' if unavailable else 'passed'
    return _protocol_findings(path, assessment['profile'], checks), assessment
