"""Check the lab's required late-scan manual dynamic PET reconstruction."""
from collections import Counter, defaultdict
from pathlib import Path
import math
import re

from .models import finding
from .pet_protocol import _full_timestamp, _injection_timestamp, _number
from .pet_applicability import classify_pet_exams, empty_acquisition_notes
from .policy import (automatic_pet_completeness_exemption, normalize_description,
                     pet_dynamic_family, pet_static_family)


REQUIRED_FAMILIES = ('i3_dynamic', 'scan_dynamic')


def _tracer(records):
    names = set()
    for record in records:
        for item in record.get('RadiopharmaceuticalInformationSequence') or []:
            if not isinstance(item, dict):
                continue
            values = [item.get('Radiopharmaceutical')]
            values.extend(code.get('CodeMeaning') for code in item.get('RadiopharmaceuticalCodeSequence') or []
                          if isinstance(code, dict))
            names.update(value.strip() for value in values if isinstance(value, str) and value.strip())
    kinds = set()
    for name in names:
        compact = re.sub(r'[^a-z0-9]', '', name.casefold())
        if 'florbetaben' in compact or compact in {'fbb', '18ffbb', 'f18fbb'}:
            kinds.add('fbb')
        if 'pi2620' in compact:
            kinds.add('pi2620')
    return (next(iter(kinds)) if len(kinds) == 1 else 'conflicting' if kinds else 'unknown'), sorted(names)


def _infer_fbb_late(records):
    """Corroborate an Other-labelled late FBB exam without changing its metadata."""
    records = list(records)
    tracer, names = _tracer(records)
    if tracer != 'unknown' or {name.casefold() for name in names} != {'other'}:
        return None
    groups = defaultdict(list)
    for record in records:
        if record.get('is_image'):
            groups[record.get('StudyInstanceUID'), record.get('SeriesInstanceUID')].append(record)
    supporting = []
    for identity, images in groups.items():
        if (not all(isinstance(value, str) and value.strip() for value in identity)
                or not all(str(r.get('Modality', '')).upper() == 'PT'
                           and str(r.get('Manufacturer', '')).upper().startswith('GE ')
                           and r.get('GE_reconstruction_protocol_creator') == 'GEMS_PETD_01'
                           and pet_static_family(str(r.get('SeriesDescription', ''))) == 'static'
                           for r in images)):
            continue
        inputs = []
        for record in images:
            items = record.get('RadiopharmaceuticalInformationSequence')
            if (not isinstance(items, list) or not items
                    or not all(isinstance(item, dict)
                               and str(item.get('Radiopharmaceutical', '')).strip().casefold() == 'other'
                               for item in items)):
                break
            delay = _number(record.get('GE_pet_acquisition_delay_s'))
            scan = _full_timestamp(record.get('GE_pet_scan_datetime'))
            start = _full_timestamp(record.get('GE_pet_acquisition_start'))
            injection = _injection_timestamp(record)
            if (delay is None or delay < 0 or any(t is None for t in (scan, start, injection))
                    or len({t.utcoffset() is None for t in (scan, start, injection)}) != 1):
                break
            inputs.append((delay, scan, start, injection))
        if len(inputs) != len(images) or any(value != inputs[0] for value in inputs):
            continue
        delay, scan, start, injection = inputs[0]
        elapsed = (scan-injection).total_seconds()+delay
        residual = (start-scan).total_seconds()-delay
        if not 5400 <= elapsed <= 6000 or not math.isclose(residual, 0, rel_tol=0, abs_tol=1):
            continue
        supporting.append({'study_instance_uid': identity[0], 'series_instance_uid': identity[1],
                           'path': images[0].get('unit_path'), 'image_objects': len(images),
                           'series_descriptions': sorted({str(r['SeriesDescription']) for r in images}),
                           'injection_datetime': injection.isoformat(), 'source_pet_start_datetime': scan.isoformat(),
                           'recorded_static_start_datetime': start.isoformat(), 'entered_delay_s': delay,
                           'calculated_static_start_after_injection_s': elapsed, 'clock_residual_s': residual})
    if not supporting:
        return None
    return {'tracer': 'fbb', 'tracer_names': names, 'tracer_basis': 'late_static_timing_heuristic',
            'tracer_inference': {'static_start_window_s': [5400, 6000], 'clock_tolerance_s': 1,
                                 'late_series_descriptions': sorted({str(r.get('SeriesDescription', '')) for r in records
                                     if re.search(r'(?<!\d)(?:65|70|90)[\s_]*-[\s_]*110(?!\d)',
                                                  str(r.get('SeriesDescription', '')))}),
                                 'supporting_static_series': supporting}}


