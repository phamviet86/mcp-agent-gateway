"""Case-id check of contract 0701 (T0701-02): every local contract case has exactly one test named after it.

Run from the project root: `python tests/check_case_ids.py`. It collects the suite with
`pytest --collect-only -q`, parses every `tests/cases/*/README.md` table (copies of the stack's
`system-design/contract-tests/*/README.md`), and exits 1 with
the ids listed when a `real-local` or `simulated` case has no test, a test names no known case, or a case
has more than one test.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from gw_testkit.case_ids import compare, load_cases

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_TESTS = ROOT / "tests" / "cases"


def collected_tests() -> set[str]:
    proc = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "tests"],
                          cwd=ROOT, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit(2)
    return {line.split("::")[-1] for line in proc.stdout.splitlines() if "::" in line}


def main() -> int:
    cases = load_cases(CONTRACT_TESTS)
    if not cases:
        print(f"no contract cases found under {CONTRACT_TESTS}")
        return 2
    missing, unknown, duplicated = compare(cases, collected_tests())
    for label, ids in (("local cases without a test", missing), ("tests without a known case", unknown),
                       ("cases with more than one test", duplicated)):
        if ids:
            print(f"{label}: {', '.join(ids)}")
    if missing or unknown or duplicated:
        return 1
    print(f"ok: {len(cases)} cases, every real-local and simulated case has exactly one test")
    return 0


if __name__ == "__main__":
    sys.exit(main())
