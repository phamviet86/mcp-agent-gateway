"""Secret redaction for event payloads, audit details, and error messages before they reach SQLite or a log.

It does not cover every column: `jobs.text` and `jobs.answer` are stored as given, and the `transcript` tool
redacts on read.

Contract 0602 (transcript): values that start with `gwk_`, `gwc_`, `sk-`, `ghp_`, or `github_pat_`,
and the text after `Bearer `, become `[redacted]`.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[redacted]"

PATTERNS = [
    re.compile(r"github_pat_[A-Za-z0-9_]+"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]+"),
    re.compile(r"\bgw[kc]_[A-Za-z0-9_\-]+"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]+"),
    re.compile(r"(?i)(Bearer\s+)[^\s\"',;]+"),
]


def redact_text(value: str) -> str:
    for pattern in PATTERNS:
        if pattern.groups:
            value = pattern.sub(lambda m: m.group(1) + REDACTED, value)
        else:
            value = pattern.sub(REDACTED, value)
    return value


def redact(value: Any) -> Any:
    """Return a copy of `value` with every string redacted, recursing into lists and dicts."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value
