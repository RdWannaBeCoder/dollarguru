"""Print the *layout* of a bank export, never its contents (docs/specs/M1.2.md §3.4, Q1).

Run it on your own computer against statement files you downloaded. It prints what an import
profile needs (encoding, delimiter, header, column shapes, date and sign patterns, OFX tag tree,
PDF column positions) with every digit turned into 9 and every letter of free text into x.
Read the output before you share it: it is meant to hold nothing that identifies you.

    uv run python tools/import_sniff.py ~/Downloads/statement.csv
    uv run --with pdfplumber python tools/import_sniff.py ~/Downloads/statement.pdf

Stdlib only, except PDFs (pdfplumber). Real files must never be copied into the repo.
"""

from __future__ import annotations

import argparse
import codecs
import csv
import io
import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

MAX_SAMPLE_ROWS = 3
MAX_PDF_PAGES = 2
OFX_SAMPLE_TXNS = 2  # transactions whose tag tree is printed
OFX_SAMPLE_REPEATS = 3
# A column's distinct values are shown only when they look like a small fixed vocabulary
# (e.g. "Debit"/"Credit", "Posted"/"Pending", "Chequing"/"Visa"), never free text.
VOCAB_MAX_DISTINCT = 6
VOCAB_MIN_ROWS = 10
VOCAB_MIN_SHARE = 0.2
VOCAB_MAX_LEN = 20
VOCAB_MIN_COUNT = 3

# Words printed as-is in PDF layouts: statement vocabulary, never personal data. Everything else
# is masked.
_PDF_WORDS = """
    account accounts activity amount amounts available balance balances beginning brought
    business card cheque cheques chequing closing credit credits date dates deposit
    deposits description details due ending fee fees for forward from interest limit
    minimum new of on opening page payment payments period posted posting previous
    purchases received savings statement summary through to total totals transaction
    transactions withdrawal withdrawals your the and in out paid date: balance: total:
    visa mastercard rbc royal bank scotiabank scotia tangerine sun life cad usd $
"""
PDF_VOCAB = frozenset(_PDF_WORDS.split())

OFX_KEEP_VALUES = frozenset(
    {"CURDEF", "TRNTYPE", "SEVERITY", "CODE", "ACCTTYPE", "ORG", "FID", "LANGUAGE", "VERSION"}
)

