"""Establish PET applicability without guessing the contents of unread units."""
from collections import defaultdict

from .policy import replay_exemption


UNREAD_CODES = {
    'archive_nesting_not_assessed', 'archive_read_error', 'dicom_read_error',
    'directory_read_error', 'empty_archive', 'empty_file', 'empty_pet_raw_archive',
    'file_changed_during_validation', 'no_dicom_or_pet_payload', 'scratch_inside_input',
    'special_file_not_read', 'symlink_not_followed', 'unit_validation_incomplete',
    'unsafe_archive_member', 'unsupported_file',
}


def classify_pet_exams(inventory, checked_units, findings=(), *, root=None):
    """Return per-exam PET, MR-only or unresolved observed inventory evidence."""
    by_exam = defaultdict(list)
    for unit in inventory:
        by_exam[str(unit.exam)].append(unit)
    if not by_exam and root is not None:
        by_exam[str(root)] = []
    checked = {str(unit.path): (records, materialized)
               for unit, records, materialized in checked_units}
    empty_errors = {str(issue.path) for issue in findings
                    if issue.code == 'empty_acquisition' and issue.severity == 'error'}
    result = {}
    for exam, units in sorted(by_exam.items()):
        records, uncertain, raw_paths = [], set() if units else {exam}, []
        checked_empty, unread = set(), False
        for unit in units:
            path = str(unit.path)
            if path not in checked:
                uncertain.add(path)
                continue
            group, materialized = checked[path]
            records.extend(group)
            raw = bool(materialized and (materialized.has_pet_lists or materialized.has_pet_rdfs))
            if raw:
                raw_paths.append(path)
            if not group and not raw:
                if materialized is None or materialized.file_count == 0:
                    checked_empty.add(path)
                expected_empty = (replay_exemption(unit.label, unit.layout)
                                  and (materialized is None or materialized.file_count == 0))
                if not expected_empty:
                    uncertain.add(path)
            if materialized and materialized.dicom_paths and len(materialized.dicom_paths) != len(group):
                uncertain.add(path)
        for issue in findings:
            path = str(issue.path)
            if (issue.code in UNREAD_CODES and (path == exam or path.startswith(exam + '/')
                                                or exam.startswith(path.rstrip('/') + '/'))):
                uncertain.add(path)
                unread = True
        pet = bool(raw_paths) or any(record.get('is_raw')
            or 'PET' in str(record.get('Modality', '')).upper()
            or str(record.get('Modality', '')).upper() == 'PT' for record in records)
        mr = (any(record.get('is_image') for record in records)
              and all(str(record.get('Modality', '')).upper() == 'MR' for record in records))
        classification = 'pet' if pet else 'mr_only' if mr and not uncertain else 'not_assessed'
        result[exam] = {
            'exam': exam, 'classification': classification,
            'reason': ('PET images or validated PET raw data are present.' if pet else
                       'All observed DICOM objects are MR and every acquisition unit is accounted for.'
                       if classification == 'mr_only' else
                       'Empty, unreadable or unclassified acquisition units prevent establishing PET applicability.'),
            'modalities': sorted({str(record.get('Modality', '')).upper() for record in records}),
            'raw_pet_paths': raw_paths, 'uncertain_paths': sorted(uncertain),
        }
        if (classification == 'not_assessed' and uncertain and not unread
                and (not records or mr) and uncertain <= checked_empty & empty_errors):
            result[exam]['covered_by_empty_acquisition'] = sorted(uncertain)
    return result


def empty_acquisition_notes(applicability):
    return [{'code': 'pet_applicability_covered_by_empty_acquisition',
             'message': 'Existing empty-acquisition errors account for this PET-applicability uncertainty.',
             'details': item}
            for item in applicability.values() if item.get('covered_by_empty_acquisition')]
