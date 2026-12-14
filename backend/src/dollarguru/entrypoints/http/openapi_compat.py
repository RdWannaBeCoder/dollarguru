"""Rewrite the contract for the iOS client generator.

`openapi/openapi.json` stays exactly as FastAPI writes it (oasdiff checks it for breaking
changes). `tools/export_openapi.py` also writes a client copy through this module into
`ios/Packages/DGKit/Sources/DGAPI/openapi.json`; both come from one render and are checked
together, so the Swift client cannot drift from the contract.

Pydantic writes an optional field as `anyOf: [{type: T, ...}, {type: "null"}]`. Apple's
swift-openapi-generator does not support a bare `{type: "null"}` schema and silently drops
the whole field or parameter, so the generated client would lose it. OpenAPI 3.1 has an
equivalent spelling it does support: `type: [T, "null"]`. A `$ref` that may be null cannot use
a type array, so it becomes the bare `$ref` (a one-branch anyOf would generate a wrapper
struct); such a field is never required, and the generated Swift decoder maps JSON `null` to
`nil`. Its title and default are dropped: a `$ref` takes no siblings in the generator.
"""

from __future__ import annotations

from typing import Any

_NULL = {"type": "null"}
_T_OR_NULL = 2  # anyOf: [T, null]


def _collapse(schema: dict[str, Any]) -> dict[str, Any] | None:
    variants = schema.get("anyOf")
    if not isinstance(variants, list) or len(variants) != _T_OR_NULL or _NULL not in variants:
        return None
    other: dict[str, Any] = next(v for v in variants if v != _NULL)  # pyright: ignore[reportUnknownVariableType]
    rest = {k: v for k, v in schema.items() if k != "anyOf"}
    kind = other.get("type")
    if isinstance(kind, str):
        return {**other, **rest, "type": [kind, "null"]}
    if "$ref" in other:
        return dict(other)
    return None


def nullable_as_type_arrays(node: Any) -> Any:
    """Return a copy of an OpenAPI document with every `T | null` anyOf rewritten."""
    if isinstance(node, list):
        return [nullable_as_type_arrays(item) for item in node]  # pyright: ignore[reportUnknownVariableType]
    if not isinstance(node, dict):
        return node
    walked: dict[str, Any] = {k: nullable_as_type_arrays(v) for k, v in node.items()}  # pyright: ignore[reportUnknownVariableType]
    return _collapse(walked) or walked
