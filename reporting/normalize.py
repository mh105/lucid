"""Turn LUCID reports into review rows without confusing rows with findings.

One finding can affect several sequence folders. Such rows retain one
``finding_id``; ``row_id`` identifies the individual displayed row. Exam-level
findings stay at exam level unless their evidence identifies affected folders.
This module reads reports only and never opens imaging source files.
Presentation details omit direct PatientName/PatientID values; raw reports and
the stable identity of each original finding are preserved.
"""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re


EXAM = re.compile(r'^(?:\d+_\d{8}|Exam\d+)$', re.I)
DATED = re.compile(r'^\d{2}-\d{2}-\d{2}\.')
UNKNOWN = '[Description unavailable]'
PATIENT_FIELDS = {'PatientName', 'PatientID'}


def _path(value):
    return str(PurePosixPath(str(value))) if value else ''


def _within(path, parent):
    return bool(parent) and (path == parent or path.startswith(parent + '/'))


def _description(series):
    values = series.get('series_description') or []
    if isinstance(values, str):
        values = [values]
    return ' | '.join(sorted({str(value) for value in values if value})) or UNKNOWN


def _context(path):
    parts = PurePosixPath(path).parts
    dated = next((part for part in reversed(parts) if DATED.match(part)), '')
    year = next((part for part in reversed(parts) if re.fullmatch(r'20\d{2}', part)), '')
    for index, part in enumerate(parts):
        if EXAM.fullmatch(part):
            exam_path = str(PurePosixPath(*parts[:index + 1]))
            folder = str(PurePosixPath(*parts[:index + 2])) if index + 1 < len(parts) else ''
            return dated, year, exam_path, folder
    return dated, year, '', ''


def _intervals(values):
    text = [str(a) if a == b else f'{a}–{b}' for a, b in values[:12]]
    return ', '.join(text) + (' …' if len(values) > 12 else '')


def _finding_text(finding):
    code, details = finding.get('code', ''), finding.get('details') or {}
    if code == 'manual_pet_reconstruction_missing' and details.get('missing_families'):
        names = [{'scan_dynamic': 'SCAN_dynamic', 'static': 'STATIC 90-110 MIN'}.get(name, name)
                 for name in details['missing_families']]
        return 'Missing required manual PET reconstruction: ' + ', '.join(names) + '.'
    if code == 'pet_reconstruction_protocol_mismatch':
        parts = []
        for check in details.get('checks', []):
            label = {'frame_schedule_contiguous': 'five-minute frame spacing',
                     'matrix': 'matrix size'}.get(check.get('id'),
                                                check.get('id', 'setting').replace('_', ' '))
            evidence = check.get('evidence') or {}
            if len(evidence) == 1:
                observed = next(iter(evidence.values())).get('values', [])
                values = [item.get('value') for item in observed]
                parts.append(f"{label}: expected {json.dumps(check.get('expected'), ensure_ascii=False)}, "
                             f"recorded {json.dumps(values, ensure_ascii=False)}")
            else:
                parts.append(label)
        if parts:
            return 'PET reconstruction settings mismatch: ' + '; '.join(parts) + '.'
    if code in {'image_number_gaps', 'missing_images_at_end'}:
        label = ('Missing DICOM images' if details.get('pet_coverage') else
                 'Internal image numbering gaps' if code == 'image_number_gaps' else 'Missing images at end')
        count = details.get('missing_number_count', '?')
        intervals = _intervals(details.get('missing_intervals') or [])
        if intervals and details.get('pet_coverage'):
            intervals = 'InstanceNumber ' + intervals
        return f'{label}: {count} missing' + (f' ({intervals}).' if intervals else '.')
    if code == 'embedded_dicom_header':
        offset = details.get('pixel_byte_offset')
        return 'Corrupted PixelData: embedded DICOM header' + (f' at byte {offset}.' if offset is not None else '.')
    if code == 'pet_index_coverage_incomplete':
        count = details.get('missing_index_count')
        if count is not None:
            intervals = _intervals(details.get('missing_index_intervals') or [])
            return f'Incomplete PET ImageIndex coverage: {count} missing indices' + (f' ({intervals}).' if intervals else '.')
    if (code == 'expected_counts_inconsistent' and details.get('prescribed_total') is not None
            and details.get('ImagesInAcquisition') is not None):
        return (f"Count metadata mismatch: ImagesInAcquisition={details['ImagesInAcquisition']}; "
                f"GE diffusion prescription={details['prescribed_total']}.")
    if (code == 'temporal_coverage_incomplete' and details.get('expected_volumes') is not None
            and details.get('observed_volumes') is not None):
        return (f"Volume-count mismatch: expected {details['expected_volumes']}; "
                f"observed {details['observed_volumes']}.")
    if code == 'spatial_coverage_incomplete' and details.get('incomplete_volume_count') is not None:
        count = details['incomplete_volume_count']
        noun = 'volume/stack' if count == 1 else 'volumes/stacks'
        return f'Incomplete spatial coverage: {count} {noun} affected.'
    return finding.get('message') or code.replace('_', ' ').capitalize()


