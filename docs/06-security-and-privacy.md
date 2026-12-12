# 06 · Security and Privacy

Maps to PRD NFR-001…NFR-018 and the risk register. The scope is personal use (Phases 0–4), designed so that the controls carry over to distribution.

## 1. Threat model (personal phase)

| Asset | Threat | Control |
|---|---|---|
| Full financial picture in Postgres | VM compromise via an exposed service | **No public ingress** (Tailscale only); host firewall; automatic security updates; minimal images; non-root containers; read-only root filesystems where possible |
| Provider tokens (Plaid) | Theft → data exfiltration (read-only scopes limit the damage) | Vault-only storage, envelope encryption, never logged, rotated on a schedule |
| Documents (slips, NOA, IDs) | Leak via backup or bucket | Per-file encryption before backup; restic encryption; bucket private and versioned |
| Phone | Lost or stolen device | Face ID gate, Keychain, remote session revoke from the console, no sensitive data in notifications on the lock screen (`.private` content) |
| LLM provider | Data retention, prompt injection | Minimized context (card + tool results); no document images in chat; injection defence: tool results are wrapped as data, documents and emails are treated as untrusted text, no tool can exfiltrate (no outbound send tools) |
| Email ingestion | Phishing or a malicious attachment | Dedicated mailbox; allowlisted senders for alerts; attachments parsed in a sandboxed worker (no macros, PDFs parsed text-only); never auto-click links |
| Unofficial clients | Account lock or ToS breach | Read-only use, a polite schedule (≤ a few syncs/day), stop on any challenge, never automate MFA bypass; a CSV fallback always exists |
| Supply chain | Malicious package (including REA copies) | Pinned lockfiles, `pip-audit`, Dependabot; install REA only from the official `morluto/rea` repo or the npm package `rea-agents`, and run it on your Mac, never on the VM |

## 2. Controls checklist by NFR

| NFR | Control | Phase |
|---|---|---|
| 001 encryption | TLS (Caddy/Tailscale), LUKS/provider disk encryption, envelope encryption for payloads and documents | 0 |
| 002/003 auth + MFA | SIWA + device-bound tokens + Face ID; passkeys on the console | 0 |
| 004/005 household isolation | RLS on every table; INV-07 tests | 0 |
| 006 audit | Hash-chained `audit_log`; agent tool calls logged | 0 |
| 007 credentials via providers | The app never sees bank passwords (Plaid Link); statement files for everything else | 1 |
| 008 secure documents | Encrypted blobs, signed short-lived download URLs inside the tailnet | 1 |
| 009 export & deletion | `GET /export` (full JSON + documents zip); `DELETE /household` with a 7-day grace period, then crypto-shred (destroy the data keys) | 1 |
| 010–013 consent & AI control | `consent` table; per-account "exclude from AI" toggle; AI on/off | 0/3 |
| 014 no ads use | No third-party analytics SDKs in the app; first-party metrics only | 0 |
| 015 retention | Configurable retention for raw payloads, chat transcripts and documents; nightly purge job | 1 |
| 030–035 reliability | Deterministic engines, decimal money, provenance, idempotent ingestion, recoverable syncs, history kept after disconnect | 0–1 |

## 3. Privacy posture for later distribution (design now, implement at the Gate)

- Canadian data residency, documented subprocessors (Anthropic, Plaid, …), a PIPEDA/Law 25 privacy impact assessment, a breach runbook, and a DSAR export that reuses `/export`.
- Use Anthropic's commercial/API terms and confirm the data-retention settings for the account (zero data retention, if offered, at the Gate).
- The advice perimeter is reviewed by counsel before any public release (CSA Staff Notice 11-348 context; provincial rules on the "financial planner/advisor" title). Avoid those titles in the UI: "AI CFO" is a product feature name, not a professional designation.
