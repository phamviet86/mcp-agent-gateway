"""Static check for T0203-41: the engine class satisfies the `JobEngine` Protocol under `mypy --strict`.

This file is never imported at test time; `mypy --strict` reads it. The assignments fail the check when a
method of the contract interface is missing from `TeamJobEngine` or has the wrong signature.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from gw_jobs import JobEngine, JobListener, TeamJobEngine


class Listener:
    async def on_final(self, record: Mapping[str, Any]) -> None:
        return None


def engine_face(engine: TeamJobEngine) -> JobEngine:
    face: JobEngine = engine
    listener: JobListener = Listener()
    face.subscribe(listener)
    return face