_DATE_SHAPES = (
    (re.compile(r"^\d{4}-\d{2}-\d{2}$"), "YYYY-MM-DD"),
    (re.compile(r"^\d{8}$"), "YYYYMMDD"),
    (re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$"), "N/N/YYYY (MM/DD or DD/MM)"),
    (re.compile(r"^\d{1,2}/\d{1,2}/\d{2}$"), "N/N/YY"),
    (re.compile(r"^\d{1,2}-[A-Za-z]{3}-\d{2,4}$"), "DD-Mon-YYYY"),
    (re.compile(r"^[A-Za-z]{3} \d{1,2},? \d{4}$"), "Mon DD, YYYY"),
)
_AMOUNT = re.compile(r"^\(?-?\$?\s?[\d,]*\.?\d+\)?-?$")


def mask(text: str) -> str:
    """Digits become 9, letters become x; punctuation and spacing keep the shape."""
    return re.sub(r"[A-Za-z\u00c0-\u024f]", "x", re.sub(r"\d", "9", text))


def mask_header(text: str) -> str:
    """Headers are the bank's labels; only long digit runs (account numbers) are masked."""
    return re.sub(r"\d{3,}", lambda m: "9" * len(m.group()), text)


def date_shape(value: str) -> str | None:
    v = value.strip()
    for rx, name in _DATE_SHAPES:
        if rx.match(v):
            return name
    return None


def describe_column(values: Sequence[str]) -> list[str]:
    out: list[str] = []
    filled = [v.strip() for v in values if v.strip()]
    out.append(f"filled {len(filled)}/{len(values)}")
    if not filled:
        return out
    dates = Counter(d for v in filled if (d := date_shape(v)))
    if dates and sum(dates.values()) == len(filled):
        out.append(f"dates: {dict(dates)}")
        days = [int(re.split(r"[/-]", v)[0]) for v in filled if "/" in v]
        if days:
            out.append(f"first part max {max(days)} (>12 means DD first)")
        return out
    if all(_AMOUNT.match(v) for v in filled):
        neg = sum(1 for v in filled if v.startswith(("-", "(")) or v.endswith("-"))
        decimals = Counter(len(v.split(".")[1].rstrip(")-")) if "." in v else 0 for v in filled)
        out.append(
            f"amounts: {neg} negative, {len(filled) - neg} positive; "
            f"decimals {dict(decimals)}; thousands sep {any(',' in v for v in filled)}; "
            f"'$' {any('$' in v for v in filled)}; "
            f"parentheses {any(v.startswith('(') for v in filled)}"
        )
        return out
    counts = Counter(filled)
    if (
        len(filled) >= VOCAB_MIN_ROWS
        and len(counts) <= VOCAB_MAX_DISTINCT
        and all(len(v) <= VOCAB_MAX_LEN and not re.search(r"\d", v) for v in counts)
        and all(
            c >= VOCAB_MIN_COUNT and c / len(filled) >= VOCAB_MIN_SHARE for c in counts.values()
        )
    ):
        out.append(f"vocabulary: {sorted(counts)}")
        return out
    shapes = Counter(mask(v) for v in filled).most_common(3)
    out.append(f"text; top shapes {[s for s, _ in shapes]}; max len {max(map(len, filled))}")
    return out


def decode(raw: bytes) -> tuple[str, str]:
    if raw.startswith(codecs.BOM_UTF8):
        return raw[3:].decode("utf-8"), "utf-8-sig"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), "cp1252"


def sniff_csv(raw: bytes) -> list[str]:
    text, encoding = decode(raw)
    lines = text.splitlines()
    out = [f"encoding: {encoding}", f"line endings: {'CRLF' if b'\r\n' in raw else 'LF'}"]
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines[:20]), delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        delim = ","
    out.append(f"delimiter: {delim!r}")
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return [*out, "no rows"]
    width = Counter(len(r) for r in rows).most_common(1)[0][0]
    start = next(i for i, r in enumerate(rows) if len(r) == width)
    for pre in rows[:start]:
        out.append(f"preamble line ({len(pre)} cells): {[mask(c) for c in pre]}")
    first = rows[start]
    has_header = not any(date_shape(c) or _AMOUNT.match(c.strip() or "x") for c in first)
    header = [mask_header(c) for c in first] if has_header else None
    body = rows[start + 1 :] if has_header else rows[start:]
    out.append(f"header: {header if header else 'none (data starts on the first row)'}")
    out.append(
        f"data rows: {len(body)}; columns: {width}; "
        f"ragged rows: {sum(len(r) != width for r in body)}"
    )
    for i in range(width):
        col = [r[i] if i < len(r) else "" for r in body]
        name = header[i] if header and i < len(header) else f"col {i}"
        out.append(f"  [{i}] {name}: " + " | ".join(describe_column(col)))
    out.append("sample rows (masked):")
    out.extend(f"  {[mask(c) for c in r]}" for r in body[:MAX_SAMPLE_ROWS])
    return out


