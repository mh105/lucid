"""LUCID — Lucas Utility for Checking Imaging Data."""

__version__ = "0.3.16"


def validate_exam(path, *, layout="auto", temp_dir=None, progress=None, ignore_completeness=(), workers=1):
    """Validate a local exam, dated subject folder, or acquisition read-only.

    Return a JSON-serializable report. No connection to Flywheel is made.
    ``progress``, when supplied, receives one dictionary at each unit boundary.
    """
    from .validator import validate_exam as validate

    return validate(path, layout=layout, temp_dir=temp_dir, progress=progress,
                    ignore_completeness=ignore_completeness, workers=workers)
