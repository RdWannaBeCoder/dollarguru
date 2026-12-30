# 05 · Guru: AI Agent Design

Guru is DollarGuru's AI agent: one orchestrator that answers questions, narrates insights and proposes edits. Earlier drafts (PRD v2.1 and before) called it the "CFO orchestrator" or "AI CFO"; those names are retired.

PRD Modules 14 (agent), 15 (purchase decisions), 20 (insight feed and digest) and 27 (MCP). This builds on ADR-007 and ADR-009.

## 1. What the agent is and isn't

| The agent **is** | The agent **is not** |
|---|---|
| A reasoning layer over deterministic engines and your data | A calculator: it never does arithmetic itself |
| Proactive, via detectors that run on schedules and events | A free-running autonomous loop that "thinks" about your money all day |
| Able to *propose* internal edits (categorize, create a rule or budget, record a decision) that you approve | Able to move money, trade, pay, file, email third parties or change anything outside DollarGuru |
| Educational and personalized on cash flow, registered-account mechanics, debt and tax mechanics | A source of security-specific buy/sell recommendations (outside the perimeter) |

## 2. Components

```mermaid
flowchart TB
    subgraph Inputs
        Q["Your question<br/>(app chat, push reply, Siri, MCP)"]
        INS["Insight candidates<br/>(detectors)"]
    end
    CC["Context card builder<br/>(household summary, cached)"]
    ORCH["Guru (orchestrator)<br/>(Claude Sonnet, tool loop)"]
    WF["Workflow prompts<br/>cash-flow · budget · investment · GIC · property · tax · retirement · purchase · household"]
    TOOLS["Tool layer (typed, household-scoped)<br/>read tools · simulate tools · propose tools"]
    ENG["Engines + application services"]
    GUARD["Guards<br/>consent · perimeter classifier · faithfulness check · PII redaction"]
    OUT["Answer + sources + proposals"]
    APR["ApprovalRequests"]
    NARR["Narrator (Claude Haiku)<br/>insight title/body from facts"]

    Q --> ORCH
    CC --> ORCH
    WF --> ORCH
    ORCH <--> TOOLS --> ENG
    ORCH --> GUARD --> OUT
    OUT --> APR
    INS --> NARR --> GUARD
```

## 3. Tool catalogue (grows by phase)

All tools take an implicit `household_id` from the session (never from model arguments), return `{data, facts, sources, certainty, as_of}`, and are logged.

| Group | Tools (examples) | Kind | Phase |
|---|---|---|---|
| Accounts & ledger | `list_accounts`, `get_account`, `search_transactions(filters)`, `spending_by_category(period)`, `get_merchant_history`, `explain_transaction` | read | 1 |
| Budgets & recurring | `get_budget_status`, `list_recurring(kind)`, `subscription_changes(since)`, `upcoming_bills(days)` | read | 1 |
| Events & insights | `list_upcoming_events(days)`, `list_insights(status)`, `explain_insight(id)` | read | 1 |
| Cash flow | `get_cashflow_forecast(days)`, `safe_to_spend(until)` | read | 2 |
| Wealth | `get_networth(as_of, breakdown)`, `get_holdings`, `get_allocation`, `get_fixed_income(status)`, `gic_maturity_value(id)`, `get_property(id)`, `rental_performance(id, period)`, `amortization_schedule(liability_id)` | read | 2 |
| Planning | `goal_status`, `required_savings(goal)`, `contribution_room(person, plan)`, `retirement_projection(plan, overrides)` | read / simulate | 2 |
| Simulation | `simulate_purchase(desc, price, financing)`, `simulate_prepay_vs_invest`, `simulate_rrsp_vs_tfsa`, `simulate_gic_options(id, options)`, `simulate_refinance`, `simulate_retire_at(age)` | simulate (pure, no writes) | 3 |
| Proposals | `propose_recategorize(txns, category)`, `propose_rule(conditions, actions)`, `propose_budget(...)`, `propose_goal(...)`, `record_decision(...)`, `propose_memory(text)` | propose → ApprovalRequest | 3 |
| Tax | `tax_estimate(year, scenario)`, `list_tax_items(year, status)`, `missing_documents(year)`, `marginal_rate(person, income_delta)` | read / simulate | 4 |

The MCP server (ADR-015) exposes the **read** tools from Phase 1, adding **simulate** tools in Phase 3. Proposals are never exposed over MCP until the approval UX exists there.

## 4. Prompting design

- **System prompt** (versioned in `intelligence/agent/prompts/system.md`): role ("Guru, DollarGuru's AI agent for this household"); hard rules (numbers only from tools; say "I don't know" or "I estimate" with the certainty label; never recommend a specific security; never imply an action was taken; Canadian context first; cite sources by tool result); style (concise, the answer first, then why, then what you could do).
- **Context card**, regenerated on `household_changed` and cached with prompt caching:
    - members (first names, ages)
    - province
    - account list (names, kinds, registered types, balances rounded to $100)
    - active goals
    - next 10 events
    - open urgent insights
    - stated preferences (MemoryItems)
    - last-sync freshness per connection
