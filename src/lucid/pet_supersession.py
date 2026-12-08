"""Recognize corrected manual PET outputs using source, time and grid evidence."""
from collections import defaultdict
from datetime import datetime, timedelta
import math

from .pet_protocol import _full_timestamp, _number, _timestamp, check_pet_protocol
from .policy import pet_dynamic_family, pet_static_family


CODE = 'manual_pet_reconstruction_superseded'
_SUPERSEDED_CODES = {'pet_index_coverage_incomplete', 'image_number_gaps',
                     'missing_images_at_end', 'pet_reconstruction_protocol_mismatch'}


def _single(records, key):
    values = [record.get(key) for record in records]
    return values[0] if values and all(value == values[0] for value in values) else None


def _vector(value, length):
    if not isinstance(value, (list, tuple)) or len(value) != length:
        return None
    result = [_number(item) for item in value]
    return result if all(item is not None for item in result) else None


def _close(left, right, tolerance=.001):
    return len(left) == len(right) and all(math.isclose(a, b, rel_tol=0, abs_tol=tolerance)
                                           for a, b in zip(left, right))


def _clock_range(records, date_key, time_key):
    clocks = []
    for record in records:
        date, time = record.get(date_key), record.get(time_key)
        if not isinstance(date, str) or not isinstance(time, str):
            return None
        offset = record.get('TimezoneOffsetFromUTC') or ''
        clock = _full_timestamp(date + time + str(offset))
        if clock is None:
            return None
        clocks.append(clock)
    if len({clock.utcoffset() is None for clock in clocks}) != 1:
        return None
    return {'first': min(clocks).isoformat(), 'last': max(clocks).isoformat()}


