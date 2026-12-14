"""Per-job capability tokens of contract 0401: minted by the job core, stored only as a digest."""

from __future__ import annotations

from gw_auth.keys import CAPABILITY_PREFIX, generate
from gw_store import Store


def mint_capability(store: Store, *, job: str, principal: str, root_job: str, depth: int,
                    expires_at: float) -> str:
    """Create a `gwc_` token bound to the job and return it; the caller passes it only to the runtime."""
    token = generate(CAPABILITY_PREFIX)
    store.create_capability(token_id=token.key_id, sha256=token.sha256, job=job, principal=principal,
                            root_job=root_job, depth=depth, expires_at=expires_at)
    return token.full
