# 01 · Domain Model

**Status:** v1.0 · Dec 12, 2026 · Covers PRD v2.1 Modules 1–27 and Phases 0–6.
**Read with:** `02-system-architecture.md`, `03-key-design-decisions.md` (ADR-004 money, ADR-005 provenance, ADR-008 jurisdictions).

The domain model is designed once for the full product (Phases 0–6). Each entity has a **Build phase** tag. An entity tagged Phase 5 or 6 is not built early, but the Phase 0 tables leave room for it: jurisdiction and currency columns are in place from day one, so the US and cross-border phases add rows and plugins, not migrations that rewrite core tables.

---

## 1. Modelling principles (non-negotiable)

1. **Money is never a float.** Every amount is `Money(amount_minor: int, currency: str)`. Rates, percentages, FX and unit prices are `Decimal` with an explicit scale. See ADR-004 in `03-key-design-decisions.md`.
2. **Every financial fact has provenance.** Columns: `source` (enum: `plaid`, `questrade_api`, `wealthsimple`, `file_import`, `email`, `wallet_tap`, `document`, `manual`, `derived`, …), `source_ref` (provider id / file hash / document id), `observed_at`, `ingested_at`, and `certainty` (`verified` | `reported` | `estimated` | `user_asserted`). This implements FR-031, FR-288 and NFR-032.
3. **Facts are append-only; corrections are new facts.** A user re-categorizing a transaction writes a new `transaction_annotation` version. Provider updates write a new `raw_record` and re-project. History is never silently overwritten (FR-031, FR-090, FR-441).
4. **Tenancy is the household.** Every row that holds user data carries `household_id`. Postgres row-level security enforces it (NFR-004/005), and foreign keys between household tables include `household_id`, because foreign-key checks ignore RLS. The app connects as `dg_app`, which cannot bypass RLS; the outbox dispatcher uses its own role with a narrow policy (M0.3); the FX job writes rates as `dg_fx` and the job queue runs as `dg_queue`, neither with any household table (M0.5). Visibility inside a household is a second, restrictive policy (`person_view`) based on `visibility` and account ownership; it hides rows when no person is named, and background jobs ask for the full view explicitly (M1.12, FR-089).
5. **People are not users.** A `Person` is a human whose finances are modelled: a tax filer, a dependant or a joint owner. A `User` is a login. A child can be a Person with no User, and an accountant can be a User who is not a household Person.
6. **Jurisdiction and currency are first-class from Phase 0.** Accounts, tax profiles, slips and rules carry `jurisdiction` (ISO 3166-2, e.g. `CA`, `CA-ON`, `US`, `US-NY`) and `currency` (ISO 4217).
7. **Derived numbers are reproducible.** Snapshots, forecasts, tax estimates and insights store the `engine`, `engine_version` and `inputs_hash` that produced them. Re-running the same engine version on the same inputs gives byte-identical output (NFR-030).
8. **No double counting.** An investment account's balance and its holdings are two views of the same value: net worth uses holdings when present and falls back to balance otherwise (FR-111). Transfers between own accounts are linked and excluded from income and spending (FR-025, FR-032).

---

## 2. Bounded contexts

| # | Context | Owns | PRD modules | First built |
|---|---|---|---|---|
| A | Identity & Household | User, Person, Household, Membership, Role, Grant, Consent | 5, 23 | Phase 0 |
| B | Connectivity | Institution, Connection, SourceAdapter config, SyncRun, RawRecord | 1, 16, 22 | Phase 0–1 |
| C | Ledger | Account, Transaction, Split, TransferLink, Merchant, Category, Rule, BalanceObservation | 1, 2 | Phase 0–1 |
| D | Planning | Budget, RecurringSeries, Goal, Forecast, DebtPlan | 3, 4, 9, 18, 19 | Phase 1–2 |
| E | Wealth | Security, Price, Holding, Lot, FixedIncome, Property, Liability, Snapshot, RetirementPlan | 6, 7, 8, 10, 11 | Phase 2 |
| F | Registered Plans & Tax | Jurisdiction, ResidencyPeriod, TaxProfile, ContributionRoom, TaxSlip, TaxItem, TaxEstimate, Benefit, GovNotice, FilingPack | 12, 17, 25 | Phase 2 (room) / Phase 4 |
| G | Documents | Document, Extraction, EvidenceLink | 13, 22 | Phase 1 (statements) / Phase 4 |
| H | Intelligence | FinancialEvent, Insight, Recommendation, Scenario, Decision, ApprovalRequest, AgentSession, MemoryItem, Notification | 14, 15, 20, 26 | Phase 1 (rules) / Phase 3 |
| I | Platform | AuditLog, OutboxEvent, FxRate, Currency, Calendar, RuleSetVersion | all | Phase 0 |

Contexts talk to each other through **application services and domain events** (outbox), never by writing another context's tables. In the code each context is a Python package with `domain/`, `application/`, `infrastructure/` and `api/` layers (see `02-system-architecture.md` §4).

---

## 3. Context A — Identity & Household

```mermaid
erDiagram
    USER ||--o{ MEMBERSHIP : has
    HOUSEHOLD ||--o{ MEMBERSHIP : has
    HOUSEHOLD ||--o{ PERSON : models
    USER |o--o| PERSON : "is (optional)"
    MEMBERSHIP }o--|| ROLE : grants
    HOUSEHOLD ||--o{ ACCESS_GRANT : issues
    USER ||--o{ ACCESS_GRANT : receives
    PERSON ||--o{ CONSENT : gives
```

