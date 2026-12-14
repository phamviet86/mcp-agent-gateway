"""Deliberately failing sample for T0701-04. Not collected by the suite; run only by path."""

import pytest


@pytest.mark.unit
def test_sample_fails() -> None:
    assert 1 + 1 == 3, "this sample fails on purpose"