- **Workflow prompts**: short playbooks Guru loads for a question type. Example for *Purchase*: (1) restate the purchase; (2) `simulate_purchase` for cash vs each financing option; (3) check the emergency-fund floor and goals; (4) give opportunity cost; (5) offer 2–3 alternatives; (6) show assumptions; (7) offer `record_decision`. This meets FR-300 to FR-315; the output is a reasoned assessment, not approve/reject.
- **Few-shot examples** live in the eval set, not the prompt, to keep the prompt small.

## 5. Guards (run on every answer and every narrated insight)

| Guard | Implementation | On failure |
|---|---|---|
| Consent | `ai_access` consent row active; per-account AI exclusions honoured in tool queries | Refuse with a Settings deep link |
| Faithfulness | Extract every number/date/percent from the draft; each must match a value in tool results or facts (with formatting normalization and tolerance for rounding to the displayed precision) | Regenerate once with feedback; then fall back to a template answer built from the facts |
| Perimeter | Haiku classifier + regex (tickers, "buy/sell X") → `education` / `general` / `personalized_cash_flow` / `out_of_perimeter` | Rewrite into a trade-off explanation without a security pick; log |
| Certainty | Any fact with `certainty=estimated` must be labelled "estimated" in the text | Auto-insert the label |
| PII minimization | Account numbers masked; no SIN ever stored or sent; document images sent to the LLM only for extraction jobs, never in chat context | Strip |
| Action honesty | The model may not say "I've changed / moved / paid"; proposals are phrased "I can… (tap Approve)" | Rewrite |

## 6. Proactive engine: detector catalogue (initial)

| Detector | Trigger | Facts computed by | Severity | Phase |
|---|---|---|---|---|
| `gic_maturity_upcoming` | Maturity in ≤30/7/1 days with no decision | fixed_income | opportunity → urgent | 2 |
| `low_balance_forecast` | Projected balance below buffer within 14 days | forecast | warning | 2 |
| `bill_due` | Recurring bill due in ≤3 days and balance below the bill | recurring, ledger | warning | 1 |
| `subscription_price_increase` | Amount up more than 5% vs median | recurring | info | 1 |
| `duplicate_charge` | Same merchant + amount within 48 h, not split | ledger | warning | 1 |
| `unusual_transaction` | Robust z-score per merchant/category above threshold, or first-time merchant above $X | ledger | info/warning | 1 |
| `budget_pace` | Projected period spend above 100% of plan by mid-period | budget | info | 1 |
| `connection_stale` | `needs_reauth` for more than 72 h | connectivity | warning | 1 |
| `balance_drift` | Ledger vs provider balance mismatch beyond tolerance | ledger | info | 1 |
| `tfsa_overcontribution_risk` | Projected contributions above room | room | urgent | 2 |
| `rrsp_deadline` | ≤30 days to the deadline, room > 0, marginal-rate benefit > threshold | room, tax | opportunity | 2 (basic) / 4 (rate) |
| `fhsa_unused_room` | Open FHSA with carry-forward at risk | room | opportunity | 2 |
| `mortgage_renewal` | Term end ≤120 days | amortization | opportunity | 2 |
| `rental_noi_drop` | NOI down more than 15% vs trailing 6 months | rental | warning | 2 |
| `idle_cash` | Chequing above N months of expenses for more than 60 days | ledger, forecast | opportunity | 3 |
| `goal_off_track` | Projected completion after target date | goals | info | 2 |
| `slip_missing` | An expected slip (from last year or an account type) not received by Mar 15 | tax | warning | 4 |
| `deduction_candidate` | Tax-relevant category spending without evidence | tax, documents | opportunity | 4 |
| `instalment_due` | CRA instalment date approaching (if applicable) | tax | warning | 4 |
| `noa_room_update` | NOA parsed → room differs from tracked | room | info | 4 |
| `scam_pattern` | e-Transfer to a new payee after an unusual-login style pattern, crypto-ATM merchant, etc. | fraud rules | urgent | 1 (rules) / 3 |

Each detector is a pure function, `detect(snapshot) -> list[InsightCandidate]`, with unit tests and a `dedupe_key`.

## 7. Learning loop

- Every insight records `seen`, `acted`, `dismissed (reason)` and `snoozed` (FR-285).
- Each `Recommendation` that leads to a `Decision` gets an `OutcomeCheck` 30/90/365 days later (FR-315).
- A weekly offline job (Opus) reviews dismissed insights and suggests threshold changes. **You** approve threshold changes; they never auto-apply.
- Categorization learning: two consistent corrections for a merchant, with none to another category, produce a proposed rule.

## 8. Evals (gate for prompt or model changes)

- About 150 questions over the synthetic Rivera household, with expected tools, expected facts and forbidden content (security picks, invented numbers).
- Graders: deterministic (tool sequence, faithfulness), plus an Opus rubric grader for helpfulness and clarity.
- CI blocks the merge if faithfulness is below 100% or perimeter violations exceed 0, and warns if helpfulness drops more than 3 points.
- Monthly: re-run on scrubbed real-data snapshots, locally only.

## 9. Cost controls

- Prompt caching for the system prompt, tool schemas and context card.
- Haiku for narration and classification; Sonnet only for interactive turns; batch categorization per sync (built in M1.8: up to 50 shops a call, each shop asked once, at most US$1 a month).
- A per-household monthly token budget, enforced in code with graceful degradation to template insights.
