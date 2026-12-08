"""Review tracer-specific exam-folder counts within a dated subject."""
from pathlib import Path
import re

from .inputs import EXAM_NAME
from .manual_pet import _tracer
from .models import finding
from .pet_applicability import classify_pet_exams, empty_acquisition_notes


def check_exam_count(root, exam_paths, tracer, *, tracer_basis='radiopharmaceutical_metadata',
                     tracer_names=()):
    """Check an inventoried exam list without inferring tracer from its size."""
    root = Path(root)
    dated = bool(re.match(r'^\d{2}-\d{2}-\d{2}\.\d+_', root.name))
    exams = sorted({str(Path(path)) for path in exam_paths
                    if Path(path).parent == root and EXAM_NAME.fullmatch(Path(path).name)})
    expected = {'fbb': 2, 'pi2620': 1}.get(tracer)
    assessment = {'scope': 'dated_subject' if dated else 'exam',
                  'status': 'not_applicable' if not dated else 'not_assessed',
                  'tracer': tracer, 'tracer_basis': tracer_basis,
                  'tracer_names': sorted(tracer_names), 'exams': exams,
                  'expected_exam_count': expected, 'observed_exam_count': len(exams),
                  'manual_review_required': False}
    if not dated:
        return [], assessment
    if expected is None:
        return [finding('exam_count_tracer_unavailable', 'not_assessed', root,
                        'Tracer evidence cannot establish the expected exam-folder count.',
                        tracer=tracer, tracer_basis=tracer_basis,
                        tracer_names=sorted(tracer_names), exams=exams)], assessment
    assessment['status'] = 'passed' if len(exams) == expected else 'needs_review'
    if len(exams) == expected:
        return [], assessment
    assessment['manual_review_required'] = True
    return [finding('dated_subject_exam_count', 'exam', root,
                    f'Expected {expected} exam folder(s) for {tracer}; inventoried {len(exams)}. '
                    'Manually verify the scan history and folder inventory.',
                    tracer=tracer, tracer_basis=tracer_basis, tracer_names=sorted(tracer_names),
                    expected_exam_count=expected, observed_exam_count=len(exams), exams=exams,
                    manual_review_required=True)], assessment


def assess_exam_count(root, units, checked_units, *, findings=()):
    """Include empty discovered exams; use retained header evidence for tracer."""
    applicability = classify_pet_exams(units, checked_units, findings, root=root)
    mr_only = {exam for exam, item in applicability.items() if item['classification'] == 'mr_only'}
    unresolved = {exam for exam, item in applicability.items() if item['classification'] == 'not_assessed'}
    covered_empty = {exam for exam in unresolved if applicability[exam].get('covered_by_empty_acquisition')}
    records = (record for unit, group, _ in checked_units if str(unit.exam) not in mr_only | covered_empty
               for record in group)
    tracer, names = _tracer(records)
    basis = 'radiopharmaceutical_metadata'
    if tracer == 'unknown':
        descriptions = {str(record.get('SeriesDescription', ''))
                        for unit, group, _ in checked_units if str(unit.exam) not in mr_only | covered_empty
                        for record in group}
        if any(re.search(r'(?<!\d)(?:90|70)[\s_]*-[\s_]*110(?!\d)', description)
               for description in descriptions):
            tracer, basis = 'fbb', 'late_interval_description'
    issues, assessment = check_exam_count(root, (unit.exam for unit in units
                                                if str(unit.exam) not in mr_only | covered_empty), tracer,
                                         tracer_basis=basis, tracer_names=names)
    assessment.update(pet_applicability=list(applicability.values()), mr_only_exams=sorted(mr_only))
    notes = empty_acquisition_notes(applicability)
    if notes:
        assessment['informational_notes'] = notes
    if units and all(unit.standalone for unit in units):
        assessment.update(scope='acquisition', status='not_applicable', manual_review_required=False)
        return [], assessment
    if assessment['scope'] == 'dated_subject' and applicability:
        if len(mr_only) == len(applicability):
            assessment.update(status='not_applicable', reason='mr_only', expected_exam_count=None,
                              manual_review_required=False)
            return [], assessment
        if unresolved:
            assessment.update(status='not_assessed',
                              reason=('covered_by_empty_acquisition' if unresolved == covered_empty
                                      else 'pet_applicability_unavailable'),
                              manual_review_required=False)
            if unresolved == covered_empty:
                pet = any(item['classification'] == 'pet' for item in applicability.values())
                independent = [issue for issue in issues if issue.code == 'exam_count_tracer_unavailable'
                               or issue.code == 'dated_subject_exam_count'
                               and issue.details['observed_exam_count'] > issue.details['expected_exam_count']]
                if pet and any(issue.severity == 'exam' for issue in independent):
                    assessment.update(status='needs_review', reason='known_pet_exam_count_exceeds_expected',
                                      manual_review_required=True)
                return independent if pet else [], assessment
            existing = {item.path for item in findings if item.code == 'pet_exam_type_unavailable'}
            return [finding('pet_exam_type_unavailable', 'not_assessed', exam,
                            'PET exam-count requirements cannot be established from the available acquisition inventory.',
                            **applicability[exam]) for exam in sorted(unresolved - covered_empty)
                    if exam not in existing], assessment
    return issues, assessment
