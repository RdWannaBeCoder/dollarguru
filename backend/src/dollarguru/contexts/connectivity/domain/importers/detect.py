"""Pick the parser for a file and run it (docs/specs/M1.2.md §3.1, §3.10).

The format is decided by the file's bytes, never by its name or the MIME type the client sent:
`%PDF-` is a PDF, an OFX header or `<OFX>` is OFX/QFX, `!Type:` is QIF, and anything that decodes
as text is tried as CSV. Everything else is refused.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from dollarguru.contexts.connectivity.domain.importers import csvfile, ofx, pdf, qif
from dollarguru.contexts.connectivity.domain.importers.csvfile import ColumnMapping, CsvProfile
from dollarguru.contexts.connectivity.domain.importers.model import (
    MAX_BYTES,
    ParseResult,
    StatementError,
)
from dollarguru.contexts.connectivity.domain.importers.pdf import PdfTemplate
from dollarguru.contexts.connectivity.domain.importers.profiles import CSV_PROFILES

FORMATS = ("pdf", "ofx", "qif", "csv")


def sniff_format(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise StatementError("too_large")
    if not data.strip():
        raise StatementError("empty_file")
    if data.startswith(b"%PDF-"):
        return "pdf"
    if ofx.looks_like_ofx(data):
        return "ofx"
    if qif.looks_like_qif(data):
        return "qif"
    head = data[:8192]
    if b"\x00" in head:
        raise StatementError("unsupported_format", "binary file")
    return "csv"


@dataclass(frozen=True, slots=True)
class Options:
    """The person's answers from the preview, applied on a re-parse."""

    date_format: str | None = None
    mapping: ColumnMapping | None = None
    currency: str = "CAD"  # QIF has no currency


@dataclass(frozen=True, slots=True)
class Catalog:
    csv_profiles: Sequence[CsvProfile] = CSV_PROFILES
    pdf_templates: Sequence[PdfTemplate] = pdf.PDF_TEMPLATES
    saved_mappings: Mapping[str, ColumnMapping] = field(default_factory=dict[str, ColumnMapping])


def parse(data: bytes, *, as_of: date, options: Options, catalog: Catalog) -> ParseResult:
    kind = sniff_format(data)
    if kind == "pdf":
        return pdf.parse(data, templates=catalog.pdf_templates, as_of=as_of)
    if kind == "ofx":
        return ofx.parse(data)
    if kind == "qif":
        return qif.parse(
            data, as_of=as_of, date_format=options.date_format, currency_code=options.currency
        )
    return csvfile.parse(
        data,
        as_of=as_of,
        profiles=catalog.csv_profiles,
        saved=catalog.saved_mappings,
        mapping=options.mapping,
        date_format=options.date_format,
    )
