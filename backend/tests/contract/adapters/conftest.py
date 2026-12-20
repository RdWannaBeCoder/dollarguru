"""Parametrises the adapter contract suite over every registered case (see cases.py)."""

from __future__ import annotations

import pytest

from contract.adapters.cases import CASES, AdapterCase


@pytest.fixture(params=CASES, ids=[c.name for c in CASES])
def case(request: pytest.FixtureRequest) -> AdapterCase:
    return request.param
