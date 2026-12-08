"""Cross-subject exam-folder checks using saved report inventory only."""
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import re

from .inputs import EXAM_NAME
from .models import finding


CODE = 'duplicate_exam_folder_across_subjects'
_DATED_SUBJECT = re.compile(r'\d{2}-\d{2}-\d{2}\.\d+_3T\d+')


def _inventory(report):
    """Map lexically normalized exam paths to owners and recorded Study UIDs."""
    if report.get('layout') != 'server':
        return {}
    root = Path(os.path.normpath(report['input']))
    exams = {}
    for field in ('units', 'series'):
        for item in report.get(field, []):
            path = Path(os.path.normpath(item['path']))
            if not path.is_absolute() or not path.is_relative_to(root):
                continue
            exam = next((parent for parent in (path, *path.parents)
                         if EXAM_NAME.fullmatch(parent.name)), None)
            if exam is None:
                continue
            owner = next((parent for parent in exam.parents if _DATED_SUBJECT.fullmatch(parent.name)), None)
            if owner is None:
                continue
            entry = exams.setdefault(str(exam), {'owner': str(owner), 'uids': set(),
                                                 'series_seen': False, 'uid_missing': False})
            if field == 'series':
                entry['series_seen'] = True
                uid = item.get('study_instance_uid')
                if isinstance(uid, str) and uid.strip():
                    entry['uids'].add(uid.strip())
                else:
                    entry['uid_missing'] = True
    return exams


def assess_duplicate_exams(reports):
    """Return unique naming groups across the provided server-report inventories.

    Full exam basenames are compared; StudyInstanceUID is corroborating evidence,
    never a prerequisite for reporting a reused folder name. No paths are read,
    resolved through symlinks, or inventoried beyond the provided reports.
    """
    exams = {}
    for report in reports:
        for path, item in _inventory(report).items():
            current = exams.setdefault(path, {'owner': item['owner'], 'uids': set(),
                                              'series_seen': False, 'uid_missing': False})
            current['uids'].update(item['uids'])
            current['series_seen'] |= item['series_seen']
            current['uid_missing'] |= item['uid_missing']
    names = defaultdict(list)
    for path in sorted(exams):
        names[Path(path).name.casefold()].append(path)
    groups = []
    for name, paths in sorted(names.items()):
        owners = sorted({exams[path]['owner'] for path in paths})
        if len(owners) < 2:
            continue
        copies = [{'exam_path': path, 'dated_subject_path': exams[path]['owner'],
                   'study_instance_uids': sorted(exams[path]['uids']),
                   'study_uid_missing': exams[path]['uid_missing'] or not exams[path]['series_seen']}
                  for path in paths]
        uids = sorted({uid for copy in copies for uid in copy['study_instance_uids']})
        evidence = ('conflicting' if len(uids) > 1 else 'unavailable' if not uids
                    else 'incomplete' if any(copy['study_uid_missing'] for copy in copies) else 'consistent')
        groups.append({'group_id': 'duplicate-exam-folder-'+hashlib.sha256(name.encode()).hexdigest()[:16],
                       'exam_name': Path(paths[0]).name, 'exam_paths': paths, 'owner_paths': owners,
                       'copies': copies, 'study_uid_evidence': evidence,
                       'study_instance_uids': uids, 'byte_identity_assessed': False})
    return {'status': 'failed' if groups else 'passed', 'scope': 'provided_server_reports',
            'unique_group_count': len(groups),
            'affected_subject_count': len({owner for group in groups for owner in group['owner_paths']}),
            'groups': groups}


def apply_duplicate_exam_assessment(report, assessment):
    """Return a copy with local references to the current supplied cohort result.

    Reapplication replaces only this rule's findings. Image counts, all other
    findings, and MR/PET assessments are retained exactly.
    """
    updated = deepcopy(report)
    inventory = _inventory(report)
    local = []
    group_ids, owners = set(), set()
    for group in assessment['groups']:
        paths = sorted(set(group['exam_paths']) & inventory.keys())
        by_owner = defaultdict(list)
        for path in paths:
            by_owner[inventory[path]['owner']].append(path)
        for owner, own_paths in sorted(by_owner.items()):
            local.append(finding(CODE, 'error', own_paths[0],
                                 'The same full exam-folder name occurs under different dated-subject folders.',
                                 group_id=group['group_id'], exam_name=group['exam_name'],
                                 dated_subject_path=owner, local_exam_paths=own_paths,
                                 exam_paths=group['exam_paths'], owner_paths=group['owner_paths'],
                                 study_uid_evidence=group['study_uid_evidence'],
                                 study_instance_uids=group['study_instance_uids'],
                                 copies=group['copies'], byte_identity_assessed=False).to_dict())
            group_ids.add(group['group_id'])
            owners.add(owner)
    prior = any(item['code'] == CODE for item in report['findings'])
    if not local and not prior and 'cohort_assessment' not in report:
        return updated
    updated['findings'] = [item for item in updated['findings'] if item['code'] != CODE] + local
    updated['finding_counts'] = dict(Counter(item['severity'] for item in updated['findings']))
    updated['counts']['findings'] = len(updated['findings'])
    levels = set(updated['finding_counts'])
    updated['status'] = ('failed' if 'error' in levels else 'needs_review' if levels & {'review', 'exam'}
                         else 'not_assessed' if 'not_assessed' in levels else 'passed')
    updated['cohort_assessment'] = {'status': 'failed' if local else 'passed', 'scope': assessment['scope'],
                                   'unique_group_count': len(group_ids), 'group_ids': sorted(group_ids),
                                   'affected_subject_count': len(owners), 'local_reference_count': len(local),
                                   'cohort_unique_group_count': assessment['unique_group_count']}
    return updated
