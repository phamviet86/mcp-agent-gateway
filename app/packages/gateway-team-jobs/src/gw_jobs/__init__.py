"""Job and team engine of the MCP agent gateway (contract 0203, module `gateway-team-jobs`)."""

from gw_jobs.conformance import CheckResult, contract_check
from gw_jobs.engine import EngineSettings, RuntimeSetting, TeamJobEngine, receipt_dict
from gw_jobs.instructions import TEAM_LIMIT_DEFAULTS, worker_instructions
from gw_jobs.interface import (
    FINAL_STATES,
    Caller,
    EngineError,
    JobEngine,
    JobListener,
    JobState,
    Receipt,
    SubmitRequest,
)
from gw_jobs.rules import summary, updated_at
from gw_jobs.smoke import smoke_run

__all__ = [
    "FINAL_STATES", "TEAM_LIMIT_DEFAULTS", "Caller", "CheckResult", "EngineError", "EngineSettings", "JobEngine",
    "JobListener", "JobState", "Receipt", "RuntimeSetting", "SubmitRequest", "TeamJobEngine", "contract_check",
    "receipt_dict", "smoke_run", "summary", "updated_at", "worker_instructions",
]
