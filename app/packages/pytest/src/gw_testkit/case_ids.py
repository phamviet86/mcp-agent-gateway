"""Contract case inventory for T0701-02: parse the stack's contract-tests tables and compare them with tests.

Test names follow contract 0701: `test_<case id>_<short-name>`, the case id in lower case with the hyphen
replaced by an underscore, for example `test_t0602_01_assign_plain`.
"""

from __future__ import annotations

import re
from pathlib import Path

ROW = re.compile(r"^\|\s*(T\d{4}-\d{2,})\s*\|.*\|\s*([a-z-]+)\s*\|\s*$")
TEST_CASE = re.compile(r"^test_(t\d{4})_(\d{2,})(?:_[a-z0-9_]+)?$")
LOCAL_LEVELS = ("real-local", "simulated")


def load_cases(root: str | Path) -> dict[str, str]:
    """Return {case id: level} from every `<xxyy>/README.md` table under `root` (the contract-tests folder)."""
    cases: dict[str, str] = {}
    for readme in sorted(Path(root).glob("*/README.md")):
        for line in readme.read_text(encoding="utf-8").splitlines():
            match = ROW.match(line.strip())
            if match:
                cases[match.group(1)] = match.group(2)
    return cases


def case_of(test_name: str) -> str | None:
    """`test_t0602_01_assign_plain[2026-07-28]` -> `T0602-01`; None for a test not named after a case."""
    base = test_name.split("[", 1)[0]
    match = TEST_CASE.match(base)
    if not match:
        return None
    return f"{match.group(1).upper()}-{match.group(2)}"


def compare(cases: dict[str, str], test_names: set[str]) -> tuple[list[str], list[str], list[str]]:
    """Return (local cases without a test, tests whose case does not exist, cases with more than one test)."""
    per_case: dict[str, set[str]] = {}
    unknown: list[str] = []
    for name in test_names:
        base = name.split("[", 1)[0]
        case = case_of(base)
        if case is None:
            unknown.append(base)
            continue
        if case not in cases or cases[case] == "retired":
            unknown.append(base)   # a test of a retired case is flagged like a test of an unknown case
            continue
        per_case.setdefault(case, set()).add(base)
    missing = sorted(c for c, level in cases.items() if level in LOCAL_LEVELS and c not in per_case)
    duplicated = sorted(c for c, names in per_case.items() if len(names) > 1)
    return missing, sorted(set(unknown)), duplicated
