"""Ruff's banned-api rules in engines/ (no clock, no unseeded randomness, no float money) fire.

Ruff picks config by file path, so each snippet is checked as if it lived in engines/ and,
as a control, in a context's infrastructure where reading the clock is allowed.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
RUFF = Path(sys.executable).parent / "ruff"
ENGINE_FILE = "backend/src/dollarguru/engines/planted.py"
INFRA_FILE = "backend/src/dollarguru/contexts/ledger/infrastructure/planted.py"


def banned_api_hits(source: str, filename: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed executable, no shell
        [str(RUFF), "check", "--select", "TID251", "--stdin-filename", filename, "-"],
        input=source,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout if result.returncode else ""


@pytest.mark.parametrize(
    "source",
    [
        "from datetime import datetime\nx = datetime.now()\n",
        "import datetime\nx = datetime.date.today()\n",
        "import time\nx = time.time()\n",
        "import random\nx = random.random()\n",
        "from random import choice\nx = choice([1, 2])\n",
        "from decimal import Decimal\nx = Decimal.from_float(0.1)\n",
        "import uuid\nx = uuid.uuid4()\n",
    ],
)
def test_impure_call_is_banned_in_engines(source: str) -> None:
    assert "TID251" in banned_api_hits(source, ENGINE_FILE)


def test_seeded_random_instance_is_allowed_in_engines() -> None:
    source = (
        "import random\n\n\ndef f(seed: int) -> float:\n    return random.Random(seed).random()\n"
    )
    assert banned_api_hits(source, ENGINE_FILE) == ""


def test_clock_is_allowed_outside_engines() -> None:
    source = "from datetime import UTC, datetime\nx = datetime.now(UTC)\n"
    assert banned_api_hits(source, INFRA_FILE) == ""


def test_float_money_ban_applies_everywhere() -> None:
    source = "from decimal import Decimal\nx = Decimal.from_float(0.1)\n"
    assert "TID251" in banned_api_hits(source, INFRA_FILE)


CORE_FILE = "backend/src/dollarguru/core/planted.py"


@pytest.mark.parametrize(
    "source",
    [
        "from datetime import datetime\nx = datetime.now()\n",
        "import time\nx = time.time()\n",
        "import random\nx = random.random()\n",
        "import uuid\nx = uuid.uuid7()\n",
        "from decimal import Decimal\nx = Decimal.from_float(0.1)\n",
    ],
)
def test_impure_call_is_banned_in_core(source: str) -> None:
    assert "TID251" in banned_api_hits(source, CORE_FILE)


@pytest.mark.parametrize(
    ("filename", "source"),
    [
        (
            "backend/src/dollarguru/core/clock.py",
            "from datetime import UTC, datetime\nx = datetime.now(UTC)\n",
        ),
        ("backend/src/dollarguru/core/ids.py", "import uuid\nx = uuid.uuid7()\n"),
    ],
)
def test_clock_and_ids_modules_are_exempt_in_core(filename: str, source: str) -> None:
    assert banned_api_hits(source, filename) == ""
