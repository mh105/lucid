"""Parallel inspection must preserve complete ordered reports and archive lifetimes."""
import json
import zipfile

import pydicom
import pytest

from lucid import validate_exam
from test_validator import series


@pytest.mark.parametrize('archive', [False, True])
def test_parallel_report_matches_serial_with_cross_batch_errors(tmp_path, archive):
    root = tmp_path / 'subject'
    folder = root / '7021_03072025' / '007'
    paths = series(folder, instances=[i for i in range(1, 131) if i != 65], expected=130)
    duplicate = pydicom.dcmread(paths[0])
    duplicate.PixelData = b'\xff\0' * 16
    duplicate.save_as(folder / 'Z_conflicting.dcm', enforce_file_format=True)
    (folder / 'Z_unreadable.dcm').write_bytes(b'not a DICOM')
    if archive:
        with zipfile.ZipFile(folder / 'images.dicom.zip', 'w') as output:
            for path in sorted(folder.glob('*.dcm')):
                output.write(path, path.name)
        for path in folder.glob('*.dcm'):
            path.unlink()
    layout = 'flywheel' if archive else 'server'
    reports = [validate_exam(root, layout=layout, workers=workers) for workers in (1, 2)]
    for report in reports:
        for field in ('started_at', 'finished_at', 'elapsed_seconds'):
            report.pop(field)
    assert reports[0] == reports[1]
    assert {'conflicting_sop_pixels', 'dicom_read_error', 'image_number_gaps'} <= {
        item['code'] for item in reports[1]['findings']}
    assert reports[1]['counts']['dicom_files_checked'] == 131
    json.dumps(reports[1], allow_nan=False)


@pytest.mark.parametrize('workers', [0, -1, True, 1.5, '2'])
def test_api_rejects_invalid_worker_counts(tmp_path, workers):
    with pytest.raises(ValueError, match='positive integer'):
        validate_exam(tmp_path, workers=workers)


def test_interrupted_inspection_drains_workers_before_scratch_cleanup(tmp_path):
    from contextlib import ExitStack, contextmanager
    from lucid.validator import _inspect_paths

    scratch = tmp_path / 'extracted.dcm'
    events = []

    class InterruptedPool:
        def map(self, function, batches):
            raise KeyboardInterrupt

        def shutdown(self, *, wait, cancel_futures):
            assert wait and cancel_futures
            assert scratch.exists()
            events.append('workers_drained')

    @contextmanager
    def materialized():
        scratch.write_bytes(b'extracted input')
        try:
            yield [(scratch, 'archive!image.dcm')] * 64
        finally:
            events.append('scratch_removed')
            scratch.unlink()

    with pytest.raises(KeyboardInterrupt), ExitStack() as stack:
        with materialized() as paths:
            list(_inspect_paths(paths, 2, stack, [InterruptedPool()]))
    assert events == ['workers_drained', 'scratch_removed']
