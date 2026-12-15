"""`ApiKeyVerifier`: the `KeyVerifier` of contract 0401 over the gw-store tables.

Steps follow "Verification steps": parse, look up by id with no cache, compare SHA-256 hex digests with
`hmac.compare_digest` (a dummy digest on the unknown paths, so every path costs one comparison), reject
revoked, disabled, expired, and foreign-host credentials with one generic answer, then apply the
failed-attempt limit.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from gw_auth.keys import CAPABILITY_PREFIX, DUMMY_DIGEST, digest, parse
from gw_auth.limiter import FailedAttemptLimiter

TOUCH_INTERVAL_S = 60.0
log = logging.getLogger("gw_auth")


@dataclass(frozen=True)
class Principal:
    id: str
    kind: Literal["client", "worker"]
    scopes: frozenset[str]                    # {"read", "run", "admin"} subset, or {"worker"}
    tool_set: Literal["simple", "full"]       # always "simple" for a worker
    peers: bool                               # api_keys.peers for a client key; True for a worker
    key_id: str | None                        # set for a client key
    job: str | None                           # set for a capability token
    team: int | None                          # set for a capability token: jobs.team_id of its job
    team_label: str | None                    # set for a capability token: "<client>.<team>", such as "1.1"


@dataclass(frozen=True)
class AuthFailure:
    status: Literal[401, 429]
    error: Literal["", "invalid_token"]
    retry_after_s: int | None
    key_id: str | None = None      # parsed key or token id, for the audit row; never the secret


class KeyVerifier(Protocol):
    async def verify(self, authorization: str | None, local_host: bool) -> Principal | AuthFailure: ...


class KeyStore(Protocol):
    def api_key(self, key_id: str) -> dict[str, Any] | None: ...
    def capability(self, token_id: str) -> dict[str, Any] | None: ...
    def touch_api_key(self, key_id: str, ts: float) -> None: ...


class ApiKeyVerifier:
    def __init__(self, store: KeyStore, *, clock: Callable[[], float] = time.time,
                 limiter: FailedAttemptLimiter | None = None) -> None:
        self.store = store
        self.clock = clock
        self.limiter = limiter or FailedAttemptLimiter()

    async def verify(self, authorization: str | None, local_host: bool) -> Principal | AuthFailure:
        return await asyncio.to_thread(self.verify_sync, authorization, local_host)

    def _unknown(self, error: Literal["", "invalid_token"] = "invalid_token") -> AuthFailure:
        retry = self.limiter.fail_unknown()
        if retry is not None:
            return AuthFailure(429, error, retry)
        return AuthFailure(401, error, None)

    def _known(self, key_id: str) -> AuthFailure:
        retry = self.limiter.fail_known(key_id)
        if retry is not None:
            return AuthFailure(429, "invalid_token", retry, key_id)
        return AuthFailure(401, "invalid_token", None, key_id)

    def verify_sync(self, authorization: str | None, local_host: bool) -> Principal | AuthFailure:
        if not authorization:
            return self._unknown("")
        scheme, _, value = authorization.strip().partition(" ")
        if scheme.lower() != "bearer":
            # Contract step 1 says AuthFailure(401, ""); contract test T0401-03 expects invalid_token for a
            # Basic header. The test wins here; recorded as a contract gap in test-report.md.
            hmac.compare_digest(DUMMY_DIGEST, digest(value))
            return self._unknown()
        parsed = parse(value.strip())
        if parsed is None:
            hmac.compare_digest(DUMMY_DIGEST, digest(value))
            return self._unknown()
        is_cap = parsed.prefix == CAPABILITY_PREFIX
        row = self.store.capability(parsed.key_id) if is_cap else self.store.api_key(parsed.key_id)
        offered = digest(parsed.secret)
        if row is None:
            hmac.compare_digest(DUMMY_DIGEST, offered)
            return self._unknown()
        matches = hmac.compare_digest(str(row["sha256"]), offered)
        now = self.clock()
        if not matches or row.get("revoked_at") is not None or row.get("principal_disabled"):
            return self._known(parsed.key_id)
        if is_cap and (float(row["expires_at"]) <= now or not local_host):
            return self._known(parsed.key_id)
        self.limiter.success(parsed.key_id)
        if is_cap:
            team = row.get("team_id")
            return Principal(id=str(row["principal"]), kind="worker", scopes=frozenset({"worker"}),
                             tool_set="simple", peers=True, key_id=None, job=str(row["job"]),
                             team=None if team is None else int(team), team_label=row.get("team_label"))
        last = row.get("last_used_at")
        if last is None or now - float(last) >= TOUCH_INTERVAL_S:
            try:
                self.store.touch_api_key(parsed.key_id, now)
            except Exception:  # noqa: BLE001 - a busy database must not turn a valid key into a 503
                log.warning("last_used_at not written for key %s", parsed.key_id)
        tool_set: Literal["simple", "full"] = "full" if row.get("tool_set") == "full" else "simple"
        return Principal(id=str(row["principal"]), kind="client", scopes=frozenset(str(row["scopes"]).split()),
                         tool_set=tool_set, peers=bool(row.get("peers", 1)), key_id=parsed.key_id, job=None,
                         team=None, team_label=None)


def www_authenticate(failure: AuthFailure) -> str:
    """RFC 6750 header value: no error code when the request carried no credentials."""
    if failure.error:
        return f'Bearer realm="mcp", error="{failure.error}"'
    return 'Bearer realm="mcp"'
