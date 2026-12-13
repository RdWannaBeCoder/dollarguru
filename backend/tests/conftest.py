"""Shared test configuration.

Hypothesis profiles (select with HYPOTHESIS_PROFILE):
- dev (default): quick feedback while editing.
- ci: more examples and derandomized, so a CI failure reproduces exactly on any machine.
"""

from __future__ import annotations

import os

from hypothesis import HealthCheck, settings

settings.register_profile("dev", max_examples=50)
settings.register_profile(
    "ci",
    max_examples=500,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
    print_blob=True,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))
