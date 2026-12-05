"""Render LUCID findings as a standalone report grouped by dated-subject."""
import argparse
from collections import Counter
import csv
import io
import json
from pathlib import Path


COLUMNS = (
    ('sequence_description', 'Sequence description'),
    ('dated_subject', 'Dated-subject folder'),
    ('exam', 'Exam'),
    ('series', 'Series'),
    ('finding', 'Finding'),
    ('severity', 'Severity'),
    ('file', 'File'),
    ('details', 'Details'),
    ('source_path', 'Source path'),
    ('source_series_path', 'Source sequence folder'),
    ('report_path', 'Raw report'),
    ('finding_code', 'Finding code'),
    ('series_uid', 'Series UID(s)'),
    ('mapping_scope', 'Finding scope'),
)
SCOPE_LABELS = {
    'series': 'Specific DICOM series',
    'series_folder': 'Sequence folder; series UID not determined',
    'series_folder_ambiguous': 'Sequence folder with multiple DICOM series; which logical series is affected cannot be distinguished.',
    'exam': 'Exam-level finding',
    'dated_subject': 'Dated-subject-folder finding',
}


def _text(value):
    return '' if value is None else str(value)


def _scope_label(value):
    code = _text(value)
    return SCOPE_LABELS.get(code, code.replace('_', ' ') or 'Scope not determined')


def normalize_payload(payload):
    """Retain every supplied finding row, with explicit unknown identifiers."""
    rows = []
    for index, source in enumerate(payload['rows']):
        row = dict(source)
        for key, _ in COLUMNS:
            if key != 'details':
                row[key] = _text(row.get(key))
        row['finding_code'] = row['finding_code'] or _text(source.get('code'))
        row['finding'] = row['finding'] or row['finding_code'] or '[Finding details unavailable]'
        row['sequence_description'] = row['sequence_description'] or '[Description unavailable]'
        row['dated_subject'] = row['dated_subject'] or '[Dated-subject unavailable]'
        row['exam'] = row['exam'] or '[Exam unavailable]'
        row['series'] = row['series'] or '[Series unavailable]'
        row['severity'] = row['severity'] or 'unknown'
        row['row_id'] = _text(source.get('row_id')) or f'row-{index}'
        row['finding_id'] = _text(source.get('finding_id')) or f'finding-{index}'
        row['details'] = source.get('details', {})
        rows.append(row)
    summary = dict(payload.get('summary') or {})
    if summary.get('table_rows') is not None and int(summary['table_rows']) != len(rows):
        raise ValueError('summary.table_rows does not match the supplied finding rows')
    return {'summary': summary, 'rows': rows, 'scope_labels': SCOPE_LABELS}


def group_subjects(data):
    """Group complete finding rows; retain only dated-subjects with findings."""
    subjects = {}
    inventory = data['summary'].get('input_inventory')
    for item in inventory or []:
        key = (_text(item.get('year')), _text(item['dated_subject']))
        if key in subjects:
            raise ValueError('Duplicate dated-subject in the scan inventory')
        subjects[key] = {'subject_id': '/'.join(key), 'year': key[0],
                         'dated_subject': key[1], 'path': _text(item.get('path')), 'rows': []}
    if inventory is not None and data['summary'].get('subjects_total') is not None:
        if len(subjects) != int(data['summary']['subjects_total']):
            raise ValueError('Scan inventory does not match summary.subjects_total')
    for row in data['rows']:
        key = (_text(row.get('year')), row['dated_subject'])
        if inventory is not None and key not in subjects:
            raise ValueError('Finding dated-subject is absent from the scan inventory')
        if key not in subjects:
            subjects[key] = {'subject_id': '/'.join(key), 'year': key[0],
                             'dated_subject': key[1], 'path': '', 'rows': []}
        subjects[key]['rows'].append(row)
    result = []
    for key in sorted(subjects):
        subject = subjects[key]
        if not subject['rows']:
            continue
        findings = {row['finding_id']: row for row in subject['rows']}
        subject['impacted_sequences'] = len({row['source_series_path'] for row in subject['rows']
                                            if row['source_series_path']})
        subject['finding_count'] = len(findings)
        subject['finding_counts'] = dict(Counter(row['severity'] for row in findings.values()))
        result.append(subject)
    return result


def _csv_cell(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    text = _text(value)
    # DICOM text is untrusted input; preserve it as text when opened in Excel.
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text


def render_csv(payload):
    data = normalize_payload(payload)
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow([label for _, label in COLUMNS])
    for row in data['rows']:
        writer.writerow([_csv_cell(_scope_label(row.get(key)) if key == 'mapping_scope' else row.get(key))
                         for key, _ in COLUMNS])
    return stream.getvalue()


def render_html(payload):
    data = normalize_payload(payload)
    data['subjects'] = group_subjects(data)
    encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    encoded = encoded.replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    template = Path(__file__).with_name('table.html').read_text()
    return template.replace('/*__LUCID_DATA__*/{}', encoded)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Normalized JSON containing summary and rows')
    parser.add_argument('output', type=Path, help='New standalone HTML report')
    parser.add_argument('--csv', type=Path, help='Optional new CSV with the same finding rows')
    args = parser.parse_args(argv)
    outputs = [path for path in (args.output, args.csv) if path is not None]
    if len({path.resolve() for path in outputs}) != len(outputs):
        parser.error('Output paths must be distinct')
    if any(path.exists() for path in outputs):
        parser.error('An output already exists; choose new output paths')
    payload = json.loads(args.input.read_text())
    html = render_html(payload)
    csv_text = render_csv(payload) if args.csv else None
    args.output.write_text(html)
    if args.csv:
        args.csv.write_text('\ufeff' + csv_text)
    print(f"Rendered {len(payload['rows']):,} rows: {args.output}")


if __name__ == '__main__':
    main()
