"""Write or check openapi/openapi.json, the API contract the iOS client is generated from.

Usage: python tools/export_openapi.py [--check]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dollarguru.db.settings import DatabaseSettings
from dollarguru.entrypoints.api import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT = REPO_ROOT / "openapi" / "openapi.json"


def render() -> str:
    # The schema does not touch the database; the URL is never used.
    app = create_app(DatabaseSettings(app_url="postgresql://unused@localhost/unused"))
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the OpenAPI contract.")
    parser.add_argument("--check", action="store_true", help="fail if openapi.json is stale")
    args = parser.parse_args(argv)
    content = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != content:
            print("openapi/openapi.json is stale: run `make openapi` and review the diff.")
            return 1
        print("openapi/openapi.json is up to date.")
        return 0
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(content, encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
