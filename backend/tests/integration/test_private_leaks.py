"""No route or page tells Alex about Sam's private account (docs/specs/M1.12.md §3.2, §10).

Every operation in the API and every console page is listed here, so a new one fails until
someone says how it is checked:

- a read without an id must not contain any id, name or amount of the private account;
- a read or a write that names something hidden must answer exactly as for an id that does not
  exist, and change nothing.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, LiteralString

import httpx
import psycopg
import pytest
from alembic import command
from fastapi import FastAPI

from dollarguru.contexts.platform.domain.sync import SYNC_SCHEMA
from dollarguru.entrypoints.http import console_ui
from dollarguru.entrypoints.http.console_ui.security import csrf_token_for
from dollarguru.entrypoints.http.wiring import CONSOLE_COOKIE
from integration.test_identity_console import ORIGIN_HEADER, web_sign_in
from support.db import Households, Urls, alembic_config
from support.identity_app import world
from support.ledger_app import Ledger, ledger_app
from support.privacy import PrivateAccount, fill_private_account, set_level

CAD = {"amount": "10.00", "currency": "CAD"}
ROLES = ("owner", "adult", "viewer")
# Written into everything that hangs off the private account; also as amounts in cents.
WORDS = ("ZEBRAQUARTZ", "424,242", "424242", "4242.42", "313131", "3131.31")

# Each hidden thing by the name of its path parameter.
HIDDEN_SQL: dict[str, LiteralString] = {
    "account_id": "SELECT id FROM account WHERE id = %(a)s",
    "connection_id": "SELECT id FROM connection WHERE id = %(c)s",
    "transaction_id": "SELECT id FROM txn WHERE account_id = %(a)s ORDER BY id LIMIT 1",
    "transfer_id": "SELECT l.id FROM transfer_link l JOIN txn t ON t.id = l.in_txn_id "
    "WHERE t.account_id = %(a)s AND l.status = 'linked'",
    "review_id": "SELECT r.id FROM txn_duplicate_review r JOIN txn t ON t.id = r.txn_id "
    "WHERE t.account_id = %(a)s",
    "suggestion_id": "SELECT id FROM link_suggestion WHERE new_account_id = %(a)s",
    "finding_id": "SELECT id FROM data_quality_finding WHERE account_id = %(a)s LIMIT 1",
    "session_id": "SELECT id FROM link_session WHERE user_id = %(s)s",
    "import_id": "SELECT id FROM import_batch WHERE created_by = %(u)s",
    "document_id": "SELECT id FROM document WHERE uploaded_by = %(u)s",
    "rule_id": "SELECT id FROM rule WHERE person_id = %(p)s",
    "edit_id": "SELECT id FROM ledger_edit WHERE id = %(e)s",
    "consent_id": "SELECT id FROM consent WHERE person_id = %(p)s "
    "AND kind = 'llm_document_extraction'",
}
ALIASES = {"txn_id": "transaction_id", "batch_id": "import_id", "link_id": "transfer_id"}

# Reads without a hidden id in the path, with the query that makes them say the most.
READS: dict[str, dict[str, Any]] = {
    "/v1/me": {},
    "/v1/devices": {},
    "/v1/household": {},
    "/v1/persons": {},
    "/v1/consents": {"include_revoked": True},
    "/v1/consents/claude-categories": {},
    "/v1/accounts": {},
    "/v1/connections": {},
    "/v1/providers": {},
    "/v1/imports": {},
    "/v1/transactions": {"limit": 200},
    "/v1/review": {},
    "/v1/rules": {},
    "/v1/edits": {},
    "/v1/activity": {},
    "/v1/members": {},
    "/v1/merchants": {"q": "zebra"},
    "/v1/ai-exclusions": {},
    "/v1/account-sharing": {},
    "/v1/budgets": {"archived": True},
    "/v1/budget-suggestions": {},
    "/v1/budgets/{budget_id}": {},
    "/v1/budgets/{budget_id}/periods": {},
    "/v1/budgets/{budget_id}/transactions": {},
    "/v1/reference/institutions": {},
    "/v1/reference/categories": {},
    "/v1/sync": {"schema": SYNC_SCHEMA, "limit": 500},
}
# No household data: sign-in, the server's state, public reference data.
NOTHING_TO_TELL = {
    "GET /v1/reference/currencies", "GET /v1/fx/rates", "GET /healthz", "GET /readyz",
    "POST /v1/auth/challenge", "POST /v1/auth/apple/sign-in", "POST /v1/auth/refresh",
    "POST /v1/auth/sign-out", "POST /v1/session/household", "DELETE /v1/devices/{device_id}",
    "POST /v1/households", "PATCH /v1/household", "POST /v1/persons",
    "PATCH /v1/persons/{person_id}", "GET /v1/console/apple/start",
    "POST /v1/console/auth/options", "POST /v1/console/auth/verify", "POST /v1/console/sign-out",
    "POST /v1/console/passkeys/options", "POST /v1/console/passkeys/verify",
    "GET /v1/console/passkeys", "DELETE /v1/console/passkeys/{passkey_id}",
    "GET /v1/invitations", "POST /v1/invitations", "DELETE /v1/invitations/{invitation_id}",
    "POST /v1/invitations/{invitation_id}/confirm", "POST /v1/invitations/{invitation_id}/decline",
    "POST /v1/join", "GET /v1/join", "PATCH /v1/members/{user_id}", "DELETE /v1/members/{user_id}",
    "DELETE /v1/household",
    "POST /v1/console/step-up/options", "POST /v1/console/step-up/verify",
}  # fmt: skip
# Writes that can't name a hidden thing; what they answer is the caller's own doing.
OWN_DOING = {
    "POST /v1/consents", "PUT /v1/consents/claude-categories", "POST /v1/connections/refresh",
    "POST /v1/documents", "POST /v1/categories", "PATCH /v1/categories/{category_id}",
    "PATCH /v1/budgets/{budget_id}",
}  # fmt: skip

H = "HIDDEN:"  # stands for a hidden id in a body


def _owner(x: str) -> dict[str, Any]:
    return {"owners": [{"person_id": x, "share_bps": 10_000}]}


# A valid body for each write, so that the answer is about the id and not about the form.
BODIES: dict[str, Any] = {
    "PATCH /v1/accounts/{account_id}": {"nickname": "x"},
    "POST /v1/accounts/{account_id}/confirm-type": None,
    "POST /v1/accounts/{account_id}/transactions": {
        "posted_on": "2026-12-01", "amount": CAD, "description": "x"},
    "POST /v1/accounts/{account_id}/balances": {"amount": CAD, "on": "2026-12-01"},
    "PUT /v1/accounts/{account_id}/ai-exclusion": {"excluded": True},
    "PUT /v1/accounts/{account_id}/sharing": {"visibility": "shared"},
    "PUT /v1/accounts/{account_id}/owners": _owner("PERSON"),
    "POST /v1/connections/{connection_id}/refresh": None,
    "POST /v1/connections/{connection_id}/repair": None,
    "POST /v1/connections/{connection_id}/disconnect": None,
    "POST /v1/duplicates/{review_id}/confirm": None,
    "POST /v1/duplicates/{review_id}/dismiss": None,
    "POST /v1/link-suggestions/{suggestion_id}/accept": None,
    "POST /v1/link-suggestions/{suggestion_id}/dismiss": None,
    "POST /v1/findings/{finding_id}/fix": {"kind": "investment"},
    "POST /v1/findings/{finding_id}/dismiss": None,
    "POST /v1/link-sessions": {"mode": "update", "connection_id": H + "connection_id"},
    "POST /v1/link-sessions/{session_id}/complete": {"public_token": "public-x"},
    "POST /v1/link-sessions/{session_id}/exit": {},
    "POST /v1/link-sessions/{session_id}/events": {"events": []},
    "PATCH /v1/imports/{import_id}": {},
    "POST /v1/imports/{import_id}/undo": None,
    "POST /v1/imports/{import_id}/discard": None,
    "POST /v1/imports/{import_id}/commit": {},
    "POST /v1/imports/{import_id}/extract-with-claude": None,
    "DELETE /v1/documents/{document_id}": None,
    "POST /v1/transactions/{txn_id}/correct": {
        "account_id": H + "account_id", "posted_on": "2026-12-01", "amount": CAD,
        "description": "x"},
    "POST /v1/transactions/{txn_id}/void": None,
    "POST /v1/transactions/bulk-edits": {
        "transaction_ids": [H + "transaction_id"], "category_id": "CATEGORY"},
    "POST /v1/transactions/{transaction_id}/edits": {"expected_version": 1, "note": "x"},
    "POST /v1/review/decisions": {
        "transaction_ids": [H + "transaction_id"], "category_id": "CATEGORY"},
    "POST /v1/transfers": {
        "out_transaction_id": H + "transaction_id", "in_transaction_id": "TXN"},
    "POST /v1/transfers/{transfer_id}/confirm": None,
    "POST /v1/transfers/{transfer_id}/unlink": None,
    "POST /v1/rules": {
        "conditions": {"account_ids": [H + "account_id"]}, "actions": {"exclude": True}},
    "POST /v1/rules/preview": {
        "conditions": {"account_ids": [H + "account_id"]}, "actions": {"exclude": True}},
    "PUT /v1/rules/order": {"rule_ids": [H + "rule_id"]},
    "PATCH /v1/rules/{rule_id}": {"status": "disabled"},
    "POST /v1/edits/{edit_id}/undo": None,
    "POST /v1/consents/{consent_id}/revoke": None,
    "POST /v1/accounts": {
        "name": "x", "kind": "cash", "currency": "CAD", **_owner(H + "account_id")},
    "POST /v1/budgets": {
        "name": "x", "period_type": "monthly", "start_on": "2026-12-01",
        "plan": {"total": CAD, "filter": {"account_ids": [H + "account_id"]}}},
    "POST /v1/budgets/{budget_id}/versions": {
        "expected_version": 1, "applies": "from_this_period",
        "plan": {"total": CAD, "filter": {"account_ids": [H + "account_id"]}}},
    "PUT /v1/budgets/{budget_id}/picks/{transaction_id}": {"included": True},
    "DELETE /v1/budgets/{budget_id}/picks/{transaction_id}": None,
}  # fmt: skip

CONSOLE_READS = {
    "/console", "/console/household", "/console/connections", "/console/accounts",
    "/console/sharing", "/console/transactions", "/console/review", "/console/rules",
    "/console/categories", "/console/budgets", "/console/budgets/{budget_id}",
    "/console/activity", "/console/imports", "/console/audit", "/console/devices",
    "/console/passkeys", "/console/members", "/console/join", "/console/household/activity",
}  # fmt: skip
CONSOLE_NOTHING_TO_TELL = {
    "/console/static/{name}", "/console/sign-in", "/console/step-up", "/console/ops/health",
    "/console/ops/jobs", "/console/ops/audit", "/console/ops/sync", "/console/ops/notices",
}  # fmt: skip


@dataclass
class Rig:
    urls: Urls
    hh: uuid.UUID
    private: PrivateAccount
    hidden: dict[str, str]
    secrets: set[str]  # ids and words that must not appear
    known: dict[str, str]

    def fill(self, body: Any, ids: dict[str, str]) -> Any:
        match body:
            case dict():
                return {k: self.fill(v, ids) for k, v in body.items()}
            case list():
                return [self.fill(v, ids) for v in body]
            case str() if body.startswith(H):
                return ids[body.removeprefix(H)]
            case str():
                return self.known.get(body, body)
            case _:
                return body

    def path(self, template: str, ids: dict[str, str]) -> str:
        """`{decision}` and the like are words, not ids."""
        words = {"decision": "dismiss", "action": "disable", "choice": "add"}
        return re.sub(
            r"\{(\w+)\}",
            lambda m: {**words, **self.known, **ids}[ALIASES.get(m[1], m[1])],
            template,
        )

    def leaks(self, text: str) -> list[str]:
        return sorted(s for s in self.secrets if s in text)


@pytest.fixture(scope="module")
def rig(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> Rig:
    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    households = household_loader(urls)
    hh = households.a
    made = fill_private_account(urls.admin, hh)
    params = {**made.params, "s": made.sam}
    with ledger_app(urls, households) as alex:
        alex.classify()
        budget = alex.post("/v1/budgets", {
            "name": "All", "period_type": "monthly", "start_on": "2026-11-01",
            "plan": {"total": CAD}}, 201)["id"]  # fmt: skip
        category = alex.category("dining")
    with psycopg.connect(urls.admin) as c, c.transaction():
        c.execute("SELECT set_config('app.household_id', %s, true)", (str(hh),))
        for sql in (
            "UPDATE account SET name = 'ZEBRAQUARTZ one', nickname = NULL WHERE id = %(a)s",
            "UPDATE connection SET display_name = 'ZEBRAQUARTZ bank' WHERE id = %(c)s",
            "UPDATE txn SET description_raw = 'ZEBRAQUARTZ shop' WHERE account_id = %(a)s",
            "UPDATE txn SET amount_minor = 424242 WHERE account_id = %(a)s AND posted_on = "
            "(SELECT max(posted_on) FROM txn WHERE account_id = %(a)s)",
            "UPDATE txn_enrichment SET merchant_name = 'ZEBRAQUARTZ', bank_description = "
            "'ZEBRAQUARTZ', merchant_key = 'name:zebraquartz' WHERE txn_id IN "
            "(SELECT id FROM txn WHERE account_id = %(a)s)",
            "UPDATE balance_observation SET current_minor = 313131 WHERE account_id = %(a)s",
            "UPDATE rule SET name = 'ZEBRAQUARTZ', conditions = "
            '\'{"merchant": "name:zebraquartz"}\' WHERE person_id = %(p)s',
            "UPDATE sync_run SET counts = '{\"txns_new\": 424242}' WHERE connection_id = %(c)s",
            "INSERT INTO transfer_link (id, household_id, out_txn_id, in_txn_id, method, "
            "confidence, status) SELECT gen_random_uuid(), h.id, o.id, i.id, 'user', 1, 'linked' "
            "FROM household h, LATERAL (SELECT t.id FROM txn_current t JOIN account x "
            "ON x.id = t.account_id WHERE x.visibility = 'shared' AND t.household_id = h.id "
            "AND NOT EXISTS (SELECT 1 FROM transfer_link l WHERE t.id IN (l.out_txn_id, "
            "l.in_txn_id)) ORDER BY t.id LIMIT 1) o, LATERAL (SELECT t.id FROM txn_current t "
            "WHERE t.account_id = %(a)s AND NOT EXISTS (SELECT 1 FROM transfer_link l WHERE "
            "l.status = 'linked' AND t.id IN (l.out_txn_id, l.in_txn_id)) ORDER BY t.id DESC "
            "LIMIT 1) i WHERE h.id = app_household()",
        ):
            c.execute(sql, params)
        hidden = {}
        for name, sql in HIDDEN_SQL.items():
            row = c.execute(sql, params).fetchone()
            assert row is not None, name
            hidden[name] = str(row[0])
        ids = {
            str(r[0])
            for r in c.execute(
                "SELECT id FROM txn WHERE account_id = %(a)s UNION ALL "
                "SELECT l.id FROM transfer_link l "
                "JOIN txn t ON t.id IN (l.out_txn_id, l.in_txn_id) "
                "WHERE t.account_id = %(a)s UNION ALL "
                "SELECT id FROM sync_run WHERE connection_id = %(c)s",
                params,
            ).fetchall()
        }
        [(own_txn,)] = c.execute(
            "SELECT t.id FROM txn_current t JOIN account a ON a.id = t.account_id "
            "WHERE t.household_id = app_household() AND a.visibility = 'shared' LIMIT 1"
        ).fetchall()
        [(person,)] = c.execute(
            "SELECT id FROM person WHERE user_id = %s AND household_id = %s", (made.alex, hh)
        ).fetchall()
    known = {"budget_id": budget, "CATEGORY": category, "TXN": str(own_txn), "PERSON": str(person),
             "category_id": category}  # fmt: skip
    return Rig(urls, hh, made, hidden, {*hidden.values(), *ids, *WORDS}, known)


@pytest.fixture(params=ROLES)
def alex(rig: Rig, request: pytest.FixtureRequest) -> Iterator[Ledger]:
    households = Households(rig.hh, uuid.uuid4())
    with ledger_app(rig.urls, households, role=request.param) as made:
        yield made


def _operations(led: Ledger) -> Iterator[tuple[str, str]]:
    app = led.client.app
    assert isinstance(app, FastAPI)
    for path, item in app.openapi()["paths"].items():
        for method in item:
            yield method.upper(), path


def _names_hidden(path: str) -> bool:
    return any(ALIASES.get(p, p) in HIDDEN_SQL for p in re.findall(r"\{(\w+)\}", path))


def _nowhere(rig: Rig) -> dict[str, str]:
    return {name: str(uuid.uuid4()) for name in rig.hidden}


def _plain(r: httpx.Response, ids: dict[str, str]) -> tuple[int, str]:
    """An answer without what differs by itself: the ids asked for, tokens and keys."""
    text = r.text
    for value in ids.values():
        text = text.replace(value, "ID")
    text = re.sub(r'(name="(?:idempotency_key|csrf_token)" value=)"[^"]*"', r"\1", text)
    return r.status_code, text


def _private_rows(rig: Rig) -> list[Any]:
    """What a write could have changed."""
    with psycopg.connect(rig.urls.admin) as c:
        return [
            c.execute(sql, {**rig.private.params, "s": rig.private.sam}).fetchall()
            for sql in (
                "SELECT to_jsonb(a) FROM account a WHERE id = %(a)s",
                "SELECT to_jsonb(o) FROM account_ownership o WHERE account_id = %(a)s",
                "SELECT to_jsonb(c) FROM connection c WHERE id = %(c)s",
                "SELECT to_jsonb(t) FROM txn t WHERE account_id = %(a)s ORDER BY id",
                "SELECT count(*) FROM txn_annotation x JOIN txn t ON t.id = x.txn_id "
                "WHERE t.account_id = %(a)s",
                "SELECT count(*) FROM balance_observation WHERE account_id = %(a)s",
                "SELECT to_jsonb(l) FROM transfer_link l JOIN txn t ON t.id = l.in_txn_id "
                "WHERE t.account_id = %(a)s ORDER BY l.id",
                "SELECT to_jsonb(r) FROM rule r WHERE person_id = %(p)s",
                "SELECT to_jsonb(d) FROM document d WHERE uploaded_by = %(u)s",
                "SELECT to_jsonb(b) FROM import_batch b WHERE created_by = %(u)s",
                "SELECT to_jsonb(c) FROM consent c WHERE person_id = %(p)s ORDER BY id",
                "SELECT to_jsonb(s) FROM link_session s WHERE user_id = %(s)s",
                "SELECT to_jsonb(s) FROM link_suggestion s WHERE new_account_id = %(a)s",
                "SELECT to_jsonb(f) FROM data_quality_finding f WHERE account_id = %(a)s "
                "ORDER BY id",
            )
        ]


def test_every_operation_says_how_it_is_checked(alex: Ledger) -> None:
    unknown = []
    for method, path in _operations(alex):
        op = f"{method} {path}"
        covered = (
            op in NOTHING_TO_TELL or op in OWN_DOING or op in BODIES
            or (method == "GET" and (path in READS or _names_hidden(path)))
        )  # fmt: skip
        if not covered:
            unknown.append(op)
    assert unknown == []


def test_lists_do_not_contain_it(rig: Rig, alex: Ledger) -> None:
    for path, params in READS.items():
        url, query = rig.path(path, {}), dict(params)
        for _ in range(50):
            r = alex.client.get(url, params=query)
            if path in {"/v1/me", "/v1/devices"} and r.status_code in {401, 403}:
                break  # needs a real session; holds no account data
            assert r.status_code == 200, (path, r.text)
            assert rig.leaks(r.text) == [], path
            body = r.json()
            if path == "/v1/sync" and body["has_more"]:
                query["since"] = body["cursor"]
            elif path == "/v1/transactions" and body["next_cursor"]:
                query["before"] = body["next_cursor"]
            else:
                break


def test_sam_sees_it_so_the_words_are_really_there(rig: Rig) -> None:
    with ledger_app(rig.urls, Households(rig.hh, uuid.uuid4()), user="sam_user") as sam:
        for path in ("/v1/accounts", "/v1/transactions", "/v1/connections", "/v1/rules",
                     "/v1/imports", "/v1/account-sharing"):  # fmt: skip
            assert rig.leaks(sam.client.get(path, params={"limit": 200}).text), path


def test_a_hidden_id_answers_like_one_that_does_not_exist(rig: Rig, alex: Ledger) -> None:
    before = _private_rows(rig)
    for method, path in _operations(alex):
        op = f"{method} {path}"
        if op not in BODIES and not (method == "GET" and _names_hidden(path)):
            continue
        answers = []
        for ids in (rig.hidden, _nowhere(rig)):
            body = rig.fill(BODIES.get(op), ids)
            r = alex.client.request(
                method, rig.path(path, ids), json=body,
                headers={"Idempotency-Key": uuid.uuid4().hex},
            )  # fmt: skip
            assert r.status_code != 500, (op, r.text)
            assert "extra_forbidden" not in r.text, (op, r.text)
            assert '"missing"' not in r.text, (op, r.text)
            answers.append(_plain(r, ids))  # type: ignore[arg-type]
        assert answers[0] == answers[1], op
        # Revoking needs the sign-in service, which only the console test below has.
        assert 400 <= answers[0][0] < 500 or op.endswith("/revoke"), (op, answers[0])
    assert _private_rows(rig) == before


def test_search_does_not_confirm_a_guess(rig: Rig, alex: Ledger) -> None:
    guesses: tuple[dict[str, Any], ...] = (
        {"q": "ZEBRAQUARTZ"},
        {"q": "4242.42"},
        {"merchant_key": "name:zebraquartz"},
        {"account_id": rig.hidden["account_id"]},
    )
    for query in guesses:
        assert alex.get("/v1/transactions", **query) == {"transactions": [], "next_cursor": None}


# ------------------------------------------------------------------ the console


def _pages() -> Iterator[tuple[str, str]]:
    app = FastAPI(openapi_url=None)
    console_ui.install(app)
    todo: list[Any] = list(app.routes)
    while todo:
        route = todo.pop()
        router = getattr(route, "original_router", None)
        if router is not None:
            todo.extend(router.routes)
        else:
            for method in route.methods - {"HEAD"}:
                yield method, route.path


def _roles(rig: Rig, alex: str, sam: str) -> None:
    with psycopg.connect(rig.urls.admin) as c:
        for user, role in sorted(
            ((rig.private.alex, alex), (rig.private.sam, sam)), key=lambda x: x[1] != "owner"
        ):
            c.execute(
                "UPDATE membership SET role = %s::member_role WHERE household_id = %s "
                "AND user_id = %s",
                (role, rig.hh, user),
            )


@pytest.mark.parametrize("role", ROLES)
def test_console_pages_do_not_contain_it(rig: Rig, role: str) -> None:
    pages = sorted(set(_pages()))
    assert len(pages) > 50  # the scan still finds them
    reads = {p for m, p in pages if m == "GET" and not _names_hidden(p)}
    assert reads == CONSOLE_READS | CONSOLE_NOTHING_TO_TELL
    _roles(rig, role, "owner")  # the household keeps an owner
    try:
        with world(rig.urls) as w:
            web_sign_in(w, "000000.rivera-alex.0001")
            for path in sorted(CONSOLE_READS):
                r = w.client.get(rig.path(path, {}))
                allowed = {200, 403} if path == "/console/audit" else {200}
                assert r.status_code in allowed, (path, r.status_code)
                assert rig.leaks(r.text) == [], path
            before = _private_rows(rig)
            form = {
                "csrf_token": csrf_token_for(w.client.cookies[CONSOLE_COOKIE]),
                "visibility": "shared", "amount": "1.00", "on": "2026-12-01", "kind": "cash",
                "posted_on": "2026-12-01", "description": "x", "version": "1", "note": "x",
                "what": "details", f"share_{rig.known['PERSON']}": "100",
            }  # fmt: skip
            for method, path in pages:
                if not _names_hidden(path):
                    continue
                answers = []
                for ids in (rig.hidden, _nowhere(rig)):
                    url = rig.path(path, ids)
                    r = (
                        w.client.get(url)
                        if method == "GET"
                        else w.client.post(
                            url, data={**form, "idempotency_key": uuid.uuid4().hex},
                            headers=ORIGIN_HEADER, follow_redirects=False,
                        )
                    )  # fmt: skip
                    assert r.status_code != 500, (method, path)
                    answers.append(_plain(r, ids))  # type: ignore[arg-type]
                assert answers[0] == answers[1], (method, path)
            assert _private_rows(rig) == before
    finally:
        _roles(rig, "owner", "adult")


def test_balance_only_shows_the_balance_and_no_transaction(rig: Rig) -> None:
    set_level(rig.urls, rig.hh, rig.private.sam, rig.private.account, "balance_only")
    try:
        with ledger_app(rig.urls, Households(rig.hh, uuid.uuid4())) as alex:
            account = rig.hidden["account_id"]
            shown = alex.client.get(f"/v1/accounts/{account}").text
            assert "3131.31" in shown
            hidden = {"ZEBRAQUARTZ shop", "424242", "4242.42", rig.hidden["transaction_id"],
                      rig.hidden["transfer_id"]}  # fmt: skip
            for path, params in READS.items():
                text = alex.client.get(rig.path(path, {}), params=params).text
                assert not [s for s in hidden if s in text], path
            assert alex.get(f"/v1/accounts/{account}/transactions")["transactions"] == []
            alex.get(f"/v1/transactions/{rig.hidden['transaction_id']}", 404)
    finally:
        set_level(rig.urls, rig.hh, rig.private.sam, rig.private.account, "private")