| Entity | Key fields | Notes | Phase |
|---|---|---|---|
| `User` | id, apple_sub, email, passkey_credentials[], locale (`en-CA`/`fr-CA`), created_at | Sign in with Apple + passkeys (ADR-018). | 0 |
| `Household` | id, name, base_currency (default `CAD`), home_jurisdiction (`CA-ON`), created_at | The tenant. All data rows reference it. | 0 |
| `Person` | id, household_id, display_name, birth_date, user_id?, relationship (`self`,`partner`,`child`,`other`), is_tax_filer, left_at? (M1.12) | Birth date drives CPP/OAS, RESP and FHSA rules. | 0 |
| `Membership` | user_id, household_id, role (`owner`,`adult`,`viewer`,`advisor`) | FR-080, FR-088. | 0 (single owner), 1 (invites) |
| `HouseholdInvitation` (M1.12) | id, household_id, role, person_id? or display_name and relationship, invited_by, code_hash (SHA-256; the code is shown once), expires_at, claimed_by?, match_number?, outcome? (`confirmed`,`declined`,`cancelled`) | Entering the code only asks. An owner compares the number and confirms, and only then is there a membership. | 1 |
| `AccessGrant` | id, household_id, grantee_user_id, scope (`read_all`,`read_tax`,`read_selected_accounts`), account_ids[], expires_at, revoked_at | Read-only accountant/advisor access (Module 23, FR-390–395). | 4 |
| `Consent` | id, person_id, kind (`account_access`,`ai_access`,`ai_memory`,`email_ingest`,`advisor_share`), granted_at, revoked_at, scope_json | `llm_document_extraction` consents are per file (one active per `scope.document_id`) and not listed as settings. NFR-010, NFR-013, FR-286. Checked at runtime before AI or connector access. | 0 |

**Sign-in records (M0.4, user-scoped: keyed by `user_id`, not `household_id`)**

| Entity | Key fields | Notes |
|---|---|---|
| `AuthDevice` | id, user_id, key_id, public_key, key_kind (`production`/`development`/`software`), sign_count, revoked_at | One App Attest key per iPhone install; `software` only when `DG_ENV=dev` (simulator). |
| `AuthSession` | id, user_id, kind (`app`/`console`), device_id?, household_id?, family_id, parent_id, access/refresh hashes and expiries, absolute_expires_at, step_up_at, revoked_at | Opaque tokens stored only as SHA-256 hashes. Refresh rotates within a family; reusing a spent refresh token revokes the family. `household_id` is the session's current household. |
| `WebauthnCredential` | id, user_id, credential_id, public_key, sign_count, revoked_at | Console passkeys; a sign-count regression revokes the credential. |
| `AuthChallenge` | id, purpose, challenge_hash, binding_hash?, user_id?, expires_at, consumed_at | Single-use, 5 minutes. Internal to `dg_auth`. |
| `IdempotencyKey` | user_id, key, request_hash, response, expires_at | `Idempotency-Key` replay for 24 h. |

A user may belong to several households and can create one (up to `DG_MAX_OWNED_HOUSEHOLDS`) or join by invitation (M1.12).

**Invariants**
- A household has at least one `owner` membership (deferred constraint trigger; deleting the household itself is allowed).
- A person who once signed in keeps that `user_id` for good, also after leaving (trigger, M1.12). Leaving deletes the membership and sets `left_at`. Accounts that are theirs alone and not Shared are then **sealed**: the `person_view` policy hides them from everyone else until the same user is a member again.
- At most one active consent per (household, person, kind); consents are revoked, never edited or deleted.
- `AccessGrant` is always read-only. Grantees never see `visibility=private` accounts unless those accounts are named in `account_ids`.
- Revoking `ai_access` consent hides the household from the agent's tools on the next call. Every tool call checks it.

---

## 4. Context B — Connectivity

```mermaid
erDiagram
    INSTITUTION ||--o{ CONNECTION : "connected via"
    CONNECTION ||--o{ SYNC_RUN : runs
    SYNC_RUN ||--o{ RAW_RECORD : produces
    CONNECTION ||--o{ PROVIDER_ACCOUNT_LINK : maps
    PROVIDER_ACCOUNT_LINK }o--|| ACCOUNT : "to ledger account"
```

