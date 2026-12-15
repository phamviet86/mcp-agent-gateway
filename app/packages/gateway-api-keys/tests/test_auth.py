"""Unit tests of gw_auth (contract 0401): key format, verifier, limiter, capabilities, gw-admin key commands."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import pytest
from gw_auth import ApiKeyVerifier, AuthFailure, Principal
from gw_auth.admin import add_key_parser, run_key_command
from gw_auth.capabilities import mint_capability
from gw_auth.keys import KEY_PATTERN, digest, generate, parse, valid_scopes
from gw_auth.limiter import FailedAttemptLimiter
from gw_auth.verifier import www_authenticate
from gw_store import Store

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "data")
    yield s
    s.close()


def admin(store: Store, *argv: str) -> tuple[int, str, str]:
    parser = argparse.ArgumentParser()
    add_key_parser(parser.add_subparsers(dest="command"))
    out, err = io.StringIO(), io.StringIO()
    code = run_key_command(parser.parse_args(argv), store, out, err)
    return code, out.getvalue(), err.getvalue()


def test_key_format_and_digest() -> None:
    key = generate()
    assert KEY_PATTERN.match(key.full)
    parsed = parse(key.full)
    assert parsed and parsed.key_id == key.key_id and digest(parsed.secret) == key.sha256
    assert parse("gwk_zzzzzzzz_x") is None and parse("nope") is None
    assert valid_scopes("run,read") == ["read", "run"] and valid_scopes("root") is None


def test_admin_create_list_revoke(store: Store) -> None:
    code, out, err = admin(store, "key", "create", "--name", "laptop", "--scopes", "read")
    assert code == 0 and KEY_PATTERN.match(out.strip()) and "only once" in err
    assert admin(store, "key", "create", "--name", "laptop")[0] == 1
    assert admin(store, "key", "create", "--name", "Bad Name")[0] == 2
    listed = json.loads(admin(store, "key", "list", "--json")[1])
    assert listed[0]["name"] == "laptop" and out.strip() not in json.dumps(listed)
    assert admin(store, "key", "revoke", "laptop")[0] == 0
    assert admin(store, "key", "revoke", "laptop")[0] == 3
    assert {r["action"] for r in store.audit_rows()} >= {"admin:key-create", "admin:key-list", "admin:key-revoke"}


def test_create_key_helper_for_register(store: Store) -> None:
    # decision 17: gw-admin register reuses the create step and audits under its own action
    from gw_auth.admin import create_key

    created = create_key(store, "claude", "owner", "read,run", action="admin:register", detail={"client": "claude"},
                         registration="claude:gateway")
    assert created.code == 0 and created.key is not None and created.scopes == ("read", "run")
    assert [r["key_id"] for r in store.registered_keys("claude:gateway")] == [created.key.key_id]
    again = create_key(store, "claude", "owner", "read,run", action="admin:register")
    assert again.code == 1 and again.key is None and "already named claude" in again.message
    assert create_key(store, "claude", "owner", "root").code == 2
    rows = [r for r in store.audit_rows() if r["action"] == "admin:register"]
    assert [r["outcome"] for r in rows] == ["ok", "conflict"]
    assert created.key.full not in json.dumps(rows, default=str)


def test_verifier_paths(store: Store) -> None:
    clock = Clock()
    verifier = ApiKeyVerifier(store, clock=clock)
    key = admin(store, "key", "create", "--name", "k1", "--scopes", "read,run")[1].strip()
    ok = verifier.verify_sync(f"Bearer {key}", local_host=False)
    assert isinstance(ok, Principal) and ok.kind == "client" and ok.scopes == {"read", "run"}
    assert ok.tool_set == "simple" and ok.peers is True and ok.team is None
    missing = verifier.verify_sync(None, False)
    assert isinstance(missing, AuthFailure) and missing.error == "" and www_authenticate(missing) == 'Bearer realm="mcp"'
    wrong = verifier.verify_sync(f"Bearer {key[:-2]}xx", False)
    assert isinstance(wrong, AuthFailure) and wrong.status == 401 and wrong.key_id == parse(key).key_id
    assert 'error="invalid_token"' in www_authenticate(wrong)


def test_per_key_limit(store: Store) -> None:
    clock = Clock()
    verifier = ApiKeyVerifier(store, clock=clock, limiter=FailedAttemptLimiter(clock))
    key = admin(store, "key", "create", "--name", "k2")[1].strip()
    bad = f"Bearer {key[:-2]}xx"
    statuses = [verifier.verify_sync(bad, False).status for _ in range(6)]  # type: ignore[union-attr]
    assert statuses == [401] * 5 + [429]
    clock.now += 61
    assert isinstance(verifier.verify_sync(f"Bearer {key}", False), Principal)


def test_capability_token_local_only(store: Store) -> None:
    clock = Clock()
    verifier = ApiKeyVerifier(store, clock=clock)
    store.ensure_principal("owner")
    store.db.execute("PRAGMA foreign_keys = OFF")  # no job row needed to test the verifier alone
    token = mint_capability(store, job="job_1", principal="owner", root_job="job_1", expires_at=clock.now + 60)
    assert token.startswith("gwc_")
    worker = verifier.verify_sync(f"Bearer {token}", local_host=True)
    assert isinstance(worker, Principal) and worker.kind == "worker" and worker.job == "job_1"
    assert worker.tool_set == "simple" and worker.peers and worker.team is None and worker.team_label is None
    assert isinstance(verifier.verify_sync(f"Bearer {token}", local_host=False), AuthFailure)
    clock.now += 61
    assert isinstance(verifier.verify_sync(f"Bearer {token}", local_host=True), AuthFailure)


def test_tool_set_and_peers_flags(store: Store) -> None:
    verifier = ApiKeyVerifier(store, clock=Clock())
    full = admin(store, "key", "create", "--name", "full", "--tools", "full", "--no-peers")[1].strip()
    principal = verifier.verify_sync(f"Bearer {full}", False)
    assert isinstance(principal, Principal) and principal.tool_set == "full" and principal.peers is False
    with pytest.raises(SystemExit) as refused:
        admin(store, "key", "create", "--name", "wide", "--tools", "wide")
    assert refused.value.code == 2
    listed = json.loads(admin(store, "key", "list", "--json")[1])
    assert listed[0]["number"] == 1 and listed[0]["tool_set"] == "full" and listed[0]["peers"] is False
    assert listed[0]["registration"] is None
    table = admin(store, "key", "list")[1]
    assert "TOOL_SET" in table.splitlines()[0] and "NUMBER" in table.splitlines()[0]
