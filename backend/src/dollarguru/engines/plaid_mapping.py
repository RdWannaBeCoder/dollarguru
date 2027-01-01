"""Plaid's vocabulary -> ours: account kinds (FR-002; docs/specs/M1.3.md §3.4) and transaction
categories (FR-020; docs/specs/M1.8.md §3.2).

Pure. Plaid reports `type` (depository, credit, loan, investment, other) and a `subtype`, which
for Canadian accounts includes the registered plans (tfsa, rrsp, resp, ...). The account kind
decides the asset/liability side and how balances are signed; the registered plan feeds
contribution room (M2.6). An unknown subtype falls back by type and is reported, so the table
can be extended instead of guessing. The same holds for `personal_finance_category.detailed`:
an unknown or deliberately unmapped code gives no category, and the coverage report counts it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from dollarguru.engines import investment_flows

ENGINE_VERSION = "plaid_mapping/3"

# Plaid investment subtypes that are registered plans in Canada (or the US, for Phase 5),
# mapped to our `registered_plan` enum. Plaid's names: https://plaid.com/docs/api/accounts/
REGISTERED: Mapping[str, str] = {
    "tfsa": "TFSA",
    "rrsp": "RRSP",
    "resp": "RESP",
    "rrif": "RRIF",
    "lira": "LIRA",
    "lif": "LIF",
    "rdsp": "RDSP",
    "fhsa": "FHSA",
    "dpsp": "DPSP",
    "401k": "401K",
    "ira": "IRA",
    "roth": "ROTH_IRA",
    "hsa": "HSA",
    "529": "529",
}
# Locked-in or retirement plans that our enum has no member for: investment, no plan.
UNREGISTERED_INVESTMENT = frozenset(
    {
        "brokerage",
        "non-taxable brokerage account",
        "mutual fund",
        "gic",
        "cash isa",
        "stock plan",
        "trust",
        "lrsp",
        "lrif",
        "prif",
        "rlif",
        "sarsep",
        "sep ira",
        "simple ira",
        "pension",
        "retirement",
        "profit sharing plan",
        "other",
        "other annuity",
        "other insurance",
        "fixed annuity",
        "variable annuity",
        "life insurance",
        "education savings account",
        "health reimbursement arrangement",
        "keogh",
        "ugma",
        "utma",
        "crypto exchange",
        "non-custodial wallet",
        "403b",
        "457b",
        "401a",
        "roth 401k",
        "thrift savings plan",
        "isa",
        "sipp",
    }
)
DEPOSITORY = frozenset(
    {"checking", "savings", "cash management", "money market", "cd", "hsa", "prepaid", "ebt"}
)
LOAN: Mapping[str, str] = {
    "mortgage": "mortgage",
    "home equity": "line_of_credit",
    "line of credit": "line_of_credit",
    "overdraft": "line_of_credit",
    "auto": "loan",
    "student": "loan",
    "consumer": "loan",
    "construction": "loan",
    "business": "loan",
    "commercial": "loan",
    "loan": "loan",
    "other": "loan",
}
FALLBACK_BY_TYPE: Mapping[str, str] = {
    "depository": "depository",
    "credit": "credit_card",
    "loan": "loan",
    "investment": "investment",
    "brokerage": "investment",
}


@dataclass(frozen=True, slots=True)
class Mapped:
    kind: str  # an account_kind value
    registered_plan: str | None
    known: bool  # False: fell back by type (raise an `unmapped_subtype` finding)


def map_account(plaid_type: str | None, subtype: str | None) -> Mapped:
    t = (plaid_type or "").strip().lower()
    s = (subtype or "").strip().lower()
    if t in {"investment", "brokerage"}:
        kind = "fixed_income_holder" if s == "gic" else "investment"
        known = s in REGISTERED or s in UNREGISTERED_INVESTMENT
        return Mapped(kind, REGISTERED.get(s), known)
    if t == "depository":
        return Mapped("depository", None, known=s in DEPOSITORY)
    if t == "credit":
        return Mapped("credit_card", None, known=s in {"credit card", "paypal"})
    if t == "loan":
        return Mapped(LOAN.get(s, "loan"), None, known=s in LOAN)
    return Mapped(FALLBACK_BY_TYPE.get(t, "other_asset"), None, known=False)


def owed_is_positive(kind: str) -> bool:
    """Plaid reports what is owed on credit and loan accounts as a positive balance."""
    return kind in {"credit_card", "line_of_credit", "loan", "mortgage"}


# Plaid's detailed personal finance categories (taxonomy v2 plus the three v1-only codes; code
# list checked 2026-12-30: https://plaid.com/documents/pfc-taxonomy-all.csv) -> our category keys
# (refdata/categories.yaml). The mapping is ours. None: Plaid's code says too little for us to
# pick a category (a deposit, a wire, "other"), so the row goes to Review instead.
CATEGORY_BY_PFC: Mapping[str, str | None] = {
    "INCOME_CHILD_SUPPORT": "other_income",
    "INCOME_CONTRACTOR": "business_income",
    "INCOME_DIVIDENDS": "dividend_income",
    "INCOME_GIG_ECONOMY": "business_income",
    "INCOME_INTEREST_EARNED": "interest_income",
    "INCOME_LONG_TERM_DISABILITY": "benefits",
    "INCOME_MILITARY": "salary",
    "INCOME_RENTAL": "rental_income",
    "INCOME_RETIREMENT_PENSION": "other_income",
    "INCOME_SALARY": "salary",
    "INCOME_WAGES": "salary",  # v1
    "INCOME_TAX_REFUND": "refunds_rebates",
    "INCOME_UNEMPLOYMENT": "benefits",
    "INCOME_OTHER": None,
    "INCOME_OTHER_INCOME": None,  # v1
    # Money borrowed is not income; the loan account shows what is owed.
    "LOAN_DISBURSEMENTS_AUTO": "transfer",
    "LOAN_DISBURSEMENTS_CASH_ADVANCES": "transfer",
    "LOAN_DISBURSEMENTS_EWA": "transfer",
    "LOAN_DISBURSEMENTS_MORTGAGE": "transfer",
    "LOAN_DISBURSEMENTS_PERSONAL": "transfer",
    "LOAN_DISBURSEMENTS_STUDENT": "transfer",
    "LOAN_DISBURSEMENTS_OTHER_DISBURSEMENT": "transfer",
    "LOAN_PAYMENTS_BNPL": "loan_principal",
    "LOAN_PAYMENTS_CAR_PAYMENT": "loan_principal",
    "LOAN_PAYMENTS_CASH_ADVANCES": "loan_principal",
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "credit_card_payment",
    "LOAN_PAYMENTS_EWA": "loan_principal",
    "LOAN_PAYMENTS_MORTGAGE_PAYMENT": "mortgage_principal",
    "LOAN_PAYMENTS_PERSONAL_LOAN_PAYMENT": "loan_principal",
    "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": "loan_principal",
    "LOAN_PAYMENTS_OTHER_PAYMENT": "loan_principal",
    "TRANSFER_IN_ACCOUNT_TRANSFER": "transfer",
    "TRANSFER_IN_CASH_ADVANCES_AND_LOANS": "transfer",  # v1
    "TRANSFER_IN_DEPOSIT": None,
    "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS": "transfer",
    "TRANSFER_IN_SAVINGS": "transfer",
    # Payment apps and wires usually involve someone outside the household.
    "TRANSFER_IN_TRANSFER_IN_FROM_APPS": None,
    "TRANSFER_IN_WIRE": None,
    "TRANSFER_IN_OTHER_TRANSFER_IN": None,
    "TRANSFER_OUT_ACCOUNT_TRANSFER": "transfer",
    "TRANSFER_OUT_CRYPTO": "savings_non_registered",
    "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS": "savings_non_registered",
    "TRANSFER_OUT_SAVINGS": "transfer",
    "TRANSFER_OUT_TRANSFER_OUT_FROM_APPS": None,
    "TRANSFER_OUT_WIRE": None,
    "TRANSFER_OUT_WITHDRAWAL": "cash_withdrawal",
    "TRANSFER_OUT_OTHER_TRANSFER_OUT": None,
    "BANK_FEES_ATM_FEES": "bank_fees",
    "BANK_FEES_INSUFFICIENT_FUNDS": "bank_fees",
    "BANK_FEES_INTEREST_CHARGE": "loan_interest",
    "BANK_FEES_FOREIGN_TRANSACTION_FEES": "bank_fees",
    "BANK_FEES_OVERDRAFT_FEES": "bank_fees",
    "BANK_FEES_LATE_FEES": "bank_fees",
    "BANK_FEES_CASH_ADVANCE": "bank_fees",
    "BANK_FEES_OTHER_BANK_FEES": "bank_fees",
    "ENTERTAINMENT_CASINOS_AND_GAMBLING": "entertainment",
    "ENTERTAINMENT_MUSIC_AND_AUDIO": "subscriptions",
    "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS": "entertainment",
    "ENTERTAINMENT_TV_AND_MOVIES": "entertainment",
    "ENTERTAINMENT_VIDEO_GAMES": "hobbies",
    "ENTERTAINMENT_OTHER_ENTERTAINMENT": "entertainment",
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": "alcohol",
    "FOOD_AND_DRINK_COFFEE": "coffee",
    "FOOD_AND_DRINK_FAST_FOOD": "dining",
    "FOOD_AND_DRINK_GROCERIES": "groceries",
    "FOOD_AND_DRINK_RESTAURANT": "dining",
    "FOOD_AND_DRINK_VENDING_MACHINES": "coffee",
    "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK": "dining",
    "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS": "books",
    "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES": "clothing",
    "GENERAL_MERCHANDISE_CONVENIENCE_STORES": "coffee",
    "GENERAL_MERCHANDISE_DEPARTMENT_STORES": "general_merchandise",
    "GENERAL_MERCHANDISE_DISCOUNT_STORES": "general_merchandise",
    "GENERAL_MERCHANDISE_ELECTRONICS": "electronics",
    "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES": "gifts",
    "GENERAL_MERCHANDISE_OFFICE_SUPPLIES": "books",
    "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": "general_merchandise",
    "GENERAL_MERCHANDISE_PET_SUPPLIES": "pets",
    "GENERAL_MERCHANDISE_SPORTING_GOODS": "hobbies",
    "GENERAL_MERCHANDISE_SUPERSTORES": "general_merchandise",
    "GENERAL_MERCHANDISE_TOBACCO_AND_VAPE": "general_merchandise",
    "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE": "general_merchandise",
    "HOME_IMPROVEMENT_FURNITURE": "home_goods",
    "HOME_IMPROVEMENT_HARDWARE": "home_goods",
    "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE": "home_maintenance",
    "HOME_IMPROVEMENT_SECURITY": "home_maintenance",
    "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT": "home_maintenance",
    "MEDICAL_DENTAL_CARE": "medical",
    "MEDICAL_EYE_CARE": "medical",
    "MEDICAL_NURSING_CARE": "medical",
    "MEDICAL_PHARMACIES_AND_SUPPLEMENTS": "personal_care",
    "MEDICAL_PRIMARY_CARE": "medical",
    "MEDICAL_VETERINARY_SERVICES": "pets",
    "MEDICAL_OTHER_MEDICAL": "medical",
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": "health_fitness",
    "PERSONAL_CARE_HAIR_AND_BEAUTY": "personal_care",
    "PERSONAL_CARE_LAUNDRY_AND_DRY_CLEANING": "personal_care",
    "PERSONAL_CARE_OTHER_PERSONAL_CARE": "personal_care",
    "GENERAL_SERVICES_ACCOUNTING_AND_FINANCIAL_PLANNING": None,
    "GENERAL_SERVICES_AUTOMOTIVE": "auto_maintenance",
    "GENERAL_SERVICES_CHILDCARE": "childcare",
    "GENERAL_SERVICES_CONSULTING_AND_LEGAL": None,
    "GENERAL_SERVICES_EDUCATION": "education",
    "GENERAL_SERVICES_INSURANCE": "insurance",
    "GENERAL_SERVICES_POSTAGE_AND_SHIPPING": "general_merchandise",
    "GENERAL_SERVICES_STORAGE": "home_maintenance",
    "GENERAL_SERVICES_OTHER_GENERAL_SERVICES": None,
    "GOVERNMENT_AND_NON_PROFIT_DONATIONS": "donations",
    "GOVERNMENT_AND_NON_PROFIT_GOVERNMENT_DEPARTMENTS_AND_AGENCIES": None,
    "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": "tax_payment",
    "GOVERNMENT_AND_NON_PROFIT_OTHER_GOVERNMENT_AND_NON_PROFIT": None,
    "TRANSPORTATION_BIKES_AND_SCOOTERS": "transit",
    "TRANSPORTATION_GAS": "fuel",
    "TRANSPORTATION_PARKING": "parking_tolls",
    "TRANSPORTATION_PUBLIC_TRANSIT": "transit",
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": "ride_hailing",
    "TRANSPORTATION_TOLLS": "parking_tolls",
    "TRANSPORTATION_OTHER_TRANSPORTATION": "transport",
    "TRAVEL_FLIGHTS": "travel",
    "TRAVEL_LODGING": "travel",
    "TRAVEL_RENTAL_CARS": "travel",
    "TRAVEL_OTHER_TRAVEL": "travel",
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": "utilities",
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": "phone_internet",
    "RENT_AND_UTILITIES_RENT": "rent",
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": "utilities",
    "RENT_AND_UTILITIES_TELEPHONE": "phone_internet",
    "RENT_AND_UTILITIES_WATER": "utilities",
    "RENT_AND_UTILITIES_OTHER_UTILITIES": "utilities",
    "OTHER_OTHER": None,
}
# Plaid documents HIGH as over 90% and VERY_HIGH as over 98% confident
# (https://plaid.com/docs/api/products/transactions/, checked 2026-12-30).
CONFIDENT = frozenset({"HIGH", "VERY_HIGH"})


def map_category(detailed: str | None, confidence: str | None) -> str | None:
    """Our category key for a confident Plaid category, else None."""
    if detailed is None or confidence not in CONFIDENT:
        return None
    if detailed in investment_flows.ALL_CODES:
        return "transfer"  # money into or out of an investment account (M1.4 §3.2)
    return CATEGORY_BY_PFC.get(detailed)
