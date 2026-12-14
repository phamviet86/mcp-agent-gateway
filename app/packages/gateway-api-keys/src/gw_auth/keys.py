"""Key format of contract 0401: `gwk_<key_id>_<secret>` for clients, `gwc_<token_id>_<secret>` for workers."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass

CLIENT_PREFIX = "gwk"
CAPABILITY_PREFIX = "gwc"
KEY_PATTERN = re.compile(r"^gwk_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$")
ID_PATTERN = re.compile(r"^[0-9a-f]{8}$")
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
SCOPES = ("read", "run", "admin")
DUMMY_DIGEST = hashlib.sha256(b"gw-dummy-secret-for-constant-time-paths").hexdigest()


@dataclass(frozen=True)
class NewKey:
    full: str        # shown once; never stored
    key_id: str      # public, 8 hex characters
    sha256: str      # stored


@dataclass(frozen=True)
class ParsedKey:
    prefix: str
    key_id: str
    secret: str


def digest(secret: str) -> str:
    """SHA-256 of the secret part only, as 64 hex characters (contract 0401, Storage)."""
    return hashlib.sha256(secret.encode()).hexdigest()


def generate(prefix: str = CLIENT_PREFIX) -> NewKey:
    key_id = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    return NewKey(full=f"{prefix}_{key_id}_{secret}", key_id=key_id, sha256=digest(secret))


def parse(value: str) -> ParsedKey | None:
    """Split with `split("_", 2)`, because the urlsafe alphabet contains `_`; None when malformed."""
    parts = value.split("_", 2)
    if len(parts) != 3:
        return None
    prefix, key_id, secret = parts
    if prefix not in (CLIENT_PREFIX, CAPABILITY_PREFIX) or not ID_PATTERN.match(key_id) or not secret:
        return None
    return ParsedKey(prefix, key_id, secret)


def valid_scopes(text: str) -> list[str] | None:
    """Parse `read,run` or `read run`; None when a scope is unknown or the list is empty."""
    items = [s for s in re.split(r"[,\s]+", text.strip()) if s]
    if not items or any(s not in SCOPES for s in items):
        return None
    return [s for s in SCOPES if s in items]