def _presentation_details(value):
    """Keep identity conflicts visible without embedding direct identifiers."""
    if isinstance(value, list):
        return [_presentation_details(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: '[redacted]' if key in PATIENT_FIELDS else _presentation_details(item)
              for key, item in value.items()}
    if value.get('field') in PATIENT_FIELDS and 'values' in value:
        values = value['values'] if isinstance(value['values'], list) else [value['values']]
        result.pop('values', None)
        result['distinct_count'] = len({json.dumps(item, sort_keys=True, default=str) for item in values})
        result['values_redacted'] = True
        result['redaction_note'] = 'Direct patient-identifier values omitted; see the raw report for original evidence.'
    return result


def _targets(report, finding):
    """Return affected folder/series targets, plus any unresolved folder context."""
    series = report.get('series') or []
    units = report.get('units') or []
    path = _path(finding.get('path'))
    details = finding.get('details') or {}
    if finding.get('code') == 'dated_subject_exam_count':
        return [{'path': path, 'exam': '', 'description': '[Dated-subject-level finding]',
                 'uid': '', 'scope': 'dated_subject'}]
    uids = set(details.get('series_instance_uids') or [])
    if details.get('series_instance_uid'):
        uids.add(str(details['series_instance_uid']))
    explicit = [value for key in ('folders', 'files') for value in details.get(key, [])
                if isinstance(value, str)]
    if explicit:
        paths = [_path(value) for value in explicit]
    else:
        paths = [path]
        if uids and not any(_within(path, _path(item.get('path'))) for item in series):
            paths = [_path(item.get('path')) for item in series
                     if item.get('series_instance_uid') in uids and _within(_path(item.get('path')), path)] or paths
    targets = []
    seen = set()
    exam_paths = {_path(item.get('exam')) for item in (*series, *units)} - {''}
    for affected in paths:
        matches = [item for item in series if _within(affected, _path(item.get('path')))]
        if matches:
            depth = max(len(_path(item['path'])) for item in matches)
            matches = [item for item in matches if len(_path(item['path'])) == depth]
            selected = [item for item in matches if item.get('series_instance_uid') in uids] if uids else matches
            matches = selected or matches
            if len(matches) > 1 and not uids and finding.get('code') not in {'mixed_series_folder', 'mixed_mr_pet_folder'}:
                # The report cannot associate an individual file with a UID
                # inside a mixed folder. Preserve candidates without blaming all.
                matches = [{**matches[0],
                            'series_description': [_description(item) for item in matches],
                            'series_instance_uid': ' | '.join(sorted({str(item.get('series_instance_uid') or '') for item in matches})),
                            '_scope': 'series_folder_ambiguous'}]
            for item in matches:
                target = {'path': _path(item['path']), 'exam': _path(item.get('exam')),
                          'description': _description(item), 'uid': item.get('series_instance_uid') or '',
                          'number': item.get('series_number'),
                          'scope': item.get('_scope', 'series')}
                key = target['path'], target['uid'], target['scope']
                if key not in seen:
                    targets.append(target)
                    seen.add(key)
            continue
        unit_matches = [item for item in units if _within(affected, _path(item.get('path')))]
        if unit_matches:
            unit = max(unit_matches, key=lambda item: len(_path(item['path'])))
            target_path, exam_path = _path(unit['path']), _path(unit.get('exam'))
            # A unit at the dated-subject/exam root is not necessarily a series.
            scope = 'exam' if target_path == exam_path else 'series_folder'
        elif affected in exam_paths or EXAM.fullmatch(PurePosixPath(affected).name):
            target_path = exam_path = affected
            scope = 'exam'
        else:
            _, _, exam_path, target_path = _context(affected)
            scope = 'series_folder' if target_path else 'exam' if exam_path else 'dated_subject'
            target_path = target_path or exam_path or affected
        # A split UID may have its summary in a different folder. Its explicit
        # folder still gets a row, using the known UID's description if unique.
        related = [item for item in series if item.get('series_instance_uid') in uids] if uids else []
        description = _description(related[0]) if len(related) == 1 else UNKNOWN
        if finding.get('code') == 'empty_acquisition' and description == UNKNOWN:
            description = '[Empty folder — description unavailable]'
        if scope == 'exam':
            description = '[Exam-level finding]'
        elif scope == 'dated_subject':
            description = '[Dated-subject-level finding]'
        target = {'path': target_path, 'exam': exam_path, 'description': description,
                  'uid': related[0].get('series_instance_uid') if len(related) == 1 else '', 'scope': scope}
        key = target_path, target['uid'], scope
        if key not in seen:
            targets.append(target)
            seen.add(key)
    return targets


def normalize_report(report, dated_subject=None, year=None, report_path=''):
    """Return one row per affected sequence/finding; never discard a finding."""
    rows = []
    input_path = _path(report.get('input'))
    input_dated, input_year, _, _ = _context(input_path)
    for index, finding in enumerate(report.get('findings') or []):
        source_path = _path(finding.get('path')) or input_path
        context_dated, context_year, _, _ = _context(source_path)
        subject = str(dated_subject or context_dated or input_dated or PurePosixPath(input_path).name)
        scan_year = str(year or context_year or input_year)
        payload = json.dumps([scan_year, subject, input_path, index, finding], sort_keys=True, default=str)
        finding_id = sha256(payload.encode()).hexdigest()[:24]
        targets = _targets(report, {**finding, 'path': source_path})
        for target in targets:
            scope, folder = target['scope'], target['path']
            exam_name = PurePosixPath(target['exam']).name if target['exam'] else ''
            if finding.get('code') == 'dated_subject_exam_count':
                exam_name = ' | '.join(PurePosixPath(exam).name for exam in finding['details']['exams']) or '[No exam folders]'
            if DATED.match(exam_name) or re.fullmatch(r'20\d{2}', exam_name):
                exam_name = ''
            series_name = PurePosixPath(folder).name
            if DATED.match(series_name) or EXAM.fullmatch(series_name) or re.fullmatch(r'20\d{2}', series_name):
                series_name = str(target['number']) if target.get('number') is not None else '[Not determined]'
            files = [value for value in (finding.get('details') or {}).get('files', [])
                     if isinstance(value, str) and _within(_path(value), folder) and _path(value) != folder]
            if not files and _within(source_path, folder) and source_path != folder:
                files = [source_path]
            entry = ' | '.join(dict.fromkeys(_path(value)[len(folder):].lstrip('/') for value in files))
            row_key = json.dumps([finding_id, folder, target['uid'], scope])
            rows.append({
                'sequence_description': target['description'], 'dated_subject': subject,
                'exam': exam_name or '[Not determined]',
                'series': series_name if scope.startswith('series') else '[Exam-level]' if scope == 'exam' else '[Not determined]',
                'finding': _finding_text(finding), 'severity': finding.get('severity', 'not_assessed'),
                'file': entry, 'details': _presentation_details(finding.get('details') or {}), 'source_path': source_path,
                'year': scan_year, 'finding_code': finding.get('code', ''), 'report_path': str(report_path),
                'finding_id': finding_id, 'row_id': sha256(row_key.encode()).hexdigest()[:24],
                'series_uid': target['uid'], 'mapping_scope': scope,
                'source_series_path': folder if scope.startswith('series') else '',
            })
    return rows


def normalize_reports(reports):
    """Aggregate reports or ``{report, dated_subject, year, report_path}`` records.

    Coverage completeness and source-change receipts belong to the batch runner;
    this function reports only counts justified by the reports it receives.
    ``affected_series_count`` counts sequence folders, including unreadable ones.
    """
    rows, raw_counts, versions, subjects = [], Counter(), set(), defaultdict(list)
    starts, finishes = [], []
    finding_records = 0
    for entry in reports:
        report = entry.get('report', entry)
        metadata = {key: entry.get(key) for key in ('dated_subject', 'year', 'report_path')} if 'report' in entry else {}
        current = normalize_report(report, **metadata)
        rows.extend(current)
        raw_counts.update(report.get('counts') or {})
        finding_records += len(report.get('findings') or [])
        versions.add(str(report.get('lucid_version', 'unknown')))
        dated, scan_year, _, _ = _context(_path(report.get('input')))
        subject = (str(metadata.get('year') or scan_year), str(metadata.get('dated_subject') or dated or report.get('input', '')))
        subjects[subject].append(report.get('run_status') == 'completed')
        if report.get('started_at'):
            starts.append(report['started_at'])
        if report.get('finished_at'):
            finishes.append(report['finished_at'])
    summary = {
        'finding_records': finding_records, 'table_rows': len(rows),
        'affected_series_count': len({row['source_series_path'] for row in rows if row['source_series_path']}),
        'affected_exams_count': len({(row['year'], row['dated_subject'], exam) for row in rows
                                    for exam in ([PurePosixPath(path).name for path in row['details']['exams']]
                                                 if row['finding_code'] == 'dated_subject_exam_count' else [row['exam']])
                                    if exam != '[Not determined]'}),
        'affected_subjects_count': len({(row['year'], row['dated_subject']) for row in rows}),
        'subjects_total': len(subjects), 'subjects_completed': sum(all(values) for values in subjects.values()),
        'dicom_files_checked': raw_counts['dicom_files_checked'], 'series_total': raw_counts['series'],
        'finding_rows_by_severity': dict(Counter(row['severity'] for row in rows)),
        'finding_records_by_severity': {
            level: len({row['finding_id'] for row in rows if row['severity'] == level})
            for level in {row['severity'] for row in rows}},
        'counts': dict(raw_counts), 'lucid_version': ', '.join(sorted(versions)),
        'started_at': min(starts) if starts else None, 'finished_at': max(finishes) if finishes else None,
    }
    return {'rows': rows, 'summary': summary}