def _related(item, path):
    if item.code.startswith('DERIVATIVE_'):
        return False
    paths = [item.path, *item.details.get('files', [])]
    return any(isinstance(value, str) and (value == path or value.startswith(path + '/')
                                          or value.startswith(path + '!')) for value in paths)


def _candidate(records, summary, findings):
    images = [record for record in records if record.get('is_image')]
    if not any(str(record.get('Modality', '')).upper() == 'PT' for record in images):
        return None
    descriptions = {str(record.get('SeriesDescription', '')) for record in images}
    names = {pet_dynamic_family(name) or pet_static_family(name) for name in descriptions}
    inference = summary.get('pet_protocol', {}).get('profile_inference')
    if inference:
        names = {inference['profile']}
    if not names & {'i3_dynamic', 'scan_dynamic', 'static'}:
        return None
    verified = bool(images) and all(
        str(record.get('Modality', '')).upper() == 'PT'
        and str(record.get('Manufacturer', '')).upper().startswith('GE ')
        and record.get('GE_reconstruction_protocol_creator') == 'GEMS_PETD_01'
        for record in images)
    protocols = [record.get('GE_reconstruction_protocol') for record in images]
    automatic = verified and (automatic_pet_completeness_exemption(images)
                             or names == {'static'} and all(isinstance(value, str) and value.strip() for value in protocols)
                             and len({value.strip() for value in protocols}) == 1)
    empty = all(record.get('GE_reconstruction_protocol') in (None, '')
                or isinstance(record.get('GE_reconstruction_protocol'), str)
                and not record['GE_reconstruction_protocol'].strip() for record in images)
    mode = 'automatic' if automatic else 'manual' if verified and empty and len(names) == 1 and None not in names else 'unverified'
    numbering = summary['numbering']
    diagnostics = [item for item in findings if _related(item, summary['path'])]
    image_diagnostics = [item for item in diagnostics
                         if not item.code.startswith('pet_reconstruction_protocol_')
                         and item.code != 'pet_injection_metadata_missing']
    complete = (mode == 'manual' and numbering.get('status') == 'passed'
                and numbering.get('expected_count') is not None
                and numbering.get('unique_dicom_objects') == numbering['expected_count']
                and numbering.get('coverage_missing_count') == 0
                and not image_diagnostics)
    protocol_status = summary.get('pet_protocol', {}).get('status', 'not_assessed')
    valid = complete and protocol_status == 'passed'
    status = ('not_applicable' if mode == 'automatic' else 'passed' if valid else 'failed' if mode == 'manual' and (
        protocol_status == 'failed' or numbering.get('status') in {'failed', 'needs_review'}
        or any(item.severity in {'error', 'review'} for item in image_diagnostics)) else 'not_assessed')
    candidate = {'exam': summary['exam'], 'path': summary['path'],
            'series_number': summary['series_number'],
            'series_instance_uid': summary['series_instance_uid'],
            'series_description': summary['series_description'], 'classification': mode,
            'family': next(iter(names)) if len(names) == 1 and None not in names else None,
            'families': sorted(name for name in names if name),
            'complete': complete, 'protocol_status': protocol_status,
            'compliant': mode == 'manual' and protocol_status == 'passed',
            'valid': valid, 'status': status, 'active': True, 'image_objects': summary['image_objects'],
            'expected_count': numbering.get('expected_count'),
            'coverage_missing_count': numbering.get('coverage_missing_count'),
            'protocol_creator_counts': dict(Counter(str(record.get('GE_reconstruction_protocol_creator'))
                                                   for record in images)),
            'protocol_field_counts': dict(Counter(
                'populated' if str(record.get('GE_reconstruction_protocol') or '').strip()
                else 'blank' if record.get('GE_reconstruction_protocol_present') else 'absent'
                for record in images)),
            'reconstruction_protocols': sorted({str(record['GE_reconstruction_protocol']).strip()
                                               for record in images if record.get('GE_reconstruction_protocol')}),
            'diagnostic_codes': sorted({item.code for item in diagnostics})}
    if inference:
        candidate['profile_inference'] = inference
    return candidate


