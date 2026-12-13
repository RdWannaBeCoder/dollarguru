"""The layering contracts are real: they hold today and they fail when broken.

Each planted violation copies the package to a temp dir, adds one bad import, and runs
lint-imports against the committed .importlinter. A contract that silently passes a
violation would make the whole architecture gate meaningless.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC = REPO_ROOT / "backend" / "src"
LINT_IMPORTS = Path(sys.executable).parent / "lint-imports"


def lint_imports(src: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(src)}
    return subprocess.run(  # noqa: S603 - fixed executable, no shell
        [str(LINT_IMPORTS), "--config", str(REPO_ROOT / ".importlinter"), "--no-cache"],
        cwd=src,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_contracts_file_is_up_to_date() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(REPO_ROOT / "tools" / "gen_import_contracts.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout


def test_contracts_hold_on_the_repository() -> None:
    result = lint_imports(SRC)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    ("module", "bad_import", "broken_contract"),
    [
        ("engines/bad.py", "import dollarguru.contexts.ledger.domain", "Engines are pure"),
        ("engines/bad.py", "import sqlalchemy", "Engines are pure"),
        ("core/bad.py", "import dollarguru.engines", "Core imports no engines"),
        (
            "contexts/ledger/domain/bad.py",
            "import dollarguru.contexts.ledger.infrastructure",
            "infrastructure -> application -> domain",
        ),
        (
            "contexts/ledger/domain/bad.py",
            "import dollarguru.contexts.wealth.application",
            "domain imports only core and engines",
        ),
        (
            "contexts/ledger/application/bad.py",
            "import dollarguru.contexts.wealth.infrastructure",
            "ledger reaches other contexts only through their application layer",
        ),
        ("contexts/tax/infrastructure/bad.py", "import stripe", "INV-10"),
        ("core/bad.py", "import dollarguru.db.session", "Core imports no engines"),
        ("engines/bad.py", "import dollarguru.db.session", "Engines are pure"),
        ("db/bad.py", "import dollarguru.contexts.platform.application", "db imports only core"),
        (
            "contexts/ledger/domain/bad.py",
            "import dollarguru.db.session",
            "domain imports only core and engines",
        ),
        (
            "contexts/ledger/domain/bad.py",
            "import sqlalchemy",
            "domain imports only core and engines",
        ),
    ],
)
def test_planted_violation_breaks_contract(
    tmp_path: Path, module: str, bad_import: str, broken_contract: str
) -> None:
    src = tmp_path / "src"
    shutil.copytree(SRC, src, ignore=shutil.ignore_patterns("__pycache__"))
    (src / "dollarguru" / module).write_text(bad_import + "\n", encoding="utf-8")
    result = lint_imports(src)
    assert result.returncode == 1, result.stdout
    broken = [ln for ln in result.stdout.splitlines() if ln.rstrip().endswith("BROKEN")]
    assert any(broken_contract in ln for ln in broken), result.stdout