def sniff_ofx(raw: bytes) -> list[str]:
    text, encoding = decode(raw)
    out = [f"encoding: {encoding}"]
    head, _, body = text.partition("<OFX>")
    for line in head.splitlines():
        if line.strip():
            out.append(
                f"header: {line.strip() if ':' in line or line.startswith('<?') else mask(line)}"
            )
    tags = re.findall(r"<(/?)([A-Z0-9.]+)>([^<\r\n]*)", "<OFX>" + body)
    stack: list[str] = []
    seen, trn = Counter[str](), 0
    for closing, tag, value in tags:
        if closing:
            if tag in stack:  # an aggregate closes; XML leaf closers are ignored
                del stack[stack.index(tag) :]
            continue
        trn += tag == "STMTTRN"
        shown = value.strip()
        if shown and tag not in OFX_KEEP_VALUES:
            shown = mask(shown)
        key = f"{tag}:{shown if tag in OFX_KEEP_VALUES else ''}"
        seen[key] += 1
        if trn <= OFX_SAMPLE_TXNS and seen[key] <= OFX_SAMPLE_REPEATS:
            out.append(f"{'  ' * len(stack)}<{tag}>{shown}")
        if not shown:
            stack.append(tag)
    out.append(f"transactions (STMTTRN): {trn}")
    out.append(f"tag counts: {dict(Counter(t for c, t, _v in tags if not c))}")
    return out


def sniff_qif(raw: bytes) -> list[str]:
    text, encoding = decode(raw)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    out = [f"encoding: {encoding}"]
    out += [f"type line: {ln}" for ln in lines if ln.startswith("!")]
    out.append(
        f"field letters: {dict(Counter(ln[0] for ln in lines if not ln.startswith(('!', '^'))))}"
    )
    out.append(f"records: {sum(1 for ln in lines if ln.startswith('^'))}")
    dates = Counter(date_shape(ln[1:]) or mask(ln[1:]) for ln in lines if ln.startswith("D"))
    out.append(f"date shapes: {dict(dates)}")
    amounts = [ln[1:] for ln in lines if ln.startswith(("T", "U"))]
    out.append("amounts: " + " | ".join(describe_column(amounts)))
    return out


def _pdf_word(text: str) -> str:
    return text if text.lower().strip(".:,") in PDF_VOCAB else mask(text)


def sniff_pdf(path: Path) -> list[str]:
    try:
        import pdfplumber  # noqa: PLC0415 (optional dependency)
    except ImportError:
        return [
            "pdfplumber missing: run with `uv run --with pdfplumber python tools/import_sniff.py`"
        ]
    out: list[str] = []
    with pdfplumber.open(path) as pdf:
        out.append(f"pages: {len(pdf.pages)}")
        for n, page in enumerate(pdf.pages[:MAX_PDF_PAGES], start=1):
            words = page.extract_words(keep_blank_chars=False, use_text_flow=False)
            out.append(
                f"--- page {n} ({round(page.width)}x{round(page.height)} pt, {len(words)} words, "
                f"text layer {'yes' if words else 'NO (scanned)'}) ---"
            )
            lines: dict[int, list[tuple[float, str]]] = {}
            for w in words:
                lines.setdefault(round(w["top"] / 3), []).append((w["x0"], w["text"]))
            for top in sorted(lines):
                cells = sorted(lines[top])
                out.append(
                    f"y{top * 3:>4}: " + "  ".join(f"@{round(x)}:{_pdf_word(t)}" for x, t in cells)
                )
    return out


def sniff(path: Path) -> Iterable[str]:
    raw = path.read_bytes()
    yield f"=== {mask(path.stem)}{path.suffix.lower()} ({len(raw)} bytes) ==="
    head = raw[:2048].lstrip()
    if raw.startswith(b"%PDF-"):
        yield "format: PDF"
        yield from sniff_pdf(path)
    elif b"OFXHEADER" in head or b"<OFX>" in head.upper():
        yield "format: OFX/QFX"
        yield from sniff_ofx(raw)
    elif head.startswith(b"!Type") or head.startswith(b"!Account"):
        yield "format: QIF"
        yield from sniff_qif(raw)
    else:
        yield "format: CSV/text"
        yield from sniff_csv(raw)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("files", nargs="+", type=Path)
    args = ap.parse_args(argv)
    print("# Layout only. Check that nothing below identifies you before sharing it.")
    for f in args.files:
        for line in sniff(f):
            print(line)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