def _pi2620_static_findings(candidates, tracer_evidence):
    """Reject verified manual statics only with explicit PI2620 tracer evidence."""
    result = []
    for candidate in candidates:
        evidence = tracer_evidence.get(candidate['exam'], {})
        if (candidate['classification'] != 'manual' or candidate['family'] != 'static'
                or evidence.get('tracer') != 'pi2620'
                or evidence.get('tracer_basis') != 'radiopharmaceutical_metadata'
                or not evidence.get('tracer_names')):
            continue
        code = 'manual_pet_static_prohibited'
        candidate.update(valid=False, status='failed', prohibited=True)
        candidate['diagnostic_codes'] = sorted({*candidate['diagnostic_codes'], code})
        result.append(finding(code, 'error', candidate['path'],
                              'Manual static reconstruction is prohibited for PI2620 exams.',
                              exam=candidate['exam'], family='static', tracer='pi2620',
                              tracer_names=evidence['tracer_names'], tracer_basis=evidence['tracer_basis'],
                              series_number=candidate['series_number'],
                              series_instance_uid=candidate['series_instance_uid']))
    return result


def assess_required_manual_families(candidates, required, exam):
    """Check exactly one active, valid manual output for each required profile."""
    families, findings = [], []
    for family in required:
        matching = [candidate for candidate in candidates if family in candidate['families']]
        active = [candidate for candidate in matching if candidate.get('active', True)]
        manual = [candidate for candidate in active if candidate['classification'] == 'manual']
        unknown = [candidate for candidate in active if candidate['classification'] == 'unverified']
        valid = [candidate for candidate in manual if candidate['valid']]
        multiple = len(manual) > 1
        status = ('failed' if multiple else 'not_assessed' if unknown else 'passed' if valid
                  else 'not_assessed' if any(candidate['status'] == 'not_assessed' for candidate in manual)
                  else 'failed')
        reason = ('manual_output_multiple' if multiple else 'manual_output_unverified' if status == 'not_assessed'
                  else 'valid_manual_output' if valid else 'manual_output_missing' if not manual
                  else 'manual_output_invalid')
        paths = [candidate['path'] for candidate in manual]
        superseded = [candidate['path'] for candidate in matching
                      if candidate['classification'] == 'manual' and not candidate.get('active', True)]
        families.append({'family': family, 'status': status, 'reason': reason,
                         'candidate_paths': [candidate['path'] for candidate in matching],
                         'valid_candidate_paths': [candidate['path'] for candidate in valid],
                         'active_candidate_paths': paths, 'superseded_candidate_paths': superseded,
                         'required_active_count': 1, 'active_manual_count': len(manual),
                         'unverified_candidate_paths': [candidate['path'] for candidate in unknown]})
        if multiple:
            findings.append(finding('manual_pet_reconstruction_multiple', 'error', exam,
                                    f'Expected exactly one active manual PET reconstruction for {family}; '
                                    f'observed {len(manual)}.',
                                    exam=str(exam), family=family, expected_count=1,
                                    observed_count=len(manual), candidate_paths=paths,
                                    superseded_candidate_paths=superseded))
    return families, findings


