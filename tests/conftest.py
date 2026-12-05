"""Shared fixtures and Hypothesis profiles.

Profiles (select with HYPOTHESIS_PROFILE=<name>):
  default   - derandomised, 100 examples per property (CI / make test)
  thorough  - derandomised, 1500 examples per property (pre-release soak)
Derandomised = the same examples on every run, so the suite is deterministic.
"""

import decimal
import os
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

settings.register_profile(
    "default",
    max_examples=100,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
settings.register_profile(
    "thorough",
    max_examples=1500,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))

# Test-side Decimal arithmetic must be *more* precise than the engine's 50-digit
# context, otherwise assertions would measure Python's default 28-digit rounding.
decimal.getcontext().prec = 60

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "data" / "sample"


@pytest.fixture(scope="session")
def sample_dir() -> Path:
    return SAMPLE
