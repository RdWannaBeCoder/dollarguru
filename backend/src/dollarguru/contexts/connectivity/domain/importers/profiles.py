"""Built-in CSV profiles for your institutions (docs/specs/M1.2.md §3.4).

PROVISIONAL until rebuilt from `tools/import_sniff.py` output of your own exports: the column
layouts below come from public descriptions of each bank's "download transactions" CSV, and a
`provisional` profile adds a warning to every preview. Sign rules are per profile, with the
reason next to them. Dates are detected unless the layout is known to be US-ordered.
"""

from __future__ import annotations

from dollarguru.contexts.connectivity.domain.importers.csvfile import ColumnMapping, CsvProfile

RBC = CsvProfile(
    key="rbc",
    version=1,
    institution="rbc",
    header=(
        "account type",
        "account number",
        "transaction date",
        "cheque number",
        "description 1",
        "description 2",
        "cad$",
        "usd$",
    ),
    shape=None,
    # One file holds every selected account; a row's amount sits in the CAD$ or the USD$
    # column, already signed from the account holder's view.
    mapping=ColumnMapping(
        date=2,
        description=(4, 5),
        amounts=((6, "CAD"), (7, "USD")),
        account=1,
        kind=0,
        kinds=(
            ("chequing", "chequing"),
            ("savings", "savings"),
            ("visa", "credit_card"),
            ("mastercard", "credit_card"),
            ("line of credit", "line_of_credit"),
        ),
    ),
    date_format="MM/DD/YYYY",
    provisional=True,
)

TANGERINE = CsvProfile(
    key="tangerine",
    version=1,
    institution="tangerine",
    header=("date", "transaction", "name", "memo", "amount"),
    shape=None,
    mapping=ColumnMapping(date=0, description=(2, 3), amounts=((4, "CAD"),)),
    date_format=None,
    provisional=True,
)

SCOTIABANK = CsvProfile(
    key="scotiabank",
    version=1,
    institution="scotiabank",
    header=(
        "filter",
        "date",
        "description",
        "sub-description",
        "status",
        "type of transaction",
        "amount",
    ),
    shape=None,
    # Pending rows are left out: they post later under another description and would only
    # reach the duplicate review. Posted rows are the record.
    mapping=ColumnMapping(
        date=1, description=(2, 3), amounts=((6, "CAD"),), skip_values=((4, "pending"),)
    ),
    date_format=None,
    provisional=True,
)

SCOTIABANK_LEGACY = CsvProfile(
    key="scotiabank_legacy",
    version=1,
    institution="scotiabank",
    header=None,
    # The older export has no header: date, signed amount, "-", description, sub-description.
    shape=("date", "amount", "-", "text", "text"),
    mapping=ColumnMapping(date=0, description=(3, 4), amounts=((1, "CAD"),)),
    date_format=None,
    provisional=True,
)

CSV_PROFILES: tuple[CsvProfile, ...] = (RBC, TANGERINE, SCOTIABANK, SCOTIABANK_LEGACY)