| Entity | Key fields | Notes | Phase |
|---|---|---|---|
| `Institution` | id, name, country, kind (`bank`,`credit_union`,`brokerage`,`insurer`,`lender`,`government`), routing (preferred adapters ordered), logo | Seeded list; routing is data, not code (Module 16). | 0 |
| `Connection` | id, household_id, institution_id, person_id? (whose login, or whose iPhone for adapter `wallet`), adapter (`plaid`,`questrade`,`wealthsimple`,`file`,`email`,`wallet`,`flinks`,`snaptrade`,…), status (`healthy`,`degraded`,`needs_reauth`,`broken`,`disabled`), credential_ref, last_success_at, last_error_code, consent_id, cursor, next_sync_at | Credentials and tokens never live in this table. As built in M1.1 they are sealed in `ConnectionCredential`, which only the `dg_cred` role can read (ADR-012). Each person has one `wallet` connection for Apple Wallet taps (ADR-022), so tap raw records have a connection like any other source. | 1 |
| `SyncRun` | id, connection_id, started_at, finished_at, outcome, counts_json, cursor_before, cursor_after, error_detail, product_results (M1.4: `OK` or the provider's code per optional call) | Gives FR-008/009 and the Connection Health Center its history. | 1 |
| `RawRecord` | id, household_id, connection_id, sync_run_id?, kind (`txn`,`balance`,`holding`,`activity`,`statement_line`,`email_alert`,`wallet_tap`), external_id, payload_jsonb (encrypted at rest), payload_hash, received_at | Immutable. The ledger is a projection of raw records plus annotations, so re-projection after a parser fix is always possible. | 1 |
| `LinkSession` | id, household_id, user_id (who opened it), person_id, adapter, mode (`create`,`update`), status (`pending`,`ready`,`exchanging`,`done`,`duplicate`,`exited`,`failed`,`expired`), link_token, sealed public token, institution, accounts (masks only), connection_id, error_code, expires_at | M1.3. Tracks one Plaid Link attempt. The public token is sealed to the worker's intake key, so the API never holds a usable token or the Plaid secret. Item count and cap live in the global `ProviderQuota` row. | 1 |
| `ProviderAccountLink` | connection_id, external_account_id, account_id, mask, first_seen_at | One ledger account can link to several providers, e.g. Plaid and CSV fallback for the same chequing account. | 1 |
| `ConnectionCredential` (M1.1) | connection_id, household_id, key_version, secret_enc (ChaCha20-Poly1305, AAD bound to the row), created_at, rotated_at | Provider tokens. Only `dg_cred` (worker) reads or writes it; disconnect deletes the row. | 1 |
| `DataKey` (M1.1) | household_id, purpose (`payload`, `credential`), version, kek_version, wrapped (by `kek_v<N>`), retired_at | Per-household data keys. Deleting a household's keys is the crypto-shred of M1.16. | 1 |
| `TxnDuplicateReview` (M1.1) | txn_id, duplicate_of_txn_id, score, status (`pending`,`confirmed`,`dismissed`) | A possible duplicate stays out of totals while `pending` and once confirmed (spec Q4). | 1 |
| `DataQualityFinding` (M1.1) | account_id, check_kind (`inverted_sign`, `currency_mismatch`, `stale_liability`, `missing_balance`, `unmapped_subtype` (M1.4)), detail, status (`open`,`fixed`,`dismissed`) | Shown in the Health Center; "fix" on `inverted_sign` flips the link's sign and re-projects. A dismissed finding stays closed until its detail changes (M1.4). | 1 |
| `LinkSuggestion` (M1.1) | connection_id, external_account_id, new_account_id, candidate_account_id, status (`pending`,`accepted`,`dismissed`) | Created when a new provider account only loosely matches an existing one (spec Q5). | 1 |
| `InstitutionNotice` (M1.1) | institution_id, severity, title, body, starts_at, ends_at | System-wide (no household); posted and ended by operators through `ops_post_notice` / `ops_end_notice` (FR-324). | 1 |

**Invariants**
- A `RawRecord` with the same `(connection_id, kind, external_id, payload_hash)` is stored once, which makes ingestion idempotent (NFR-033). As built (M1.1), `payload_hash` is an HMAC-SHA256 under a key derived (HKDF) from the household's first payload key, over the payload only, so it reveals nothing about the content and the same payload seen at another time is still one record.
- A transaction projected from a provider has a stable id, `uuid5(household | connection | txn | external id)`, so re-projection keeps its annotations, splits and transfer links.
- A connection in `needs_reauth` for more than 72 h raises a `FinancialEvent(kind=connection_stale)`. The insight engine decides whether to notify.

---

## 5. Context C — Ledger

```mermaid
erDiagram
    ACCOUNT ||--o{ TRANSACTION : contains
    ACCOUNT ||--o{ BALANCE_OBSERVATION : observed
    ACCOUNT ||--o{ ACCOUNT_OWNERSHIP : "owned by"
    PERSON ||--o{ ACCOUNT_OWNERSHIP : owns
    TRANSACTION ||--o{ SPLIT : "divided into"
    SPLIT }o--|| CATEGORY : categorized
    TRANSACTION }o--o| MERCHANT : at
    TRANSACTION ||--o{ TRANSACTION_ANNOTATION : "versions"
    TRANSACTION }o--o| TRANSFER_LINK : "paired by"
    RULE }o--|| CATEGORY : assigns
    CATEGORY ||--o{ CATEGORY : parent
```

### 5.1 Account

| Field | Type | Notes |
|---|---|---|
| id, household_id | uuid | |
| name, nickname | text | |
| kind | enum | `depository`, `credit_card`, `line_of_credit`, `loan`, `mortgage`, `investment`, `fixed_income_holder`, `property` (virtual), `cash`, `other_asset`, `other_liability` |
| subtype | enum | `chequing`, `savings`, `hisa`, `heloc`, `auto_loan`, `student_loan`, `brokerage`, … |
| registered_plan | enum? | `RRSP`, `SPOUSAL_RRSP`, `TFSA`, `FHSA`, `RESP`, `RDSP`, `LIRA`, `RRIF`, `LIF`, `DPSP`; US later: `401K`, `IRA`, `ROTH_IRA`, `HSA`, `529` (Phase 5). Only on `investment` and `fixed_income_holder`; a person's choice is never changed by a sync, and changing it files linked contributions again (M1.4). |
| type_confirmed_at | timestamptz? | When a person confirmed or changed the type or plan (M1.4). |
| currency | char(3) | Native currency of the account. |
| jurisdiction | text | Where the account is held (`CA`, `US`). Drives foreign-asset reporting (T1135 / FBAR in Phase 6). |
| institution_id | uuid? | Null for manual accounts. |
| visibility | enum | `shared` (the household), `balance_only` (others see the account and its balances, not its transactions), `private` (others see nothing). The strictest choice among the owners who can sign in (`account_ownership.visibility`), kept by a trigger. Only the account's own owners see past it, **whatever their household role** (M1.12, FR-089). |
| is_business | bool | Side-business separation (FR-442). |
| opened_on, closed_on | date | |
| status | enum | `active`, `closed`, `hidden` |

`AccountOwnership(account_id, person_id, share_bps)`: joint accounts are 5000/5000. Shares drive member-level views and, in Phase 4, attribution of income for tax (attribution rules are flagged for review, not decided by the system).

### 5.2 Transaction (projection) and annotations

`Transaction` is the **normalized projection** of one or more raw records:

| Field | Notes |
|---|---|
| id, household_id, account_id | |
| posted_on, authorized_at | `pending` when `posted_on` is null. |
| amount | `Money` in the account currency; negative = money out of the account. |
| original_amount | `Money?` for card transactions in a foreign currency, with `fx_rate` and `fx_source`. |
| description_raw, description_clean | |
| merchant_id | Nullable. |
| kind | `spend`, `income`, `transfer`, `fee`, `interest`, `dividend`, `refund`, `investment_contribution`, `debt_principal`, `debt_interest`, `tax_payment`, `adjustment` — FR-032 separation. |
| dedupe_key | Hash of (account, date ± window, amount, normalized description). Used by FR-007. |
| source / certainty / source_ref | Provenance (principle 2). |
| superseded_by | When a pending transaction posts, or a CSV row is matched to a provider row. |

`TransactionAnnotation` (append-only, versioned): category splits, notes, tags, `is_excluded`, `budget_overrides`, `tax_relevance`, `business_flag`, `author` (user or `rule:<id>` or `agent:<session>`), `created_at`. From M1.8 a version also says what decided it (`step`: `person`, `transfer`, `rule`, `wording`, `merchant`, `provider`, `claude`, `none`), the `reason`, whether it `needs_review`, and the engine version and inputs hash. A version whose step is `person` is never replaced by an automatic one. When the bank changes an amount or a pending row posts, the ledger writes the next version in the same transaction, so splits always add up. The **current view** is the latest annotation. This gives the edit log (FR-441) and lets the agent's suggested categorizations show who made each change.

`Split(transaction_id, annotation_version, category_id, amount, person_id?, memo)`: split amounts must sum exactly to the transaction amount.

`TransferLink(id, out_txn_id, in_txn_id, method (`rule`,`heuristic`,`user`), confidence)`: both legs are excluded from spend and income. From M1.8 a link has a `status` (`linked`, `suggested`, `rejected`, `broken`), and a row is in at most one `linked` pair. The outgoing leg takes its category from the account the money went to (a card payment, a TFSA contribution, a plain transfer); the incoming leg is always a plain transfer, so nothing counts twice.

`TxnEnrichment(txn_id, bank_description, provider_merchant, provider_category, provider_confidence, merchant_key, merchant_name)`: what the wording says about a row, rebuildable from raw records and reference data. `merchant_key` is `sys:<key>` for a system merchant, else `name:<normalized name>`, whichever route the row came by.

**Kinds and spending (M1.8).** `txn.kind` follows from the category and the link. Spending is the groups `essential` and `discretionary`, without linked, excluded, voided or held rows. Money back in a spending category is a `refund` and lowers that category's spending. Unsorted money in has the category `uncategorized` and the kind `income` until someone says what it was, so it is never spending. A whole mortgage or loan payment is a debt payment until M2.4 splits out the interest.

`LedgerEdit` (append-only): one entry per thing a person did, however many rows it changed, with who, when and what. Every version it wrote carries its `edit_id`. Undo is a new entry that restores the versions before it; rows that changed again since keep their newer state.

### 5.3 Categories, merchants, rules

- `Category(id, household_id?, parent_id, name, group (`income`,`essential`,`discretionary`,`savings`,`debt`,`transfer`,`business`), tax_hint)`. Rows with null `household_id` are the system taxonomy; households add their own (FR-021).
- `Merchant(id, canonical_name, aliases[], mcc?, website?, default_category_id, is_subscription_capable)`.
- `Rule(id, household_id, person_id?` (a personal rule: only that person sees it, and it acts only on accounts hidden from others, M1.12)`, priority, conditions_jsonb, actions_jsonb, origin (`user`,`learned`,`agent_suggested`), status, hit_count, last_hit_at)`. Conditions match merchant, description (contains, starts with, equals; never regular expressions), direction, amount range, account and day of month. Actions set category, tag, exclude, mark transfer or set business. Learned rules are proposed after repeated corrections and become active only when the user accepts them (FR-023). Rule evaluation is deterministic and ordered.

### 5.4 Balances

`BalanceObservation(account_id, as_of, current, available?, limit?, source, certainty)`. The ledger never assumes that its running balance equals the bank balance. A daily **reconciliation check** compares the two and raises `FinancialEvent(kind=balance_drift)` when they differ.

---

## 6. Context D — Planning

```mermaid
erDiagram
    BUDGET ||--o{ BUDGET_LINE : has
    BUDGET_LINE }o--o{ CATEGORY : covers
    BUDGET ||--o{ BUDGET_PERIOD : "materialized"
    GOAL ||--o{ GOAL_LINK : funded_by
    GOAL_LINK }o--|| ACCOUNT : account
    RECURRING_SERIES ||--o{ TRANSACTION : matches
    DEBT_PLAN ||--o{ ACCOUNT : targets
```

| Entity | Key fields | Notes | Phase |
|---|---|---|---|
| `Budget` | id, household_id, name, scope (`household`,`person`,`event`,`custom`), person_id?, cadence (`monthly`,`quarterly`,`annual`,`one_time`,`pay_cycle`), method (`category_limit`,`zero_based`,`envelope`), start_on, end_on?, rollover_policy, filter_jsonb | Budgets are **views** over transactions, so one transaction can count in several budgets without duplicating cash (FR-044, FR-045). | 1 |
| `BudgetLine` | budget_id, category_ids[] or tag/filter, planned Money, rollover | | 1 |
| `BudgetPeriod` | budget_id, period_start, period_end, planned, actual, projected, carried_in (all derived) | **Not stored** (M1.9): calculated when read by `engines/budgets.py`, so a late or recategorized transaction is right at once. Stored instead: `BudgetVersion` (each change to the plan) and `BudgetPick` (a transaction added, removed or moved by hand). | 1 |
| `RecurringSeries` | id, household_id, merchant_id?, account_id, cadence (`weekly`,`biweekly`,`semimonthly`,`monthly`,`quarterly`,`annual`,`irregular`), expected_amount (+tolerance), next_expected_on, kind (`bill`,`subscription`,`income`,`transfer`,`loan_payment`), status (`active`,`paused`,`ended`,`suspected`), detected_by (`algo`,`user`), price_history[] | Modules 4 and 18. A `suspected` series needs a user confirmation or three clean matches before it becomes active. | 1 |
| `Goal` | id, household_id, kind (`emergency`,`vacation`,`education`,`home`,`renovation`,`retirement`,`debt_free`,`custom`), target Money, target_on, priority, owner_person_ids[], status | Module 9. | 2 |
| `GoalLink` | goal_id, account_id or asset_id, share_bps | FR-172. | 2 |
| `CashflowForecast` | id, household_id, horizon_days, generated_at, engine_version, inputs_hash, daily_series (jsonb: date → projected balance per account), low_points[] | Module 18. Inputs: recurring series, scheduled events, budgets and GIC maturities. | 2 |
| `DebtPlan` | id, household_id, strategy (`avalanche`,`snowball`,`custom`), extra_payment Money, account_ids[], generated schedule (derived) | Module 19. | 2 |

---

## 7. Context E — Wealth

```mermaid
erDiagram
    ACCOUNT ||--o{ HOLDING : holds
    SECURITY ||--o{ HOLDING : "is"
    SECURITY ||--o{ PRICE : priced
    HOLDING ||--o{ LOT : "made of"
    ACCOUNT ||--o{ INVESTMENT_ACTIVITY : records
    ACCOUNT ||--o{ FIXED_INCOME : contains
    PROPERTY ||--o{ PROPERTY_VALUATION : valued
    PROPERTY ||--o{ LIABILITY : "secured by"
    PROPERTY ||--o{ RENTAL_UNIT : has
    HOUSEHOLD ||--o{ NET_WORTH_SNAPSHOT : tracks
```

### 7.1 Investments (Module 6)

| Entity | Key fields |
|---|---|
| `Security` | id, symbol, exchange, isin?, cusip?, name, kind (`equity`,`etf`,`mutual_fund`,`bond`,`gic`,`crypto`,`option`,`other`), currency, fund_holdings_ref? (look-through, FR-447) |
| `Price` | security_id, as_of (date), close Decimal, currency, source (`questrade`,`yahoo`,`manual`,`statement`), fetched_at |
| `Holding` | account_id, security_id, quantity Decimal(20,8), as_of, market_value Money (derived), source |
| `InvestmentActivity` | id, account_id, trade_date, settle_date, kind (`buy`,`sell`,`dividend`,`interest`,`distribution`,`roc`,`reinvest`,`split`,`fee`,`contribution`,`withdrawal`,`transfer_in`,`transfer_out`,`fx`), security_id?, quantity, price, gross Money, fees Money, fx_rate, raw_record_id |
| `Lot` / `AcbPool` | For Canada the tax engine keeps **ACB per security per person across all non-registered accounts** (the identical-properties pooling rule; FR-446). Registered accounts keep no ACB for tax. Lots are kept for US tax lots in Phase 5 (specific identification / FIFO). |

ACB is recomputed by a pure function over the activity history (`acb_engine`). Superficial-loss candidates (a repurchase within ±30 days of a sale, including by the spouse or in a registered account) are **flagged** for review, never applied automatically.

### 7.2 Fixed income / GICs (Module 7)

`FixedIncomeInstrument`:

| Field | Notes |
|---|---|
| id, household_id, account_id (wrapper account: TFSA, RRSP, non-registered or bank), institution_id | |
| product_kind | `gic`, `term_deposit`, `bond`, `t_bill`, `hisa_promo`, `cd` (US, Phase 5) |
| principal Money, annual_rate Decimal(9,6) | |
| compounding | `simple`, `annual`, `semiannual`, `monthly`, `at_maturity` |
| payout | `at_maturity`, `annual`, `semiannual`, `monthly` |
| day_count | `act_365`, `act_act`, `30_360` (default `act_365` for Canadian GICs; configurable) |
| start_on, maturity_on | |
| redeemable | `non_redeemable`, `redeemable`, `cashable_after_days(n)` with penalty rule |
| auto_renew | bool, renewal_term |
| status | `active`, `matured`, `renewed`, `redeemed` |
| decision | `undecided`, `renew`, `move`, `withdraw` (FR-127) |
| parent_id | When renewed, the new instrument links to the old one (ladder history, FR-448). |

Derived by `fixed_income_engine` (pure): `maturity_value`, `accrued_interest(as_of)` and `interest_income_by_tax_year()`. The last one matters because non-registered compound GIC interest must be reported **annually on the anniversary**, even when it is paid at maturity. This feeds T5 expectations in Phase 4.

### 7.3 Property and liabilities (Modules 8, 19)

| Entity | Key fields | Notes |
|---|---|---|
| `Property` | id, household_id, address (structured), kind (`principal_residence`,`rental`,`cottage`,`mixed`), acquired_on, purchase_price, closing_costs, ownership shares (via `PropertyOwnership`), principal_residence_years[] | Principal-residence designation affects capital gains (Phase 4 flags only). |
| `PropertyValuation` | property_id, as_of, value Money, method (`user`,`assessment`,`comparable`,`appraisal`), source_note | Labelled as an estimate with its date (risk register). |
| `Liability` | id, account_id (ledger account of kind mortgage/loan/LOC/card), original_principal, rate Decimal, rate_type (`fixed`,`variable`), rate_index? (`prime`), spread?, amortization_months, term_months, term_end_on (renewal date), payment Money, payment_frequency, compounding (Canadian fixed mortgages: `semiannual`) | The amortization engine handles the Canadian semi-annual compounding convention. |
| `RentalUnit` | property_id, name, current_lease_id | |
| `Lease` | unit_id, tenant_label, rent Money, frequency, start_on, end_on, deposit | |
| Rental ledger | No separate table. Transactions tagged `property_id` with categories in the CRA T776 expense set. The `rental_engine` derives cash flow, NOI, yield and the T776 draft. | |

### 7.4 Net worth, health and retirement (Modules 10, 11)

- `NetWorthSnapshot(household_id, as_of, assets_by_class jsonb, liabilities_by_class jsonb, net_worth, liquid_assets, attribution jsonb, engine_version)`. Written daily. `attribution` splits the change into market movement, contributions, repayments and revaluation (FR-196, FR-197).
- `HealthIndicators(household_id, as_of, savings_rate, emergency_months, debt_to_asset, dti, retirement_readiness_score, …)` (FR-198 to FR-202).
- `RetirementPlan(household_id, persons[], retire_ages, spending_target, inflation, return_assumptions (by asset class), cpp_start_ages, oas_start_ages, pensions[], longevity_age)` and `RetirementRun(plan_id, engine_version, method (`deterministic`,`monte_carlo`), seed, results jsonb, chance_of_success)` (FR-210 to FR-224, FR-449). Monte Carlo runs use a fixed `seed` so they are reproducible.

---

## 8. Context F — Registered Plans & Tax

This context is jurisdiction-pluggable (ADR-008). Canadian content is built first. US and cross-border entities share the same tables and add jurisdiction plugins.

```mermaid
erDiagram
    PERSON ||--o{ RESIDENCY_PERIOD : resides
    PERSON ||--o{ TAX_PROFILE : "files in"
    TAX_PROFILE ||--o{ TAX_SLIP : receives
    TAX_PROFILE ||--o{ TAX_ITEM : claims
    TAX_PROFILE ||--o{ TAX_ESTIMATE : estimated
    PERSON ||--o{ CONTRIBUTION_ROOM : has
    CONTRIBUTION_ROOM ||--o{ CONTRIBUTION_EVENT : changes
    TAX_PROFILE ||--o{ GOV_NOTICE : receives
    TAX_PROFILE ||--o{ FILING_PACK : produces
    RULE_SET_VERSION ||--o{ TAX_ESTIMATE : used_by
```

| Entity | Key fields | Phase |
|---|---|---|
| `ResidencyPeriod` | person_id, jurisdiction, start_on, end_on?, status (`resident`,`non_resident`,`deemed_resident`,`part_year`), basis_note, needs_review | 4 (CA basic); 6 (multi) |
| `TaxProfile` | id, person_id, jurisdiction (`CA` + province of residence on Dec 31, e.g. `CA-ON`; `US` + state), tax_year, marital_status, dependants[], disability_flags, filing_status (US), status (`collecting`,`ready`,`estimated`,`filed`,`assessed`) | 4 |
| `ContributionRoom` | person_id, plan (`RRSP`,`TFSA`,`FHSA`,`RESP_beneficiary`), year, opening_room Money, source (`noa`,`cra_myaccount`,`user`,`computed`), certainty | 2 (Module 17) |
| `ContributionEvent` | room_id, txn_id?, activity_id?, kind (`contribution`,`withdrawal`,`transfer`,`over_contribution`), amount, on_date, counts_in_year | 2 |
| `TaxSlip` | id, tax_profile_id, slip_type (`T4`,`T4A`,`T5`,`T3`,`T5008`,`T4RSP`,`T4RIF`,`RRSP_RECEIPT`,`FHSA_T4FHSA`,`T2202`,`RL-1`…; US `W-2`,`1099-*` in Phase 5), issuer, boxes jsonb (box code → Decimal/Money), document_id?, source (`document`,`cra_autofill_export`,`manual`), certainty | 4 |
| `TaxItem` | id, tax_profile_id, kind (`deduction`,`credit`,`income_adjustment`), code (e.g. `CA.medical_expenses`, `CA.charitable_donations`, `CA.childcare`, `CA.moving`, `CA.home_office`, `CA.rental_T776.<line>`), amount, eligibility (`eligible`,`potentially_eligible`,`not_eligible`,`needs_review`) — the PRD's three-way split, evidence_links[], rationale, rule_ref | 4 |
| `RuleSetVersion` | id, jurisdiction, tax_year, version, effective_from, content_hash, source_citations[] | Versioned tables: brackets, credits, limits (RRSP/TFSA/FHSA dollar limits, CPP/EI maxima, OAS clawback threshold), deadlines. Data files in the repo, loaded and hashed. | 0 (structure) / 2 (limits) / 4 (full) |
| `TaxEstimate` | id, tax_profile_id, rule_set_version_id, engine_version, inputs_hash, computed_at, lines jsonb (T1 line → amount), totals (federal, provincial, credits, payable, refund/balance), warnings[], scenario_id? | 4 |
| `Benefit` | person_id/household_id, program (`CCB`,`GST_HST_credit`,`CWB`,`OTB`,`CAIP`…), benefit_year (July–June for CCB), expected_payments[], source | 4 (Module 25) |
| `GovNotice` | id, tax_profile_id, kind (`NOA`,`reassessment`,`instalment_reminder`,`request_for_info`,`benefit_notice`), received_on, document_id, extracted jsonb (e.g. RRSP deduction limit, TFSA room), action_required_by? | 4 |
| `FilingPack` | id, tax_profile_id, estimate_id, format (`worksheet_pdf`,`slip_summary`,`partner_payload`), created_at, status (`draft`,`final`), filed_via (`netfile_external`,`partner`,`efile_professional`), confirmation_number? | 4 |

**Phase 6 additions, no core rewrite:** `ForeignTaxPaid(tax_profile_id, source_jurisdiction, income_kind, amount)`, `TreatyPosition(person_id, treaty, article, position, reviewed_by)`, `ForeignAssetReport(person_id, year, form (`T1135`,`FBAR`,`8938`), max_cost/value, accounts[])`, `CrossBorderLink(tax_profile_ca_id, tax_profile_us_id)`. Rule-based detectors raise `needs_review` items. Treaty and residency determinations are always `requires_professional_review=true` (PRD §4.5).

---

## 9. Context G — Documents & Evidence

| Entity | Key fields | Phase |
|---|---|---|
| `Document` | id, household_id, person_id?, kind (`receipt`,`invoice`,`statement`,`tax_slip`,`noa`,`contract`,`insurance_policy`,`will`,`other`), tax_year?, storage_key (encrypted object), sha256, mime, pages, captured_via (`camera`,`upload`,`email`,`share_sheet`), retention_until?, deleted_at? | 1 (statements) / 4 |
| `Extraction` | document_id, version, extractor (`apple_vision_ondevice`,`claude_vision:<model>`,`template:<name>`, and in M1.2 `csv:<profile>`, `ofx@1`, `qif@1`), statement imports keep the parsed statement as plain JSON with every account number replaced by a keyed hash and its last 4 digits, fields jsonb (vendor, date, total, taxes, line items, slip boxes, …), field_confidence jsonb, status (`auto`,`needs_review`,`confirmed`), corrected_by? | 1/4 (FR-252 to FR-255, FR-264) |
| `ImportBatch` (M1.2 as built) | id, household_id, document_id?, intake_id?, extraction_id?, connection_id? (adapter `file`), status (`parsing`,`needs_input`,`extracting`,`ready`,`committed`,`discarded`,`failed`,`undone`), needs (`date_format`,`mapping`,`unknown_pdf`,`accounts`), seq, options jsonb (answers, account targets), counts, checks_ok, period_from/to, duplicate_of?, committed_at, undone_at | 1 (FR-006). The preview never touches ledger tables; commit hands the batch to `run_sync(trigger='import')`. Undo voids what only this batch vouches for. |
| `ImportProfile` (M1.2) | id, household_id, header_signature, mapping jsonb (column indexes only) | 1. A column mapping you saved for a CSV layout. |
| `LlmUsage` (M1.2) | id, household_id, purpose (`statement_extraction`), model, input_tokens, output_tokens, cost_micros (US$ millionths), document_id, created_at | 1. No content. The monthly cap (default US$5) reads it. |
| `EvidenceLink` | document_id, target_kind (`transaction`,`tax_item`,`tax_slip`,`property`,`fixed_income`,`liability`), target_id, role (`receipt`,`proof_of_payment`,`statement`,`contract`), created_by | 4 (FR-256 to FR-258) |
| `EmailRoute` | id, household_id, person_id, kind (`forwarding`,`imap_pull`), address_token_hash (forwarding: the random token in the person's private address), connection_id (required for both kinds since M0.3: forwarding routes use a `Connection` with adapter `email` and no credential; imap_pull: a `Connection` with adapter `email` whose `credential_ref` holds the mailbox login), folder? (imap_pull: the one label or folder read), allowed_senders[] (bank alert and receipt domains), verified_forwarder? (the person's own address that forwards in), status (`pending_verification`,`active`,`paused`,`revoked`), created_at, rotated_at?, revoked_at? | 1 (FR-380, FR-385; ADR-022). One person can have several routes (e.g. personal and work mail). Created only with that person's `email_ingest` consent. Rotating the address makes a new token and revokes the old one. |
| `EmailIngest` | id, household_id, person_id, email_route_id, message_id, from_addr, received_at, classification (`receipt`,`bill`,`bank_alert`,`statement_notice`,`forwarding_verification`,`ignore`), parsed_to (document_id / raw_record_id) | 1 (bank alerts) / 4 (Module 22). Unique on (email_route_id, message_id), so the same alert seen twice is ingested once. |

---

## 10. Context H — Intelligence

```mermaid
erDiagram
    FINANCIAL_EVENT }o--|| HOUSEHOLD : "timeline of"
    FINANCIAL_EVENT ||--o{ INSIGHT : triggers
    INSIGHT ||--o| RECOMMENDATION : "may propose"
    RECOMMENDATION ||--o{ APPROVAL_REQUEST : needs
    RECOMMENDATION ||--o| DECISION : "user decides"
    DECISION ||--o{ OUTCOME_CHECK : "followed up"
    SCENARIO ||--o{ SCENARIO_RUN : runs
    AGENT_SESSION ||--o{ AGENT_TURN : has
    AGENT_TURN ||--o{ TOOL_CALL : makes
    INSIGHT ||--o{ NOTIFICATION : delivered_as
```

| Entity | Key fields | Notes | Phase |
|---|---|---|---|
| `FinancialEvent` | id, household_id, kind (`gic_maturity`,`mortgage_renewal`,`bill_due`,`subscription_renewal`,`price_increase`,`low_balance_forecast`,`large_txn`,`unusual_txn`,`deadline`,`benefit_payment`,`slip_expected`,`connection_stale`,`balance_drift`,`goal_milestone`,…), due_on?, subject_ref, payload, source_engine, status (`upcoming`,`occurred`,`dismissed`) | The unified **financial event timeline** (PRD appendix). Scheduled events (maturities, deadlines) are generated ahead of time; detected events (unusual spend) are written as they happen. | 1 |
| `Insight` | id, household_id, event_ids[], detector (`rule:<id>`), severity (`info`,`opportunity`,`warning`,`urgent`), value_estimate Money?, confidence, title, body_md (LLM-written in Phase 3, template text before then), facts jsonb (numbers from engines; the text may only quote these), status (`new`,`seen`,`acted`,`dismissed`,`snoozed`), dedupe_key, expires_at | Module 20 feed. **Every number shown is copied from `facts`.** A text-faithfulness check rejects any number not in `facts` (ADR-009). | 1 (rules), 3 (LLM) |
| `Recommendation` | id, insight_id?, kind, proposed_actions jsonb, assumptions jsonb, alternatives jsonb, rationale_md, advice_class (`education`,`general_guidance`,`personalized_cash_flow`,`out_of_perimeter`) | Advice-perimeter classification (ADR-009, §6). | 3 |
| `ApprovalRequest` | id, recommendation_id or agent_tool_call_id, action (`recategorize`,`create_rule`,`create_budget`,`mark_transfer`,`set_goal`,`draft_email`,…), payload, status (`pending`,`approved`,`rejected`,`expired`), decided_by, decided_at | FR-289, NFR-016-type logging. **Only internal data edits are executable. There is no money movement anywhere in the system.** | 3 |
| `Decision` | id, household_id, kind (`purchase`,`gic_renewal`,`refinance`,`contribution`,…), question, recommendation_id?, chosen_option, decided_on, predicted jsonb | FR-314. | 3 |
| `OutcomeCheck` | decision_id, check_on, actual jsonb, delta jsonb | FR-315: compares predicted with actual outcomes. | 3 |
| `Scenario` / `ScenarioRun` | scenario: id, kind (`purchase`,`prepay_vs_invest`,`rrsp_vs_tfsa`,`sell_vs_keep_rental`,`retire_earlier`,…), inputs jsonb; run: engine_version, results jsonb | The scenario simulator (PRD appendix). | 3 |
| `AgentSession` / `AgentTurn` / `ToolCall` | session: user_id, channel (`app`,`mcp`,`push_reply`); turn: role, content (encrypted), model, tokens; tool_call: tool, args, result_hash, latency | Kept for explainability and evals. Retention is configurable (NFR-015). | 3 (1 for MCP) |
| `MemoryItem` | id, household_id, person_id?, kind (`preference`,`constraint`,`fact_stated`), text, source_turn_id, consent_id, created_at, revoked_at | Agent memory with consent (FR-286). Users can see and delete each item. | 3 |
| `Notification` | id, user_id, insight_id?, channel (`push`,`digest`,`in_app`,`email`), scheduled_for, sent_at, opened_at, suppressed_reason (`quiet_hours`,`budget`,`duplicate`) | A per-user **notification budget** (risk register: intrusive notifications). | 1 |
| `NotificationPreference` | user_id, topic, min_severity, quiet_hours, max_per_day, digest_day | | 1 |
| `FraudSignal` | id, household_id, txn_id?, kind (`new_merchant_large`,`card_testing_pattern`,`duplicate_charge`,`foreign_unusual`,`scam_payee`), score | Module 26 (rules first). | 1 |
| `CreditScoreRecord` | person_id, bureau, score, model, as_of, source (`import`,`partner`) | Module 24 (import in Phase 3). | 3 |

---

## 11. Context I — Platform

- `AuditLog(id, household_id, actor (user / system / agent / advisor), action, target_kind, target_id, before_hash, after_hash, ip, user_agent, at)` — NFR-006. Append-only, with a hash chain (each row stores the previous row's hash) for tamper evidence. One chain per household (household_id NULL is the system chain); the database computes the hashes under a per-chain lock, and `meta` never holds secrets, account numbers or document text (M0.3).
- `OutboxEvent(id, household_id, aggregate, aggregate_id, type, payload, created_at, processed_at)`: the transactional outbox. It drives budget recomputation, insight detection, snapshots and notifications. `OutboxDelivery(event_id, consumer, delivered_at, attempts, last_error, next_attempt_at, dead_at)` records each consumer's delivery, so a delivered pair is never handled twice.
- `FxRate(base, quote, as_of, rate Decimal(18,10), source (`boc_valet`,`provider`,`manual`), source_ref, fetched_at)`. Bank of Canada daily rates are the default for CAD conversions; the rate used is stored on each converted figure. `source_ref` names the series (`boc_valet:FXUSDCAD`). Rates are append-only facts: a revised BoC value is audited, never written over the stored one. Only the `dg_fx` role inserts rates (M0.5); lookups fall back to the latest business day within 7 days.
- `Currency(code, name, minor_units)`.
- **Reference data** (M0.5): `Currency`, `Institution`, system `Category` rows and `Merchant` carry a stable `key` and the id `uuid5(REFDATA_NAMESPACE, "<kind>:<key>")`, so every host has the same ids. They are loaded from `dollarguru/refdata/*.yaml` by an owner-run, idempotent loader that never deletes (a removed key must be listed as retired; a retired category is archived).
- `CalendarEvent` (statutory dates, e.g. the RRSP deadline and tax filing deadlines) comes from `RuleSetVersion` data, not code.

---

## 12. Cross-cutting invariants (test these as properties)

| ID | Invariant | Enforced by |
|---|---|---|
| INV-01 | The splits of a transaction sum exactly to its amount (in minor units). | Domain object + DB check (deferred constraint trigger). |
| INV-02 | Both legs of a transfer net to zero after FX conversion at the recorded rate, within 1 minor unit per FX leg. | `TransferLink` validator. |
| INV-03 | Net worth = Σ asset values − Σ liability balances, where investment accounts with holdings use holdings and never balance + holdings. | `networth_engine` property test. |
| INV-04 | Re-ingesting the same raw records produces no new transactions. | Idempotency tests (NFR-033). |
| INV-05 | Every displayed number in an insight or agent answer exists in that response's `facts` or tool results. | Faithfulness checker (ADR-009). |
| INV-06 | A tax estimate is reproducible from `(inputs_hash, rule_set_version, engine_version)`. | Golden tests. |
| INV-07 | Rows are invisible across households (RLS), including to the agent and MCP paths. | RLS tests with two seeded households. |
| INV-08 | Contribution room can go negative (over-contribution) but is never silently clamped. Negative room raises `urgent`. | Room engine. |
| INV-09 | Budget actuals for a period equal the sum of matching non-excluded, non-transfer splits. | Nothing is stored, so the engine's sum is checked against a separate SQL sum. Lines plus Everything else equal the total. Exceptions, by design: savings and debt payments count when a line covers them, and a person can add or remove a transaction. |
| INV-10 | No code path can move money or place trades. There is no such capability or credential scope (PRD §10). | Architecture test (import linter) + adapter scopes are read-only. |

---

## 13. Phase map of entities

| Phase | Entities built |
|---|---|
| 0 | User, Household, Person, Membership, Consent, Institution, Account, AccountOwnership, Category (seed), Merchant (seed), AuditLog, OutboxEvent, FxRate, Currency, RuleSetVersion (structure) |
| 1 | Connection, SyncRun, RawRecord, ProviderAccountLink, Transaction, TransactionAnnotation, Split, TransferLink, Rule, BalanceObservation, Budget, BudgetLine, BudgetPeriod, RecurringSeries, FinancialEvent, Insight (rules), Notification, NotificationPreference, FraudSignal (rules), Document + Extraction (statements only), EmailRoute, EmailIngest (bank alerts), basic NetWorthSnapshot |
| 2 | Security, Price, Holding, InvestmentActivity, AcbPool, FixedIncomeInstrument, Property, PropertyValuation, Liability, RentalUnit, Lease, Goal, GoalLink, CashflowForecast, DebtPlan, ContributionRoom, ContributionEvent, full NetWorthSnapshot, HealthIndicators, RetirementPlan, RetirementRun |
| 3 | Recommendation, ApprovalRequest, Decision, OutcomeCheck, Scenario, ScenarioRun, AgentSession/Turn/ToolCall, MemoryItem, CreditScoreRecord |
| 4 | ResidencyPeriod (CA), TaxProfile, TaxSlip, TaxItem, TaxEstimate, Benefit, GovNotice, FilingPack, EvidenceLink, AccessGrant, full Document/Extraction, EmailIngest (receipts/bills) |
| 5 | US plugin rows: US registered-plan enums, US slip types, US RuleSetVersions, lots for US tax; no new core tables |
| 6 | ForeignTaxPaid, TreatyPosition, ForeignAssetReport, CrossBorderLink, multi-period ResidencyPeriod |

A starter DDL for the Phase 0–1 core is in `docs/schema/001_core.sql`.
