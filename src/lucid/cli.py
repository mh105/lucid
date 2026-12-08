"""Command-line entry point; exit status describes validation, not traversal."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys

from . import __version__, validate_exam
from .cohort import apply_duplicate_exam_assessment, assess_duplicate_exams


EXIT_CODES = {"passed": 0, "failed": 1, "needs_review": 1, "not_assessed": 2}


def render_text(report):
    reports = report.get("reports", [report])
    lines = [f"LUCID {__version__}: {report['status']}"]
    cohort = report.get('cohort_assessment', {})
    if cohort.get('unique_group_count'):
        lines.append(f"Duplicate exam-folder groups: {cohort['unique_group_count']}")
    for item in reports:
        lines.extend(["", f"Input: {item['input']}", f"Layout: {item['layout']}",
                      f"Result: {item['status']} ({item['elapsed_seconds']} seconds)",
                      f"Counts: {json.dumps(item['counts'], sort_keys=True)}"])
        grouped = Counter(f["code"] for f in item["findings"])
        lines.append("Finding codes: " + (", ".join(f"{k}={v}" for k, v in sorted(grouped.items())) or "none"))
        for series in item["series"]:
            if series["numbering"]["status"] == "excluded":
                reason = series["numbering"].get("completeness_exclusion", {}).get("reason")
                lines.append("Completeness excluded: " + series["path"] + " — "
                             + (reason.replace("_", " ") if reason else
                                ", ".join(series["numbering"]["allowlist_match"])))
        for entry in item["findings"][:200]:
            lines.extend([f"[{entry['severity']}] {entry['code']}: {entry['path']}",
                          f"  {entry['message']}"])
            if entry["details"]:
                lines.append("  " + json.dumps(entry["details"], sort_keys=True))
        if len(item["findings"]) > 200:
            lines.append(f"Text preview limited to 200 findings; all {len(item['findings'])} are in JSON.")
        lines.append("Scope: " + item["scope"]["limitation"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="LUCID — Lucas Utility for Checking Imaging Data")
    parser.add_argument("--version", action="version", version=f"LUCID {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="Validate local exam/acquisition folders read-only")
    validate.add_argument("paths", nargs="+", type=Path)
    validate.add_argument("--layout", choices=("auto", "server", "flywheel"), default="auto")
    validate.add_argument("--output", type=Path, help="New JSON report; defaults to standard output")
    validate.add_argument("--text", type=Path, help="Optional new human-readable report")
    validate.add_argument("--temp-dir", type=Path, help="Scratch parent for temporary archive extraction")
    validate.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1),
                          help="DICOM inspection processes (default: up to 8 CPUs); use 1 for serial validation")
    validate.add_argument("--ignore-completeness", action="append", default=[], metavar="SERIES_DESCRIPTION",
                          help="Additional exact developmental series description to exclude from completeness checks; repeatable")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be a positive integer.")
    outputs = [p for p in (args.output, args.text) if p is not None]
    if len({p.resolve() for p in outputs}) != len(outputs):
        parser.error("Report paths must be distinct.")
    for output in outputs:
        if output.exists() or output.is_symlink():
            parser.error(f"Report already exists: {output}")
        if not output.parent.is_dir():
            parser.error(f"Report parent does not exist: {output.parent}")
        if any(output.resolve().is_relative_to(p.resolve()) for p in args.paths):
            parser.error("Reports must be outside all input folders.")
    if args.temp_dir:
        if not args.temp_dir.is_dir():
            parser.error("Scratch parent must be an existing directory.")
        if any(args.temp_dir.resolve().is_relative_to(p.resolve()) for p in args.paths):
            parser.error("Scratch parent must be outside all input folders.")

    def progress(event):
        if event["event"] == "unit_started":
            print(f"[{event['index']}/{event['total']}] {event['unit']}", file=sys.stderr, flush=True)

    try:
        reports = [validate_exam(p, layout=args.layout, temp_dir=args.temp_dir, progress=progress,
                                 ignore_completeness=args.ignore_completeness, workers=args.workers)
                   for p in args.paths]
        cohort = assess_duplicate_exams(reports)
        reports = [apply_duplicate_exam_assessment(report, cohort) for report in reports]
        if len(reports) == 1:
            result = reports[0]
            result['cohort_assessment'] = cohort
        else:
            statuses = {r["status"] for r in reports}
            status = next((s for s in ("failed", "needs_review", "not_assessed") if s in statuses), "passed")
            result = {"schema_version": "1.0", "lucid_version": __version__,
                      "status": status, "reports": reports, "cohort_assessment": cohort}
        encoded = json.dumps(result, indent=2, allow_nan=False) + "\n"
        if args.output:
            with args.output.open("x") as target:
                target.write(encoded)
            print(render_text(result), end="")
        else:
            print(encoded, end="")
        if args.text:
            with args.text.open("x") as target:
                target.write(render_text(result))
        return EXIT_CODES[result["status"]]
    except KeyboardInterrupt:
        print("LUCID interrupted; validation is incomplete.", file=sys.stderr)
        return 130
    except Exception as error:
        print(f"LUCID could not complete: {type(error).__name__}: {error}", file=sys.stderr)
        return 3
