"""Rulesets: versioned, cited rule data per jurisdiction and tax year (ADR-011, CLAUDE.md #8).

A ruleset folder (`rulesets/ca/2026/`) holds `meta.yaml` plus data files. Every data file has a
`sources:` map, and every value is a leaf `{value, unit, source, note?}` whose `source` names an
entry of that map. Statutory numbers live only here, never in code.

`parse_ruleset` validates a folder's files and normalises them to JSON (dates as ISO strings,
money as decimal strings), which is what `rule_set_version.content` stores and what the content
hash covers. `CaRuleSet` is the typed view engines receive.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from dollarguru.core.currency import CAD
from dollarguru.core.errors import DomainError
from dollarguru.core.hashing import canonical_json
from dollarguru.core.money import Money, sum_money

# Official sources only. Add a domain here only for a government publisher.
ALLOWED_SOURCE_DOMAINS = ("canada.ca", "ontario.ca", "laws-lois.justice.gc.ca")
type Json = str | int | list[Json] | dict[str, Json] | None

_CAD = re.compile(r"^\d+\.\d{2}$")
_RATE = re.compile(r"^\d+(\.\d+)?$")
_ROOT_KEY = re.compile(r"^[a-z][a-z0-9_]*$")
TFSA_FIRST_YEAR = 2009  # the year TFSAs began; history tables start here


class RulesetError(DomainError):
    """A ruleset file breaks the format or a value is uncited."""


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: Annotated[str, StringConstraints(pattern=r"^https://")]
    title: Annotated[str, StringConstraints(min_length=1)]
    retrieved: date


class RulesetMeta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    jurisdiction: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}(-[A-Z]{2})?$")]
    tax_year: Annotated[int, Field(ge=2000, le=2100)]
    version: Annotated[str, StringConstraints(pattern=r"^\d{4}\.\d+$")]
    effective_from: date
    status: Literal["complete", "partial"]


@dataclass(frozen=True, slots=True)
class ParsedRuleset:
    meta: RulesetMeta
    content: dict[str, Json]  # file stem -> normalised tree (sources removed)
    citations: list[dict[str, str]]  # every source, with the file it belongs to
    content_hash: str  # sha256 of the canonical JSON of meta + content + citations


def _check_url(url: str, where: str) -> None:
    host = urlsplit(url).hostname or ""
    if not any(host == d or host.endswith("." + d) for d in ALLOWED_SOURCE_DOMAINS):
        raise RulesetError(f"{where}: source {url} is not an official domain")


def _cad(value: object, where: str) -> str:
    if not isinstance(value, str) or not _CAD.fullmatch(value):
        raise RulesetError(f"{where}: CAD amounts are decimal strings with 2 places, got {value!r}")
    return value


def _rate(value: object, where: str) -> Json:
    if not isinstance(value, str) or not _RATE.fullmatch(value):
        raise RulesetError(f"{where}: rates are decimal strings, got {value!r}")
    return value


def _years(value: object, where: str) -> Json:
    if type(value) is not int or value <= 0:
        raise RulesetError(f"{where}: years must be a positive int, got {value!r}")
    return value


def _date(value: object, where: str) -> Json:
    if not isinstance(value, date):
        raise RulesetError(f"{where}: expected a date, got {value!r}")
    return value.isoformat()


def _dates(value: object, where: str) -> Json:
    if not isinstance(value, list):
        raise RulesetError(f"{where}: expected a list of dates")
    return [_date(d, where) for d in value]  # pyright: ignore[reportUnknownVariableType]


def _cad_by_year(value: object, where: str) -> Json:
    if not isinstance(value, dict) or not value:
        raise RulesetError(f"{where}: expected a year -> amount map")
    years: dict[str, Json] = {}
    for year, amount in value.items():  # pyright: ignore[reportUnknownVariableType]
        if type(year) is not int:
            raise RulesetError(f"{where}: year keys must be ints, got {year!r}")
        years[str(year)] = _cad(amount, f"{where}.{year}")
    return years


_UNIT_CHECKS: dict[str, Callable[[object, str], Json]] = {
    "cad": _cad,
    "cad_by_year": _cad_by_year,
    "rate": _rate,
    "date": _date,
    "dates": _dates,
    "years": _years,
}


def _leaf(raw: Mapping[str, object], sources: Mapping[str, Source], where: str) -> dict[str, Json]:
    extra = set(raw) - {"value", "unit", "source", "note"}
    if extra or not {"value", "unit", "source"} <= set(raw):
        raise RulesetError(f"{where}: a value needs exactly value, unit, source (and note)")
    unit, src = raw["unit"], raw["source"]
    if not isinstance(unit, str) or unit not in _UNIT_CHECKS:
        raise RulesetError(f"{where}: unknown unit {unit!r}")
    if not isinstance(src, str) or src not in sources:
        raise RulesetError(f"{where}: source {src!r} is not in this file's sources")
    leaf: dict[str, Json] = {
        "value": _UNIT_CHECKS[unit](raw["value"], where),
        "unit": unit,
        "source": src,
    }
    if "note" in raw:
        leaf["note"] = str(raw["note"])
    return leaf


def _tree(node: object, sources: Mapping[str, Source], where: str) -> dict[str, Json]:
    if not isinstance(node, Mapping):
        raise RulesetError(f"{where}: expected a mapping")
    if "unit" in node:
        return _leaf(node, sources, where)  # pyright: ignore[reportUnknownArgumentType]
    out: dict[str, Json] = {}
    for key, child in node.items():  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(key, str) or not _ROOT_KEY.fullmatch(key):
            raise RulesetError(f"{where}: bad key {key!r}")
        out[key] = _tree(child, sources, f"{where}.{key}")
    return out


def parse_ruleset(files: Mapping[str, object]) -> ParsedRuleset:
    """Validate one ruleset folder: `files` maps file stem (e.g. "meta") to its parsed YAML."""
    if "meta" not in files:
        raise RulesetError("a ruleset needs meta.yaml")
    meta = RulesetMeta.model_validate(files["meta"])
    if meta.effective_from.year != meta.tax_year:
        raise RulesetError("effective_from must fall in the tax year")
    content: dict[str, Json] = {}
    citations: list[dict[str, str]] = []
    for stem in sorted(set(files) - {"meta"}):
        raw = files[stem]
        if not isinstance(raw, Mapping) or "sources" not in raw:
            raise RulesetError(f"{stem}: every data file needs a sources: map")
        raw_sources: object = raw["sources"]
        if not isinstance(raw_sources, Mapping):
            raise RulesetError(f"{stem}: sources must be a mapping")
        sources = {
            str(k): Source.model_validate(v)
            for k, v in raw_sources.items()  # pyright: ignore[reportUnknownVariableType]
        }
        for sid, s in sources.items():
            _check_url(s.url, f"{stem}.sources.{sid}")
            citations.append(
                {
                    "file": stem,
                    "id": sid,
                    "url": s.url,
                    "title": s.title,
                    "retrieved": s.retrieved.isoformat(),
                }
            )
        body = {k: v for k, v in raw.items() if k != "sources"}  # pyright: ignore[reportUnknownVariableType]
        if not body:
            raise RulesetError(f"{stem}: no values")
        content[stem] = _tree(body, sources, stem)
    meta_json: dict[str, Json] = {
        "jurisdiction": meta.jurisdiction,
        "tax_year": meta.tax_year,
        "version": meta.version,
        "effective_from": meta.effective_from.isoformat(),
        "status": meta.status,
    }
    digest = hashlib.sha256(
        canonical_json({"meta": meta_json, "content": content, "citations": citations}).encode()
    ).hexdigest()
    return ParsedRuleset(meta, content, citations, "sha256:" + digest)


# ---------------------------------------------------------------------------- typed view


def _get(content: Mapping[str, Json], path: str) -> Json:
    node: Json = dict(content)
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    if not isinstance(node, dict) or "value" not in node:
        raise RulesetError(f"{path} is not a value")
    return node["value"]


def _money(content: Mapping[str, Json], path: str) -> Money | None:
    value = _get(content, path)
    if value is None:
        return None
    if not isinstance(value, str):
        raise RulesetError(f"{path} is not an amount")
    return Money.of(value, CAD)


def _view_rate(content: Mapping[str, Json], path: str) -> Decimal | None:
    value = _get(content, path)
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:  # pragma: no cover - parse_ruleset already checked
        raise RulesetError(f"{path} is not a rate") from exc


def _view_date(content: Mapping[str, Json], path: str) -> date | None:
    value = _get(content, path)
    return None if value is None else date.fromisoformat(str(value))


@dataclass(frozen=True, slots=True)
class CaRuleSet:
    """Canada (federal) values engines use. `None` = not in this (possibly partial) ruleset."""

    tax_year: int
    version: str
    content_hash: str
    tfsa_annual_limit: Money | None
    tfsa_limit_history: Mapping[int, Money]
    rrsp_dollar_limit: Money | None
    rrsp_earned_income_rate: Decimal | None
    rrsp_excess_allowance: Money | None
    fhsa_annual_limit: Money | None
    fhsa_lifetime_limit: Money | None
    fhsa_carryforward_max: Money | None
    rrsp_contribution_deadline: date | None
    t1_filing_deadline: date | None
    t1_filing_deadline_self_employed: date | None

    @classmethod
    def from_parsed(cls, parsed: ParsedRuleset) -> CaRuleSet:
        if parsed.meta.jurisdiction != "CA":
            raise RulesetError(f"not a CA ruleset: {parsed.meta.jurisdiction}")
        return cls.from_content(
            parsed.meta.tax_year, parsed.meta.version, parsed.content_hash, parsed.content
        )

    @classmethod
    def from_content(
        cls, tax_year: int, version: str, content_hash: str, content: Mapping[str, Json]
    ) -> CaRuleSet:
        c = content
        history_raw = _get(c, "registered_plans.tfsa.annual_limit_history") or {}
        if not isinstance(history_raw, dict):
            raise RulesetError("TFSA history must be a map")
        history = {int(y): Money.of(str(v), CAD) for y, v in history_raw.items()}
        return cls(
            tax_year=tax_year,
            version=version,
            content_hash=content_hash,
            tfsa_annual_limit=_money(c, "registered_plans.tfsa.annual_limit"),
            tfsa_limit_history=history,
            rrsp_dollar_limit=_money(c, "registered_plans.rrsp.dollar_limit"),
            rrsp_earned_income_rate=_view_rate(c, "registered_plans.rrsp.earned_income_rate"),
            rrsp_excess_allowance=_money(c, "registered_plans.rrsp.excess_allowance"),
            fhsa_annual_limit=_money(c, "registered_plans.fhsa.annual_limit"),
            fhsa_lifetime_limit=_money(c, "registered_plans.fhsa.lifetime_limit"),
            fhsa_carryforward_max=_money(c, "registered_plans.fhsa.carryforward_max"),
            rrsp_contribution_deadline=_view_date(c, "deadlines.rrsp_contribution_deadline"),
            t1_filing_deadline=_view_date(c, "deadlines.t1_filing_deadline"),
            t1_filing_deadline_self_employed=_view_date(
                c, "deadlines.t1_filing_deadline_self_employed"
            ),
        )

    def tfsa_cumulative_limit(self, first_eligible_year: int) -> Money:
        """Sum of the TFSA dollar limits from `first_eligible_year` (at least 2009) to this year.

        This is the room of someone who never contributed; actual room also depends on their
        contributions and withdrawals (engine work in Phase 2).
        """
        start = max(first_eligible_year, TFSA_FIRST_YEAR)
        years = range(start, self.tax_year + 1)
        missing = [y for y in years if y not in self.tfsa_limit_history]
        if missing:
            raise RulesetError(f"TFSA history lacks {missing}")
        return sum_money((self.tfsa_limit_history[y] for y in years), CAD)
