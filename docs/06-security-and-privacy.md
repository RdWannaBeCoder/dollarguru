# 06 · Security and Privacy

Maps to PRD NFR-001…NFR-018 and the risk register. The scope is personal use (Phases 0–4), designed so that the controls carry over to distribution.

## 1. Threat model (personal phase)

| Asset | Threat | Control |
|---|---|---|
| Full financial picture in Postgres (on your Mac) | Malware or a compromised app on your daily-use Mac; an exposed service | **No public or LAN ingress** (services bound to Tailscale only); macOS firewall; FileVault; automatic macOS security updates; minimal images; non-root containers; DB only reachable inside the Docker network; vault master key in Keychain, not in files; screen lock |
| Laptop | Theft, loss or hardware failure | FileVault; Tailscale node key revocable from the admin console; nightly encrypted backups to an external drive plus a rotated offsite drive; restore drill proves recovery |
| Data leaving the host | Plaid (bank data), Anthropic (AI context), Apple Push (alert text); in AWS mode (ADR-023), AWS stores everything in `ca-central-1` | In local mode these are the only services that receive data. In AWS mode, AWS is a processor for all data, protected by KMS, private RDS and S3, and no inbound rules (`10-deployment-modes.md` §5). AI context is minimized; push payloads use lock-screen-private content; Sentry and heartbeat services are off by default |
| Provider tokens (Plaid) | Theft → data exfiltration (read-only scopes limit the damage) | Vault-only storage, envelope encryption, never logged, rotated on a schedule |
| Documents (slips, NOA, IDs) | Leak via backup or bucket | Per-file encryption before backup; restic encryption; bucket private and versioned |
| Phone | Lost or stolen device | Face ID gate, Keychain, remote session revoke from the console, no sensitive data in notifications on the lock screen (`.private` content) |
| LLM provider | Data retention, prompt injection | Minimized context (card + tool results); no document images in chat; injection defence: tool results are wrapped as data, documents and emails are treated as untrusted text, no tool can exfiltrate (no outbound send tools) |
| Email ingestion | Phishing or a malicious attachment; one person's mail landing in another's records; a stolen mailbox password | Per-person `EmailRoute`s (ADR-022): forwarding by default, so DollarGuru never holds a login to anyone's inbox; random, rotatable address tokens; allowlisted senders per route; IMAP logins (optional route) only in `SecretStore`, never on the device, read scope limited to one folder; attachments parsed in a sandboxed worker (no macros, PDFs parsed text-only); never auto-click links (forwarding-verification codes are shown to the person instead) |
| Unofficial clients | Account lock or ToS breach | Read-only use, a polite schedule (≤ a few syncs/day), stop on any challenge, never automate MFA bypass; a CSV fallback always exists |
| Supply chain | Malicious package (including REA copies) | Pinned lockfiles, `pip-audit`, Dependabot; install REA only from the official `morluto/rea` repo or the npm package `rea-agents`, and run it in a separate folder (ideally a separate macOS user account) on your Mac, never inside the production stack or its data directory |

## 1a. Sign-in and tokens (M0.4, `docs/specs/M0.4.md`)

- **Opaque tokens, not JWTs.** 256 random bits, base64url, prefixed `dga_` (access, 15 min), `dgr_` (refresh, 30 days idle, 180 days absolute) and `dgc_` (console cookie, 12 h absolute, 1 h idle). Only SHA-256 hashes are stored, and every request checks the database, so revocation is immediate.
- **Refresh rotation.** Each refresh issues a new pair in the same family. Reusing a spent refresh token revokes the whole family; a retry within 10 s revokes the just-issued child and issues a new pair.
- **Device binding (App Attest).** Sign-in carries an attestation verified against the pinned Apple App Attestation root (checked into `identity/infrastructure/certs/`), nonce, rpIdHash, counter 0 and AAGUID. Every refresh carries an assertion over `dg-refresh-v1|device|sha256(token)|timestamp` with a strictly increasing counter. Development-environment keys and simulator software keys are accepted only when `DG_ENV=dev`.
- **Sign in with Apple.** RS256 only, Apple JWKS by `kid` (cached, refetched at most once a minute), `iss`/`aud`/`exp`/`iat` checked, nonce = SHA-256 of a single-use server challenge.
- **Console.** Web SIWA (`form_post`, `__Host-` state cookie) then a `__Host-dg_console` cookie (Secure, HttpOnly, SameSite=Strict); passkeys with user verification; adding a passkey needs a sign-in in the last 5 minutes; strict CSP; Origin check on every cookie-authenticated unsafe request.
- **Abuse limits.** Per-IP rate limits on challenge, sign-in and refresh; `DG_SIGNUP=paused` stops new users; generic error messages never say whether a user exists.
- **Joining a household (M1.12).** An invitation code has 80 random bits, is stored only as a hash, is shown once, works for one person and expires after 7 days. Attempts are limited per person (10 a minute) and per address, and wrong, used, expired and cancelled codes get the same answer. The code alone opens nothing: an owner compares a 6-digit number with the person and confirms. Inviting is off unless `DG_INVITES=on`.
- **Leaving (M1.12).** Membership, consents and open bank-login sessions end in one transaction, and a job disconnects their banks and deletes the stored access. The database hides accounts that were theirs alone and not Shared.
- **Logging.** A log-record redaction filter masks bearer tokens, `dg?_` tokens and cookies.

