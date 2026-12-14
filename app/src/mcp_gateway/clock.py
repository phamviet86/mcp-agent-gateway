"""The gateway clock: wall time plus an optional test offset.

When `GW_TEST_CLOCK_FILE` names a file, its content (seconds, a float) is added to `time.time()`. Contract
0701's `clock` fixture writes that file to move the clock for timeouts, budgets, `prune`, retention, and
`last_used_at`. Production installs never set the variable, and the job core removes every `GW_*` variable
from runtime environments.
"""

from __future__ import annotations

import os
import time


class Clock:
    def __init__(self, offset_file: str | None = None) -> None:
        self.offset_file = offset_file if offset_file is not None else os.environ.get("GW_TEST_CLOCK_FILE")

    def offset(self) -> float:
        if not self.offset_file:
            return 0.0
        try:
            with open(self.offset_file, encoding="utf-8") as handle:
                return float(handle.read().strip() or 0)
        except (OSError, ValueError):
            return 0.0

    def now(self) -> float:
        return time.time() + self.offset()
