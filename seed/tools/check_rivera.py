#!/usr/bin/env python3
"""Check the synthetic Rivera household fixture (seed/rivera_household.yaml).

What it does
  1. Structural checks: unique keys, references resolve, money strings have
     exactly two decimals, splits sum to the transaction amount (INV-01),
     ownership shares sum to 10000 bps, enum values exist in the schema.
  2. Recomputes every `check: arithmetic` expectation from the fixture and
     compares it with the stated value, so the mockup numbers and the data
     cannot drift apart.
  3. With --dsn, loads the Phase 0–1 rows (household, people, accounts,
     transactions, annotations, splits, balances, …) into a database migrated
     with `make migrate` and loaded with the system reference data (`refdata load`;
     connect as dg_owner), then re-checks net worth in SQL.
     Row-level security is forced, so the loader sets app.household_id (and
     app.user_id for user rows) exactly like the app does.

Usage
  python seed/tools/check_rivera.py
  python seed/tools/check_rivera.py --dsn postgresql://dg_owner:…@localhost/dollarguru
  python seed/tools/check_rivera.py --dsn … --variant b --no-platform   # a second household

Needs PyYAML and the dollarguru package (system categories); --dsn also needs
psycopg (all in the uv workspace). Uses only
Decimal, never float, for money. Enum values are checked against
docs/schema/current.sql, the schema snapshot generated from the migrations.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import uuid
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml

from dollarguru.contexts.platform.application.refdata import read_files
from dollarguru.contexts.platform.domain.refdata import reference_id

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "seed" / "rivera_household.yaml"
SCHEMA = ROOT / "docs" / "schema" / "current.sql"

CENT = Decimal("0.01")
MONEY_RE = re.compile(r"^-?\d+\.\d{2}$")
SPEND_GROUPS = {"essential", "discretionary"}


def D(s: str | int) -> Decimal:
    return Decimal(str(s))


def pct(n: Decimal, d: Decimal, places: str = "1") -> str:
    """Percentage n/d rounded half-up to `places` (e.g. "1" whole, "0.1")."""
    return str((n / d * 100).quantize(Decimal(places), ROUND_HALF_UP))


ADAPTER_SYNCED = frozenset({"plaid", "flinks"})


class Fixture:
    def __init__(self, data: dict, variant: str | None = None):
        self.d = data
        # A variant is the same household under other ids and Apple subs, for two-household
        # isolation tests (INV-07).
        self.variant = variant
        self.errors: list[str] = []
        self.as_of = dt.datetime.fromisoformat(data["meta"]["as_of"]).date()
        self.ns = uuid.UUID(data["meta"]["id_namespace"])
        if variant:
            self.ns = uuid.uuid5(self.ns, f"variant:{variant}")
        self.accounts = {a["key"]: a for a in data["accounts"]}
        self.txns = {t["key"]: t for t in data["transactions"]}
        # Categories are the system taxonomy (refdata, M0.5), not fixture rows.
        self.cats = {
            r.key: {"key": r.key, "name": r.name, "grp": r.grp, "tax_hint": r.tax_hint}
            for r in read_files()[0].categories
        }
        self.merchants = {m["key"]: m for m in data["platform"]["merchants"]}
        self.persons = {p["key"]: p for p in data["persons"]}
        self.lp = data["later_phase"]
        # --linked-via-adapter (make dev, M1.1 Q8): aggregator-linked accounts get their
        # transactions and balances from the fixture adapter's sync instead of this loader.
        self.via_adapter = False

    def adapter_fed(self) -> set[str]:
        """Account keys whose ledger rows a sync will supply (empty unless via_adapter)."""
        if not self.via_adapter:
            return set()
        conns = {c["key"] for c in self.d["connections"] if c["adapter"] in ADAPTER_SYNCED}
        return {k for k, a in self.accounts.items() if a.get("link", {}).get("connection") in conns}

    def uid(self, section: str, key: str) -> str:
        return str(uuid.uuid5(self.ns, f"{section}:{key}"))

    def err(self, msg: str) -> None:
        self.errors.append(msg)

    # ── helpers ──
    def splits(self, t: dict) -> list[dict]:
        if "splits" in t:
            return t["splits"]
        return [{"cat": t["cat"], "amt": t["amt"]}]

    def latest_balance(self, acct: dict) -> Decimal:
        bal = acct["balances"]
        latest = max(bal, key=_as_dt)
        return D(bal[latest])

    def balance_on(self, acct: dict, day: dt.date) -> Decimal:
        candidates = [k for k in acct["balances"] if _as_dt(k).date() <= day]
        if not candidates:
            return Decimal(0)
        return D(acct["balances"][max(candidates, key=_as_dt)])

    def net_worth(self, day: dt.date | None = None) -> Decimal:
        total = Decimal(0)
        for a in self.accounts.values():
            total += self.latest_balance(a) if day is None else self.balance_on(a, day)
        return total

    def spending(
        self,
        start: dt.date,
        end: dt.date,
        *,
        exclude_property: bool,
        cat: str | None = None,
        tag: str | None = None,
    ) -> Decimal:
        total = Decimal(0)
        for t in self.txns.values():
            on = t.get("date")
            if on is None or not (start <= on <= end):
                continue
            if exclude_property and t.get("property"):
                continue
            if tag and tag not in t.get("tags", []):
                continue
            for s in self.splits(t):
                if cat and s["cat"] != cat:
                    continue
                if self.cats[s["cat"]]["grp"] in SPEND_GROUPS:
                    total += -D(s["amt"])
        return total

    def income(self, start: dt.date, end: dt.date) -> Decimal:
        total = Decimal(0)
        for t in self.txns.values():
            on = t.get("date")
            if on is None or not (start <= on <= end):
                continue
            for s in self.splits(t):
                if self.cats[s["cat"]]["grp"] == "income":
                    total += D(s["amt"])
        return total

    def holdings_value(self) -> dict[str, dict[str, Decimal]]:
        """account → asset_class → value."""
        px = {k: D(v) for k, v in self.lp["prices"]["close"].items()}
        cls = {s["key"]: s["asset_class"] for s in self.lp["securities"]}
        out: dict[str, dict[str, Decimal]] = {}
        for acct, h in self.lp["holdings"].items():
            row: dict[str, Decimal] = defaultdict(Decimal)
            for sym, qty in h.items():
                if sym == "cash":
                    row["cash"] += D(qty)
                else:
                    row[cls[sym]] += px[sym] * D(qty)
            out[acct] = row
        return out


def _as_dt(k) -> dt.datetime:
    if isinstance(k, dt.datetime):
        return (
            k.replace(tzinfo=None)
            if k.tzinfo is None
            else k.astimezone(dt.UTC).replace(tzinfo=None)
        )
    if isinstance(k, dt.date):
        return dt.datetime.combine(k, dt.time(23, 59))
    return (
        dt.datetime.fromisoformat(str(k).replace("Z", "+00:00"))
        .astimezone(dt.UTC)
        .replace(tzinfo=None)
    )


# ───────────── structural checks ─────────────


def parse_enums(ddl: str) -> dict[str, set[str]]:
    enums = {}
    for name, body in re.findall(r"CREATE TYPE\s+(\w+)\s+AS ENUM\s*\(([^)]*)\)", ddl):
        enums[name] = set(re.findall(r"'([^']+)'", body))
    return enums


def structural(fx: Fixture, enums: dict[str, set[str]]) -> None:
    d = fx.d
    # unique keys per section
    for section in ("accounts", "transactions", "persons", "users", "connections"):
        keys = [r["key"] for r in d[section]]
        dupes = {k for k in keys if keys.count(k) > 1}
        if dupes:
            fx.err(f"{section}: duplicate keys {sorted(dupes)}")

    def money(where: str, v) -> None:
        if not isinstance(v, str) or not MONEY_RE.match(v):
            fx.err(f"{where}: money must be a decimal string with 2 places, got {v!r}")

    inst = {i["key"] for i in d["platform"]["institutions"]}
    conns = {c["key"] for c in d["connections"]}
    for c in d["connections"]:
        if c["status"] not in enums["conn_status"]:
            fx.err(f"connection {c['key']}: bad status {c['status']}")

    for a in fx.accounts.values():
        k = a["key"]
        if a["kind"] not in enums["account_kind"]:
            fx.err(f"account {k}: kind {a['kind']} not in account_kind")
        if a.get("registered_plan") and a["registered_plan"] not in enums["registered_plan"]:
            fx.err(f"account {k}: registered_plan {a['registered_plan']} not in enum")
        if a.get("institution") and a["institution"] not in inst:
            fx.err(f"account {k}: unknown institution {a['institution']}")
        if a.get("link") and a["link"]["connection"] not in conns:
            fx.err(f"account {k}: unknown connection")
        if a["balance_src"] not in enums["data_source"]:
            fx.err(f"account {k}: balance_src {a['balance_src']} not in data_source")
        if sum(a["owners"].values()) != 10000:
            fx.err(f"account {k}: ownership shares do not sum to 10000")
        for p in a["owners"]:
            if p not in fx.persons:
                fx.err(f"account {k}: unknown owner {p}")
        for when, v in a["balances"].items():
            money(f"account {k} balance {when}", v)

    for t in fx.txns.values():
        k = t["key"]
        money(f"txn {k}", t["amt"])
        if t["acct"] not in fx.accounts:
            fx.err(f"txn {k}: unknown account {t['acct']}")
        if t["kind"] not in enums["txn_kind"]:
            fx.err(f"txn {k}: kind {t['kind']} not in txn_kind")
        src = t.get("src", fx.accounts[t["acct"]]["balance_src"])
        if src not in enums["data_source"]:
            fx.err(f"txn {k}: src {src} not in data_source")
        if t.get("merchant") and t["merchant"] not in fx.merchants:
            fx.err(f"txn {k}: unknown merchant {t['merchant']}")
        total = Decimal(0)
        for s in fx.splits(t):
            money(f"txn {k} split", s["amt"])
            if s["cat"] not in fx.cats:
                fx.err(f"txn {k}: unknown category {s['cat']}")
            if s.get("person") and s["person"] not in fx.persons:
                fx.err(f"txn {k}: unknown person {s['person']}")
            total += D(s["amt"])
        if total != D(t["amt"]):  # INV-01
            fx.err(f"txn {k}: splits sum {total} != amount {t['amt']}")
        if t.get("property") and t["property"] not in {p["key"] for p in fx.lp["properties"]}:
            fx.err(f"txn {k}: unknown property {t['property']}")

    for c in fx.cats.values():
        if c["grp"] not in enums["category_group"]:
            fx.err(f"category {c['key']}: grp {c['grp']} not in category_group")

    for link in d["transfer_links"]:
        a, b = fx.txns.get(link["out"]), fx.txns.get(link["in"])
        if not a or not b:
            fx.err(f"transfer_link {link}: unknown txn")
        elif D(a["amt"]) != -D(b["amt"]):
            fx.err(f"transfer_link {link['out']}→{link['in']}: legs do not offset")

    # investment balances = holdings
    hv = fx.holdings_value()
    for acct, row in hv.items():
        got = sum(row.values(), Decimal(0))
        want = fx.latest_balance(fx.accounts[acct])
        if got != want:
            fx.err(f"holdings {acct}: {got} != latest balance {want}")

    # Ledger reconciles to observations from Dec 6 for cash and card accounts.
    start = dt.date(2026, 12, 6)
    for k in ("nb_chequing", "lc_savings", "maplecard_visa"):
        a = fx.accounts[k]
        last_key = max(a["balances"], key=_as_dt)
        last_day = _as_dt(last_key).date()
        moved = sum(
            (
                D(t["amt"])
                for t in fx.txns.values()
                if t["acct"] == k and t.get("date") and start < t["date"] <= last_day
            ),
            Decimal(0),
        )
        if fx.balance_on(a, start) + moved != D(a["balances"][last_key]):
            fx.err(
                f"reconcile {k}: {fx.balance_on(a, start)} + {moved} != {a['balances'][last_key]}"
            )


# ───────────── arithmetic expectations ─────────────


def compute(fx: Fixture) -> dict[str, object]:
    A = fx.accounts
    lp = fx.lp
    asof = fx.as_of
    dec1, nov1, nov30 = dt.date(2026, 12, 1), dt.date(2026, 11, 1), dt.date(2026, 11, 30)
    out: dict[str, object] = {}

    nw = fx.net_worth()
    out["net_worth"] = str(nw)
    out["net_worth_change_30d"] = str(nw - fx.net_worth(dt.date(2026, 11, 12)))
    out["net_worth_change_week"] = str(nw - fx.net_worth(dt.date(2026, 12, 6)))
    out["net_worth_change_12m"] = str(nw - fx.net_worth(dt.date(2025, 12, 12)))

    by_kind: dict[str, Decimal] = defaultdict(Decimal)
    for a in A.values():
        by_kind[a["kind"]] += fx.latest_balance(a)
    out["available_cash"] = str(by_kind["depository"])
    out["liquid_assets"] = str(
        by_kind["depository"] + by_kind["investment"] + by_kind["fixed_income_holder"]
    )
    assets = sum((fx.latest_balance(a) for a in A.values() if fx.latest_balance(a) > 0), Decimal(0))
    liabs = -sum((fx.latest_balance(a) for a in A.values() if fx.latest_balance(a) < 0), Decimal(0))
    out["debt_to_assets_pct"] = pct(liabs, assets)
    out["account_count"] = sum(1 for a in A.values() if a["kind"] != "property")

    dec_spent = fx.spending(dec1, asof, exclude_property=True)
    out["december_budget_spent"] = str(dec_spent)
    g = fx.spending(dec1, asof, exclude_property=True, cat="groceries")
    dn = fx.spending(dec1, asof, exclude_property=True, cat="dining")
    out["groceries_dec"], out["dining_dec"] = str(g), str(dn)
    lines = {ln["categories"][0]: D(ln["planned"]) for ln in lp["budgets"][0]["lines"]}
    out["dining_dec_pct"] = pct(dn, lines["dining"])
    out["groceries_dec_pct"] = pct(g, lines["groceries"])
    travel = fx.spending(
        dt.date(2026, 1, 1), dt.date(2026, 12, 31), exclude_property=True, cat="travel"
    )
    out["travel_2026"] = str(travel)
    out["travel_2026_pct"] = pct(travel, D(lp["budgets"][1]["planned_total"]))
    out["week_spent"] = str(fx.spending(dt.date(2026, 12, 7), asof, exclude_property=True))

    shared = Decimal(0)
    paid: dict[str, Decimal] = defaultdict(Decimal)
    for t in fx.txns.values():
        if t.get("date") and dec1 <= t["date"] <= asof and "shared" in t.get("tags", []):
            amt = -D(t["amt"])
            shared += amt
            (payer,) = A[t["acct"]]["owners"].keys()
            paid[payer] += amt
    out["shared_spending_dec"] = str(shared)
    out["shared_paid_alex_pct"] = pct(paid["alex"], shared)
    split = fx.d["household"]["settings"]["shared_split_bps"]
    alex_owes = (shared * split["alex"] / 10000).quantize(CENT) - paid["alex"]
    out["settle_up"] = (
        {"debtor": "alex", "creditor": "sam", "amount": str(alex_owes)}
        if alex_owes > 0
        else {"debtor": "sam", "creditor": "alex", "amount": str(-alex_owes)}
    )

    summit = sum(
        (fx.latest_balance(a) for a in A.values() if a.get("institution") == "summit_invest"),
        Decimal(0),
    )
    out["accounts_list"] = {
        "nb_chequing": str(fx.latest_balance(A["nb_chequing"])),
        "nb_hisa": str(fx.latest_balance(A["nb_hisa"])),
        "lc_savings": str(fx.latest_balance(A["lc_savings"])),
        "maplecard_visa": str(fx.latest_balance(A["maplecard_visa"])),
        "summit_total": str(summit),
        "gic_total": str(by_kind["fixed_income_holder"]),
    }
    conn_status = {c["key"]: c["status"] for c in fx.d["connections"]}
    stale = sum(
        (
            abs(fx.latest_balance(a))
            for a in A.values()
            if a.get("link") and conn_status[a["link"]["connection"]] != "healthy"
        ),
        Decimal(0),
    )
    out["stale_balances"] = str(stale)
    out["connections"] = {
        "needs_attention": sum(
            1 for c in fx.d["connections"] if c["status"] != "healthy" and c["adapter"] != "email"
        )
    }

    T = fx.txns
    out["transactions_list"] = {
        "lakeview": T["t1211_lakeview"]["amt"],
        "fithub": T["t1210_fithub"]["amt"],
        "etransfer": T["t1210_etransfer_in"]["amt"],
        "cedar_bistro": T["t1209_cedar"]["amt"],
        "payroll": T["t1201_payroll"]["amt"],
        "rent": T["t1201_rent"]["amt"],
        "cedar_mortgage": T["t1201_rental_mtg"]["amt"],
        "principal": str(
            -D(
                next(
                    s["amt"]
                    for s in T["t1201_rental_mtg"]["splits"]
                    if s["cat"] == "mortgage_principal"
                )
            )
        ),
        "interest": str(
            -D(
                next(
                    s["amt"]
                    for s in T["t1201_rental_mtg"]["splits"]
                    if s["cat"] == "mortgage_interest"
                )
            )
        ),
    }
    out["review_queue"] = sum(1 for t in T.values() if "review" in t)

    subs = lp["recurring_series"]["subscriptions"]
    annual = Decimal(0)
    for s in subs:
        amt = D(s.get("price_change", {}).get("to", s["expected"]))
        annual += amt * 12 if s["cadence"] == "monthly" else amt
    out["subscriptions_annual"] = str(annual)
    out["subscriptions_monthly"] = str((annual / 12).quantize(CENT))
    out["subscription_count"] = len(subs)
    sp = next(s for s in subs if s["merchant"] == "streamplus")
    old, new = D(sp["expected"]), D(sp["price_change"]["to"])
    out["streamplus_increase"] = {"pct": pct(new - old, old), "annual": str((new - old) * 12)}
    tunely_ind = next(
        s for s in subs if s["merchant"] == "tunely" and s.get("plan") == "individual"
    )
    saving = D(tunely_ind["expected"]) * 12
    out["tunely_duplicate_saving"] = str(saving)
    out["savings_found"] = str((saving + (new - old) * 12).quantize(Decimal(1), ROUND_HALF_UP))

    hv = fx.holdings_value()
    port = sum((sum(r.values(), Decimal(0)) for r in hv.values()), Decimal(0))
    out["portfolio_value"] = str(port)
    classes: dict[str, Decimal] = defaultdict(Decimal)
    for r in hv.values():
        for c, v in r.items():
            classes[c] += v
    out["allocation_pct"] = {
        c: pct(classes[c], port)
        for c in ("canadian_equity", "us_equity", "international_equity", "bonds", "cash")
    }
    mbk = D(lp["prices"]["close"]["MBK"]) * sum(D(h.get("MBK", 0)) for h in lp["holdings"].values())
    out["mbk_concentration_pct"] = pct(mbk, port)
    out["account_values"] = {
        k: str(fx.latest_balance(A[k]))
        for k in ("summit_alex_rrsp", "summit_alex_tfsa", "summit_joint_nonreg")
    }
    jn = hv["summit_joint_nonreg"]
    jn_sec = sum((v for c, v in jn.items() if c != "cash"), Decimal(0))
    cost = sum((D(lot["total_cost"]) for lot in lp["acb"]["summit_joint_nonreg"]), Decimal(0))
    out["joint_unrealized"] = str(jn_sec - cost)

    gics = lp["fixed_income"]
    out["gic_principal"] = str(sum((D(g["principal"]) for g in gics), Decimal(0)))
    accrued = sum((gic_accrued(g, asof) for g in gics), Decimal(0))
    out["gic_accrued"] = str(accrued.quantize(Decimal(1), ROUND_HALF_UP))
    nbg = next(g for g in gics if g["key"] == "gic_nb_1yr")
    out["gic_nb_maturity_value"] = str(
        (D(nbg["principal"]) * (1 + D(nbg["annual_rate"]) / 100)).quantize(CENT)
    )
    out["gic_nb_days_to_maturity"] = (nbg["maturity_on"] - asof).days

    # Rental (screen 11): last full month of property-tagged flows
    flows: dict[str, Decimal] = defaultdict(Decimal)
    for t in T.values():
        if t.get("property") == "harbour_1204" and t.get("date") and dec1 <= t["date"] <= asof:
            for s in fx.splits(t):
                flows[s["cat"]] += D(s["amt"])
    rent = flows.pop("rental_income")
    cf = rent + sum(flows.values(), Decimal(0))
    op = cf - flows["mortgage_principal"]
    prop = next(p for p in lp["properties"] if p["key"] == "harbour_1204")
    value = D(prop["valuations"][-1]["value"])
    condo = next(
        b for b in lp["recurring_series"]["bills_and_income"] if b["name"].startswith("Condo")
    )
    c_old, c_new = (-D(p["amount"]) for p in condo["price_history"])
    out["rental_cash_flow"] = {
        "monthly": str(cf),
        "operating_before_principal": str(op),
        "gross_yield_pct": pct(rent * 12, value, "0.1"),
        "equity": str(value + fx.latest_balance(A["cedar_rental_mtg"])),
        "condo_increase_pct": pct(c_new - c_old, c_old),
    }

    goals = {g["key"]: g for g in lp["goals"]}

    def goal_funded(g: dict) -> Decimal:
        return sum(
            (fx.latest_balance(A[f["account"]]) * f["share_bps"] / 10000 for f in g["funded_by"]),
            Decimal(0),
        ).quantize(CENT)

    out["goals"] = {
        "planned_monthly": str(sum((D(g["planned_monthly"]) for g in goals.values()), Decimal(0))),
        "emergency": str(goal_funded(goals["g_emergency"])),
        "japan": str(goal_funded(goals["g_japan"])),
        "kitchen": str(goal_funded(goals["g_kitchen"])),
        "resp": str(goal_funded(goals["g_resp"])),
    }

    inc = fx.income(nov1, nov30)
    spend = fx.spending(nov1, nov30, exclude_property=False)
    out["november_report"] = {"income": str(inc), "savings_rate_pct": pct(inc - spend, inc, "0.1")}

    out["debt_total"] = str(
        -sum((fx.latest_balance(A[k]) for k in lp["debt_plan"]["accounts"]), Decimal(0))
    )

    room = {(r["person"], r["plan"]): D(r["opening_room"]) for r in lp["contribution_room"]}
    ev: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for e in lp["contribution_events"]:
        ev[(e["person"], e["plan"], e["kind"])] += D(e["amount"]) * len(e["dates"])
    rrsp_c = ev[("alex", "RRSP", "contribution")]
    out["rrsp_room_alex"] = {
        "left": str(room[("alex", "RRSP")] - rrsp_c),
        "contributed": str(rrsp_c),
        "deadline": rrsp_deadline(2026),
    }
    alex_tfsa_now = room[("alex", "TFSA")] - ev[("alex", "TFSA", "contribution")] + Decimal(0)
    out["tfsa_room_alex_now"] = str(alex_tfsa_now)
    out["tfsa_room_alex_2027"] = str(alex_tfsa_now + TFSA_LIMIT_2027)
    sam_room = (
        room[("sam", "TFSA")] - ev[("sam", "TFSA", "contribution")]
    )  # withdrawals restore next Jan 1
    out["tfsa_overcontribution_sam"] = {
        "excess": str(max(-sam_room, Decimal(0))),
        "penalty_pct_per_month": "1",
    }
    resp_c = ev[("maya", "RESP_beneficiary", "contribution")]
    cap = room[("maya", "RESP_beneficiary")]
    out["resp_cesg"] = {
        "contributed": str(resp_c),
        "add": str(cap - resp_c),
        "cesg_left": str(((cap - resp_c) * CESG_RATE).quantize(CENT)),
    }

    tax = lp["tax_2026"]
    docs = tax["expected_documents"]
    items = {i["code"]: i for i in tax["tax_items"]}
    out["tax_documents"] = {
        "received": sum(1 for x in docs if x["status"] == "received"),
        "expected": len(docs),
        "missing": sum(1 for x in docs if x["status"] == "missing"),
        "medical": items["CA.medical_expenses"]["amount"],
        "home_office": items["CA.home_office"]["amount"],
    }
    ins = tax["instalments"][0]
    out["instalments_sam"] = {
        "due": ins["next_due_on"],
        "amount": ins["per_quarter"],
        "paid": str(-sum((D(T[k]["amt"]) for k in ins["paid"]), Decimal(0))),
        "total": ins["reminder_total"],
    }
    st = lp["card_statements"][0]
    out["maplecard_due"] = {
        "due": st["due_on"],
        "statement": st["statement_balance"],
        "min": st["minimum_payment"],
    }
    pend = [t for t in T.values() if t.get("merchant") == "payqx"]
    out["card_testing"] = {
        "count": len(pend),
        "amount_each": pend[0]["amt"],
        "card_mask": A[pend[0]["acct"]]["link"]["mask"],
    }
    return out


# Statutory values the fixture relies on. In the app these come from rulesets/ca/<year>/
# (CLAUDE.md rule 8); they are repeated here only so this stopgap check can run before
# the rulesets exist. Sources:
#   TFSA 2027 dollar limit $7,500 — CRA, "MP, DB, RRSP, DPSP, ALDA, TFSA limits, YMPE and the YAMPE"
#   CESG 20 % on the first $2,500 of annual contributions — ESDC, Canada Education Savings Grant
#   RRSP deadline: 60 days after the tax year ends — Income Tax Act s.146(5)
TFSA_LIMIT_2027 = Decimal("7500.00")
CESG_RATE = Decimal("0.20")


def rrsp_deadline(year: int) -> dt.date:
    return dt.date(year, 12, 31) + dt.timedelta(days=60)


def gic_accrued(g: dict, as_of: dt.date) -> Decimal:
    """Accrued interest, act/365. Mirrors what the M2.3 fixed_income engine must produce."""
    p, r = D(g["principal"]), D(g["annual_rate"]) / 100
    days = (as_of - g["start_on"]).days
    if g["compounding"] in ("simple", "at_maturity"):
        return (p * r * days / 365).quantize(CENT, ROUND_HALF_UP)
    if g["compounding"] == "annual":
        acc = Decimal(0)
        start = g["start_on"]
        while (anniv := start.replace(year=start.year + 1)) <= as_of:
            acc += (p + acc) * r
            start = anniv
        acc += (p + acc) * r * (as_of - start).days / 365
        return acc.quantize(CENT, ROUND_HALF_UP)
    raise ValueError(g["compounding"])


def normalize(v):
    if isinstance(v, dict):
        return {str(k): normalize(x) for k, x in v.items()}
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    return str(v)


def check_expectations(fx: Fixture) -> list[str]:
    got = compute(fx)
    lines = []
    for e in fx.d["expectations"]:
        if e["check"] != "arithmetic":
            continue
        if e["id"] not in got:
            fx.err(f"expectation {e['id']}: no computation")
            continue
        want, have = normalize(e["value"]), normalize(got[e["id"]])
        if isinstance(want, dict):
            want = dict(want.items())
            have = {k: have[k] for k in want} if isinstance(have, dict) else have
        if e["id"] == "rrsp_room_alex":
            want["deadline"] = str(e["value"]["deadline"])
        ok = want == have
        lines.append(f"{'ok ' if ok else 'BAD'} {e['id']}: {have}")
        if not ok:
            fx.err(f"expectation {e['id']}: fixture gives {have}, file says {want}")
    return lines


# ───────────── Postgres load (Phase 0–1 tables in 001_core.sql) ─────────────


def q(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, Decimal)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "ARRAY[" + ",".join(q(x) for x in v) + "]::text[]" if v else "'{}'"
    return "'" + str(v).replace("'", "''") + "'"


def minor(s: str) -> int:
    return int(D(s) * 100)


def build_sql(fx: Fixture, include_platform: bool = True) -> str:
    d, U = fx.d, fx.uid
    hh = U("household", d["household"]["key"])
    out = ["BEGIN;", f"SELECT set_config('app.household_id', '{hh}', true);"]

    def ins(table, row):
        values = ", ".join(q(v) for v in row.values())
        out.append(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({values});")

    cat_ids = {k: str(reference_id("category", k)) for k in fx.cats}
    if include_platform:
        platform_sql(fx, ins, out, cat_ids)
    load_household(fx, ins, out, hh, cat_ids)
    out.append("COMMIT;")
    return "\n".join(out)


def U0(fx: Fixture, section: str, key: str) -> str:
    """Platform ids are shared by every variant (one system taxonomy per database)."""
    return str(uuid.uuid5(uuid.UUID(fx.d["meta"]["id_namespace"]), f"{section}:{key}"))


def platform_sql(fx: Fixture, ins, out: list[str], cat_ids: dict[str, str]) -> None:
    d = fx.d

    def U(section: str, key: str) -> str:
        return U0(fx, section, key)

    # Currencies and categories are system reference data (`refdata load`, M0.5). Fixture
    # institutions get `fixture_` keys so they never collide with the real-bank list.
    for i in d["platform"]["institutions"]:
        ins(
            "institution",
            {
                "id": U("institution", i["key"]),
                "key": f"fixture_{i['key']}",
                "name": i["name"],
                "country": i["country"],
                "kind": i["kind"],
            },
        )
        # routing is jsonb; set it separately to keep the generic inserter simple
        out.append(
            f"UPDATE institution SET routing = {q(json.dumps(i['routing']))}::jsonb "
            f"WHERE id = '{U('institution', i['key'])}';"
        )
    for m in d["platform"]["merchants"]:
        ins(
            "merchant",
            {
                "id": U("merchant", m["key"]),
                "key": f"fixture_{m['key']}",
                "canonical_name": m["canonical_name"] or m["aliases"][0],
                "aliases": m["aliases"],
                "default_category_id": cat_ids.get(m["default_category"])
                if m["default_category"]
                else None,
                "is_subscription_capable": bool(m.get("subscription_capable")),
            },
        )


def load_household(fx: Fixture, ins, out: list[str], hh: str, cat_ids: dict[str, str]) -> None:
    d, U = fx.d, fx.uid
    fed = fx.adapter_fed()
    suffix = f":{fx.variant}" if fx.variant else ""
    h = d["household"]
    ins(
        "household",
        {
            "id": hh,
            "name": h["name"] + (f" ({fx.variant})" if fx.variant else ""),
            "base_currency": h["base_currency"],
            "home_jurisdiction": h["home_jurisdiction"],
        },
    )
    for u in d["users"]:
        # app_user rows are visible and writable only to that user (RLS, spec F4).
        out.append(f"SELECT set_config('app.user_id', '{U('user', u['key'])}', true);")
        ins(
            "app_user",
            {
                "id": U("user", u["key"]),
                "apple_sub": u["apple_sub"] + suffix,
                "email": u["email"],
                "locale": u["locale"],
            },
        )
    for p in d["persons"]:
        ins(
            "person",
            {
                "id": U("person", p["key"]),
                "household_id": hh,
                "display_name": p["display_name"],
                "birth_date": p["birth_date"],
                "user_id": U("user", p["user"]) if p["user"] else None,
                "relationship": p["relationship"],
                "is_tax_filer": p["is_tax_filer"],
            },
        )
    for m in d["memberships"]:
        ins("membership", {"user_id": U("user", m["user"]), "household_id": hh, "role": m["role"]})
    for c in d["consents"]:
        ins(
            "consent",
            {
                "id": U("consent", c["key"]),
                "household_id": hh,
                "person_id": U("person", c["person"]),
                "kind": c["kind"],
                "granted_at": c["granted_at"],
            },
        )
    for c in d["connections"]:
        ins(
            "connection",
            {
                "id": U("connection", c["key"]),
                "household_id": hh,
                "institution_id": U0(fx, "institution", c["institution"]),
                "adapter": c["adapter"],
                "status": c["status"],
                "credential_ref": c["credential_ref"],
                "last_success_at": c["last_success_at"],
                "last_error_code": c.get("last_error_code"),
                "consent_id": U("consent", c["consent"]),
            },
        )
    for a in fx.accounts.values():
        aid = U("account", a["key"])
        ins(
            "account",
            {
                "id": aid,
                "household_id": hh,
                "name": a["name"],
                "nickname": a.get("nickname"),
                "kind": a["kind"],
                "subtype": a.get("subtype"),
                "registered_plan": a.get("registered_plan"),
                "currency": "CAD",
                "institution_id": U0(fx, "institution", a["institution"])
                if a.get("institution")
                else None,
                "opened_on": a.get("opened_on"),
            },
        )
        for p, bps in a["owners"].items():
            ins(
                "account_ownership",
                {
                    "account_id": aid,
                    "person_id": U("person", p),
                    "household_id": hh,
                    "share_bps": bps,
                    # The owners' choice; the database derives the account's level from it.
                    "visibility": a.get("visibility", "shared"),
                },
            )
        if a.get("link"):
            ins(
                "provider_account_link",
                {
                    "connection_id": U("connection", a["link"]["connection"]),
                    "external_account_id": a["link"]["external_id"],
                    "account_id": aid,
                    "household_id": hh,
                    "mask": a["link"]["mask"],
                },
            )
        cert = "user_asserted" if a["balance_src"] == "manual" else "reported"
        for when, v in ({} if a["key"] in fed else a["balances"]).items():
            ts = _as_dt(when).isoformat() + "+00:00"
            ins(
                "balance_observation",
                {
                    "account_id": aid,
                    "household_id": hh,
                    "as_of": ts,
                    "current_minor": minor(v),
                    "limit_minor": minor(a["credit_limit"]) if a.get("credit_limit") else None,
                    "currency": "CAD",
                    "source": a["balance_src"],
                    "certainty": cert,
                },
            )
    props = {p["key"]: U("property", p["key"]) for p in fx.lp["properties"]}
    for t in fx.txns.values():
        if t["acct"] in fed:
            continue
        tid = U("txn", t["key"])
        src = t.get("src", fx.accounts[t["acct"]]["balance_src"])
        ins(
            "txn",
            {
                "id": tid,
                "household_id": hh,
                "account_id": U("account", t["acct"]),
                "posted_on": t.get("date"),
                "authorized_at": t.get("at"),
                "amount_minor": minor(t["amt"]),
                "currency": "CAD",
                "description_raw": t["desc"],
                "merchant_id": U0(fx, "merchant", t["merchant"]) if t.get("merchant") else None,
                "kind": t["kind"],
                "dedupe_key": f"seed:{t['key']}",
                "source": src,
                "source_ref": f"seed:rivera:{t['key']}",
                "certainty": "user_asserted" if src == "manual" else "reported",
                "observed_at": t.get("at") or t.get("date"),
            },
        )
        ins(
            "txn_annotation",
            {
                "txn_id": tid,
                "version": 1,
                "household_id": hh,
                "tags": t.get("tags", []),
                "property_id": props.get(t.get("property")),
                "author": t.get("author", "rule:seed"),
            },
        )
        for n, s in enumerate(fx.splits(t), start=1):
            ins(
                "txn_split",
                {
                    "txn_id": tid,
                    "version": 1,
                    "line": n,
                    "household_id": hh,
                    "category_id": cat_ids[s["cat"]],
                    "amount_minor": minor(s["amt"]),
                    "person_id": U("person", s["person"]) if s.get("person") else None,
                },
            )
    for link in d["transfer_links"]:
        if {fx.txns[link["out"]]["acct"], fx.txns[link["in"]]["acct"]} & fed:
            continue  # the transfer engine (M1.8) links the synced legs again
        ins(
            "transfer_link",
            {
                "id": U("transfer_link", link["out"]),
                "household_id": hh,
                "out_txn_id": U("txn", link["out"]),
                "in_txn_id": U("txn", link["in"]),
                "method": link["method"],
                "confidence": D(link["confidence"]),
            },
        )
    for r in d["rules"]:
        out.append(
            "INSERT INTO rule "
            "(id, household_id, priority, conditions, actions, origin, status) VALUES ("
            f"{q(U('rule', r['key']))}, {q(hh)}, {r['priority']}, "
            f"{q(json.dumps(r['conditions']))}::jsonb, "
            f"{q(json.dumps(r['actions']))}::jsonb, {q(r['origin'])}, {q(r['status'])});"
        )


def sql_value(dsn: str, sql: str) -> str:
    import psycopg  # noqa: PLC0415 - only needed with --dsn

    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.execute(sql)  # type: ignore[arg-type] - generated from the fixture, no params
        while cur.nextset():
            pass
        row = cur.fetchone() if cur.description else None
    return "" if row is None or row[0] is None else str(row[0])


def load_postgres(
    fx: Fixture, dsn: str, include_platform: bool = True, skip_if_loaded: bool = False
) -> None:
    migrated = sql_value(dsn, "SELECT to_regclass('public.alembic_version') IS NOT NULL")
    if migrated != "True":
        raise SystemExit("--dsn must point at a database migrated with `make migrate`")
    loaded = sql_value(
        dsn, "SELECT count(*) FROM category WHERE household_id IS NULL AND key = 'uncategorized'"
    )
    if loaded != "1":
        raise SystemExit("load the system reference data first: refdata load (make dev does it)")
    hh = fx.uid("household", fx.d["household"]["key"])
    scope = f"SELECT set_config('app.household_id', '{hh}', false);"
    if sql_value(dsn, scope + f"SELECT count(*) FROM household WHERE id = '{hh}'") != "0":
        if skip_if_loaded:
            print("postgres: household already loaded, skipping")
            return
        raise SystemExit("this household is already loaded (use --skip-if-loaded)")
    sql_value(dsn, build_sql(fx, include_platform))
    nw = sql_value(
        dsn,
        scope
        + """
      SELECT sum(current_minor) FROM (
        SELECT DISTINCT ON (account_id) current_minor FROM balance_observation
        ORDER BY account_id, as_of DESC) b;""",
    )
    counts = sql_value(
        dsn,
        scope + "SELECT string_agg(t || '=' || n, ' ') FROM ("
        "SELECT 'txn' t, count(*) n FROM txn UNION ALL "
        "SELECT 'txn_split', count(*) FROM txn_split UNION ALL "
        "SELECT 'account', count(*) FROM account UNION ALL "
        "SELECT 'balance_observation', count(*) FROM balance_observation) x;",
    )
    want = minor(str(fx.net_worth()))
    print(f"postgres: loaded {counts}; net worth in SQL = {nw} minor units")
    if fx.via_adapter:
        print("postgres: linked accounts wait for `cli dev-sync`; net worth check skipped")
    elif int(nw) != want:
        fx.err(f"postgres net worth {nw} != {want}")


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--dsn", help="migrated Postgres database (as dg_owner) to load the fixture into"
    )
    ap.add_argument("--variant", help="load the household under other ids (isolation tests)")
    ap.add_argument(
        "--no-platform", action="store_true", help="skip the fixture institutions and merchants"
    )
    ap.add_argument(
        "--skip-if-loaded", action="store_true", help="do nothing if the household exists"
    )
    ap.add_argument(
        "--linked-via-adapter",
        action="store_true",
        help="leave Plaid/Flinks-linked transactions and balances to the fixture adapter's sync",
    )
    ap.add_argument(
        "-v", "--verbose", action="store_true", help="print every arithmetic expectation"
    )
    args = ap.parse_args()

    fx = Fixture(yaml.safe_load(FIXTURE.read_text()), args.variant)
    fx.via_adapter = args.linked_via_adapter
    structural(fx, parse_enums(SCHEMA.read_text()))
    lines = check_expectations(fx)
    if args.verbose:
        print("\n".join(lines))
    if args.dsn and not fx.errors:
        load_postgres(
            fx, args.dsn, include_platform=not args.no_platform, skip_if_loaded=args.skip_if_loaded
        )
    n_arith = sum(1 for e in fx.d["expectations"] if e["check"] == "arithmetic")
    if fx.errors:
        print(f"FAIL: {len(fx.errors)} problem(s)")
        for e in fx.errors:
            print("  -", e)
        return 1
    print(
        f"OK: {len(fx.txns)} transactions, {len(fx.accounts)} accounts, "
        f"{n_arith} arithmetic expectations match"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
