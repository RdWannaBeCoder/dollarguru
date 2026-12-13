# DollarGuru · Engineering Foundations

**Version 1.3 · December 13, 2026** (v1.1: household setup — Ontario, Scotiabank, Tangerine, RBC, Sun Life; v1.2: self-hosted on your Mac, host-portable, ADR-021; v1.3: per-person email routes, ADR-022; local Mac and AWS deployment modes with costs, ADR-023; the agent is named Guru). Companion to *DollarGuru PRD v2.1*.

## What this pack is

These are the engineering deliverables that sit between the PRD and the code:

| Doc | Answers |
|---|---|
| `01-domain-model.md` | What the data is: 9 bounded contexts, every entity with its fields, invariants, and the phase it is built in |
| `02-system-architecture.md` | How the system is shaped: containers, runtime flows, code layout, API, deployment |
| `03-key-design-decisions.md` | Why it is shaped that way: 23 ADRs |
| `04-technology-and-infrastructure.md` | What it is built with: the stack, build-vs-buy per capability, running costs, repo layout |
| `05-ai-agent-design.md` | How Guru, the AI agent, works: tools, guards, detectors, evals |
| `06-security-and-privacy.md` | How the data is protected |
| `07-phase-plan.md` | What gets built in which order: Phases 0–4 as about 60 milestones with exit tests; Phases 5–6 hooks |
| `08-reverse-engineering-playbook.md` | How REA is used, and where |
| `09-testing-and-quality.md` | How correctness is proven |
| `docs/schema/001_core.sql` | Starter DDL for the Phase 0–1 core (validated on PostgreSQL) |
| `10-deployment-modes.md` | Local Mac and AWS deployment modes: architecture, switching, monthly cost |
| `runbooks/host-migration.md` | How to lift and shift the stack to another Mac, a Mac mini or a cloud VM |
| `CLAUDE.md` | Standing instructions for Claude Code in the repo |

## The design in ten lines

1. **Design for Phases 0–6, build 0–4, personal use first.** US and cross-border support are hooks in the model (jurisdiction, currency, plugins), not code yet.
2. **Modular monolith** in Python (FastAPI) with five processes; **native SwiftUI** iOS app; **one PostgreSQL** database that is also the job queue.
3. **Money is exact** (integer minor units); **every fact has provenance**; facts are **append-only**, and the ledger is a re-buildable projection.
4. **Deterministic engines** do all the math. The **Claude-based agent** only reasons, explains and proposes, and every number it shows must come from a tool.
5. **Proactive = rules-first detectors** plus LLM narration, a notification budget and a weekly digest.
6. **Approve-before-act** for every edit the agent suggests. **No money movement exists anywhere** in the system.
7. **Build over buy.** Personal-phase data for your institutions (Scotiabank, Tangerine, RBC, Sun Life) comes from the Plaid Trial (free, up to 10 logins), with statement/CSV and bank-alert-email fallbacks and Bank of Canada FX. All are $0.
8. **Self-hosted on your Mac** (always on, in Ontario), reachable only over Tailscale. Encrypted local backups with restore drills. **Portable by design:** the same stack lifts and shifts to another Mac, a Mac mini or a cloud VM with one backup and restore (ADR-021). Roughly US$10–20/month all-in. An **AWS mode** (`ca-central-1`) uses the same images with S3, KMS, RDS and SES behind the same ports, at about US$53–61/month all-in (ADR-023).
9. **A read-only MCP server ships in Phase 1**, so you can question your real data from Claude before the in-app agent exists.
10. **REA** is used for clean-room behaviour specs on your own accounts and lawful files, never to copy code or bypass security.

## Where this departs from PRD v2.1

| PRD v2.1 | This pack | Reason |
|---|---|---|
| Section 13: buy aggregation (Flinks/Plaid/Wealthica/SnapTrade), OCR and a filing partner | Personal phase: free sources plus build; commercial providers deferred to the **Distribution Gate** (ADR-020) | Building is cheaper for one household; same interfaces later |
| Module 27 MCP connector: "Could", Phase 5 | Phase 1, read-only | Fastest feedback loop; shares the agent tool layer |
| Phase 4: CRA-certified filing or partner | Estimate engine + filing pack; you file via free certified software | Certification is not justifiable for one user (ADR-014) |
| Credit score via partner | Import only until the Gate | No free bureau API |
| Agent called the "CFO orchestrator" / "AI CFO" | **Guru** | Product moved away from the "Personal CFO" name |
| Module 22: forwarding address per user | Per-person email routes: forwarding by default, own-mailbox IMAP optional (ADR-022) | Same requirement; IMAP option added for providers where forwarding is awkward |
| (Engineering v1.0) Toronto cloud VM | Self-hosted on your Mac, portable to another Mac, a Mac mini or a VM | Cost and keeping financial data off the cloud (ADR-021) |

## Household setup (decided Dec 12, 2026)

| Item | Decision | Where it lands |
|---|---|---|
| Province | **Ontario** (`CA-ON`) | Household default jurisdiction; `tax_ca` builds federal + ON first (M4.5); ON benefits (Ontario Trillium Benefit) in M4.8 |
| Scotiabank | Banking, TFSA, mortgage, GIC, RESP | Plaid (Scotiabank supports transactions, balances, liabilities and investments on Plaid); statement fallback; GIC/RESP details from statements (M2.3, M2.6) |
| Tangerine | Banking, TFSA, GIC | Plaid (separate login and Item from Scotiabank); CSV/OFX fallback |
| RBC | Banking, TFSA, mortgage, GIC, RESP | Plaid, with a **known breakage history** → RBC CSV/statement fallback built first-class (M1.2) |
| Sun Life | Group RRSP (and DPSP/group TFSA if your plan has them) | Plaid listing to be confirmed at M1.3; otherwise my Sun Life transaction history + statements via import (M1.5–M1.6); RRSP receipts from my Sun Life documents (M4.3) |
| Server | **Your Mac** (self-hosted, never sleeps except overnight). No cloud storage of financial data for now | M0.6; ADR-021. A Toronto cloud VM or a Mac mini remains a one-restore move later (`docs/runbooks/host-migration.md`) |
| Household members connecting accounts | **2 adults** | **About 5 Plaid Items in total** for the Canadian institutions (joint accounts share logins), leaving about 5 of the 10-Item Trial cap for US banks later |
| RESP beneficiaries | **Two children, born 2015 and 2022** | `Person` rows (relationship `child`); birth years drive RESP grant (CESG) eligibility windows and contribution-room tracking (M2.6) |
| US accounts | **Some exist; added in Phase 5** | Not connected in Phases 0–4. The model already carries `jurisdiction` and `currency`, so they slot in later. About 5 Trial Items remain for them; only a paid Plaid tier or file imports are needed if US logins exceed that |

## Open items for you

- **Trademark:** run a formal CIPO/USPTO search for "DollarGuru" before any public use. The web check found no direct conflict, but it is not legal clearance.
- **US accounts:** before Phase 5, list the US institutions so routing and the Plaid Item budget can be planned.
