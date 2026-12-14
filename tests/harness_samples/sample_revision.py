"""Revision sample for T0701-05: records the revision and URL the `mcp_client` fixture gives each run."""

import os

import pytest


@pytest.mark.integration
def test_sample_revision(mcp_client) -> None:  # type: ignore[no-untyped-def]
    assert "runtimes" in mcp_client.call("catalog")
    with open(os.environ["GW_SAMPLE_OUT"], "a", encoding="utf-8") as handle:
        handle.write(f"{mcp_client.revision} {mcp_client.url}\n")
