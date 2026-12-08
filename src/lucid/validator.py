"""Coordinate the independent checks on local exam and acquisition folders."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
import multiprocessing
import re
import tempfile
import time

from . import __version__
from .models import finding
from .exam_rules import suppress_repeated_early_terminations
from .mr_reformats import assess_mr_reformats
from .derived_mr import is_mip_projection
from .policy import (SERVER_REPLAY_SERIES, completeness_allowlist,
                     completeness_exemption, replay_exemption)


def _status(findings):
    severities = {f.severity for f in findings}
    return next((status for level, status in (("error", "failed"),
                ("exam", "needs_review"), ("review", "needs_review"), ("not_assessed", "not_assessed"))
                if level in severities), "passed")


def _values(records, field):
    values = {}
    for record in records:
        value = record.get(field)
        if value is not None and value != "" and value != []:
            values.setdefault(str(value), value)
    return list(values.values())


def _inside(path, folder):
    return str(path).startswith(str(folder).rstrip('/') + '/')


def consolidate_nested_duplicates(findings, folder_counts):
    """Keep identical nested-copy evidence on its structural finding.

    ``folder_counts`` contains all DICOM objects in each discovered unit. Unknown
    counts cannot establish that an entire repeated series is only a copy.
    """
    result, structures = [], {}
    for item in findings:
        if item.code != 'nested_series_folder':
            result.append(item)
            continue
        if item.path not in structures:
            structures[item.path] = finding(item.code, item.severity, item.path,
                                             item.message, **item.details)
            result.append(structures[item.path])
        target = structures[item.path]
        target.details['nested_paths'] = sorted(set(target.details.get('nested_paths', []))
                                                | set(item.details.get('nested_paths', [])))
    if not structures:
        return result
    all_nested = [path for item in structures.values() for path in item.details['nested_paths']]
    conflicts = {item.details.get('sop_instance_uid') for item in findings
                 if item.code == 'conflicting_sop_pixels'}
    owners, covered = {}, defaultdict(lambda: defaultdict(set))
    for item in result:
        if (item.code != 'duplicate_sop_instance' or item.severity != 'review'
                or item.details.get('byte_identical') is not True
                or item.details.get('sop_instance_uid') in conflicts):
            continue
        files = item.details.get('files', [])
        if len(files) < 2 or any(not isinstance(path, str) for path in files) or len(set(files)) != len(files):
            continue
        candidates = []
        for target in structures.values():
            roots = [next((root for root in target.details['nested_paths'] if _inside(path, root)), None)
                     for path in files]
            outside = [path for path, root in zip(files, roots) if root is None]
            nested_roots = [root for root in roots if root is not None]
            if (len(outside) == 1 and len(set(nested_roots)) == len(files) - 1
                    and not any(_inside(outside[0], root) for root in all_nested)):
                candidates.append(target)
        if not candidates:
            continue
        target = max(candidates, key=lambda value: len(value.path))
        owners[id(item)] = target
        for path in files:
            folders = [folder for folder in folder_counts if _inside(path, folder)]
            if folders:
                covered[target.path][max(folders, key=len)].add(item.details['sop_instance_uid'])
    for item in result:
        if item.code != 'duplicate_series_number' or item.severity != 'review':
            continue
        folders = item.details.get('folders', [])
        if len(item.details.get('series_instance_uids', [])) != 1 or len(folders) < 2:
            continue
        for target in structures.values():
            counts = covered[target.path]
            outside = [folder for folder in folders if not any(
                folder == root or _inside(folder, root) for root in target.details['nested_paths'])]
            if (len(outside) == 1 and not any(outside[0] == root or _inside(outside[0], root)
                                              for root in all_nested)
                    and len({frozenset(counts[folder]) for folder in folders}) == 1
                    and all(folder_counts.get(folder, 0) > 0 and len(counts[folder]) == folder_counts[folder]
                            for folder in folders)):
                owners[id(item)] = target
                break
    kept = []
    for item in result:
        target = owners.get(id(item))
        if target is None:
            kept.append(item)
            continue
        counts = target.details.setdefault('consolidated_duplicate_counts', {})
        counts[item.code] = counts.get(item.code, 0) + 1
        target.details.setdefault('consolidated_duplicate_findings', []).append(item.to_dict())
    return kept


def _nested_header_findings(units, existing):
    """Different series in real child directories can establish an unlabeled boundary."""
    from .inputs import _exam_for, nested_series_finding

    groups = defaultdict(list)
    paths = {Path(unit.path): records for unit, records, _ in units}
    standalone = [path for path, records in paths.items() if records
                  and path.name.lower() != 'acquisitions'
                  and any(child != path and child.is_relative_to(path) for child in paths)
                  and not any(child.is_relative_to(path / 'acquisitions') for child in paths)]
    for unit, records, _ in units:
        unit_path = Path(unit.path)
        ancestors = [path for path in (unit_path, *unit_path.parents)
                     if path.parent.name.lower() == 'acquisitions']
        detached = [path for path in standalone if unit_path == path or unit_path.is_relative_to(path)]
        parent = ancestors[-1] if ancestors else min(detached, key=lambda path: len(path.parts)) if detached else unit_path
        groups[parent].extend(records)
    found = []
    for parent, records in groups.items():
        if parent.name.lower() == 'acquisitions':
            continue
        if any(item.code == 'nested_series_folder' and item.path == str(parent) for item in existing):
            continue
        by_folder = defaultdict(set)
        for record in records:
            # ZIP member directories are storage paths, not filesystem acquisitions.
            source = Path(record['path'].split('!', 1)[0])
            if record.get('SeriesInstanceUID'):
                folder = source.parent
                if folder.is_relative_to(parent) and all(part.lower() in {'files', 'dicom'}
                                                         for part in folder.relative_to(parent).parts):
                    folder = parent
                by_folder[folder].add(record['SeriesInstanceUID'])
        if not by_folder or len(set().union(*by_folder.values())) < 2:
            continue
        nested = [folder for folder, uids in by_folder.items()
                  if folder != parent and len(uids) == 1 and uids != by_folder.get(parent)]
        if nested:
            found.append(nested_series_finding(parent, nested, _exam_for(parent)))
    return found


def _series_checks(records, path, allowlist):
    from .completeness import check_completeness

    findings = []
    for field in ("StudyInstanceUID", "SeriesNumber", "Modality", "SOPClassUID",
                  "PatientID", "PatientName", "StudyID", "StudyDate"):
        values = _values(records, field)
        if len(values) > 1:
            findings.append(finding("inconsistent_series_header", "review", path,
                                    f"{field} varies within one SeriesInstanceUID.",
                                    field=field, values=values))
    images = [r for r in records if r.get("is_image")]
    for field in ("Rows", "Columns", "PixelSpacing", "BitsAllocated", "SamplesPerPixel",
                  "PhotometricInterpretation", "PixelRepresentation"):
        values = _values(images, field)
        if len(values) > 1 and not (field == "PixelSpacing" and is_mip_projection(images)):
            findings.append(finding("varying_image_geometry", "review", path,
                                    f"{field} varies within the series; check sequence expectations.",
                                    field=field, values=values))
    by_number = defaultdict(list)
    for record in images:
        if record.get("InstanceNumber") is not None:
            by_number[str(record["InstanceNumber"])].append(record)
    for number, group in by_number.items():
        if len({r.get("SOPInstanceUID") for r in group}) > 1:
            findings.append(finding("duplicate_instance_number", "review", path,
                                    "Distinct image objects share an InstanceNumber.",
                                    instance_number=number, files=[r["path"] for r in group]))
    numbered_findings, numbering = check_completeness(records, path)
    exempt = completeness_exemption(records, allowlist)
    if exempt:
        findings.extend(item for item in numbered_findings
                        if item.code in {"duplicate_pet_image_index", "expected_counts_inconsistent"})
        numbering = {**numbering, "status": "excluded", "allowlist_match": exempt,
                     "exclusion_scope": "completeness_only"}
    else:
        findings.extend(numbered_findings)
    return findings, numbering


def _exam_checks(units, layout, allowlist, input_findings=()):
    from .pet_protocol import check_pet_protocol

    findings = _nested_header_findings(units, input_findings) if layout == 'flywheel' else []
    summaries = []
    exams = defaultdict(list)
    sop_uids = defaultdict(list)
    for unit, records, materialized in units:
        exams[unit.exam].append((unit, records, materialized))
        for record in records:
            if record.get("SOPInstanceUID"):
                sop_uids[record["SOPInstanceUID"]].append(record)
    # SOP identities are global, including across exams in a dated folder.
    for uid, group in sop_uids.items():
        if len(group) < 2:
            continue
        pixel_hashes = {r["decoded_pixel_sha256"] for r in group
                        if r.get("decoded_pixel_sha256")}
        file_hashes = {r.get("file_sha256") for r in group if r.get("file_sha256")}
        conflict = len(pixel_hashes) > 1
        findings.append(finding("conflicting_sop_pixels" if conflict else "duplicate_sop_instance",
                                "error" if conflict else "review", group[0]["unit_path"],
                                "The same SOPInstanceUID has conflicting pixel content." if conflict else
                                "A SOPInstanceUID occurs more than once; duplicate objects require review.",
                                sop_instance_uid=uid, files=[r["path"] for r in group],
                                byte_identical=len(file_hashes) == 1 and all(r.get("file_sha256") for r in group)))
    for exam, groups in exams.items():
        records = [r for _, group, _ in groups for r in group]
        for field in ("PatientID", "PatientName", "StudyID", "StudyInstanceUID"):
            values = _values(records, field)
            if len(values) > 1:
                findings.append(finding("inconsistent_exam_identity", "review", exam,
                                        f"Multiple {field} values occur within this exam.",
                                        field=field, values=values))
        numbers, series = defaultdict(list), defaultdict(list)
        folder_numbers = defaultdict(set)
        for unit, group, _ in groups:
            match = re.match(r"^(\d+)(?:_|$)", unit.label)
            if match:
                folder_numbers[str(int(match.group(1)))].add(str(unit.path))
        for record in records:
            if record.get("SeriesNumber") is not None:
                numbers[str(record["SeriesNumber"])].append(record)
            key = (record.get("StudyInstanceUID"), record.get("SeriesInstanceUID"))
            series[key].append(record)
        flagged_numbers = set()
        for number, group in numbers.items():
            uids = sorted({r["SeriesInstanceUID"] for r in group if r.get("SeriesInstanceUID")})
            paths = sorted({r["unit_path"] for r in group if r.get("unit_path")})
            if len(uids) > 1 or len(paths) > 1:
                flagged_numbers.add(number)
                findings.append(finding("duplicate_series_number", "review", exam,
                                        "SeriesNumber occurs in multiple series or folders.",
                                        series_number=number, series_instance_uids=uids, folders=paths))
        for number, paths in folder_numbers.items():
            if len(paths) > 1 and number not in flagged_numbers:
                findings.append(finding("duplicate_series_number", "review", exam,
                                        "Multiple acquisition folders have the same numeric series prefix.",
                                        series_number=number, folders=sorted(paths), number_source="folder_label"))
        checked, protocols = {}, {}
        for key, group in series.items():
            path = group[0].get("unit_path", exam)
            series_findings, numbering = _series_checks(group, path, allowlist)
            if any(str(record.get("Modality", "")).upper() == "PT" for record in group):
                protocol_findings, protocols[key] = check_pet_protocol(group, path)
                series_findings.extend(protocol_findings)
            checked[key] = (group, series_findings, numbering)
        assess_mr_reformats(list(checked.values()), [*input_findings, *findings])
        suppress_repeated_early_terminations(list(checked.values()), [*input_findings, *findings])
        for (study_uid, series_uid), (group, series_findings, numbering) in checked.items():
            path = group[0].get("unit_path", exam)
            findings.extend(series_findings)
            summary = {"exam": exam, "path": path, "study_instance_uid": study_uid,
                       "series_instance_uid": series_uid,
                       "series_number": group[0].get("SeriesNumber"),
                       "series_description": _values(group, "SeriesDescription"),
                       "modality": _values(group, "Modality"),
                       "dicom_objects": len(group), "image_objects": sum(bool(r.get("is_image")) for r in group),
                       "numbering": numbering}
            if (study_uid, series_uid) in protocols:
                summary["pet_protocol"] = protocols[study_uid, series_uid]
            summaries.append(summary)
        if layout == "flywheel":
            has_pet = any(str(r.get("Modality", "")).upper() == "PT" or r.get("is_raw") or
                          "PET" in str(r.get("Modality", "")).upper() for r in records)
            has_pet = has_pet or any(m.has_pet_rdfs for _, _, m in groups)
            if has_pet and not any(m.has_pet_lists for _, _, m in groups):
                isolated = all(getattr(unit, "standalone", False) for unit, _, _ in groups)
                findings.append(finding("pet_list_session_unavailable" if isolated else "missing_pet_lists",
                                        "not_assessed" if isolated else "error", exam,
                                        "An isolated acquisition cannot establish session-level petLists.zip retention."
                                        if isolated else "PET exam has no valid, nonempty petLists.zip archive."))
    return findings, summaries


def _inspect_batch(paths):
    from .dicom import inspect_dicom
    from .metadata_cache import MetadataCache

    cache = MetadataCache()
    return [inspect_dicom(actual, display_path=display, metadata_cache=cache)
            for actual, display in paths]


def _inspect_paths(paths, workers, stack, pools):
    # Amortize process startup and IPC across images, preserving input order.
    if workers == 1 or len(paths) < 64:
        yield from _inspect_batch(paths)
        return
    if not pools:
        pools.append(stack.enter_context(ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context("spawn"))))
    batches = (paths[start:start + 64] for start in range(0, len(paths), 64))
    try:
        for batch in pools[0].map(_inspect_batch, batches):
            yield from batch
    except BaseException:
        # Stop queued reads and finish active reads before archive scratch exits.
        pools.pop().shutdown(wait=True, cancel_futures=True)
        raise


def validate_exam(path, *, layout="auto", temp_dir=None, progress=None, ignore_completeness=(), workers=1):
    from .derivatives import validate_derivatives
    from .inputs import discover_units, materialize_unit

    started = datetime.now(timezone.utc).isoformat()
    clock = time.monotonic()
    allowlist = completeness_allowlist(ignore_completeness)
    root = Path(path).expanduser().absolute()
    if layout not in ("auto", "server", "flywheel"):
        raise ValueError("layout must be auto, server, or flywheel")
    if not isinstance(workers, int) or isinstance(workers, bool) or workers < 1:
        raise ValueError("workers must be a positive integer")
    scratch = Path(temp_dir if temp_dir is not None else tempfile.gettempdir()).expanduser().resolve()
    if not scratch.is_dir() or scratch.is_relative_to(root.resolve()):
        raise ValueError("Scratch parent must be an existing directory outside the input folder")
    selected_layout, units, findings = discover_units(root, layout=layout)
    results, unit_summaries = [], []
    counts = Counter()
    counts["expected_empty_replay_folders"] = 0
    pools = []
    with ExitStack() as stack:
        for index, unit in enumerate(units, 1):
            if progress:
                progress({"event": "unit_started", "unit": str(unit.path), "index": index, "total": len(units)})
            before = len(findings)
            records = []
            replay = None
            try:
                with materialize_unit(unit, temp_dir=scratch) as materialized:
                    findings.extend(materialized.findings)
                    counts["files"] += materialized.file_count
                    counts["archives"] += materialized.archive_count
                    replay = replay_exemption(unit.label, selected_layout, materialized.has_pet_rdfs)
                    for record, file_findings in _inspect_paths(
                            materialized.dicom_paths, workers, stack, pools):
                        findings.extend(file_findings)
                        counts["dicom_files_checked"] += 1
                        if record:
                            record["unit_path"] = str(unit.path)
                            records.append(record)
                    if materialized.file_count == 0:
                        if selected_layout == "server" and replay:
                            counts["expected_empty_replay_folders"] += 1
                        else:
                            findings.append(finding("empty_acquisition", "error", unit.path,
                                                    "Sequence/acquisition folder is empty."))
                    elif not records and not materialized.has_pet_lists and not materialized.has_pet_rdfs:
                        findings.append(finding("no_dicom_or_pet_payload", "error", unit.path,
                                                "Folder contains no readable DICOM objects or validated PET raw archive."))
                    series = _values(records, "SeriesInstanceUID")
                    modalities = set(str(r.get("Modality", "")).upper() for r in records)
                    if len(series) > 1:
                        findings.append(finding("mixed_series_folder", "review", unit.path,
                                                "One sequence/acquisition folder contains multiple SeriesInstanceUIDs.",
                                                series_instance_uids=series))
                    if {"MR", "PT"} <= modalities:
                        findings.append(finding("mixed_mr_pet_folder", "error", unit.path,
                                                "MR and PET images are mixed within one sequence/acquisition folder."))
                    if selected_layout == "flywheel":
                        findings.extend(validate_derivatives(materialized.derivative_folder, records,
                                                             display_path=str(unit.path),
                                                             derivative_paths=getattr(materialized, "derivative_paths", None),
                                                             temp_dir=scratch))
                    # Keep metadata only; extracted pixel files are removed on context exit.
                    results.append((unit, records, materialized))
            except (OSError, ValueError) as error:
                findings.append(finding("unit_validation_incomplete", "not_assessed", unit.path,
                                        "This unit could not be fully validated.",
                                        error_type=type(error).__name__, error=str(error)))
            unit_summaries.append({"path": str(unit.path), "exam": str(unit.exam),
                                   "dicom_objects": len(records),
                                   "replay": replay,
                                   "initial_status": _status(findings[before:])})
            if progress:
                progress({"event": "unit_completed", **unit_summaries[-1], "index": index, "total": len(units)})
    exam_findings, series = _exam_checks(results, selected_layout, allowlist, findings)
    findings.extend(exam_findings)
    findings = consolidate_nested_duplicates(findings, {str(unit.path): len(records)
                                                       for unit, records, _ in results})
    from .manual_pet import assess_manual_pet
    manual_findings, manual_assessment = assess_manual_pet(root, results, series, findings, inventory=units)
    findings.extend(manual_findings)
    from .exam_inventory import assess_exam_count
    exam_count_findings, exam_count_assessment = assess_exam_count(root, units, results, findings=findings)
    findings.extend(exam_count_findings)
    counts['manual_pet_exams'] = len(manual_assessment['manual_exams'])
    counts['complete_manual_pet_exams'] = len(manual_assessment['complete_manual_exams'])
    counts['valid_manual_pet_exams'] = len(manual_assessment.get('valid_manual_exams', []))
    counts['superseded_manual_pet_series'] = sum(
        not candidate.get('active', True) for candidate in manual_assessment.get('candidates', []))
    counts['pet_protocol_mismatch_series'] = sum(
        item.get('pet_protocol', {}).get('status') == 'failed' and not item.get('manual_pet_supersession')
        for item in series)
    counts['pet_protocol_unassessed_series'] = sum(
        item.get('pet_protocol', {}).get('status') == 'not_assessed' and not item.get('manual_pet_supersession')
        for item in series)
    counts['manual_pet_requirement_failed_exams'] = sum(
        exam['status'] == 'failed' for exam in manual_assessment['exams'])
    counts["units"] = len(units)
    counts["series"] = len(series)
    counts["image_objects"] = sum(s["image_objects"] for s in series)
    counts["completeness_exempt_series"] = sum(s["numbering"]["status"] == "excluded" for s in series)
    counts["automatic_pet_completeness_exempt_series"] = sum(
        s["numbering"].get("completeness_exclusion", {}).get("reason") == "automatic_pet_reconstruction"
        for s in series)
    for code, counter in (("early_termination_repeated", "early_terminated_repeated_series"),
                          ("incomplete_multiband_interleaving", "incomplete_multiband_series")):
        counts[counter] = sum(any(note.get("code") == code
                                  for note in s["numbering"].get("informational_notes", [])) for s in series)
    counts["interleaved_early_terminated_repeated_series"] = sum(
        any(note.get("code") == "early_termination_repeated"
            and note.get("details", {}).get("interleaved_terminal_volume")
            for note in s["numbering"].get("informational_notes", [])) for s in series)
    counts["findings"] = len(findings)
    report = {"schema_version": "1.0", "lucid_version": __version__, "input": str(root),
            "layout": selected_layout, "status": _status(findings), "run_status": "completed",
            "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds": round(time.monotonic() - clock, 3),
            "dependencies": {name: version(name) for name in ("pydicom", "numpy", "nibabel")},
            "scope": {"local_only": True, "source_access": "read_only",
                      "source_inventory_comparison": "excluded",
                      "completeness_allowlist": list(allowlist.values()),
                      "server_replay_series_allowlist": sorted(SERVER_REPLAY_SERIES),
                      "derivatives": "checked" if selected_layout == "flywheel" else "not_applicable",
                      "limitation": "A local folder alone cannot reveal a wholly absent exam/series "
                                    "or establish the cause of an incomplete acquisition."},
            "counts": dict(counts), "finding_counts": dict(Counter(f.severity for f in findings)),
            "units": unit_summaries, "series": series,
            "manual_pet_assessment": manual_assessment,
            "exam_count_assessment": exam_count_assessment,
            "findings": [f.to_dict() for f in findings]}
    from .cohort import assess_duplicate_exams, apply_duplicate_exam_assessment
    assessment = assess_duplicate_exams([report])
    report = apply_duplicate_exam_assessment(report, assessment)
    report["cohort_assessment"] = assessment
    return report
