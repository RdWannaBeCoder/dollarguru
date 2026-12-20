"""The statement parser's child process (docs/specs/M1.2.md §3.10). Run only by parse_sandbox.

Reads one request from stdin (a JSON line, then the file's bytes), parses, and writes one JSON
answer to stdout. It opens no sockets: `socket.socket` is replaced before any parser runs, and
the parent has already set CPU, memory, file-size and open-file limits. It never writes the
file anywhere and logs nothing.
"""

from __future__ import annotations

import json
import socket
import sys
from datetime import date
from typing import Any, NoReturn


def _no_network(*_args: object, **_kwargs: object) -> NoReturn:
    raise PermissionError("the statement parser has no network")


def _answer(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload))
    sys.stdout.flush()


def main() -> int:
    socket.socket = _no_network  # type: ignore[assignment,misc]
    socket.create_connection = _no_network  # type: ignore[assignment]
    socket.getaddrinfo = _no_network  # type: ignore[assignment]

    # Imported after the network is gone: nothing the parsers load can open a socket.
    from dollarguru.contexts.connectivity.domain.importers import detect, pdf  # noqa: PLC0415
    from dollarguru.contexts.connectivity.domain.importers.csvfile import (  # noqa: PLC0415
        ColumnMapping,
    )
    from dollarguru.contexts.connectivity.domain.importers.model import (  # noqa: PLC0415
        StatementError,
    )
    from dollarguru.contexts.connectivity.domain.importers.serialize import (  # noqa: PLC0415
        result_to_json,
    )
    from dollarguru.contexts.documents.application.extraction import (  # noqa: PLC0415
        text_amounts,
    )

    stream = sys.stdin.buffer
    header = json.loads(stream.readline())
    data = stream.read()
    try:
        if header["mode"] == "pdf_amounts":
            pages = pdf.read_pages(data)
            printed = text_amounts(pdf.page_text(pages))
            _answer({"ok": True, "amounts": sorted(str(a) for a in printed), "pages": len(pages)})
            return 0
        opts = header.get("options") or {}
        mapping = opts.get("mapping")
        options = detect.Options(
            date_format=opts.get("date_format"),
            mapping=ColumnMapping.from_json(mapping) if mapping else None,
            currency=opts.get("currency") or "CAD",
        )
        saved: dict[str, ColumnMapping] = {}
        for signature, mapping_json in (header.get("saved") or {}).items():
            try:
                saved[signature] = ColumnMapping.from_json(mapping_json)
            except StatementError:
                continue  # an outdated saved mapping: ask again rather than fail the file
        result = detect.parse(
            data,
            as_of=date.fromisoformat(header["as_of"]),
            options=options,
            catalog=detect.Catalog(saved_mappings=saved),
        )
        pages_count = len(pdf.read_pages(data)) if result.format == "pdf" else None
        _answer({"ok": True, "result": result_to_json(result), "pages": pages_count})
    except StatementError as exc:
        _answer({"ok": False, "code": exc.code})
    return 0


if __name__ == "__main__":
    sys.exit(main())
