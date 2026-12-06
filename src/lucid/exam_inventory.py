"""Review tracer-specific exam-folder counts within a dated subject."""
from pathlib import Path
import re

from .inputs import EXAM_NAME
from .manual_pet import _tracer
from .models import finding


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


def assess_exam_count(root, units, checked_units):
    """Include empty discovered exams; use retained header evidence for tracer."""
    records = (record for _, group, _ in checked_units for record in group)
    tracer, names = _tracer(records)
    basis = 'radiopharmaceutical_metadata'
    if tracer == 'unknown':
        descriptions = {str(record.get('SeriesDescription', ''))
                        for _, group, _ in checked_units for record in group}
        if any(re.search(r'(?<!\d)(?:90|70)[\s_]*-[\s_]*110(?!\d)', description)
               for description in descriptions):
            tracer, basis = 'fbb', 'late_interval_description'
    findings, assessment = check_exam_count(root, (unit.exam for unit in units), tracer,
                                            tracer_basis=basis, tracer_names=names)
    if units and all(unit.standalone for unit in units):
        assessment.update(scope='acquisition', status='not_applicable', manual_review_required=False)
        return [], assessment
    return findings, assessment
