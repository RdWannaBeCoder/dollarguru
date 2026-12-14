"""Write or check openapi/openapi.json (the API contract) and the iOS client's copy of it.

The client copy spells nullable fields as `type: [T, "null"]` (see
dollarguru.entrypoints.http.openapi_compat) so swift-openapi-generator keeps them.

Usage: python tools/export_openapi.py [--check]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dollarguru.db.settings import DatabaseSettings
from dollarguru.entrypoints.api import create_app
from dollarguru.entrypoints.http.openapi_compat import nullable_as_type_arrays

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT = REPO_ROOT / "openapi" / "openapi.json"
IOS_OUTPUT = REPO_ROOT / "ios" / "Packages" / "DGKit" / "Sources" / "DGAPI" / "openapi.json"


def _dump(document: object) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def render() -> dict[Path, str]:
    # The schema does not touch the database; the URL is never used.
    app = create_app(DatabaseSettings(app_url="postgresql://unused@localhost/unused"))
    document = app.openapi()
    return {OUTPUT: _dump(document), IOS_OUTPUT: _dump(nullable_as_type_arrays(document))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the OpenAPI contract.")
    parser.add_argument("--check", action="store_true", help="fail if openapi.json is stale")
    args = parser.parse_args(argv)
    rendered = render()
    if args.check:
        stale = [
            path
            for path, content in rendered.items()
            if not path.exists() or path.read_text(encoding="utf-8") != content
        ]
        for path in stale:
            name = path.relative_to(REPO_ROOT)
            print(f"{name} is stale: run `make openapi` and review the diff.")
        if stale:
            return 1
        print("OpenAPI contract and iOS client copy are up to date.")
        return 0
    for path, content in rendered.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"wrote {path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
