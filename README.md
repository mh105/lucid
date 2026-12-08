# LUCID — Lucas Utility for Checking Imaging Data

**Current version: 0.3.16** · Python 3.10+

LUCID validates local PET-MR exam folders, dated subject folders containing
multiple exams, and individual series/acquisitions. It supports the legacy
server layout and local Flywheel downloads. It never contacts Flywheel and
opens source data read-only. Archives are processed in disposable scratch space;
reports must be written outside the input folders.

Its rules include lab-specific GE PET-MR completeness and reconstruction
policies. Review the [implemented checks](#implemented-checks) before applying
them to another acquisition protocol.

## Changes in 0.3.16

- Flag the same canonical exam-folder name under different dated-subject paths,
  including across years. Link every affected copy to one shared duplication
  group and retain all locations and available StudyInstanceUID evidence.
  Compare full exam names, so an exam number reused with a different date does
  not trigger this rule. The check covers only the supplied input inventory;
  it does not establish byte identity or choose a copy to delete.

## Changes in 0.3.15

- Infer a late FBB exam when tracer names are only `Other`, supported late-PET
  descriptions are present, and consistent recorded clocks place the STATIC
  frame start 90–100 minutes after injection. Require a nonnegative entered
  delay and agreement with the source/output clocks within one second.
  Record the heuristic evidence and continue checking every required manual
  reconstruction. Explicit FBB/PI2620 metadata retain precedence.

## Changes in 0.3.14

- Check the verified linear `(per del, mean PW, REF) eASL DelEnc 3PLD VasCrush`
  composite against its independently declared GE delay count and spatial grid.
  Validate every per-delay, full-label PW and reference stack; missing entire
  components or individual planes remain findings. Keep the raw six-pass model.
- Report acquisition folders nested inside another series/acquisition as a
  structural error. Consolidate duplicate-SOP and series-number reviews only
  when byte-identical nested copies fully explain them, retaining the evidence
  on the structural finding. Continue inspecting all files and preserve pixel
  conflicts, uncertain duplicates and unrelated findings. Flywheel storage
  wrappers and ordinary ZIP member directories remain supported.

## Changes in 0.3.13

- Recognize complete later localizer repeats when earlier missing orientation
  groups were consolidated into terminal or internal numbering findings.
  Individual missing slices and incomplete later repeats remain findings.
- For GE `HV 3PLoc Reference`, allow positive TR changes and uniform in-plane
  recentering when the reference frame, protocol, physical slice planes and
  grid dimensions agree and a clean, complete three-plane repeat is available.
  Record the replacement series and the observed TR and position changes.

## Changes in 0.3.12

- Calculate manual static PET start after injection from the recorded injection
  datetime, source PET start, and entered reconstruction delay. Starts before
  90 minutes are errors; there is no upper cutoff or fixed delay window.
  Retain source/output clock agreement within one second. Both manual dynamic
  profiles still require zero delay for FBB and PI2620.

## Changes in 0.3.11

- Widen the manual static PET source-relative acquisition delay to 15–25
  minutes inclusive (20 minutes ±5). The recorded delay must still agree with
  the source/output clocks within one second; dynamic outputs still require zero.

## Changes in 0.3.10

- Use independently declared cardiac phases for `aMRI - Anatomy`; its inherited
  acquisition total includes a separate Preview stack. Check FastCINE PC outputs
  against the declared phases and five verified output types, and B1 maps
  against their declared two-output spatial prescription.
- Validate GE Dixon MRAC components, interpolated `Sag CUBE T2` and AIF outputs,
  derived CBF maps, and the raw six-pass DelEnc ASL profile with their specific
  reconstruction dimensions. Unsupported metadata and missing images remain
  findings; received counts do not establish their own expected totals.
- Accept contiguous reformat numbering offsets only with independent full-source
  field-of-view proof. Source acquisition times may span one second when the
  target retains the exact acquisition start.
- Recognize `3Plane Loc SSFSE`, `Station 1`, and `Calibration Scan` through the
  existing guarded localizer and coil-calibration models.
- Treat explicitly marked rotating MIP and pasted whole-body localizer images
  as derived outputs with unknown planned counts. Validate every image's grid
  and retain internal gaps and integrity findings.
- Use the independently declared full image total for the verified original
  `SOURCE: DTI_108_7s_2thick_2space_DL` profile when it corroborates the prescribed
  directions and received b0/diffusion image types; do not reinterpret zero b0
  metadata on other diffusion outputs.
- Accept a shorter final manual dynamic PET frame when preceding frames have
  the required 300-second duration, all declared frames contain 89 distinct
  physical slice planes, and frame ordering, timing, and duration fields agree.
  Preserve the shortened duration as information. Missing slices, shortened
  non-final frames, and other reconstruction mismatches remain findings.

## Changes in 0.3.9

- Recognize `HV 3PLoc Reference` with the existing orientation-grouped localizer
  completeness checks.
- Validate the confirmed GE `ASSET Cal` and `Cal RM:8HRBrain` reconstructed
  body/head-coil outputs using declared counts, receive-coil identity, and
  matching physical grids. Missing coils or planes, inconsistent metadata,
  and unsupported calibration profiles remain findings.

## Changes in 0.3.8

- Assess explicitly derived, orthogonal MR reformats against a trusted original
  source's physical field of view before accepting inherited acquisition counts
  as a false-positive output-count mismatch. Record the source and geometric
  evidence. Partial, unmatched, or ambiguous reformats remain for review;
  original-acquisition early-stop rules and integrity checks remain in effect.

## Changes in 0.3.7

- Recognize an original GE 2D diffusion acquisition that stops during an
  interleaved final volume, after complete preceding volumes. A validated
  odd/even physical-slice prefix is accepted as an early stop without requiring
  a later complete repeat. Its numbering, spatial, and volume-count findings
  become an informational note; observed and prescribed counts remain intact.
  Other missing-slice patterns and integrity findings remain reportable.

## Changes in 0.3.6

- Exempt the confirmed LO text-length warning for `SeriesDescription (0008,103E)`
  only when its complete value is
  `SOURCE: Ax WMn v1 nTE4 pf70 bw62 ti500 rt2200 sr100 arc2x2 DLhigh du5:43`.
  The full description is preserved. Other descriptions, fields, and reader
  warnings retain their existing behavior; source DICOMs are not rewritten.

## Changes in 0.3.5

- Ignore server processing folders named `mri` directly beneath a dated-subject
  folder, before discovery and validation. Copies in these folders no longer
  contribute duplicate-image findings or manual PET reconstruction candidates.

## Changes in 0.3.4

- Check dated-subject PET exam counts: exactly two for FBB and one for PI2620.
  Deviations use severity `exam` and require manual verification, including
  documented skipped scans and repeated exams. Tracer evidence is independent
  of the observed folder count.
- Display `exam` findings in the HTML report. The report also supports `miss`
  findings supplied from external missing-acquisition reconciliation evidence;
  local DICOM validation does not discover wholly absent acquisitions.

## Changes in 0.3.3

- Accept `VPFXS` as the equivalent of `VPFX-S` when checking manual i3/static
  PET reconstruction methods. The recorded value remains intact in evidence.
  SCAN dynamic reconstructions continue to require `VPHD`.
- Exempt the confirmed LO text-length warning for `SoftwareVersions (0018,1020)`
  during its normal metadata conversion. The complete original software-version
  value is retained. Length warnings in other fields and other parser warnings
  remain reportable. This exception does not rewrite source DICOMs.

Spatial-count reviews, unsupported localizer assessments, pixel checks, and
other validation policies retain their existing behavior.

## Install

Clone the repository and install into a virtual environment:

```sh
git clone https://github.com/mh105/lucid.git
cd lucid
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
lucid --version
```

The distribution name is `lucas-lucid`; its Python module and executable are
both `lucid`. Dependencies are pydicom, NumPy, and NiBabel. Additional pixel
decoding plugins may be needed for compressed DICOM transfer syntaxes. Missing
decoders produce explicit `not_assessed` findings.

For an existing Python environment, `python -m pip install .` is sufficient.
To deploy without a source checkout, build a wheel as described under
[development](#development-and-validation), then install that wheel.

## Command line

```sh
lucid validate /data/2025/25-06-13.1_3T1 \
  --output /reports/subject.json --text /reports/subject.txt

lucid validate /downloads/subject/session --layout flywheel \
  --temp-dir /scratch --output /reports/flywheel.json

lucid validate /data/exam1 /data/exam2 --output /reports/batch.json

lucid validate /data/exam --ignore-completeness MY_DEVELOPMENTAL_RECON \
  --output /reports/subject.json
```

`--layout auto` is the default. It recognizes numeric server series folders and
Flywheel acquisitions/archives. Use `--layout server` or `--layout flywheel` to
resolve ambiguous downloads. Only files under the supplied input are inspected;
an isolated acquisition cannot establish session-wide PET raw-data retention.
In server layouts, a processing folder named `mri` directly under a dated-subject
folder is ignored, including its contents. Other folders and Flywheel acquisitions
named `mri` remain eligible for validation.

Without `--output`, JSON is written to standard output. Progress goes to standard
error. `--output` and `--text` create new files and refuse existing report paths.
Report parent directories must already exist. `--temp-dir` must exist and be
outside all inputs; otherwise the system temporary directory is used.

### Validation speed

Version 0.3.2 reduces repeated DICOM reads, metadata conversion, geometry work,
and PET evidence serialization. Every image still receives the full integrity,
pixel decoding, identity, completeness, and applicable protocol checks.

The 0.3.2 single-worker path also reuses warning-free scalar metadata conversions
within each acquisition or worker batch. Reuse requires identical stored bytes,
VR, character encoding, and pydicom configuration; mutable record lists remain
independent. Values that emitted warnings are converted again on each image.
Every file retains its own metadata record. A changed value is converted
separately, so within-series identity/geometry discrepancies and mixed-series
or mixed-MR/PET folders remain detectable.

A small optional C extension accelerates ordinary buffered explicit-VR,
little-endian header parsing with the tested pydicom 3.0.2 reader. It retains
pydicom's public raw-element constructor, value conversion, and pixel decoder.
Other encodings, unsupported structures, custom hooks/configuration, malformed
lengths, and unsupported pydicom versions use the original reader. Installation
without a compiler still provides the Python implementation and metadata cache;
a platform wheel includes the native extension. No additional runtime packages
are required.

On the same 20,087-DICOM exam on the lab server, fresh single-worker runs measured:

| Version | Validation wall time |
|---|---:|
| 0.2.20 | 67.2 seconds |
| 0.3.1 | 45.5 seconds |
| 0.3.2, native reader enabled | 29.7 seconds |
| 0.3.2, Python reader fallback | 33.9 seconds |

The 0.3.2 native result averages two runs: 35% less time than 0.3.1 and
2.26 times faster than 0.2.20. These validation API timers exclude interpreter
startup and report serialization. The installed CLI took 32.4 seconds including
both. Inputs were warmed on a shared NAS/server; these are single-exam results,
not cold-read or whole-cohort throughput. All compared report content matched
after excluding version and run timing fields.

The CLI uses up to eight DICOM inspection processes by default. Set `--workers N`
to choose the process count, or `--workers 1` for serial inspection. Files are
processed in batches and merged in their original order, so parallelism preserves
finding order and cross-image checks. Archives remain available until their
inspection workers finish. Small acquisitions avoid process startup.

The Python API keeps serial inspection by default; pass `workers=8` to opt in.
Scripts that enable workers must call validation inside an
`if __name__ == '__main__':` guard. When scheduling several subjects concurrently,
budget the total inspection processes across all jobs rather than giving every
subject all CPUs. For thousands of subjects, validate dated-subject folders
individually so image metadata can be released between subjects.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | All applicable implemented checks passed |
| 1 | At least one error or finding requiring review |
| 2 | Unassessed checks without a stronger finding, or invalid CLI arguments |
| 3 | Unexpected execution or report-writing failure; no completed result |
| 130 | Interrupted; validation is incomplete |

Batch exit codes reflect the strongest finding across inputs. Inspect the JSON
`finding_counts` as well: a failed/review result may also contain unassessed
checks. Traversal completion and data-validation success are distinct.

## Python API

```python
from lucid import validate_exam

report = validate_exam('/data/exam', layout='auto', temp_dir='/scratch')
print(report['status'])
for item in report['findings']:
    print(item['severity'], item['code'], item['path'])
```

The returned dictionary is JSON serializable. It includes package/dependency
versions, input/layout, timings, counts, series numbering summaries, and findings
with evidence. Severity is `error`, `exam`, `review`, or `not_assessed`; overall status
is `failed`, `needs_review`, `not_assessed`, or `passed`. An optional `progress`
callback receives a dictionary at each series/acquisition boundary.

The CLI compares exam folders across all supplied inputs. A single Python call
also compares dated-subject folders within its input. For reports collected in
separate calls, run the same cohort check after collecting the complete queue:

```python
from lucid.cohort import assess_duplicate_exams, apply_duplicate_exam_assessment

assessment = assess_duplicate_exams(reports)
reports = [apply_duplicate_exam_assessment(report, assessment) for report in reports]
print(assessment['unique_group_count'])
```

Each affected dated subject receives a linked error; `unique_group_count`
counts underlying duplication groups independently of these local references.

`ignore_completeness=['MY_DEVELOPMENTAL_RECON']` extends the built-in completeness
allowlist. The corresponding CLI option is repeatable `--ignore-completeness`.
Custom entries match the full DICOM `SeriesDescription`, ignoring case and treating
spaces and underscores equivalently; custom entries do not use prefixes or wildcards.
Any sequence description containing `NOT_DIAGNOSTIC_`, including bm20,
is exempt from missing-index and incomplete-coverage findings. Matching is
case-insensitive and normalizes spaces and underscores. The exact built-in
entries also include `3D Saved State - AutoSave`.
All images in a series must match an exact allowlist entry or the
`NOT_DIAGNOSTIC_` rule before completeness findings are excluded.
Exclusions remain explicit in JSON (`series[].numbering.status = "excluded"`)
and text. Pixel corruption, decoding, headers, duplicate objects, PET raw retention,
and derivative checks still run for these acquisitions.

## Implemented checks

- **Embedded headers:** searches actual stored PixelData, and decoded samples
  for compressed images. A bare `DICM` byte sequence does not generate a finding.
  Coherent file-meta and matching donor SOP identifiers establish a corruption
  finding; partial supporting header structure requires review. No preamble,
  donor subject ID, or complete donor dataset is required.
- **Files and archives:** zero-byte/unreadable DICOMs, truncated values, native
  pixel-length consistency, pixel decoding, ZIP/gzip integrity, repeated ZIP
  member names, unsafe members, and explicit unsupported-input findings.
  `.img`, `.ima`, `.dcm`, `.dicom`, and recognizable extensionless datasets are
  supported. ZIP and gzip members are checked without changing source files.
- **Single-volume MR completeness:** validates one image per physical spatial
  location against GE `Locations in Acquisition (0021,104F)`. Split water/fat,
  in-phase/out-of-phase, and derived susceptibility outputs are assessed as
  separate volumes. GE `Images in Series (0025,1007)` is retained as metadata
  but never supplies an expected file total; acquisition-level image counts and
  inherited echo counts are not blindly multiplied into output counts.
- **GE ZTE-MRAC output totals:** original, single-echo, single-timepoint 3D
  ZTE-MRAC outputs use a consistent positive integer `ImagesInAcquisition
  (0020,1002)` on every image. Both the unique DICOM count and distinct physical
  slice-plane count must match this total. GE `Locations in Acquisition` remains
  acquisition metadata; it does not override this reconstructed output total.
  The count is not hardcoded to 116 and no `120 - 4` correction is applied.
  Missing or conflicting counts and unsupported ZTE dimensions remain explicit;
  numbering, corruption, duplicate, and other integrity checks still run.
- **Localizer completeness:** original, 2D, single-echo, single-timepoint
  `3-Plane Localizer` and `HV 3PLoc Reference` series have a separate path.
  It compares unique DICOM objects and distinct
  planes, grouped by orientation, against a consistent GE `Locations in
  Acquisition` count on every image. It does not require all images to be
  parallel or assume 21 images or equal counts per orientation. Unsupported
  localizer dimensions, unavailable counts, and invalid geometry remain explicit;
  numbering gaps, duplicate images, and the other integrity checks still run.
  Whole missing orientation groups can be treated as an early termination when
  a complete later localizer in the same exam matches the protocol, sampling
  parameters, and every retained image's orientation and physical position.
  Individual missing planes within a retained group remain findings. The
  exception records the missing groups and replacement series as information.
- **GE coil calibration completeness:** the confirmed original 3D, single-echo
  magnitude `ASSET Cal` and `Cal RM:8HRBrain` profile requires a consistent
  `ImagesInAcquisition` total on every image, equal to four times the declared
  acquisition locations: two reconstructed planes per acquisition location for
  each of the `BODY` and `RM:8HRBrain` receive coils. Each coil must contain one
  image at every reconstructed plane on matching physical grids with regular
  spacing and slice thickness equal to twice that spacing. The expected total is
  independent of received images; GE `ImagesInSeries` remains informational.
  Missing coils/planes and unsupported metadata remain findings. Other coil
  names, reconstruction factors, and calibration profiles are not inferred.
- **Derived MR projections:** images explicitly marked `DERIVED` and
  `PROJECTION IMAGE` in `ImageType` are not treated as a parallel spatial volume.
  Inherited acquisition locations do not predict the number of collapse or
  vascular projection outputs. Their planned output count remains unknown and
  informational; internal numbering gaps, inconsistent count headers, and all
  other integrity checks still run.
- **Multi-volume MR completeness:** checks spatial coverage within temporal,
  acquisition, or echo groups supported by the geometry. A fallback uses
  InstanceNumber cycles only when their correspondence to physical positions
  is consistent. `NumberOfTemporalPositions`, when available, supplies the
  planned temporal dimension. Repeated b0 images/diffusion directions do not
  collapse into one volume. An unavailable planned temporal total remains
  explicitly unassessed for original MR while observed-volume spatial coverage
  is checked. For derived MR outputs, missing planned-count metadata alone is
  informational: JSON retains `expected_count: null`,
  `planned_count_assessment: "unknown"`, and `informational_notes`, without a
  finding or an overall status penalty. Actual index gaps, spatial discrepancies,
  inconsistent count headers, and the other integrity checks still produce findings.
  Original GE 2D diffusion outputs with complete preceding volumes and a
  geometry-verified odd/even acquisition prefix in the terminal partial volume
  are classified as early stops under lab policy. Their numbering, spatial,
  and volume-count discrepancies are informational; a complete later repeat
  is not required for this specific pattern. JSON preserves the actual counts,
  retained planes, and suppressed findings. This pattern-based classification
  does not independently prove the acquisition or transfer history.
  Other shortened acquisitions with a consecutive prefix of received volumes can be
  recognized as an early stop when a complete, valid later matching acquisition
  occurs in the same exam. The trailing-volume discrepancy then becomes an informational note;
  internal gaps and unexplained incomplete spatial coverage remain findings.
  Repeat matching checks protocol and sampling parameters; a terminal `RPT`
  description marker is allowed when the remaining matching criteria agree.
  Matching incomplete repeats cannot supply a replacement: their temporal
  findings remain visible as errors when no complete matching later acquisition
  is available. Known integrity findings also disqualify a later replacement.
  Repeat suppression is limited to multi-volume original MR and supported
  multi-plane localizers; incomplete manual PET reconstructions remain findings
  even when a later PET reconstruction is complete.
- **PET completeness:** follows standard `ImageIndex` and the declared
  `SeriesType`: slices for static/whole-body, slices times time slices for
  dynamic, and slices times R-R intervals times time slots for gated PET.
  Missing dimensions are unassessed. Generic InstanceNumber alone does not
  replace PET's dimensional index. Under the lab's automatic-reconstruction
  convention, GE `i3_dynamic` and `SCAN_dynamic` series (including the observed
  `e+1 ` prefix) with a consistent nonblank GE Recon Protocol
  `(0009,10E4)` from `GEMS_PETD_01` on every image are excluded from completeness
  findings. Ordinary `ProtocolName` or a series number alone does not establish
  this exclusion. Corruption, duplicate-image, identity and mixing checks remain
  active, and the exclusion and suppressed completeness evidence remain in JSON.
  When a missing InstanceNumber explains all missing PET ImageIndex positions,
  verified frame and slice geometry consolidates these into one missing-DICOM
  error with the PET coverage evidence attached. Independent or unproven
  ImageIndex discrepancies retain their own coverage finding.
- **Exam folders repeated across subjects:** the same full canonical server exam
  name under different dated-subject paths is a duplication/naming error, even
  when the dated-subject labels match but their year paths differ. Repeated
  observations of the same exam path are counted once. Different date suffixes
  and ordinary repeated Flywheel session labels are not matches. Available
  StudyInstanceUIDs corroborate or qualify the evidence; missing or conflicting
  UIDs do not make the folder-name collision valid. JSON retains one shared
  cohort group with all locations and linked findings on affected subjects.
- **Exam-folder count:** dated-subject folders require exactly two FBB exam
  folders or one PI2620 exam folder, including wholly empty discovered exams.
  Radiopharmaceutical metadata identify the tracer independently of exam count;
  a 70-110 or 90-110 description supplies the existing FBB fallback only when
  explicit tracer metadata are unavailable. Unknown or conflicting tracer
  evidence leaves this check unassessed. Count deviations use severity `exam`
  and require manual review of the scan history and inventory. Documented skipped
  early scans and repeated exams remain visible; a count deviation alone does
  not establish data loss. An isolated exam or acquisition cannot establish this
  dated-subject-folder requirement. JSON retains `exam_count_assessment`.
- **Manual PET reconstruction retention:** every dated subject folder must have
  exactly one exam with manual PET outputs. Both `i3_dynamic` and
  `SCAN_dynamic` (including `e+1 ` prefixes) are required. The selected late FBB
  exam additionally requires `STATIC 90-110 MIN`. Manual static reconstructions
  in explicitly identified PI2620 exams are errors, even when their images are
  complete and their reconstruction parameters pass.
  Radiopharmaceutical names and coded meanings identify the tracer; a shared
  fluorine-18 radionuclide or a copied static description cannot identify it.
  An unlabelled exam can be identified as late FBB by a 90-110 or 70-110
  description, including MRAC images. Explicit PI2620 metadata take precedence.
  A candidate is
  identified as manual when all images verify the GE private creator and have
  an unfilled reconstruction-protocol field.
  Each required type needs at least one output that passes count, coverage,
  integrity and reconstruction-protocol checks. A unique late-interval exam
  takes precedence over early injection exams. When no reconstruction or timing
  marker identifies an exam, a single inventoried exam folder supplies its ID;
  ambiguous multiple-exam inputs retain a subject-level finding with the candidate
  exam paths. Early FBB exams do not acquire a separate static requirement.
  Incomplete manual outputs
  remain findings even when another valid output of the same type satisfies the requirement.
  Existing findings carry an unmet requirement when they already explain it.
  JSON retains the assessment and candidate evidence; an isolated acquisition
  cannot establish exam-wide retention and is explicitly unassessed.
- **Manual PET reconstruction protocol:** each manual candidate is checked on
  every image against the lab's prescribed profile. Spatial slice count is a
  protocol requirement independent of the count declared in the DICOM. It is
  not applied to unrelated static, automatic or developmental PET series.
  Recognized manual static outputs retain their parameter checks when present,
  including prohibited PI2620 static outputs. Populated-protocol static outputs
  do not satisfy manual retention; their ordinary integrity and completeness
  checks still run.

  | Recorded setting | SCAN_dynamic | i3_dynamic | STATIC 90-110 MIN |
  |---|---|---|---|
  | Reconstruction method | VPHD: VUE Point HD | VPFX-S: TOF with SharpIR | VPFX-S: TOF with SharpIR |
  | Slices per spatial volume | 89 | 89 | 89 |
  | Matrix | 192 x 192 | 256 x 256 | 256 x 256 |
  | Reconstruction diameter | 256 mm | 300 mm | 300 mm |
  | Iterations / subsets | 4 / 16 | 3 / 28 | 3 / 28 |
  | Post-filter code | 0: disabled | 1: enabled | 1: enabled |
  | Post-filter cutoff | 0.0 mm | 4.0 mm | 4.0 mm |
  | Z-axis filter | None: flag 0, ratio 0 | Standard: flag 2, ratio 4 (dimensionless) | Standard: flag 2, ratio 4 (dimensionless) |
  | Cardiac 3D filter | None | None | None |
  | Frame duration | 300 seconds; complete final frame may be shorter | Same | One 1200-second volume |
  | Injection start time `(0018,1072)` | Present and nonblank | Same | Same |
  | Injection start date/time `(0018,1078)` | Present and nonblank | Same | Same |
  | Recorded acquisition delay | Zero for FBB and PI2620 | Zero for FBB and PI2620 | Nonnegative; calculated static start at least 90 minutes after injection; agrees with source/output clocks within 1 second |
  | Attenuation correction | Measured | Measured | Measured |
  | Truncation completion | Off | Off | Off |
  | Head attenuation acquisition / segmentation | ZTEAC / ZTE | ZTEAC / ZTE | ZTEAC / ZTE |
  | Output type | Dynamic, noncardiac | Dynamic, noncardiac | Static, noncardiac; one time slice |
  | MRAC left / posterior / superior shifts | Zero | Zero | Zero |
  | Activity calibration | Applied; BQML; calibration identifier present | Same | Same |
  | Normalization | Applied; calibration identifier present | Same | Same |
  | Randoms / scatter / deadtime corrections | Singles / On / On | Same | Same |

  Static `NumberOfTimeSlices` is optional. When declared it must be one;
  static type, image indices and observed 89-plane geometry establish the volume independently.

  Recorded FOVs are checked with explicit units and floating-point tolerances,
  including consistency with matrix and pixel spacing. Observed complete frames
  must contain 89 distinct physical planes. A spatial deficit already explained
  by missing DICOMs remains the existing completeness finding rather than a
  second prescription error. Adjacent observed dynamic frame starts are compared with
  the prescribed 300-second spacing; frame durations are assessed separately.
  A single final dynamic frame may have a consistent positive duration below
  300 seconds when at least one preceding frame has the required duration.
  This exception requires complete declared frame indices, 89 distinct slice
  planes per frame, unique image identities, matching duration fields, and
  contiguous frame starts. It retains the actual duration as an informational
  note and does not establish why the acquisition ended. Missing slices,
  shortened earlier frames, and conflicting metadata retain their findings.
  The frame total is not fixed at eight: the intended full
  source interval cannot be established from the output's own count alone.

  Both injection fields are required in `RadiopharmaceuticalInformationSequence
  (0054,0016)` on every manual reconstruction image. A missing/empty sequence or
  missing/blank field is an `error`, with affected image counts retained in the
  per-setting evidence. One injection field does not substitute for the other.
  These presence checks apply to all manual profiles. Static timing additionally
  uses the recorded injection datetime as its post-injection reference.

  GE private fields are decoded through their private creators, including
  nested MRAC sequences and remapped private blocks. A definite mismatch emits
  `pet_reconstruction_protocol_mismatch` (`error`), also used for missing
  required injection timestamps; other missing, unsupported or uninterpretable
  required evidence emits
  `pet_reconstruction_protocol_unavailable` (`not_assessed`). Findings aggregate
  affected settings per series. JSON `series[].pet_protocol` retains each
  setting's expected values, observations and assessment. Candidate `complete`
  describes image completeness/integrity; `valid` additionally requires protocol
  compliance. `manual_pet_assessment.valid_manual_exams` requires every applicable
  profile, including static in the selected FBB exam. Unknown tracer metadata
  remain visible when the FBB static requirement or PI2620 static prohibition
  cannot be established; a late-interval label alone cannot certify compliance.

  Static timing uses GE source scan datetime `(0009,xx0D)`, entered delay
  `(0009,xx6B)`, and `RadiopharmaceuticalStartDateTime (0018,1078)`:
  `static start after injection = source scan datetime - injection datetime + delay`.
  A result below 5400 seconds (90 minutes) is an `error`; exactly 90 minutes
  passes. There is no upper cutoff or fixed accepted delay range. Thus a source
  start at 40 minutes with a 50-minute delay passes, as does a source start at
  90 minutes with zero delay. A source start at 70 minutes with zero delay fails.
  Negative delays are errors. The entered delay must still agree with output
  acquisition start `(0009,xx6C)` minus source scan datetime within one second;
  that tolerance does not relax the 90-minute minimum.
  Missing, unreadable, conflicting injection datetimes or incompatible timestamp
  timezone information leave timing `not_assessed`. The existing required
  injection-field presence checks still apply. The injection reference comes
  from DICOM headers and is not independently verified against REDCap. The
  separate static frame-duration check still requires 1200 seconds.

  The lab-confirmed filter pairs are exact: i3 and static require post-filter code 1
  (`post_filter`, `(0009,xxBA)`) with a 4.0-mm cutoff (`post_filt_parm`,
  `(0009,xxBB)`), and Z-filter flag 2 (Standard) with a dimensionless ratio of
  4.0 (`ir_z_filter_flag` / `ir_z_filter_ratio`, `(0009,xxDB)` / `(0009,xxDC)`).
  SCAN requires post-filter code 0 with a 0.0-mm cutoff, and Z-filter flag 0
  (None) with ratio 0.0. The post-filter cutoff and Z-filter ratio are separate
  parameters; the ratio is not measured in millimetres. A numeric code different
  from the prescribed code is a mismatch (`error`), including other positive
  post-filter codes. Unavailable or uninterpretable values remain unassessed.
  Iterations and subsets are decoded
  from `GEMS_PETD_01` private fields `(0009,10B2)` and `(0009,10B3)` in the
  usual private block; i3 requires 3 and 28, and SCAN requires 4 and 16.
  The lab-confirmed SCAN DICOM reconstruction-method target is `VPHD`.
  The separate console VPFX Mode control does not override that target.
  VPFX Mode On is an accepted lab acquisition assumption and is not independently
  checked in reconstructed DICOMs; it generates no per-series finding.
  For Flywheel inputs, the lab treats retained `petLists.zip` list-mode data as
  supporting evidence for this assumption. The existing archive-integrity and
  PET list-mode retention checks still apply.
  `VPHD-S` is a reconstruction-method mismatch (`error`): SCAN requires
  exactly `VPHD`, and i3 requires `VPFX-S`. Missing or unrecognized method
  encodings remain unassessed.
  GUI Replay/button order, selection of a non-MOCO input LST, the exact
  Default-versus-Others calibration selector and calibration/attenuation-map
  quality remain explicit limitations when not established by output metadata.
  Historical calibration file IDs/dates and inactive Q.Clear beta values are not
  fixed targets. Automatic PET outputs retain their completeness exclusion and
  do not satisfy the manual-output requirement.
- **GE diffusion output totals:** modern original, single-echo 2D directional
  DTI uses Locations in Acquisition times the sum of GE diffusion directions
  `(0019,10E0)` and T2/b0 volumes `(0019,10DF)`. `ImagesInAcquisition` is ignored
  for this model, including disagreement with the calculated count. Reverse-
  polarity b0 reference outputs do not inherit the full DTI volume total:
  received-volume spatial coverage is checked, and an unavailable separate
  planned reference-volume total remains informational. Recognized original GE diffusion
  modes 2 and 7 can use a consistent positive `ImagesInAcquisition (0020,1002)`
  total divisible by the spatial count. This narrower fallback checks the
  declared exported-image total; it does not prove that the full prescribed
  scan finished. It does not use GE Images in Series, image-count maxima, or
  inherited acquisition totals on derived ADC/maps or MR projections.
- **GE product ASL:** documented GE technique and image-type metadata identify
  the perfusion-weighted and proton-density passes. Two declared passes imply
  two spatial volumes; NEX/NumberOfAverages does not multiply the output count.
  Completeness checks each pass separately, so an omitted whole pass or a
  duplicate PW pass replacing PD remains a finding. Generic research ASL and
  derived CBF maps do not inherit this two-pass requirement.
- **GE multi-echo complex MR/QSM:** original 3D exports can be grouped by
  `EchoNumbers` and GE image component `(0043,102F)` from the verified private
  creator. Each echo/component stack receives a slice-position check, including
  comparison of spatial grids across stacks. The echo and component counts are
  not hardcoded. Single-volume maps retain their spatial-volume check even when
  their headers inherit the source's multi-echo metadata. A consistent
  acquisition-image total supplies an expected output
  count only when corroborated by declared locations, echoes, and component
  metadata; otherwise received-stack spatial coverage is still checked.
- **Numbering observations:** actual internal index gaps are distinguished from
  missing end slices/volumes and from unavailable count metadata. Missing final
  images alone do not establish early termination or a pass. Internal image,
  temporal-position and PET-index gaps are errors; this classification does not
  assign an acquisition, reconstruction or transfer cause. An incomplete
  multiband acquisition can have an expected interleaved partial terminal volume.
  That narrow exception requires declared multiband and acquisition-order
  evidence; the absence of a final image alone cannot suppress a gap error.
  For original GE 2D images without usable multiband/timing metadata, an exact
  odd/even interleaved spatial prefix in only the last partial volume can also
  be treated as an early stop when a later matching acquisition has complete
  coverage. Earlier volumes must be complete, and this exception records the
  repeat and spatial evidence without asserting a verified multiband factor.
  The report records the selected counting
  mode, count sources, spatial/temporal coverage, and explicit exclusions.
  When a validated numbering layout fully explains a spatial-coverage deficit,
  only `image_number_gaps` or `missing_images_at_end` is reported. The surviving
  finding retains the spatial evidence, and JSON retains per-volume coverage.
  Matching deficit counts alone do not establish overlap. Independent spatial
  grid problems, duplicate images, and unresolved geometry remain visible.
- **Headers and mixing:** selected identity and encoding fields are checked at
  exam/series level, grouping by study and series UIDs. Distinct series sharing
  a number, series split between folders, multiple series in one folder, and
  MR/PT mixed within one supposed series folder are flagged. PET and MR across
  an exam are expected. Slice position, diffusion encoding, and per-image PET
  rescale slope are allowed to vary.
- **Duplicate images:** repeated SOP Instance UIDs and repeated InstanceNumbers
  are flagged. Conflicting decoded pixels claiming one SOP UID are errors.
  Identical pixels at different legitimate spatial/time positions alone are
  insufficient evidence of duplicated images.
- **Empty folders:** empty Flywheel acquisitions and ordinary empty server
  series are errors. Server series `30001`–`30009` are allowlisted REPLAY
  acquisitions: empty folders are expected and produce no finding. This local
  convention uses the series number and requires no Flywheel reference. Flywheel
  REPLAY acquisitions are identified by a valid, nonempty `petRDFS.zip`, without
  a number-based exemption for empty acquisitions. JSON records the REPLAY basis
  in `units[].replay` and counts expected empty server REPLAY folders separately.
  The exemption covers emptiness only; any files present still receive the other
  validation checks, and PET list-mode retention remains required as applicable.
- **PET list mode:** Flywheel PET exams require a valid nonempty `petLists.zip`
  somewhere in the supplied exam. Its ZIP members are streamed for CRC integrity
  without expanding large raw payloads. Series `30501` is not hardcoded.
  An isolated acquisition reports session coverage as unassessed.
- **Flywheel derivatives:** checks NIfTI/JSON presence, readability, local series
  association, physical geometry, plane counts, pixels/scaling, and available
  temporal/diffusion grouping against the local DICOMs. Server inputs skip these
  checks. Raw-only acquisitions do not require image derivatives. Resampled or
  otherwise unsupported mappings remain unassessed rather than passing.

PET raw ZIP validation establishes a readable nonempty data payload and archive
integrity. It does not decode proprietary GE list-mode/RDFS events or certify
their acquisition duration. Multi-frame pixel decoding is attempted, but
multi-frame numbering completeness and derivative assembly are unassessed.
Symlinks are not followed and remain explicit coverage findings.

LUCID cannot detect an entirely absent series from a single local copy without
external acquisition evidence. Source inventories/checksums and transfer-route
comparisons are outside v1. A pass covers the implemented applicable checks;
it does not certify all possible imaging corruption or acquisition quality.

## Repository contents

- `src/lucid/`: validator, policies, command line, and optional native reader.
- `tests/`: synthetic regression tests; no server access or imaging dataset required.
- `reporting/`: helpers to normalize reports and render standalone HTML/CSV tables.
- `pyproject.toml` and `setup.py`: package metadata and optional extension build.

Imaging data, generated reports, local audit receipts, environment-specific
helper scripts, and build outputs are not committed. Validation reports retain
input paths and may include identity fields when relevant to a finding.

## Development and validation

```sh
python -m pip install '.[test]'
python -m pytest
python -m pytest reporting
python -m pip install build
python -m build
```

Tests exercise the known corruption pattern and byte coincidences, truncation,
archives, folder discovery, duplicates, interruption/gaps, mixed series, reports,
and correct/incorrect derivative assembly. The 0.3.2 core suite passed all
1,001 tests with the native extension available. The reporting tests are
separate; one historical integration test skips when its local audit reports
are absent. All remaining reporting tests use synthetic inputs.

`python -m build` creates the source archive and wheel in `dist/`. Native builds
require a C compiler and Python development headers; the Python implementation
remains available when the optional extension cannot be built. Native-reader
tests skip when that extension is unavailable.

For interactive development, use `python -m pip install -e '.[test]'`. The
repository's reporting helpers run from the checkout and are not installed as
part of the `lucid` command. `reporting.normalize.normalize_reports` combines
raw reports into review rows; render the resulting JSON with:

```sh
python reporting/render_findings.py /reports/normalized.json /reports/findings.html \
  --csv /reports/findings.csv
```

The HTML report is standalone. Normalization preserves the distinction between
finding counts and displayed rows when one finding affects multiple folders.
