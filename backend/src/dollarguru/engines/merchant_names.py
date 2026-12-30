"""Clean merchant names and stable merchant keys from bank wording (FR-020; M1.8 §3.2).

Pure. The same shop reaches us as "Tim Hortons" from Plaid and "POS PURCHASE TIM HORTONS #1234
OTTAWA ON" from a CSV. `identify` gives both the same `merchant_key`:

- `sys:<key>` when a system merchant's alias occurs in any wording we have for the row, else
- `name:<normalized name>` from the provider's merchant name or the cleaned bank wording.

Rules, review groups and corrections all hang on that key, so it must not depend on store
numbers, reference numbers, card fragments or letter case.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

ENGINE_VERSION = "merchant_names/1"

# Words a bank puts before the merchant. Longest first, so "POS PURCHASE" goes before "PURCHASE".
_PREFIXES = tuple(
    sorted(
        (
            "POINT OF SALE PURCHASE",
            "CONTACTLESS INTERAC PURCHASE",
            "INTERAC PURCHASE",
            "INTERAC FLASH PURCHASE",
            "VISA DEBIT PURCHASE",
            "VISA DEBIT AUTH",
            "VISA DEBIT",
            "DEBIT CARD PURCHASE",
            "ONLINE PURCHASE",
            "POS PURCHASE",
            "RETAIL PURCHASE",
            "PRE AUTHORIZED PAYMENT",
            "PRE AUTHORIZED DEBIT",
            "BILL PAYMENT",
            "MISC PAYMENT",
            "RECURRING PAYMENT",
            "PURCHASE",
            "APOS",
            "POS",
            "PAYPAL",
            "SQ",  # Square, Toast and Shopify put their own code before the shop's name
            "TST",
            "SP",
        ),
        key=lambda p: (-len(p), p),
    )
)
_SUFFIXES = ("PAP", "PAD", "PRE AUTH")
_PROVINCES = frozenset(
    {"ON", "QC", "PQ", "BC", "AB", "MB", "SK", "NS", "NB", "NL", "PE", "YT", "NT", "NU"}
)
_COUNTRIES = frozenset({"CA", "CAN", "CANADA"})
# Dropped only behind a store number or in front of a province: "CITY OF OTTAWA" keeps its city.
_CITIES = frozenset(
    {
        "AJAX",
        "AURORA",
        "BARRIE",
        "BRAMPTON",
        "BRANTFORD",
        "BURLINGTON",
        "BURNABY",
        "CALGARY",
        "CAMBRIDGE",
        "EDMONTON",
        "ETOBICOKE",
        "GATINEAU",
        "GUELPH",
        "HALIFAX",
        "HAMILTON",
        "KANATA",
        "KINGSTON",
        "KITCHENER",
        "LAVAL",
        "LONDON",
        "MARKHAM",
        "MILTON",
        "MISSISSAUGA",
        "MONTREAL",
        "NEPEAN",
        "NEWMARKET",
        "OAKVILLE",
        "ORLEANS",
        "OSHAWA",
        "OTTAWA",
        "PETERBOROUGH",
        "PICKERING",
        "REGINA",
        "SASKATOON",
        "SCARBOROUGH",
        "SUDBURY",
        "SURREY",
        "TORONTO",
        "VANCOUVER",
        "VAUGHAN",
        "VICTORIA",
        "WATERLOO",
        "WHITBY",
        "WINDSOR",
        "WINNIPEG",
    }
)
_SHORT_ALIAS = 6  # shorter aliases need a word end after them ("ESSO" is not in "ESSONNE")
_MIN_NAME = 2


def fold(text: str) -> str:
    """Upper case, accents removed, single spaces; punctuation kept."""
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(plain.upper().split())


def words(text: str) -> str:
    """`fold`, with every run of punctuation as one space: "TFR-TO C/C" -> "TFR TO C C"."""
    return " ".join(re.sub(r"[^0-9A-Z]+", " ", fold(text)).split())


@dataclass(frozen=True, slots=True)
class SystemMerchant:
    key: str
    name: str
    aliases: tuple[str, ...]  # upper-case substrings (refdata/merchants.yaml)
    category: str | None  # default category key


@dataclass(frozen=True, slots=True)
class MerchantMatch:
    key: str  # "sys:<key>" or "name:<normalized name>"
    name: str
    system: SystemMerchant | None = None


def _has_alias(text: str, alias: str) -> bool:
    start = text.find(alias)
    while start >= 0:
        end = start + len(alias)
        left = start == 0 or not text[start - 1].isalnum()
        right = (
            len(alias) >= _SHORT_ALIAS
            or end == len(text)
            or not (alias[-1].isalpha() and text[end].isalpha())
        )
        if left and right:
            return True
        start = text.find(alias, start + 1)
    return False


class MerchantIndex:
    """The system merchants, longest alias first ("COSTCO GAS" wins over "COSTCO")."""

    def __init__(self, merchants: Iterable[SystemMerchant]) -> None:
        pairs = [(fold(a), m) for m in merchants for a in m.aliases]
        self._pairs = sorted(pairs, key=lambda p: (-len(p[0]), p[0], p[1].key))
        self._cache: dict[str, SystemMerchant | None] = {}

    def find(self, text: str) -> SystemMerchant | None:
        folded = fold(text)
        if folded not in self._cache:
            self._cache[folded] = next(
                (m for alias, m in self._pairs if _has_alias(folded, alias)), None
            )
        return self._cache[folded]


def _strip_place(tokens: list[str]) -> list[str]:
    out = list(tokens)
    if len(out) > 1 and out[-1] in _COUNTRIES and out[-2] in _PROVINCES:
        out.pop()
    province = len(out) > 1 and out[-1] in _PROVINCES
    if province:
        out.pop()
    city = len(out) > 1 and out[-1] in _CITIES
    if city and (province or out[-2].isdigit()):
        out.pop()
    return out


def clean_descriptor(text: str) -> str:
    """The merchant part of a bank's wording, upper case; "" when nothing readable is left."""
    value = words(text)
    for prefix in _PREFIXES:
        if value.startswith(prefix + " "):
            value = value[len(prefix) + 1 :]
            break
    for suffix in _SUFFIXES:
        if value.endswith(" " + suffix):
            value = value[: -len(suffix) - 1]
            break
    tokens = _strip_place(value.split())
    # Store numbers, terminal ids and references: any token holding a digit, unless it leads
    # the name ("407 ETR", "7 ELEVEN").
    kept = [t for i, t in enumerate(tokens) if i == 0 or not any(c.isdigit() for c in t)]
    if len(kept) == 1 and kept[0].isdigit():
        return ""
    return " ".join(kept)


def _title(text: str) -> str:
    return " ".join(w if len(w) <= _MIN_NAME else w.capitalize() for w in text.split())


def identify(
    index: MerchantIndex, provider_name: str | None, wordings: Sequence[str]
) -> MerchantMatch | None:
    """The merchant behind a row, or None when the wording names nobody.

    `wordings` are the bank's descriptions, best first; `provider_name` is the aggregator's
    cleaned merchant name, which wins as the display name but not over a system merchant.
    """
    for text in filter(None, (provider_name, *wordings)):
        found = index.find(text)
        if found is not None:
            return MerchantMatch(f"sys:{found.key}", found.name, found)
    if provider_name:
        cleaned = clean_descriptor(provider_name)
        if len(cleaned) >= _MIN_NAME:
            return MerchantMatch(f"name:{cleaned.lower()}", " ".join(provider_name.split()))
    for text in wordings:
        cleaned = clean_descriptor(text)
        if len(cleaned) >= _MIN_NAME:
            return MerchantMatch(f"name:{cleaned.lower()}", _title(cleaned))
    return None
