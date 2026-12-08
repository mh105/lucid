"""Explicit projection and pasted-localizer outputs are not acquired volumes."""
import numpy as np

from .models import finding


def _matches(records, required, forbidden):
    for record in records:
        values = record.get('ImageType') or ()
        kind = {str(value).strip().upper() for value in
                (values.split('\\') if isinstance(values, str) else values)}
        if (str(record.get('Modality', '')).upper() != 'MR'
                or not required <= kind or kind & forbidden):
            return False
    return bool(records)


def is_mip_projection(records):
    return _matches(records, {'DERIVED', 'SECONDARY', 'PJN', 'MIP'},
                    {'ORIGINAL', 'PRIMARY', 'PASTED', 'WBLOCALIZER'})


def is_pasted_localizer(records):
    return _matches(records, {'DERIVED', 'PRIMARY', 'PASTED', 'WBLOCALIZER'},
                    {'ORIGINAL', 'SECONDARY', 'PJN', 'MIP', 'REFORMATTED'})


def validate_derived_geometry(records, findings, path):
    """Permit independent output grids, while validating each image's grid."""
    for record in records:
        try:
            direction = np.asarray(record['ImageOrientationPatient'], dtype=float).reshape(2, 3)
            position = np.asarray(record['ImagePositionPatient'], dtype=float)
            spacing = np.asarray(record['PixelSpacing'], dtype=float)
            shape = np.asarray([record['Rows'], record['Columns']], dtype=float)
            if (position.shape != (3,) or spacing.shape != (2,)
                    or not np.isfinite(position).all() or not np.isfinite(spacing).all()
                    or not np.isfinite(shape).all() or np.any(spacing <= 0) or np.any(shape <= 0)
                    or np.any(shape != np.floor(shape))
                    or not np.allclose(direction @ direction.T, np.eye(2), atol=1e-5, rtol=0)):
                raise ValueError('Invalid physical image-plane geometry.')
        except (KeyError, TypeError, ValueError) as error:
            findings.append(finding('spatial_geometry_unavailable', 'not_assessed', path,
                                    'Derived MR outputs require valid physical geometry on each image.',
                                    file=record.get('path'), reason=str(error)))
            return False
    return True
