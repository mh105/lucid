"""Consolidate spatial deficits explained by validated missing image numbers."""
from collections import Counter

from .models import finding


def consolidate_missing(findings, numbers, context, summary, path):
    coverage = [item for item in findings if item.code == 'spatial_coverage_incomplete']
    if not coverage or not numbers or context is None:
        return
    if len(set(numbers)) != len(numbers) or any(number < 1 or int(number) != number for number in numbers):
        return
    labels, locations, spatial = context
    if not spatial or len(labels) != len(numbers) or len(locations) != len(numbers):
        return
    if len(set(zip(labels, locations))) != len(numbers):
        return
    counts = Counter(labels)
    if any(count > spatial for count in counts.values()):
        return
    lower, upper = min(numbers), max(numbers)
    total = summary.get('expected_count')
    tail = (total is not None and lower == 1 and upper < total
            and total % spatial == 0 and total // spatial == len(counts))
    if tail:
        upper = total

    for layout in ('volume_major', 'slice_major'):
        group_indices, indexed_groups, plane_indices, indexed_planes = {}, {}, {}, {}
        for number, group, location in zip(numbers, labels, locations):
            if layout == 'volume_major':
                group_index, plane_index = divmod(number - 1, spatial)
            else:
                plane_index, group_index = divmod(number - 1, len(counts))
            if (group in group_indices and group_indices[group] != group_index
                    or group_index in indexed_groups and indexed_groups[group_index] != group
                    or location in plane_indices and plane_indices[location] != plane_index
                    or plane_index in indexed_planes and indexed_planes[plane_index] != location):
                break
            group_indices[group], indexed_groups[group_index] = group_index, group
            plane_indices[location], indexed_planes[plane_index] = plane_index, location
        else:
            deficits = []
            for group, count in counts.items():
                index = group_indices[group]
                if layout == 'volume_major':
                    first = index * spatial + 1
                    expected = max(0, min(upper, first + spatial - 1) - max(lower, first) + 1)
                else:
                    expected = (upper - 1 - index) // len(counts) - (lower - 2 - index) // len(counts)
                if expected - count != spatial - count:
                    break
                if count < spatial:
                    deficits.append({'volume': str(group), 'expected_locations': spatial,
                                     'observed_locations': count, 'missing_image_count': spatial - count})
            else:
                if deficits:
                    break
                continue
        continue
    else:
        return

    gaps = [item for item in findings if item.code == 'image_number_gaps']
    if not gaps and not tail:
        return
    evidence = {'layout': layout, 'index_field': 'InstanceNumber',
                'validated_index_range': [lower, upper],
                'explained_missing_image_count': sum(item['missing_image_count'] for item in deficits),
                'incomplete_volumes': deficits,
                'coverage_findings': [{'code': item.code, 'message': item.message, 'details': item.details}
                                      for item in coverage]}
    for item in gaps:
        item.details['spatial_coverage'] = evidence
    if tail:
        last = max(numbers)
        findings.append(finding('missing_images_at_end', 'review', path,
                                'DICOM image numbers are missing at the end of the validated expected range; acquisition and transfer causes are unresolved.',
                                index_field='InstanceNumber', missing_number_count=total - last,
                                missing_intervals=[[last + 1, total]], spatial_coverage=evidence))
        summary['terminal_image_present'] = False
    findings[:] = [item for item in findings if item.code != 'spatial_coverage_incomplete']
    summary['spatial_coverage_consolidation'] = evidence


def consolidate_pet_missing(records, numbers, locations, findings, summary, path):
    """Prefer missing DICOM numbers only when they explain all PET deficits.

    PET InstanceNumber need not equal ImageIndex. Validate a bijection of their
    frame and slice coordinates, supported by physical plane positions, before
    treating holes in the two fields as the same absent objects.
    """
    coverage = [item for item in findings if item.code == 'pet_index_coverage_incomplete']
    spatial, total = summary.get('NumberOfSlices'), summary.get('expected_count')
    missing = summary.get('instance_number_missing_count', 0)
    if (not coverage or any(item.severity != 'error' for item in coverage)
            or not missing or not total or not spatial or locations is None
            or not numbers or len(numbers) != len(set(numbers))
            or len(locations) != len(numbers) or len(set(locations)) != spatial
            or min(numbers) != 1 or max(numbers) != total
            or missing != summary.get('coverage_missing_count')):
        return
    indices = [record.get('ImageIndex') for record in records]
    if (len(indices) != len(set(indices))
            or any(index is None or int(index) != index or not 1 <= index <= total for index in indices)):
        return
    frames, reverse_frames, planes, reverse_planes = {}, {}, {}, {}
    physical, reverse_physical, frame_locations = {}, {}, {}
    frame_times = {}
    for record, number, index, location in zip(records, numbers, indices, locations):
        number_frame, number_plane = divmod(number - 1, spatial)
        index_frame, index_plane = divmod(index - 1, spatial)
        if (number_frame in frames and frames[number_frame] != index_frame
                or index_frame in reverse_frames and reverse_frames[index_frame] != number_frame
                or number_plane in planes and planes[number_plane] != index_plane
                or index_plane in reverse_planes and reverse_planes[index_plane] != number_plane
                or index_plane in physical and physical[index_plane] != location
                or location in reverse_physical and reverse_physical[location] != index_plane):
            return
        frames[number_frame], reverse_frames[index_frame] = index_frame, number_frame
        planes[number_plane], reverse_planes[index_plane] = index_plane, number_plane
        physical[index_plane], reverse_physical[location] = location, index_plane
        frame_locations.setdefault(index_frame, []).append(location)
        time = record.get('FrameReferenceTime')
        if time is not None:
            if index_frame in frame_times and frame_times[index_frame] != time:
                return
            frame_times[index_frame] = time
    if len(frames) != total // spatial or len(planes) != spatial:
        return
    if any(len(values) != len(set(values)) for values in frame_locations.values()):
        return
    incomplete = [{'frame': frame + 1, 'expected_locations': spatial,
                   'observed_locations': len(values),
                   **({'frame_reference_time': frame_times[frame]} if frame in frame_times else {})}
                  for frame, values in sorted(frame_locations.items()) if len(values) < spatial]
    evidence = {'index_field': 'ImageIndex', 'expected_count': total,
                'observed_image_count': len(records),
                'missing_index_count': summary['coverage_missing_count'],
                'missing_index_intervals': summary['coverage_missing_intervals'],
                'mapping': 'geometry-verified frame and slice permutation',
                'validated_instance_range': [1, total],
                'instance_frame_to_image_index_frame': [[key + 1, value + 1] for key, value in sorted(frames.items())],
                'instance_slice_to_image_index_slice': [[key + 1, value + 1] for key, value in sorted(planes.items())],
                'incomplete_frames': incomplete,
                'coverage_findings': [{'code': item.code, 'message': item.message, 'details': item.details}
                                      for item in coverage]}
    findings[:] = [item for item in findings if item.code != 'pet_index_coverage_incomplete']
    findings.append(finding('image_number_gaps', 'error', path,
                            'DICOM images are missing at internal InstanceNumber gaps; validated PET index and physical coverage deficits identify the same absent images.',
                            index_field='InstanceNumber', missing_number_count=missing,
                            missing_intervals=summary['instance_number_missing_intervals'],
                            pet_coverage=evidence))
    summary['pet_coverage_consolidation'] = evidence
