"""INV-10: the money-movement checker catches every rule kind and leaves read-only Plaid use alone.

Snippets are strings, never executed or imported, so this file itself stays clean.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import check_money_movement as cmm

REPO_ROOT = Path(__file__).resolve().parents[3]

DENYLIST = cmm.Denylist.load()


def rules_hit(source: str) -> set[str]:
    return {v.rule for v in cmm.check_source(source, "snippet.py", DENYLIST)}


@pytest.mark.parametrize(
    ("snippet", "rule"),
    [
        # 2. forbidden module paths inside an otherwise allowed SDK
        ("from plaid.model.transfer_create_request import TransferCreateRequest", "module"),
        ("import plaid.model.payment_initiation_payment_create_request", "module"),
        ("from plaid.model import bank_transfer_type", "module"),
        ("from plaid.model.auth_get_request import AuthGetRequest", "module"),
        ("from plaid.model.processor_token_create_request import X", "module"),
        (
            "import importlib\nimportlib.import_module('plaid.model.wallet_create_request')",
            "module",
        ),
        ("__import__('plaid.model.signal_evaluate_request')", "module"),
        # 1/2. denylisted packages at import time
        ("import stripe", "import"),
        ("from alpaca.trading.client import TradingClient", "import"),
        ("import ccxt", "import"),
        # 3. forbidden endpoint and verb names
        ("client.transfer_create(req)", "name"),
        ("client.transfer_authorization_create(req)", "name"),
        ("client.payment_initiation_payment_create(req)", "name"),
        ("client.auth_get(req)", "name"),
        ("client.processor_stripe_bank_account_token_create(req)", "name"),
        ("broker.place_order(order)", "name"),
        ("def submit_order(order): ...", "name"),
        ("async def initiate_transfer(a, b): ...", "name"),
        ("handler = create_payment", "name"),
        # 4. forbidden Plaid products
        ("LinkTokenCreateRequest(products=[Products('auth')])", "plaid-product"),
        ("LinkTokenCreateRequest(products=['transactions', 'transfer'])", "plaid-product"),
        ("req(optional_products=('payment_initiation',))", "plaid-product"),
        ("req(additional_consented_products=[Products('signal')])", "plaid-product"),
        ("p = Products('auth')", "plaid-product"),
        ("p = Products.TRANSFER", "plaid-product"),
        # 2/5. the Fern-generated SDK (plaid-python 49+): packages and sub-clients
        ("from plaid.transfer.client import AsyncTransferClient", "module"),
        ("import plaid.payment_initiation", "module"),
        ("from plaid import wallet", "module"),
        ("from plaid.auth import client", "module"),
        ("from plaid.processor.client import X", "module"),
        ("import plaid\nclient = plaid.AsyncPlaid()\nclient.transfer.create()", "plaid-client"),
        (
            "from plaid import AsyncPlaid\nawait AsyncPlaid().auth.get(access_token=t)",
            "plaid-client",
        ),
        ("from plaid import AsyncPlaid\nsub = getattr(AsyncPlaid(), 'wallet')", "plaid-client"),
        ("import plaid\nc.bank_transfer.list()", "plaid-client"),
        ("import plaid\nawait c.investments.get_auth(access_token=t)", "name"),
        ("import plaid\nawait c.sandbox.create_processor_token(x)", "name"),
        ("import plaid\nawait c.sandbox.simulate_transfer_sweep()", "name"),
        ("import plaid\nawait c.sandbox.simulate_payment()", "name"),
    ],
)
def test_forbidden_pattern_is_caught(snippet: str, rule: str) -> None:
    assert rule in rules_hit(snippet)


@pytest.mark.parametrize(
    "snippet",
    [
        # Read-only Plaid usage the connectivity context will need.
        "from plaid.api import plaid_api\nimport plaid",
        "from plaid.model.transactions_sync_request import TransactionsSyncRequest",
        "client.transactions_sync(req)",
        "client.accounts_balance_get(req)",
        "client.investments_holdings_get(req)",
        "client.investments_transactions_get(req)",
        "client.liabilities_get(req)",
        "client.item_public_token_exchange(req)",
        "LinkTokenCreateRequest(products=[Products('transactions'), Products('investments')])",
        "LinkTokenCreateRequest(optional_products=[Products('liabilities')])",
        # The Fern-generated SDK's read-only sub-clients.
        "from plaid import AsyncPlaid\nawait AsyncPlaid().transactions.sync(access_token=t)",
        "import plaid\nc.item.exchange_public_token(public_token=p)\nc.investments.get_holdings()",
        "from plaid.core.api_error import ApiError",
        # Without a plaid import, the sub-client names are ordinary words.
        "row.transfer = pair\nsession.auth = None",
        # Our own ledger nets transfers between the household's own accounts.
        "def detect_transfer_pairs(txns): ...",
        "from dollarguru.engines import transfers\ntransfers.net_transfers(rows)",
        "is_transfer = txn.category == 'transfer'",
        # The word "auth" in our own code (sign-in) is not the Plaid Auth product.
        "def auth_required(fn): ...\nrouter = APIRouter(prefix='/auth')",
    ],
)
def test_read_only_usage_passes(snippet: str) -> None:
    assert rules_hit(snippet) == set()


def test_lockfile_denylist(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "plaid-python"\nversion = "1.0"\n\n'
        '[[package]]\nname = "Stripe"\nversion = "9.0"\n\n'
        '[[package]]\nname = "alpaca_py"\nversion = "0.1"\n',
        encoding="utf-8",
    )
    found = cmm.check_lockfile(tmp_path / "uv.lock", DENYLIST)
    assert {v.detail for v in found} == {"locked package stripe", "locked package alpaca-py"}


def test_cli_fails_on_violation_and_names_the_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "pay.py"
    bad.write_text("client.transfer_create(req)\n", encoding="utf-8")
    assert cmm.main(["--root", str(tmp_path), str(bad)]) == 1
    out = capsys.readouterr().out
    assert "pay.py:1: INV-10 [name] references transfer_create" in out


def test_repository_is_clean() -> None:
    assert cmm.run(REPO_ROOT) == []


def test_every_rule_has_a_reason() -> None:
    rules = (
        *DENYLIST.distributions,
        *DENYLIST.modules,
        *DENYLIST.names,
        *DENYLIST.plaid_products,
        *DENYLIST.plaid_client_attributes,
    )
    assert rules
    assert all(r.reason.strip() for r in rules)
