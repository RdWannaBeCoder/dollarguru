"""The M0.8 web console: pages, CSRF, generic forms, the household audit viewer, the operator
role with its passkey step-up, the ops pages and job Retry/Cancel (docs/specs/M0.8.md)."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import errors

from dollarguru.entrypoints.http.console_ui.security import csrf_token_for
from dollarguru.entrypoints.http.wiring import CONSOLE_COOKIE
from integration.test_identity_console import (
    ORIGIN_HEADER,
    enrol,
    passkey_login,
    sign_out,
    web_sign_in,
)
from support.db import Households, Urls, one
from support.identity import SoftPasskey
from support.identity_app import World, world


@pytest.fixture
def w(urls: Urls, households: Households) -> Iterator[World]:
    with world(urls) as made:
        yield made


def csrf(w: World) -> dict[str, str]:
    return {**ORIGIN_HEADER, "X-CSRF-Token": csrf_token_for(w.client.cookies[CONSOLE_COOKIE])}


def user_id(w: World) -> uuid.UUID:
    return uuid.UUID(w.client.get("/v1/me").json()["user"]["id"])


def signed_in_owner(w: World, sub: str) -> uuid.UUID:
    web_sign_in(w, sub)
    created = w.client.post(
        "/v1/households",
        json={"name": "Console test", "me": {"display_name": "Owner"}},
        headers=ORIGIN_HEADER,
    )
    assert created.status_code == 201, created.text
    return uuid.UUID(created.json()["id"])


def make_operator(w: World, uid: uuid.UUID) -> None:
    with psycopg.connect(w.urls.owner) as conn:
        conn.execute(
            "INSERT INTO operator_grant (user_id, granted_at, granted_by) "
            "VALUES (%s, now(), 'test')",
            (uid,),
        )


def operator_with_passkey(w: World, sub: str) -> tuple[uuid.UUID, SoftPasskey]:
    key = SoftPasskey()
    web_sign_in(w, sub)
    assert enrol(w, key) == 201
    uid = user_id(w)
    make_operator(w, uid)
    sign_out(w)
    assert passkey_login(w, key) == 200  # a passkey sign-in counts as the ops step-up
    return uid, key


def add_job(w: World, status: str, task: str = "identity:purge_auth") -> int:
    with psycopg.connect(w.urls.admin) as conn:
        return int(
            str(
                one(
                    conn,
                    "INSERT INTO procrastinate_jobs (queue_name, task_name, status, args) "
                    "VALUES ('maintenance', %s, %s, '{\"household_id\": \"secret\"}') RETURNING id",
                    (task, status),
                )
            )
        )


class TestPagesAndCsrf:
    def test_pages_redirect_to_sign_in(self, w: World) -> None:
        for path in ("/console", "/console/household", "/console/ops/health"):
            r = w.client.get(path, follow_redirects=False)
            assert r.status_code == 303
            assert r.headers["location"].startswith("/console/sign-in?next=")

    def test_signed_in_pages_render_with_security_headers(self, w: World) -> None:
        signed_in_owner(w, "000000.console.0001")
        for path in ("/console", "/console/household", "/console/devices", "/console/passkeys",
                     "/console/audit"):  # fmt: skip
            r = w.client.get(path)
            assert r.status_code == 200, (path, r.text)
            assert r.headers["cache-control"] == "no-store"
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            assert 'integrity="sha384-' in r.text
        assert "Health" not in w.client.get("/console").text  # not an operator

    def test_writes_need_the_csrf_token(self, w: World) -> None:
        signed_in_owner(w, "000000.console.0002")
        data = {"name": "Renamed", "idempotency_key": "k" * 20}
        assert (
            w.client.post("/console/household/rename", data=data, headers=ORIGIN_HEADER).status_code
            == 403
        )
        bad = {**ORIGIN_HEADER, "X-CSRF-Token": "forged"}
        assert w.client.post("/console/household/rename", data=data, headers=bad).status_code == 403
        r = w.client.post(
            "/console/household/rename", data=data, headers=csrf(w), follow_redirects=False
        )
        assert r.status_code == 303
        assert "Renamed" in w.client.get("/console/household").text

    def test_csrf_token_in_the_form_field_works_too(self, w: World) -> None:
        signed_in_owner(w, "000000.console.0003")
        token = csrf_token_for(w.client.cookies[CONSOLE_COOKIE])
        data = {"name": "Via form", "idempotency_key": "f" * 20, "csrf_token": token}
        r = w.client.post(
            "/console/household/rename", data=data, headers=ORIGIN_HEADER, follow_redirects=False
        )
        assert r.status_code == 303

    def test_open_redirects_are_refused(self, w: World) -> None:
        r = w.client.get("/console/sign-in?next=https://evil.example/x")
        assert 'data-next="/console"' in r.text


class TestForms:
    def test_add_person_is_idempotent(self, w: World) -> None:
        hh = signed_in_owner(w, "000000.console.0010")
        data = {"display_name": "Maya", "relationship": "child", "birth_date": "2017-05-01",
                "idempotency_key": "p" * 20}  # fmt: skip
        for _ in range(2):
            r = w.client.post(
                "/console/persons", data=data, headers=csrf(w), follow_redirects=False
            )
            assert r.status_code == 303
        with psycopg.connect(w.urls.admin) as conn:
            assert (
                one(
                    conn,
                    "SELECT count(*) FROM person WHERE household_id = %s AND display_name = 'Maya'",
                    (hh,),
                )
                == 1
            )

    def test_validation_errors_render_inline(self, w: World) -> None:
        signed_in_owner(w, "000000.console.0011")
        r = w.client.post("/console/persons", data={"relationship": "pet"}, headers=csrf(w))
        assert r.status_code == 422
        assert 'class="field invalid"' in r.text

    def test_grant_and_revoke_a_consent(self, w: World) -> None:
        hh = signed_in_owner(w, "000000.console.0012")
        data = {"kind": "ai_access", "idempotency_key": "c" * 20}
        assert (
            w.client.post(
                "/console/consents", data=data, headers=csrf(w), follow_redirects=False
            ).status_code
            == 303
        )
        with psycopg.connect(w.urls.admin) as conn:
            cid = one(
                conn, "SELECT id FROM consent WHERE household_id = %s AND kind = 'ai_access'", (hh,)
            )
        r = w.client.post(
            f"/console/consents/{cid}/revoke", headers=csrf(w), follow_redirects=False
        )
        assert r.status_code == 303
        with psycopg.connect(w.urls.admin) as conn:
            assert (
                one(conn, "SELECT revoked_at IS NOT NULL FROM consent WHERE id = %s", (cid,))
                is True
            )

    def test_claude_categories_only_for_oneself(self, w: World) -> None:
        signed_in_owner(w, "000000.console.0013")
        partner = w.client.post(
            "/v1/persons",
            json={"display_name": "Sam", "relationship": "partner"},
            headers=ORIGIN_HEADER,
        ).json()["id"]
        people = {p["id"] for p in w.client.get("/v1/persons").json()}
        [me] = people - {partner}
        for person, status in ((partner, 409), ("", 409), (me, 303)):
            data = {
                "kind": "llm_categorization",
                "person_id": person,
                "idempotency_key": uuid.uuid4().hex,
            }
            r = w.client.post(
                "/console/consents", data=data, headers=csrf(w), follow_redirects=False
            )
            assert r.status_code == status, (person, r.text)
            assert ("agrees to this for themselves" in r.text) is (status == 409)
        assert w.client.get("/v1/consents/claude-categories").json()["agreed"] is True


class TestHouseholdAudit:
    def test_owner_sees_own_chain_and_verifies_it(self, w: World, households: Households) -> None:
        hh = signed_in_owner(w, "000000.console.0020")
        page = w.client.get("/console/audit")
        assert page.status_code == 200
        assert "household.created" in page.text
        with psycopg.connect(w.urls.admin) as conn:
            other = one(
                conn,
                "SELECT action FROM audit_log WHERE household_id = %s LIMIT 1",
                (households.a,),
            )
        ids_on_page = set(re.findall(r"<td>(\d+)</td>", page.text))
        with psycopg.connect(w.urls.admin) as conn:
            mine = {
                str(r[0])
                for r in conn.execute("SELECT id FROM audit_log WHERE household_id = %s", (hh,))
            }
        assert ids_on_page <= mine
        assert other is not None
        v = w.client.post("/console/audit/verify", headers=csrf(w))
        assert "Intact" in v.text


class TestOperator:
    def test_non_operators_get_403(self, w: World) -> None:
        signed_in_owner(w, "000000.console.0030")
        assert w.client.get("/console/ops/health").status_code == 403

    def test_web_sign_in_alone_is_not_enough(self, w: World) -> None:
        web_sign_in(w, "000000.console.0031")
        make_operator(w, user_id(w))
        r = w.client.get("/console/ops/jobs", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"].startswith("/console/step-up?next=/console/ops/jobs")

    def test_passkey_step_up_unlocks_ops_for_15_minutes(self, w: World) -> None:
        key = SoftPasskey()
        web_sign_in(w, "000000.console.0032")
        assert enrol(w, key) == 201
        make_operator(w, user_id(w))
        options = w.client.post("/v1/console/step-up/options", headers=ORIGIN_HEADER).json()
        r = w.client.post(
            "/v1/console/step-up/verify",
            json={"credential": key.get(options)},
            headers=ORIGIN_HEADER,
        )
        assert r.status_code == 204, r.text
        assert w.client.get("/console/ops/health").status_code == 200
        w.clock.advance(minutes=16)
        w.client.get("/v1/me")
        assert w.client.get("/console/ops/health", follow_redirects=False).status_code == 303

    def test_step_up_challenge_cannot_sign_in(self, w: World) -> None:
        key = SoftPasskey()
        web_sign_in(w, "000000.console.0033")
        assert enrol(w, key) == 201
        options = w.client.post("/v1/console/step-up/options", headers=ORIGIN_HEADER).json()
        r = w.client.post(
            "/v1/console/auth/verify", json={"credential": key.get(options)}, headers=ORIGIN_HEADER
        )
        assert r.status_code == 401

    def test_ops_pages_render_and_are_audited(self, w: World) -> None:
        uid, _ = operator_with_passkey(w, "000000.console.0034")
        for path in ("/console/ops/health", "/console/ops/jobs", "/console/ops/audit"):
            r = w.client.get(path)
            assert r.status_code == 200, (path, r.text)
        assert "Exchange rates" in w.client.get("/console/ops/health?fragment=true").text
        with psycopg.connect(w.urls.admin) as conn:
            n = one(
                conn,
                "SELECT count(*) FROM audit_log WHERE household_id IS NULL "
                "AND action = 'ops.view' AND actor = %s",
                (f"user:{uid}",),
            )
        assert n == 3
        assert "Intact" in w.client.post("/console/ops/audit/verify", headers=csrf(w)).text

    def test_revoking_the_grant_takes_effect_at_once(self, w: World) -> None:
        uid, _ = operator_with_passkey(w, "000000.console.0035")
        assert w.client.get("/console/ops/health").status_code == 200
        with psycopg.connect(w.urls.owner) as conn:
            conn.execute("UPDATE operator_grant SET revoked_at = now() WHERE user_id = %s", (uid,))
        assert w.client.get("/console/ops/health").status_code == 403


class TestJobControl:
    def test_retry_a_failed_job_and_cancel_a_waiting_one(self, w: World) -> None:
        uid, _ = operator_with_passkey(w, "000000.console.0040")
        failed, todo = add_job(w, "failed"), add_job(w, "todo")
        page = w.client.get("/console/ops/jobs")
        assert f"/console/ops/jobs/{failed}/retry" in page.text
        assert "secret" not in page.text  # job arguments are never shown
        assert (
            w.client.post(f"/console/ops/jobs/{failed}/retry", headers=csrf(w)).status_code == 200
        )
        assert w.client.post(f"/console/ops/jobs/{todo}/cancel", headers=csrf(w)).status_code == 200
        assert w.client.post(f"/console/ops/jobs/{todo}/cancel", headers=csrf(w)).status_code == 409
        with psycopg.connect(w.urls.admin) as conn:
            assert (
                one(conn, "SELECT status::text FROM procrastinate_jobs WHERE id = %s", (failed,))
                == "todo"
            )
            assert (
                one(conn, "SELECT status::text FROM procrastinate_jobs WHERE id = %s", (todo,))
                == "cancelled"
            )
            actions = [r[0] for r in conn.execute(
                "SELECT action FROM audit_log WHERE household_id IS NULL AND actor = %s "
                "AND action LIKE 'ops.job_%%' ORDER BY id", (f"user:{uid}",))]  # fmt: skip
        assert actions == ["ops.job_retried", "ops.job_cancelled"]

    def test_filters(self, w: World) -> None:
        operator_with_passkey(w, "000000.console.0042")
        failed, todo = add_job(w, "failed"), add_job(w, "todo")
        only_failed = w.client.get("/console/ops/jobs?status=failed&queue=maintenance").text
        assert f"/console/ops/jobs/{failed}/retry" in only_failed
        assert f"/console/ops/jobs/{todo}/cancel" not in only_failed
        assert w.client.get("/console/ops/jobs?status=bogus").status_code == 200
        page = w.client.get("/console/ops/audit?action=ops.view").text
        assert "ops.view" in page
        assert "ops.job_retried" not in page

    def test_job_actions_need_csrf_and_step_up(self, w: World) -> None:
        operator_with_passkey(w, "000000.console.0041")
        job = add_job(w, "failed")
        assert (
            w.client.post(f"/console/ops/jobs/{job}/retry", headers=ORIGIN_HEADER).status_code
            == 403
        )
        w.clock.advance(minutes=16)
        w.client.get("/v1/me")
        r = w.client.post(f"/console/ops/jobs/{job}/retry", headers=csrf(w))
        assert r.status_code == 403
        assert r.json()["code"] == "step_up_required"


class TestOpsRoles:
    def test_dg_ops_sees_only_the_system_chain(self, urls: Urls, households: Households) -> None:
        with psycopg.connect(urls.ops) as conn:
            conn.execute("SELECT set_config('app.household_id', %s, false)", (str(households.a),))
            assert one(conn, "SELECT count(*) FROM audit_log WHERE household_id IS NOT NULL") == 0

    def test_dg_ops_cannot_read_job_args_payloads_or_household_data(self, urls: Urls) -> None:
        for sql in ("SELECT args FROM procrastinate_jobs", "SELECT payload FROM outbox_event",
                    "SELECT household_id FROM outbox_event", "SELECT * FROM txn",
                    "SELECT * FROM person", "SELECT * FROM operator_grant"):  # fmt: skip
            with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.ops) as conn:
                conn.execute(sql)  # type: ignore[arg-type]

    def test_dg_ops_is_read_only(self, urls: Urls) -> None:
        with pytest.raises(errors.ReadOnlySqlTransaction), psycopg.connect(urls.ops) as conn:
            conn.execute("INSERT INTO audit_log (actor, action) VALUES ('x', 'y')")

    def test_dg_jobctl_has_no_table_rights(self, urls: Urls) -> None:
        for sql in ("SELECT id FROM procrastinate_jobs", "SELECT id FROM audit_log",
                    "UPDATE procrastinate_jobs SET status = 'todo'"):  # fmt: skip
            with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.jobctl) as conn:
                conn.execute(sql)  # type: ignore[arg-type]

    def test_job_functions_refuse_a_bad_actor(self, urls: Urls) -> None:
        with pytest.raises(errors.InvalidParameterValue), psycopg.connect(urls.jobctl) as conn:
            conn.execute("SELECT ops_retry_job(1, 'system:me')")

    def test_app_cannot_grant_operators(self, urls: Urls, households: Households) -> None:
        with psycopg.connect(urls.admin) as conn:
            uid = one(
                conn,
                "SELECT user_id FROM membership WHERE household_id = %s LIMIT 1",
                (households.a,),
            )
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.app) as conn:
            conn.execute("SELECT set_config('app.user_id', %s, false)", (str(uid),))
            conn.execute(
                "INSERT INTO operator_grant (user_id, granted_at, granted_by) "
                "VALUES (%s, now(), 'me')",
                (uid,),
            )


class TestConnectivityPages:
    """M1.1 §8: Connections, the ops sync panel and institution notices."""

    def test_connections_page_renders_for_a_household(self, w: World) -> None:
        signed_in_owner(w, "000000.console.0101")
        r = w.client.get("/console/connections")
        assert r.status_code == 200, r.text
        assert "No connections yet." in r.text
        assert "Nothing to review." in r.text

    def test_sync_panel_and_notices(self, w: World, households: Households) -> None:
        uid, _ = operator_with_passkey(w, "000000.console.0102")
        add_job(w, "failed", "connectivity:sync_connection")
        with psycopg.connect(w.urls.admin) as conn:
            conn.execute(
                "INSERT INTO link_session (id, household_id, user_id, adapter, mode, status, "
                "error_code, provider_session_id, events, expires_at) VALUES (gen_random_uuid(), "
                "%s, gen_random_uuid(), 'plaid', 'create', 'exited', 'INVALID_MFA', 'sess-77', "
                """'[{"name": "SUBMIT_MFA", "at": "2026-12-20T15:01:00+00:00"}]', now())""",
                (households.a,),
            )
        r = w.client.get("/console/ops/sync")
        assert r.status_code == 200, r.text
        assert "connectivity:sync_connection" in r.text
        assert "Statement imports this month" in r.text
        assert "Claude this month" in r.text
        assert "Link sessions, last 7 days" in r.text
        assert "sess-77" in r.text
        assert "SUBMIT_MFA" in r.text
        assert "<title>Sync" in r.text
        # The operator role sees totals, never which household or which file.
        with psycopg.connect(w.urls.ops) as conn:
            for sql in (
                "SELECT household_id FROM import_batch",
                "SELECT document_id FROM llm_usage",
                "SELECT link_token FROM link_session",
                "SELECT public_token_sealed FROM link_session",
                "SELECT institution_name FROM link_session",
                "SELECT institution_ext_id FROM link_session",
                "SELECT household_id FROM link_session",
            ):
                with pytest.raises(errors.InsufficientPrivilege):
                    conn.execute(sql)
                conn.rollback()
        page = w.client.get("/console/ops/notices")
        assert page.status_code == 200
        inst = re.search(r'<option value="([0-9a-f-]{36})"', page.text)
        assert inst is not None
        posted = w.client.post(
            "/console/ops/notices",
            data={"institution_id": inst.group(1), "severity": "warning",
                  "title": "Sync delays", "body": "The bank is slow today."},
            headers=csrf(w), follow_redirects=False,
        )  # fmt: skip
        assert posted.status_code == 303, posted.text
        bad = w.client.post(
            "/console/ops/notices", data={"institution_id": inst.group(1), "severity": "x"},
            headers=csrf(w),
        )  # fmt: skip
        assert bad.status_code == 422
        with psycopg.connect(w.urls.admin) as conn:
            nid = one(conn, "SELECT id FROM institution_notice WHERE title = 'Sync delays'")
            assert (
                one(
                    conn,
                    "SELECT count(*) FROM audit_log"
                    " WHERE action = 'ops.notice_posted' AND actor = %s",
                    (f"user:{uid}",),
                )
                == 1
            )
        ended = w.client.post(
            f"/console/ops/notices/{nid}/end", headers=csrf(w), follow_redirects=False
        )
        assert ended.status_code == 303
        with psycopg.connect(w.urls.admin) as conn:
            assert one(
                conn, "SELECT ends_at IS NOT NULL FROM institution_notice WHERE id = %s", (nid,)
            )
        del households

    def test_notice_functions_are_jobctl_only(self, urls: Urls) -> None:
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.app) as conn:
            conn.execute(
                "SELECT ops_end_notice(gen_random_uuid(),"
                " 'user:00000000-0000-0000-0000-000000000000')"
            )
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.jobctl) as conn:
            conn.execute("DELETE FROM institution_notice")
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.ops) as conn:
            conn.execute("SELECT * FROM sync_run")


class TestImportPages:
    """M1.2 §8: Household > Imports and Household > Accounts."""

    def _setup(self, w: World, tmp_path: Path, sub: str) -> uuid.UUID:
        from dollarguru.entrypoints.connectivity import SqlWorkspace, build_adapters  # noqa: PLC0415
        from integration.test_imports import Env, _worker  # noqa: PLC0415

        hh = signed_in_owner(w, sub)
        app: Any = w.client.app
        app.state.connectivity = SqlWorkspace(
            app.state.session_factory, None, build_adapters({}), blobs_root=tmp_path
        )
        _worker(Env(w.urls, None), tmp_path, lambda ws, tools: asyncio.sleep(0))  # type: ignore[arg-type]
        return hh

    def test_upload_preview_target_commit(self, w: World, tmp_path: Path) -> None:
        from dollarguru.contexts.connectivity.application import imports  # noqa: PLC0415
        from integration.test_imports import Env, _worker  # noqa: PLC0415
        from support import statements as st  # noqa: PLC0415

        hh = self._setup(w, tmp_path, "000000.console.0201")
        page = w.client.get("/console/imports")
        assert page.status_code == 200, page.text
        assert "No imports yet." in page.text
        r = w.client.post(
            "/console/imports",
            files={"file": ("x.csv", st.scotia_chequing_csv(), "text/csv")},
            data={"csrf_token": csrf_token_for(w.client.cookies[CONSOLE_COOKIE])},
            headers=ORIGIN_HEADER,
            follow_redirects=False,
        )
        assert r.status_code == 303, r.text
        batch = uuid.UUID(r.headers["location"].rsplit("/", 1)[1])
        working = w.client.get(f"/console/imports/{batch}")
        assert "This page updates by itself" in working.text
        out = _worker(
            Env(w.urls, None),  # type: ignore[arg-type]
            tmp_path,
            lambda ws, tools: imports.parse_batch(ws, tools, hh, batch),
        )
        assert out == "parsed"
        detail = w.client.get(f"/console/imports/{batch}")
        assert "NORTHBANK MORTGAGE PMT" in detail.text
        key = re.search(r'name="target:([^"]+)"', detail.text)
        assert key is not None
        r = w.client.post(
            f"/console/imports/{batch}/answer",
            data={f"target:{key.group(1)}": "new"},
            headers=csrf(w),
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert "error=" not in r.headers["location"]
        r = w.client.post(
            f"/console/imports/{batch}/commit", headers=csrf(w), follow_redirects=False
        )
        assert r.status_code == 303
        assert "error=" not in r.headers["location"]
        assert "committed" in w.client.get(f"/console/imports/{batch}").text
        # Discarding a committed import is refused, with a message, not a crash.
        r = w.client.post(
            f"/console/imports/{batch}/discard", headers=csrf(w), follow_redirects=False
        )
        assert "error=" in r.headers["location"]
        assert w.client.get(r.headers["location"]).status_code == 200

    def test_investment_statement(self, w: World, tmp_path: Path) -> None:
        from integration.test_imports import Env, read_with_claude  # noqa: PLC0415
        from support import investment_statements as inv  # noqa: PLC0415

        hh = self._setup(w, tmp_path, "000000.console.0204")
        pdf, data = inv.fund_statement()
        data["gics"] = [inv.gic(maturity_date="2026-11-01")]  # before its issue date
        r = w.client.post(
            "/console/imports",
            files={"file": ("x.pdf", pdf, "application/pdf")},
            data={"csrf_token": csrf_token_for(w.client.cookies[CONSOLE_COOKIE])},
            headers=ORIGIN_HEADER,
            follow_redirects=False,
        )
        batch = uuid.UUID(r.headers["location"].rsplit("/", 1)[1])
        path = f"/console/imports/{batch}"
        read_with_claude(Env(w.urls, None), tmp_path, hh, batch, data)  # type: ignore[arg-type]
        page = w.client.get(path).text
        assert "Harbour Balanced Fund" in page
        assert "100.123" in page
        assert "a GIC matures before it is issued" in page
        assert 'name="outside"' in page

        def send(action: str, form: dict[str, str]) -> None:
            r = w.client.post(
                f"{path}/{action}", data=form, headers=csrf(w), follow_redirects=False
            )
            assert r.status_code == 303, r.text
            assert "error=" not in r.headers["location"], r.headers["location"]

        send("answer", {"target:a": "new"})
        send("answer", {"outside_page": "0", "outside": "1"})
        send("commit", {"force": "on", "include_positions": "on"})
        assert "committed" in w.client.get(path).text

        # The account it made: its plan can be changed, and a guessed type confirmed.
        page = w.client.get("/console/accounts").text
        aid = re.search(r'href="/console/accounts/([0-9a-f-]{36})"', page)
        assert aid is not None
        account = f"/console/accounts/{aid.group(1)}"
        assert "TFSA" in w.client.get(account).text
        form = {"kind": "investment", "registered_plan": "FHSA"}
        r = w.client.post(f"{account}/type", data=form, headers=csrf(w), follow_redirects=False)
        assert r.status_code == 303, r.text
        with psycopg.connect(w.urls.admin) as conn:
            sql = "SELECT registered_plan::text FROM account WHERE id = %s"
            assert one(conn, sql, (aid.group(1),)) == "FHSA"
            conn.execute(
                "INSERT INTO data_quality_finding (id, household_id, account_id, check_kind, "
                "detail, status, engine_version, inputs_hash, first_seen_at, last_seen_at) VALUES "
                "(gen_random_uuid(), %s, %s, 'unmapped_subtype', '{\"subtype\": \"qshr\"}', "
                "'open', 'x', 'x', now(), now())",
                (hh, aid.group(1)),
            )
        assert "We don't recognise this account type" in w.client.get(account).text
        assert "recognise this account type" in w.client.get("/console/connections").text
        r = w.client.post(f"{account}/confirm-type", headers=csrf(w), follow_redirects=False)
        assert r.status_code == 303, r.text
        assert "We don't recognise" not in w.client.get(account).text
        bad = {"kind": "depository", "registered_plan": "TFSA"}
        r = w.client.post(f"{account}/type", data=bad, headers=csrf(w))
        assert "Only an investment or GIC account" in r.text

    def test_bad_upload_and_unknown_import(self, w: World, tmp_path: Path) -> None:
        self._setup(w, tmp_path, "000000.console.0202")
        r = w.client.post(
            "/console/imports",
            files={"file": ("x.bin", b"\x00\x01\x02", "application/octet-stream")},
            data={"csrf_token": csrf_token_for(w.client.cookies[CONSOLE_COOKIE])},
            headers=ORIGIN_HEADER,
        )
        assert r.status_code == 200
        assert "not a CSV, OFX, QFX, QIF or PDF" in r.text
        assert w.client.get(f"/console/imports/{uuid.uuid4()}").status_code == 404

    def test_manual_account_balance_and_transaction(self, w: World, tmp_path: Path) -> None:
        self._setup(w, tmp_path, "000000.console.0203")
        page = w.client.get("/console/accounts")
        assert page.status_code == 200, page.text
        idem = re.search(r'name="idempotency_key" value="([^"]+)"', page.text)
        assert idem is not None
        form = {
            "name": "Emergency GIC", "kind": "fixed_income_holder", "currency": "CAD",
            "opening_balance": "5000.00", "opening_on": "2026-12-01",
            "idempotency_key": idem.group(1),
        }  # fmt: skip
        r = w.client.post("/console/accounts", data=form, headers=csrf(w), follow_redirects=False)
        assert r.status_code == 303, r.text
        again = w.client.post("/console/accounts", data=form, headers=csrf(w))
        assert again.text.count("Emergency GIC") == 1  # the same form twice adds one account
        account = re.search(r'href="/console/accounts/([0-9a-f-]{36})"', again.text)
        assert account is not None
        aid = account.group(1)
        bad = w.client.post("/console/accounts", data={**form, "name": ""}, headers=csrf(w))
        assert bad.status_code == 422
        r = w.client.post(
            f"/console/accounts/{aid}/balances",
            data={"amount": "5012.34", "on": "2026-12-15"},
            headers=csrf(w),
            follow_redirects=False,
        )
        assert r.status_code == 303, r.text
        r = w.client.post(
            f"/console/accounts/{aid}/transactions",
            data={"posted_on": "2026-12-10", "amount": "12.34", "description": "Interest"},
            headers=csrf(w),
            follow_redirects=False,
        )
        assert r.status_code == 303, r.text
        detail = w.client.get(f"/console/accounts/{aid}")
        assert "Interest" in detail.text
        assert "5012.34" in detail.text
        txn = re.search(r'action="/console/transactions/([0-9a-f-]{36})/void"', detail.text)
        assert txn is not None
        r = w.client.post(
            f"/console/transactions/{txn.group(1)}/void",
            data={"account_id": aid},
            headers=csrf(w),
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert "error=" not in r.headers["location"]
        assert "Interest" not in w.client.get(f"/console/accounts/{aid}").text
