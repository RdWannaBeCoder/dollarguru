"""Console front-end rules (docs/specs/M0.8.md §3.7-§3.8): pinned HTMX, CSRF tokens, safe
redirects, autoescaping, the form layer and audit meta masking."""

from __future__ import annotations

import hashlib
import re
from datetime import date

from dollarguru.contexts.platform.domain.audit import REDACTED, display_meta
from dollarguru.entrypoints.http.console_ui.forms import FormState, parse
from dollarguru.entrypoints.http.console_ui.pages import PERSON, RENAME
from dollarguru.entrypoints.http.console_ui.security import (
    HERE,
    HTMX_SHA256,
    HTMX_SRI,
    STATIC,
    csrf_token_for,
    render,
    safe_next,
)


def test_vendored_htmx_matches_the_pinned_hashes() -> None:
    data = (STATIC / "htmx.min.js").read_bytes()
    assert hashlib.sha256(data).hexdigest() == HTMX_SHA256
    import base64  # noqa: PLC0415

    assert "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode() == HTMX_SRI


def test_templates_never_mark_data_safe_or_inline_script() -> None:
    for path in (HERE / "templates").rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert "|safe" not in text.replace(" ", ""), path
        assert "autoescape false" not in text, path
        assert not re.search(r"<script(?![^>]*\bsrc=)", text), path  # CSP: no inline script
        assert "style=" not in text, path  # CSP: no inline style
        assert "hx-on" not in text, path  # htmx eval is off


def test_csrf_token_is_bound_to_the_cookie() -> None:
    a, b = csrf_token_for("dgc_one"), csrf_token_for("dgc_two")
    assert a != b
    assert a == csrf_token_for("dgc_one")
    assert "dgc_one" not in a


def test_safe_next_refuses_other_origins() -> None:
    assert safe_next("/console/ops/jobs") == "/console/ops/jobs"
    for bad in (None, "", "https://evil.example", "//evil.example", "/console//evil", "/v1/me",
                "/console\\evil"):  # fmt: skip
        assert safe_next(bad) == "/console"


def test_rendering_escapes_user_text() -> None:
    page = render("sign_in.html", next='/console"><script>x</script>', active="sign-in")
    assert "<script>x</script>" not in bytes(page.body).decode()
    assert page.headers["content-security-policy"].startswith("default-src 'none'")


def test_form_parse_validates_and_keeps_values() -> None:
    model, state = parse(PERSON, {"display_name": " Maya ", "relationship": "child",
                                  "birth_date": "2017-05-01", "is_tax_filer": "on",
                                  "idempotency_key": "k" * 20})  # fmt: skip
    assert model is not None
    assert model.model_dump() == {"display_name": "Maya", "birth_date": date(2017, 5, 1),
                                  "relationship": "child", "is_tax_filer": True}  # fmt: skip
    assert state.idempotency_key == "k" * 20
    model, state = parse(PERSON, {"relationship": "pet"})
    assert model is None
    assert set(state.errors) == {"display_name", "relationship"}
    assert len(state.idempotency_key) >= 8


def test_form_state_defaults() -> None:
    state = FormState(RENAME)
    assert state.values == {}
    assert state.errors == {}
    assert len(state.idempotency_key) >= 20


def test_display_meta_masks_sensitive_keys() -> None:
    shown = display_meta({"task": "x", "access_token": "abc", "nested": {"password": "p", "n": 1}})
    assert shown == {
        "task": "x",
        "access_token": REDACTED,
        "nested": {"password": REDACTED, "n": 1},
    }
