"""Deliberately hanging sample for T0701-04: it must fail at its timeout instead of stopping the run."""

import time

import pytest


@pytest.mark.unit
def test_sample_hangs() -> None:
    time.sleep(3600)