## 1b. Statement files (M1.2, `docs/specs/M1.2.md`)

- **The API never reads an upload.** It seals the file to the worker's X25519 intake key (published in `intake_key`) and writes it to the blob volume. Only the worker opens it, stores it under the household's data key and deletes the intake copy.
- **Parser sandbox.** Every file is parsed in a child process (`python -I`, minimal environment, sockets disabled) with CPU 30 s, wall 60 s, address space 1.5 GiB, no file writes, no core dumps and 64 file descriptors. A crash or timeout fails that import, not the worker. OFX with a DOCTYPE or ENTITY declaration is refused; no XML parser runs.
- **No account numbers stored.** A full account number in a file becomes a keyed hash (household key) plus its last 4 digits before anything is written. Filenames are not kept. Logs carry ids and error codes only.
- **Claude reading is per file.** A PDF no template knows is sent to Anthropic only after the person consents for that file (recorded as `llm_document_extraction` consent and audited). The Anthropic key lives in `SecretStore` and only the worker holds it. Cost is recorded per call in `llm_usage` and capped per household per month.

## 1c. Category questions to Claude (M1.8, `docs/specs/M1.8.md` §3.5)
- Off until a person agrees, **each for themselves**: not even an owner can agree for someone else. An account is included only when every owner with a sign-in agreed and nobody excluded it. Withdrawing during a run discards its answers.
- Sent: the cleaned shop name without long numbers, money in or out, the kind of account, and our category list. Never sent: amounts, dates, balances, account names or numbers, e-Transfers, cheques, pay, linked transfers, or any row whose wording holds a household member's name. `engines/ai_questions.py` is the only place that decides this, and a test pins the exact request.
- A bank description is untrusted text. The model has no tools and can only answer with one of our category keys or "unsure", so at worst it suggests a wrong category, which waits in Review.

## 1d. Privacy between household members (M1.12, `docs/specs/M1.12.md` §3)
- **An account's level is enforced by Postgres**, not by queries: restrictive `person_view` policies for `dg_app` on every table that holds account data. A query that forgets to filter shows nothing. A session that names no person sees no private row.
- **The full view is opt-in.** `app.full_view` is set only by `job_scope`, for the worker, the command line and scheduled jobs. An architecture test keeps it out of the HTTP code.
- **Nobody is above it**, household owners included. An id you may not see gives the same answer as one that doesn't exist.
- **Household numbers contain only what everyone can see**, so a hidden amount can't be worked out by subtraction.
- **A leak test** calls every API operation and every console page as an owner, an adult and a viewer, and looks for marked names, amounts and ids of a private account. A new route fails until it is covered.
- **Limit:** whoever runs the server can reach the database and its backups. The console says so.

## 2. Controls checklist by NFR

| NFR | Control | Phase |
|---|---|---|
| 001 encryption | TLS (Tailscale Serve sidecar, M0.6), LUKS/provider disk encryption, envelope encryption for payloads and documents | 0 |
| 002/003 auth + MFA | SIWA + device-bound tokens + Face ID; passkeys on the console | 0 |
| 004/005 household isolation | RLS on every table; INV-07 tests. Between members: `person_view` policies and the leak test (§1d, M1.12) | 0, 1 |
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
- The advice perimeter is reviewed by counsel before any public release (CSA Staff Notice 11-348 context; provincial rules on the "financial planner/advisor" title). Avoid those titles in the UI: "Guru" is a product feature name, not a professional designation.