def assess_manual_pet(root, units, series, findings, *, inventory=None):
    """Return additional findings and explicit subject/exam requirement evidence.

    Each required family needs exactly one active, complete, compliant output.
    Image completeness remains separate from parameter compliance, and existing
    findings carry unmet requirements without duplicate absence findings.
    """
    root = Path(root)
    dated_subject = bool(re.match(r'^\d{2}-\d{2}-\d{2}\.\d+_', root.name))
    isolated = bool(units) and all(unit.standalone for unit, _, _ in units)
    scope = 'dated_subject' if dated_subject else 'acquisition' if isolated else 'exam'
    applicability = classify_pet_exams(inventory if inventory is not None else
                                       [unit for unit, _, _ in units], units, findings, root=root)
    mr_only = {exam for exam, item in applicability.items() if item['classification'] == 'mr_only'}
    unresolved = {exam for exam, item in applicability.items() if item['classification'] == 'not_assessed'}
    covered_empty = {exam for exam in unresolved if applicability[exam].get('covered_by_empty_acquisition')}
    records_by_series = defaultdict(list)
    records_by_exam = defaultdict(list)
    triggers = defaultdict(set)
    late_intervals = defaultdict(set)
    description_flags = {}
    for unit, records, _ in units:
        for record in records:
            records_by_series[unit.exam, record.get('StudyInstanceUID'), record.get('SeriesInstanceUID')].append(record)
            records_by_exam[unit.exam].append(record)
            description = str(record.get('SeriesDescription', ''))
            if description not in description_flags:
                description_flags[description] = (
                    bool(re.search(r'(?<!\d)(?:90|70)[\s_]*-[\s_]*110(?!\d)', description)),
                    bool(re.search(r'(?:^|_)min(?:_|$)', normalize_description(description))))
            late, minute = description_flags[description]
            if late and unit.exam not in mr_only:
                late_intervals[unit.exam].add(description)
            if minute and str(record.get('Modality', '')).upper() == 'PT':
                triggers[unit.exam].add(description)
    candidates, candidate_records = [], {}
    for summary in series:
        records = records_by_series[summary['exam'], summary['study_instance_uid'], summary['series_instance_uid']]
        candidate = _candidate(records, summary, findings)
        if candidate:
            candidates.append(candidate)
            candidate_records[candidate['path']] = records
    tracer_evidence, tracer_unavailable = {}, {}
    for exam, records in records_by_exam.items():
        tracer, tracer_names = _tracer(records)
        tracer_evidence[exam] = {'tracer': tracer, 'tracer_names': tracer_names,
                                 'tracer_basis': 'radiopharmaceutical_metadata'}
        if tracer == 'unknown':
            inferred = _infer_fbb_late(records)
            if inferred:
                tracer_evidence[exam] = inferred
            if any(record.get('is_image') and str(record.get('Modality', '')).upper() == 'PT'
                   for record in records):
                evidence = tracer_evidence[exam]
                basis = evidence['tracer_basis']
                if basis == 'radiopharmaceutical_metadata' and exam in late_intervals:
                    basis = 'late_interval_description'
                tracer_unavailable[exam] = finding(
                    'manual_pet_tracer_unavailable', 'error', exam,
                    'PET tracer metadata are missing or unrecognized; explicit tracer identification is required.',
                    tracer_names=tracer_names, tracer_basis=basis,
                    **({'inferred_tracer': evidence['tracer']} if evidence.get('tracer_inference') else {}))
    new = _pi2620_static_findings(candidates, tracer_evidence)
    prohibited_exams = {item.details['exam'] for item in new}
    new.extend(tracer_unavailable.values())
    groups = Counter((candidate['exam'], candidate['family']) for candidate in candidates
                     if candidate['classification'] == 'manual')
    notes = []
    if any(count > 1 for count in groups.values()):
        from .pet_supersession import build_reconstruction_evidence, suppress_superseded_manual_pet
        evidence = {candidate['path']: build_reconstruction_evidence(candidate_records[candidate['path']])
                    for candidate in candidates if candidate['classification'] == 'manual'
                    and groups[candidate['exam'], candidate['family']] > 1}
        notes = suppress_superseded_manual_pet(candidates, series, findings, evidence)
    notes.extend(empty_acquisition_notes(applicability))
    assessment = {'scope': scope, 'status': 'not_applicable',
                  'accepted_descriptions': ['i3_dynamic', 'SCAN_dynamic', 'STATIC 90-110 MIN'],
                  'required_descriptions': ['i3_dynamic', 'SCAN_dynamic'],
                  'required_profiles': list(REQUIRED_FAMILIES),
                  'required_manual_exams': 1 if dated_subject else None,
                  'min_marker_exams': [{'exam': exam, 'descriptions': sorted(names)}
                                       for exam, names in sorted(triggers.items())],
                  'late_interval_exams': [{'exam': exam, 'descriptions': sorted(names)}
                                          for exam, names in sorted(late_intervals.items())],
                  'candidates': candidates, 'exams': [],
                  'pet_applicability': list(applicability.values()), 'mr_only_exams': sorted(mr_only)}
    if notes:
        assessment['informational_notes'] = notes
    manual_exams = sorted({candidate['exam'] for candidate in candidates if candidate['classification'] == 'manual'})
    complete_exams = sorted({candidate['exam'] for candidate in candidates if candidate['complete']})
    unverified_exams = sorted({candidate['exam'] for candidate in candidates
                               if candidate['classification'] == 'unverified'})
    assessment.update(manual_exams=manual_exams, complete_manual_exams=complete_exams,
                      valid_manual_exams=[], unverified_manual_exams=unverified_exams)
    if applicability and len(mr_only) == len(applicability):
        assessment.update(required_manual_exams=0, required_profiles=[], required_descriptions=[],
                          reason='mr_only')
        return new, assessment
    if applicability and len(mr_only | covered_empty) == len(applicability):
        assessment['reason'] = 'covered_by_empty_acquisition'
        return new, assessment
    if isolated and (triggers or candidates):
        assessment['status'] = 'failed' if new else 'not_assessed'
        return [*new, finding('manual_pet_session_unavailable', 'not_assessed', root,
                        'An isolated acquisition cannot establish exam-level manual PET reconstruction retention.')], assessment
    if not dated_subject and not triggers and not late_intervals and not manual_exams:
        if unresolved - covered_empty and any(
                'MR' in applicability[exam]['modalities'] or applicability[exam]['uncertain_paths']
                for exam in unresolved - covered_empty):
            assessment['status'] = 'not_assessed'
            return [*new, *[finding('pet_exam_type_unavailable', 'not_assessed', exam,
                                   'PET reconstruction requirements cannot be established from the available acquisition inventory.',
                                   **applicability[exam]) for exam in sorted(unresolved - covered_empty)]], assessment
        if new:
            assessment['status'] = 'failed'
        return new, assessment
    if dated_subject and len(manual_exams) > 1:
        new.append(finding('manual_pet_multiple_exams', 'error', root,
                           'Manual dynamic PET reconstructions occur in more than one exam of this dated subject.',
                           exams=manual_exams))
    inventory_exams = sorted({unit.exam for unit, _, _ in units
                              if unit.exam != str(root) and root in Path(unit.exam).parents
                              and unit.exam not in mr_only | unresolved})
    if dated_subject and len(late_intervals) > 1:
        required_exams = manual_exams or ([str(root)] if set(late_intervals) - unresolved else [])
    else:
        required_exams = sorted((set(late_intervals or triggers) | set(manual_exams)) - mr_only - unresolved)
    if dated_subject and not required_exams:
        required_exams = inventory_exams if len(inventory_exams) == 1 else [str(root)] if inventory_exams else []
    assessment['candidate_exams'] = inventory_exams
    for exam in sorted(unresolved - covered_empty):
        new.append(finding('pet_exam_type_unavailable', 'not_assessed', exam,
                           'PET reconstruction requirements cannot be established from the available acquisition inventory.',
                           **applicability[exam]))
        assessment['exams'].append({'exam': exam, 'status': 'not_assessed', 'families': [],
                                    'missing_families': [], 'candidate_paths': [],
                                    'reason': 'pet_applicability_unavailable'})
    for exam in required_exams:
        local = [candidate for candidate in candidates if candidate['exam'] == exam or exam == str(root)]
        evidence = tracer_evidence.get(exam, {'tracer': 'unknown', 'tracer_names': []})
        tracer, tracer_names = evidence['tracer'], evidence['tracer_names']
        tracer_basis = evidence.get('tracer_basis', 'radiopharmaceutical_metadata')
        if tracer == 'unknown' and exam in late_intervals:
            tracer, tracer_basis = 'fbb', 'late_interval_description'
        required = (*REQUIRED_FAMILIES, 'static') if tracer == 'fbb' else REQUIRED_FAMILIES
        if tracer == 'fbb' and 'static' not in assessment['required_profiles']:
            assessment['required_profiles'].append('static')
            assessment['required_descriptions'].append('STATIC 90-110 MIN')
        families, count_findings = assess_required_manual_families(local, required, exam)
        new.extend(count_findings)
        states = {family['status'] for family in families}
        status = ('failed' if exam in prohibited_exams or 'failed' in states
                  else 'not_assessed' if 'not_assessed' in states else 'passed')
        missing = [family['family'] for family in families if family['reason'] == 'manual_output_missing']
        unmet = [family['family'] for family in families if family['status'] != 'passed']
        impact = {'exam': exam, 'requirement': 'exactly_one_active_complete_compliant_manual_output_per_required_family',
                  'required_families': list(required), 'unmet_families': unmet,
                  'candidate_exams': inventory_exams,
                  'candidate_paths': [candidate['path'] for candidate in local]}
        assessment['exams'].append({'exam': exam, 'status': status, 'families': families,
                                    'tracer': tracer, 'tracer_names': tracer_names, 'tracer_basis': tracer_basis,
                                    'missing_families': missing, 'candidate_paths': impact['candidate_paths']})
        if evidence.get('tracer_inference'):
            assessment['exams'][-1]['tracer_inference'] = evidence['tracer_inference']
            assessment.setdefault('informational_notes', []).append({
                'code': 'fbb_late_tracer_inferred',
                'message': 'Other-labelled tracer metadata are interpreted as late FBB from the STATIC description and corroborated 90–100-minute post-injection start.',
                'details': {'exam': exam, 'tracer_names': tracer_names, 'tracer_basis': tracer_basis,
                            **evidence['tracer_inference']}})
        if missing:
            new.append(finding('manual_pet_reconstruction_missing', 'error', exam,
                               'Required manual dynamic PET reconstruction families are absent.',
                               **impact, missing_families=missing))
        for family in families:
            if family['status'] == 'passed' or family['reason'] in {'manual_output_missing', 'manual_output_multiple'}:
                continue
            paths = [candidate['path'] for candidate in local
                     if family['family'] in candidate['families']
                     and candidate['classification'] in {'manual', 'unverified'}]
            diagnostics = [item for item in findings if any(_related(item, path) for path in paths)]
            if diagnostics:
                has_complete_images = any(candidate['complete'] for candidate in local
                                          if candidate['family'] == family['family'])
                for item in diagnostics:
                    item.details['manual_pet_requirement'] = impact
                    if family['status'] == 'failed' and not has_complete_images and item.severity == 'review':
                        item.details['original_severity'] = item.severity
                        item.severity = 'error'
            else:
                # Missing protocol evidence must remain visible even when no
                # image-integrity finding exists for the complete image set.
                code = ('manual_pet_reconstruction_invalid' if family['status'] == 'failed'
                        else 'manual_pet_reconstruction_unverified')
                new.append(finding(code, 'error' if family['status'] == 'failed' else 'not_assessed', exam,
                                   'A complete protocol-compliant manual PET reconstruction could not be verified.',
                                   **{**impact, 'candidate_paths': paths}, family=family['family']))
        if tracer == 'conflicting':
            new.append(finding('pet_tracer_conflict', 'error', exam,
                               'Radiopharmaceutical metadata identify both FBB and PI2620 in one exam.',
                               tracer_names=tracer_names))
            assessment['exams'][-1]['status'] = 'failed'
        elif exam in tracer_unavailable:
            assessment['exams'][-1]['status'] = 'failed'
    assessment['valid_manual_exams'] = sorted(item['exam'] for item in assessment['exams']
                                             if item['status'] == 'passed' and item['exam'] in manual_exams)
    states = {item['status'] for item in assessment['exams']}
    assessment['status'] = ('failed' if 'failed' in states or new and any(item.severity == 'error' for item in new)
                            else 'not_assessed' if 'not_assessed' in states else 'passed')
    possible_extra_exams = sorted(set(unverified_exams) - set(manual_exams))
    if dated_subject and assessment['status'] == 'passed' and possible_extra_exams:
        assessment['status'] = 'not_assessed'
        impact = {'requirement': 'exactly_one_manual_pet_exam', 'known_manual_exams': manual_exams,
                  'unverified_exams': possible_extra_exams}
        paths = [candidate['path'] for candidate in candidates
                 if candidate['exam'] in possible_extra_exams and candidate['classification'] == 'unverified']
        diagnostics = [item for item in findings if any(_related(item, path) for path in paths)]
        if diagnostics:
            for item in diagnostics:
                item.details['manual_pet_exam_count_requirement'] = impact
        else:
            new.append(finding('manual_pet_reconstruction_unverified', 'not_assessed', root,
                               'Unverified dynamic PET outputs prevent confirming exactly one manual reconstruction exam.',
                               **impact))
    return new, assessment
