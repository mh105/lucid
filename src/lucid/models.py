"""Shared report types for the local-folder validator."""
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Finding:
    code: str
    severity: str
    path: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def finding(code, severity, path, message, **details):
    return Finding(code, severity, str(path), message, details)
