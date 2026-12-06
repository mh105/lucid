"""Report data must survive HTML/CSV export without being interpreted as code."""
import csv
from contextlib import redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location('renderer', Path(__file__).with_name('render_findings.py'))
renderer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(renderer)


class RendererTests(unittest.TestCase):
    def test_subject_groups_exclude_no_findings_and_preserve_all_child_rows(self):
        inventory = [{'year': '2026', 'dated_subject': name, 'path': '/pet/' + name}
                     for name in ('26-01-01.1_3T1', '26-01-02.1_3T1', '26-01-03.1_3T1')]
        shared = {'year': '2026', 'dated_subject': inventory[0]['dated_subject'],
                  'finding_id': 'mixed', 'severity': 'error', 'series': '901',
                  'source_series_path': '/pet/exam1/901'}
        payload = {'summary': {'input_inventory': inventory, 'subjects_total': 3}, 'rows': [
            {**shared, 'row_id': 'mixed-mr', 'sequence_description': 'MR', 'series_uid': '1.2.3'},
            {**shared, 'row_id': 'mixed-pet', 'sequence_description': 'PET', 'series_uid': '1.2.4'},
            {**shared, 'row_id': 'other', 'finding_id': 'gap', 'severity': 'review',
             'source_series_path': '/pet/exam2/901', 'sequence_description': 'Other MR'},
            {**shared, 'row_id': 'unsupported', 'finding_id': 'unsupported',
             'dated_subject': inventory[2]['dated_subject'], 'severity': 'not_assessed',
             'source_series_path': '/pet/exam3/250'}]}
        original = json.dumps(payload, sort_keys=True)
        groups = renderer.group_subjects(renderer.normalize_payload(payload))
        self.assertEqual([group['dated_subject'] for group in groups],
                         [inventory[0]['dated_subject'], inventory[2]['dated_subject']])
        self.assertEqual(groups[0]['impacted_sequences'], 2)
        self.assertEqual(groups[0]['finding_count'], 2)
        self.assertEqual(groups[0]['finding_counts'], {'error': 1, 'review': 1})
        self.assertEqual([row['row_id'] for row in groups[0]['rows']], ['mixed-mr', 'mixed-pet', 'other'])
        self.assertEqual(groups[1]['finding_counts'], {'not_assessed': 1})
        self.assertEqual(json.dumps(payload, sort_keys=True), original)

    def test_exam_level_findings_stay_visible_without_inventing_sequence_count(self):
        data = renderer.normalize_payload({'rows': [{'dated_subject': '26-01-01.1_3T1',
                                          'finding': 'Exam identity differs', 'mapping_scope': 'exam'}]})
        groups = renderer.group_subjects(data)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['impacted_sequences'], 0)
        self.assertEqual(groups[0]['finding_count'], 1)

    def test_missing_acquisition_keeps_subject_visible_without_local_findings(self):
        inventory = [{'year': '2026', 'dated_subject': name}
                     for name in ('26-01-01.1_3T1', '26-01-02.1_3T1')]
        payload = {'summary': {'input_inventory': inventory, 'subjects_total': 2,
                              'table_rows': 2, 'finding_records': 2}, 'rows': [
            {'year': '2026', 'dated_subject': inventory[0]['dated_subject'],
             'finding_id': 'local-gap', 'severity': 'error', 'finding': 'Missing images'},
            {'year': '2026', 'dated_subject': inventory[1]['dated_subject'],
             'finding_id': 'external-missing', 'severity': 'miss', 'series': '005',
             'finding': 'Acquisition absent from saved server inventory',
             'source_series_path': '/pet/exam/005', 'mapping_scope': 'series_folder',
             'details': {'evidence_source': 'F07 reconciliation plan'}}]}
        html = renderer.render_html(payload)
        match = re.search(r'<script id="lucid-data" type="application/json">(.*?)</script>', html, re.S)
        restored = json.loads(match.group(1))
        self.assertEqual(restored['subjects'][0]['finding_counts'], {'error': 1})
        missing = restored['subjects'][1]
        self.assertEqual(missing['dated_subject'], inventory[1]['dated_subject'])
        self.assertEqual(missing['finding_counts'], {'miss': 1})
        self.assertEqual(missing['finding_count'], 1)
        self.assertEqual(missing['impacted_sequences'], 1)
        self.assertEqual(missing['rows'][0]['details']['evidence_source'], 'F07 reconciliation plan')
        csv_rows = list(csv.reader(io.StringIO(renderer.render_csv(payload))))
        self.assertEqual(csv_rows[2][5], 'miss')
        self.assertEqual(len(csv_rows), 3)

    def test_exam_count_review_keeps_subject_visible_without_inventing_series(self):
        payload = {'summary': {'subjects_total': 1, 'input_inventory': [
            {'year': '2026', 'dated_subject': '26-04-20.1_3T1'}]}, 'rows': [{
                'year': '2026', 'dated_subject': '26-04-20.1_3T1',
                'finding_id': 'exam-count', 'severity': 'exam',
                'finding': 'FBB has one exam folder; expected two. Verify the scan record.',
                'mapping_scope': 'dated_subject', 'details': {'expected_exams': 2,
                'observed_exams': 1, 'exam_folders': ['7853_04202026']}}]}
        html = renderer.render_html(payload)
        match = re.search(r'<script id="lucid-data" type="application/json">(.*?)</script>', html, re.S)
        restored = json.loads(match.group(1))
        subject = restored['subjects'][0]
        self.assertEqual(subject['finding_counts'], {'exam': 1})
        self.assertEqual(subject['finding_count'], 1)
        self.assertEqual(subject['impacted_sequences'], 0)
        self.assertEqual(subject['rows'][0]['details']['observed_exams'], 1)
        csv_rows = list(csv.reader(io.StringIO(renderer.render_csv(payload))))
        self.assertEqual(csv_rows[1][5], 'exam')

    def test_inventory_mismatches_cannot_silently_omit_subjects(self):
        inventory = [{'year': '2026', 'dated_subject': '26-01-01.1_3T1'}]
        with self.assertRaises(ValueError):
            renderer.render_html({'summary': {'input_inventory': inventory, 'subjects_total': 2}, 'rows': []})
        with self.assertRaises(ValueError):
            renderer.render_html({'summary': {'input_inventory': inventory, 'subjects_total': 1},
                                  'rows': [{'year': '2026', 'dated_subject': '26-01-02.1_3T1'}]})

    def test_embedded_data_is_preserved_without_breaking_out_of_script(self):
        dangerous = '</script><script>window.bad=true</script><img src=x onerror=alert(1)>'
        payload = {'summary': {'complete': True}, 'rows': [{'sequence_description': dangerous,
                   'finding': 'comma, quote " and\nnewline', 'details': {'raw': dangerous}}]}
        result = renderer.render_html(payload)
        self.assertNotIn(dangerous, result)
        self.assertEqual(result.count('<table '), 1)
        match = re.search(r'<script id="lucid-data" type="application/json">(.*?)</script>', result, re.S)
        restored = json.loads(match.group(1))
        self.assertEqual(restored['rows'][0]['sequence_description'], dangerous)
        self.assertEqual(restored['rows'][0]['details']['raw'], dangerous)
        self.assertEqual(restored['rows'][0]['finding'], payload['rows'][0]['finding'])

    def test_missing_identifiers_are_retained_and_labeled(self):
        data = renderer.normalize_payload({'rows': [{'finding': 'Unreadable input'}]})
        self.assertEqual(len(data['rows']), 1)
        row = data['rows'][0]
        self.assertEqual(row['finding'], 'Unreadable input')
        self.assertEqual(row['severity'], 'unknown')
        self.assertIn('unavailable', row['sequence_description'])
        self.assertIn('unavailable', row['dated_subject'])
        self.assertIn('unavailable', row['exam'])
        self.assertIn('unavailable', row['series'])

    def test_declared_row_count_mismatch_cannot_silently_render(self):
        with self.assertRaises(ValueError):
            renderer.render_html({'summary': {'table_rows': 2}, 'rows': [{'finding': 'One row'}]})

    def test_csv_matches_requested_column_order_and_quotes_multiline_values(self):
        payload = {'rows': [{'sequence_description': 'AX "MR", original', 'dated_subject': '25-03-07.1_3T1',
                   'exam': '7021', 'series': '009', 'finding': 'First line\nSecond line',
                   'details': {'nested': 'a,b'}, 'source_series_path': '/remote/exam/009'}]}
        rows = list(csv.reader(io.StringIO(renderer.render_csv(payload))))
        self.assertEqual(rows[0][:5], ['Sequence description', 'Dated-subject folder', 'Exam', 'Series', 'Finding'])
        self.assertEqual(rows[1][:5], ['AX "MR", original', '25-03-07.1_3T1', '7021', '009', 'First line\nSecond line'])
        self.assertEqual(json.loads(rows[1][7]), {'nested': 'a,b'})
        self.assertEqual(rows[1][9], '/remote/exam/009')

    def test_untrusted_csv_text_cannot_become_a_spreadsheet_formula(self):
        for value in ('=HYPERLINK("x")', '+cmd', '-2+3', '@SUM(1)', ' \t=1'):
            with self.subTest(value=value):
                self.assertEqual(renderer._csv_cell(value), "'" + value)
        self.assertEqual(renderer._csv_cell('25-03-07.1_3T1'), '25-03-07.1_3T1')

    def test_rows_with_shared_finding_id_are_not_collapsed(self):
        rows = [{'finding_id': 'exam-identity', 'series': series, 'finding': 'Exam identity differs'}
                for series in ('001', '002')]
        normalized = renderer.normalize_payload({'rows': rows})
        self.assertEqual(len(normalized['rows']), 2)
        self.assertEqual(normalized['rows'][0]['finding_id'], normalized['rows'][1]['finding_id'])

    def test_distinct_series_uids_and_scope_survive_identical_visible_columns(self):
        shared = {'sequence_description': 'Ax MR', 'dated_subject': '25-03-07.1_3T1',
                  'exam': '7021', 'series': '009', 'finding': 'Mixed sequence folder',
                  'finding_id': 'shared', 'mapping_scope': 'series'}
        payload = {'rows': [{**shared, 'series_uid': uid} for uid in ('1.2.3', '1.2.4')]}
        html = renderer.render_html(payload)
        match = re.search(r'<script id="lucid-data" type="application/json">(.*?)</script>', html, re.S)
        restored = json.loads(match.group(1))
        self.assertEqual([row['series_uid'] for row in restored['rows']], ['1.2.3', '1.2.4'])
        self.assertEqual(len(restored['rows']), 2)
        csv_rows = list(csv.reader(io.StringIO(renderer.render_csv(payload))))
        self.assertEqual(csv_rows[0][-2:], ['Series UID(s)', 'Finding scope'])
        self.assertEqual(csv_rows[1][:5], csv_rows[2][:5])
        self.assertEqual([row[-2] for row in csv_rows[1:]], ['1.2.3', '1.2.4'])
        self.assertEqual(csv_rows[1][-1], 'Specific DICOM series')

    def test_ambiguous_folder_scope_is_explicit_without_claiming_one_logical_series(self):
        payload = {'rows': [{'finding': 'Corrupted file in mixed folder',
                   'mapping_scope': 'series_folder_ambiguous', 'series_uid': '1.2.3 | 1.2.4'}]}
        html = renderer.render_html(payload)
        self.assertIn('Series UID(s)', html)
        self.assertIn('Finding scope', html)
        self.assertIn('which logical series is affected cannot be distinguished', html)
        csv_rows = list(csv.reader(io.StringIO(renderer.render_csv(payload))))
        self.assertEqual(csv_rows[1][-2], '1.2.3 | 1.2.4')
        self.assertIn('cannot be distinguished', csv_rows[1][-1])

    def test_cli_refuses_to_overwrite_an_existing_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / 'rows.json', root / 'report.html'
            source.write_text(json.dumps({'rows': []}))
            output.write_text('existing report')
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                renderer.main([str(source), str(output)])
            self.assertEqual(output.read_text(), 'existing report')


if __name__ == '__main__':
    unittest.main()
