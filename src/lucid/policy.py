"""Local REPLAY conventions and explicit completeness exceptions."""
import re


DEFAULT_COMPLETENESS_ALLOWLIST = (
    'NOT_DIAGNOSTIC_TOFBSREM_b75_MoCo',
    'NOT_DIAGNOSTIC_MRgTOFBSREM_b50_bm25',
    '3D Saved State - AutoSave',
)
SERVER_REPLAY_SERIES = frozenset(range(30001, 30010))


def replay_exemption(label, layout, has_pet_rdfs=False):
    if layout == 'flywheel':
        return {'basis': 'petRDFS.zip'} if has_pet_rdfs else None
    match = re.match(r'^(\d+)(?:_|$)', label)
    if layout == 'server' and match and int(match.group(1)) in SERVER_REPLAY_SERIES:
        return {'basis': 'server_series_number', 'series_number': int(match.group(1))}
    return None


def normalize_description(value):
    return re.sub(r'[\s_]+', '_', value.strip(' \t\r\n\0')).casefold()


def pet_dynamic_family(value):
    name = normalize_description(value)
    if name.startswith('e+1_'):
        name = name[4:]
    return name if name in {'i3_dynamic', 'scan_dynamic'} else None


def pet_static_family(value):
    name = normalize_description(value)
    if name.startswith('e+1_'):
        name = name[4:]
    return 'static' if name in {'static_90-110_min', 'static_90-110'} else None


def completeness_allowlist(extra=()):
    if isinstance(extra, str):
        extra = (extra,)
    descriptions = {}
    for name in (*DEFAULT_COMPLETENESS_ALLOWLIST, *extra):
        if not isinstance(name, str) or not normalize_description(name):
            raise ValueError('Completeness allowlist entries must be nonempty series descriptions')
        descriptions.setdefault(normalize_description(name), name)
    return descriptions


def completeness_exemption(records, allowlist):
    images = [record for record in records if record.get('is_image')]
    names = [record.get('SeriesDescription', '') for record in images]
    if images and all(name in allowlist or 'not_diagnostic_' in name
                      for name in map(normalize_description, names)):
        return sorted({allowlist.get(normalize_description(name), name) for name in names})
    return []


def automatic_pet_completeness_exemption(records):
    """Recognize the lab's protocol-linked automatic PET outputs."""
    images = [record for record in records if record.get('is_image')]
    names = {pet_dynamic_family(str(record.get('SeriesDescription', '')))
             or pet_static_family(str(record.get('SeriesDescription', ''))) for record in images}
    if not images or not all(str(record.get('Modality', '')).upper() == 'PT'
                             and str(record.get('Manufacturer', '')).upper().startswith('GE ')
                             for record in images) or len(names) != 1 or None in names:
        return None
    protocols = [record.get('GE_reconstruction_protocol') for record in images]
    if not all(isinstance(value, str) and value.strip() for value in protocols):
        return None
    protocols = {value.strip() for value in protocols}
    if len(protocols) != 1:
        return None
    return {'reason': 'automatic_pet_reconstruction',
            'basis': 'GE reconstruction protocol (0009,10E4)',
            'reconstruction_protocol': next(iter(protocols)), 'series_description': next(iter(names))}
