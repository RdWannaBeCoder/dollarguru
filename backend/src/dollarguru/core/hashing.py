"""Canonical serialisation and hashing of engine inputs (CLAUDE.md #3, INV-06).

`inputs_hash` must be stable across processes, machines and dict ordering, so a result can be
reproduced from `(inputs_hash, rule_set_version, engine_version)`.

Decimals keep their scale: `Decimal("1.10")` and `Decimal("1.1")` hash differently, because a
rate stored at a different scale is a different input (decided in docs/specs/M0.2.md, Q4).
Floats are refused outright.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import cast
from uuid import UUID

from pydantic import BaseModel

from dollarguru.core.clock import ensure_utc
from dollarguru.core.currency import Currency
from dollarguru.core.money import Money

type Canonical = bool | int | str | list[Canonical] | dict[str, Canonical] | None


def to_canonical(obj: object) -> Canonical:  # noqa: PLR0911, PLR0912 - one branch per supported type
    """Reduce `obj` to JSON-safe primitives with a single, unambiguous encoding per value.

    Types are tagged where two values could otherwise collide (Decimal "1" vs str "1").
    """
    match obj:
        # Enums first: a StrEnum or IntEnum is also a str or int and must not collide with one.
        case Enum():
            return {"$enum": [type(obj).__name__, to_canonical(obj.value)]}
        case None | bool() | str():
            return obj
        case int():
            return obj
        case float():
            raise TypeError("floats are not allowed in engine inputs; use Decimal or Money")
        case Decimal():
            if not obj.is_finite():
                raise ValueError("non-finite Decimal in engine inputs")
            return {"$decimal": str(obj)}
        case Money():
            return {"$money": [obj.amount_minor, obj.currency.code, obj.currency.minor_units]}
        case Currency():
            return {"$currency": [obj.code, obj.minor_units]}
        case datetime():
            return {"$datetime": ensure_utc(obj, "datetime").isoformat()}
        case date():
            return {"$date": obj.isoformat()}
        case UUID():
            return {"$uuid": str(obj)}
        case BaseModel():
            return to_canonical(dict(obj))
        case _ if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            fields = {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
            return {"$type": type(obj).__name__, "fields": to_canonical(fields)}
        case Mapping():
            items: dict[str, Canonical] = {}
            mapping = cast(Mapping[object, object], obj)
            for key, value in mapping.items():
                if not isinstance(key, str):
                    raise TypeError("mapping keys in engine inputs must be str")
                items[key] = to_canonical(value)
            return items
        case list() | tuple():
            return [to_canonical(v) for v in cast(tuple[object, ...] | list[object], obj)]
        case set() | frozenset():
            encoded = [to_canonical(v) for v in cast(frozenset[object] | set[object], obj)]
            return {"$set": sorted(encoded, key=canonical_json)}
        case _:
            raise TypeError(f"cannot canonicalise {type(obj).__name__}")


def canonical_json(obj: object) -> str:
    """Compact JSON with sorted keys of the canonical form."""
    return json.dumps(to_canonical(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def inputs_hash(obj: object) -> str:
    """`sha256:<hex>` of the canonical JSON of `obj`."""
    return "sha256:" + hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()