def build_reconstruction_evidence(records):
    """Compact every image's relevant headers; never read paths or pixel data.

    Missing or inconsistent metadata leave the pair unproven. Physical image
    centres and field of view permit a corrected matrix with the same coverage.
    Full InstanceCreationDate/Time ranges can establish reconstruction order when
    the SeriesDate/Time values are missing or inherited unchanged.
    """
    images = [record for record in records if record.get('is_image')]
    result = {'status': 'not_assessed', 'image_count': len(images)}

    def unavailable(reason):
        return {**result, 'reason': reason}

    if not images or not all(str(r.get('Modality', '')).upper() == 'PT'
                             and str(r.get('Manufacturer', '')).upper().startswith('GE ')
                             and r.get('GE_reconstruction_protocol_creator') == 'GEMS_PETD_01'
                             and not str(r.get('GE_reconstruction_protocol') or '').strip()
                             for r in images):
        return unavailable('A verified GE manual PT reconstruction is required.')
    family = pet_dynamic_family(str(_single(images, 'SeriesDescription') or '')) or pet_static_family(
        str(_single(images, 'SeriesDescription') or ''))
    if family is None:
        _, protocol = check_pet_protocol(records, '')
        inference = protocol.get('profile_inference')
        if inference:
            family = inference['profile']
            result['profile_inference'] = inference
    if family is None:
        return unavailable('One supported reconstruction profile is required.')
    identity = {name: _single(images, field) for name, field in (
        ('study_instance_uid', 'StudyInstanceUID'), ('series_instance_uid', 'SeriesInstanceUID'),
        ('frame_of_reference_uid', 'FrameOfReferenceUID'))}
    if not all(isinstance(value, str) and value.strip() for value in identity.values()):
        return unavailable('Consistent study, series and frame-of-reference identities are required.')
    offsets = [record.get('TimezoneOffsetFromUTC') or None for record in images]
    offset = offsets[0]
    if (any(value != offset for value in offsets)
            or offset is not None and _full_timestamp('20000101000000'+str(offset)) is None):
        return unavailable('The recorded UTC offset is invalid or inconsistent.')
    source = _full_timestamp(_single(images, 'GE_pet_scan_datetime'))
    slices = _number(_single(images, 'NumberOfSlices'))
    declared = _single(images, 'NumberOfTimeSlices')
    frames = 1.0 if family == 'static' and declared is None else _number(declared)
    if source is None or slices != 89 or frames is None or frames < 1 or not frames.is_integer():
        return unavailable('A source PET clock and supported declared frame/slice dimensions are required.')
    uids = [record.get('SOPInstanceUID') for record in images]
    if not all(isinstance(uid, str) and uid for uid in uids) or len(set(uids)) != len(images):
        return unavailable('Image object identities are absent or repeated.')
    rows, columns = _number(_single(images, 'Rows')), _number(_single(images, 'Columns'))
    spacing = _vector(_single(images, 'PixelSpacing'), 2)
    orientation = _vector(_single(images, 'ImageOrientationPatient'), 6)
    thickness = _number(_single(images, 'SliceThickness'))
    if (rows is None or columns is None or min(rows, columns) <= 0
            or not rows.is_integer() or not columns.is_integer() or spacing is None
            or min(spacing) <= 0 or orientation is None or thickness is None or thickness <= 0):
        return unavailable('A consistent physical image grid is required.')
    row, column = orientation[:3], orientation[3:]
    if (not math.isclose(sum(v*v for v in row), 1, abs_tol=.001)
            or not math.isclose(sum(v*v for v in column), 1, abs_tol=.001)
            or abs(sum(a*b for a, b in zip(row, column))) > .001):
        return unavailable('The image orientation is not orthonormal.')
    grouped, seen = defaultdict(list), set()
    for record in images:
        index = _number(record.get('ImageIndex'))
        position = _vector(record.get('ImagePositionPatient'), 3)
        start = _timestamp(record)
        durations = [_number(record[key]) / scale for key, scale in (
            ('ActualFrameDuration', 1000), ('GE_pet_frame_duration_s', 1))
            if key in record and _number(record[key]) is not None]
        if (index is None or not index.is_integer() or not 1 <= index <= slices*frames
                or index in seen or position is None or start is None or not durations
                or min(durations) <= 0 or not all(math.isclose(value, durations[0], abs_tol=.001)
                                                for value in durations)):
            return unavailable('Image indices, physical centres or frame intervals are invalid.')
        # An invalid explicit duration cannot be silently replaced by its other field.
        if any(key in record and _number(record[key]) is None
               for key in ('ActualFrameDuration', 'GE_pet_frame_duration_s')):
            return unavailable('A supplied frame duration is unreadable.')
        seen.add(index)
        centre = [position[i] + row[i]*(columns-1)*spacing[1]/2
                  + column[i]*(rows-1)*spacing[0]/2 for i in range(3)]
        grouped[(int(index)-1)//89+1].append((int(index), centre, start, durations[0]))
    frame_evidence = []
    for frame, group in sorted(grouped.items()):
        group.sort(key=lambda item: item[0])
        starts, durations = {item[2].isoformat() for item in group}, {item[3] for item in group}
        if len(starts) != 1 or len(durations) != 1:
            return unavailable('A temporal frame has inconsistent start or duration metadata.')
        frame_evidence.append({'frame': frame, 'start': next(iter(starts)),
                               'duration_s': next(iter(durations)),
                               'indices': [item[0] for item in group],
                               'centres': [item[1] for item in group]})
    return {**result, 'status': 'assessed', 'family': family, **identity,
            'source_pet_start': source.isoformat(), 'declared_slices': 89,
            'timezone_offset_from_utc': offset,
            'recorded_acquisition_delay_s': _number(_single(images, 'GE_pet_acquisition_delay_s')),
            'declared_frames': int(frames),
            'reconstruction_clocks': {
                'series': _clock_range(images, 'SeriesDate', 'SeriesTime'),
                'instance_creation': _clock_range(images, 'InstanceCreationDate', 'InstanceCreationTime')},
            'grid': {'orientation': orientation, 'fov_mm': [rows*spacing[0], columns*spacing[1]],
                     'slice_thickness': thickness}, 'frames': frame_evidence}


def _later(left, right):
    before, after = left['reconstruction_clocks'], right['reconstruction_clocks']
    created_a, created_b = before.get('instance_creation'), after.get('instance_creation')
    if created_a and created_b and created_a != created_b:
        first = datetime.fromisoformat(created_a['last'])
        last = datetime.fromisoformat(created_b['first'])
        if (first.utcoffset() is None) != (last.utcoffset() is None) or first >= last:
            return None
    a, b = before.get('series'), after.get('series')
    if a and b:
        first, last = datetime.fromisoformat(a['last']), datetime.fromisoformat(b['first'])
        if (first.utcoffset() is None) != (last.utcoffset() is None):
            return None
        if first < last:
            return {'clock': 'SeriesDate/SeriesTime', 'earlier_last': a['last'], 'later_first': b['first']}
        if a != b:
            return None
    a, b = before.get('instance_creation'), after.get('instance_creation')
    if not a or not b:
        return None
    first, last = datetime.fromisoformat(a['last']), datetime.fromisoformat(b['first'])
    if (first.utcoffset() is None) != (last.utcoffset() is None) or first >= last:
        return None
    return {'clock': 'InstanceCreationDate/InstanceCreationTime',
            'earlier_last': a['last'], 'later_first': b['first']}


def _unique_centres(frames):
    centres = []
    for frame in frames:
        for centre in frame['centres']:
            if not any(_close(centre, other) for other in centres):
                centres.append(centre)
    return centres


def _coverage(left, right):
    if (left.get('status') != 'assessed' or right.get('status') != 'assessed'
            or any(left[key] != right[key] for key in (
                'family', 'study_instance_uid', 'frame_of_reference_uid', 'source_pet_start',
                'timezone_offset_from_utc'))
            or left['series_instance_uid'] == right['series_instance_uid']
            or left['declared_frames'] > right['declared_frames']):
        return None
    a, b = left['grid'], right['grid']
    if (not _close(a['orientation'], b['orientation'], .0001)
            or not _close(a['fov_mm'], b['fov_mm'])
            or not math.isclose(a['slice_thickness'], b['slice_thickness'], abs_tol=.001)):
        return None
    ordering = _later(left, right)
    if ordering is None:
        return None
    planes = _unique_centres(left['frames'])
    if (len(planes) != 89 or any(len(_unique_centres([frame])) != len(frame['centres'])
                                for frame in left['frames'])):
        return None  # The incomplete output must independently establish its planned spatial grid.
    target = {frame['frame']: frame for frame in right['frames']}
    if set(target) != set(range(1, right['declared_frames']+1)):
        return None
    seconds = 1200 if left['family'] == 'static' else 300
    durations = {frame['duration_s'] for frame in left['frames']}
    period = next(iter(durations)) if len(durations) == 1 else seconds
    corrected_duration = (left['family'] != 'static' and 0 < period < seconds
                          and not math.isclose(period, seconds, rel_tol=0, abs_tol=.001))
    if corrected_duration:
        if left.get('recorded_acquisition_delay_s') != 0 or right.get('recorded_acquisition_delay_s') != 0:
            return None
    else:
        period = seconds
    origins = []
    observed = {frame['frame']: frame for frame in left['frames']}
    for frame in left['frames']:
        origins.append(datetime.fromisoformat(frame['start']) - timedelta(seconds=(frame['frame']-1)*period))
    if not origins or any(value != origins[0] for value in origins):
        return None
    for index, frame in target.items():
        duration_valid = math.isclose(frame['duration_s'], seconds, rel_tol=0, abs_tol=.001) or (
            left['family'] != 'static' and right['declared_frames'] >= 2
            and index == right['declared_frames'] and 0 < frame['duration_s'] < seconds)
        if (len(frame['indices']) != 89 or len(_unique_centres([frame])) != 89
                or set(frame['indices']) != set(range((index-1)*89+1, index*89+1))
                or datetime.fromisoformat(frame['start']) != origins[0] + timedelta(seconds=(index-1)*seconds)
                or not duration_valid
                or not all(any(_close(plane, centre) for centre in frame['centres']) for plane in planes)):
            return None
    for index in range(1, left['declared_frames']+1):
        frame = target[index]
        start = datetime.fromisoformat(frame['start'])
        planned = origins[0] + timedelta(seconds=(index-1)*seconds)
        if start != planned:
            return None
        original = observed.get(index)
        duration = original['duration_s'] if original and not corrected_duration else seconds
        if not math.isclose(duration, frame['duration_s'], rel_tol=0, abs_tol=.001):
            return None
    planned_end = origins[0] + timedelta(seconds=left['declared_frames']*seconds if corrected_duration else
        (left['declared_frames']-1)*seconds + (observed.get(left['declared_frames']) or {}).get('duration_s', seconds))
    receipt = {'ordering': ordering, 'source_pet_start': left['source_pet_start'],
               'earlier_declared_frames': left['declared_frames'],
               'replacement_declared_frames': right['declared_frames'], 'spatial_planes': 89,
               'planned_time_start': origins[0].isoformat(), 'planned_time_end': planned_end.isoformat()}
    if corrected_duration:
        end = datetime.fromisoformat(target[right['declared_frames']]['start']) + timedelta(
            seconds=target[right['declared_frames']]['duration_s'])
        original_end = origins[0] + timedelta(seconds=period*left['declared_frames'])
        if original_end > end or planned_end > end:
            return None
        intervals = []
        for frame in left['frames']:
            start = datetime.fromisoformat(frame['start'])
            stop = start + timedelta(seconds=frame['duration_s'])
            if start < origins[0] or stop > end:
                return None
            intervals.append({'frame': frame['frame'], 'start': start.isoformat(), 'end': stop.isoformat()})
        receipt['frame_duration_correction'] = {
            'earlier_duration_s': period, 'replacement_duration_s': seconds,
            'earlier_declared_window_end': original_end.isoformat(),
            'corrected_declared_window_end': planned_end.isoformat(),
            'observed_intervals_covered': intervals, 'recorded_acquisition_delay_s': 0}
    return receipt


def _related(item, path):
    return any(isinstance(value, str) and (value == path or value.startswith(path+'/')
                                          or value.startswith(path+'!'))
               for value in (item.path, *item.details.get('files', []), *item.details.get('folders', [])))


def _suppressible(item):
    return (item.code in _SUPERSEDED_CODES
            and not any(check.get('id') in {'injection_start_time_present', 'injection_start_datetime_present'}
                        for check in item.details.get('checks', [])))


def _evidence(candidate, summaries, evidence_by_path):
    evidence = evidence_by_path.get(candidate['path'])
    summary = summaries.get(candidate['path'])
    if (evidence is None or summary is None or evidence.get('status') != 'assessed'
            or evidence.get('image_count') != candidate['image_objects']
            or evidence.get('declared_slices', 0)*evidence.get('declared_frames', 0) != candidate.get('expected_count')
            or evidence.get('series_instance_uid') != candidate['series_instance_uid']
            or evidence.get('study_instance_uid') != summary.get('study_instance_uid')
            or evidence.get('family') != candidate.get('family')):
        return None
    return evidence


def suppress_superseded_manual_pet(candidates, series, findings, evidence_by_path):
    """Remove only verified replaced-output findings, preserving their full history.

    ``candidates`` and ``series`` are report dictionaries; ``findings`` contains
    Finding objects. Evidence is the JSON result of build_reconstruction_evidence.
    A valid output is never superseded by this rule, and multiple possible valid
    replacements remain active for the separate exact-one assessment.
    """
    notes = []
    summaries = {item['path']: item for item in series}
    for candidate in candidates:
        if (candidate.get('classification') != 'manual' or candidate.get('valid')
                or candidate.get('prohibited') or candidate.get('superseded_by')):
            continue
        if any(item.code == 'inconsistent_exam_identity'
               and (candidate['exam'] == item.path or candidate['exam'].startswith(item.path.rstrip('/')+'/'))
               for item in findings):
            continue
        diagnostics = [item for item in findings if _related(item, candidate['path'])]
        if not diagnostics or any(not _suppressible(item) for item in diagnostics):
            continue
        evidence = _evidence(candidate, summaries, evidence_by_path)
        if evidence is None:
            continue
        matches = []
        for replacement in candidates:
            if (replacement.get('classification') != 'manual' or not replacement.get('valid')
                    or not replacement.get('complete') or replacement.get('protocol_status') != 'passed'
                    or replacement.get('expected_count') != replacement['image_objects']
                    or replacement.get('prohibited') or replacement['exam'] != candidate['exam']
                    or replacement.get('family') != candidate.get('family')
                    or any(_related(item, replacement['path']) for item in findings)):
                continue
            target = _evidence(replacement, summaries, evidence_by_path)
            if target is None:
                continue
            coverage = _coverage(evidence, target)
            if coverage and coverage.get('frame_duration_correction') and any(
                    check.get('id') == 'pre_frame_delay' for item in diagnostics
                    for check in item.details.get('checks', [])):
                continue
            if coverage:
                matches.append((replacement, coverage))
        if not matches:
            continue
        replacement, coverage = sorted(matches, key=lambda pair: pair[0]['path'])[0]
        history = {'code': CODE,
                   'message': 'An earlier incomplete or incorrectly configured manual PET output is superseded by a later complete, protocol-compliant reconstruction with matching recorded source and coverage.',
                   'details': {'path': candidate['path'], 'family': candidate['family'],
                               'superseded_by': replacement['path'],
                               'replacement_series_instance_uid': replacement['series_instance_uid'],
                               'replacement_series_number': replacement['series_number'],
                               'coverage_evidence': coverage,
                               'suppressed_findings': [item.to_dict() for item in diagnostics]}}
        if evidence.get('profile_inference'):
            history['details']['profile_inference'] = evidence['profile_inference']
        findings[:] = [item for item in findings if item not in diagnostics]
        candidate.update(active=False, superseded_by=replacement['path'])
        summaries[candidate['path']]['manual_pet_supersession'] = history
        notes.append(history)
    return notes
