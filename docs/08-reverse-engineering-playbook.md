# 08 · Reverse Engineering Playbook (REA)

**Tool:** REA, "Reverse Engineer Anything" (`github.com/morluto/rea`, MIT). It is an MCP server plus CLI that lets Claude Code inspect software, from app behaviour and network activity down to binaries. Analysis runs locally and reports its evidence and limitations. Its own policy restricts use to lawful research, education, interoperability, and software you own or are authorized to examine.

**Why we use it:** ADR-016. Our default is to build rather than buy, and REA lets Claude Code learn quickly how an existing behaviour works so we can design our own clean implementation.

---

## 1. Setup (on your Mac, outside the repo and never inside the production stack)

```bash
# from a trusted directory OUTSIDE the dollarguru repo
npx rea-agents setup            # choose Claude Code; approve the plan; restart Claude Code
# or CLI only
npm install --global rea-agents && rea --help
```

- Install only from the official GitHub repo or the `rea-agents` npm package. While the project was trending, copies appeared, and one Windows download was reported to be a trojan.
- Native-binary analysis needs a legally obtained engine (Ghidra is free). DollarGuru's targets are mostly web apps, JavaScript and network traffic, which need no native engine.
- REA's published target list covers native binaries, JavaScript/Electron apps, websites, .NET, Android, firmware, and recorded runtime/network activity. It does **not** list iOS apps. For iOS behaviour, use the web version of the same service, or record its network traffic through a proxy on your own device and accounts.

## 2. Rules of engagement (every investigation)

1. **Authorization:** only your own accounts, files you lawfully hold, or publicly observable behaviour. Never another person's account.
2. **No circumvention:** do not defeat MFA, CAPTCHAs, certificate pinning on third-party apps, DRM or rate limits. If a step needs that, stop and record it as *unknown*.
3. **Behaviour, not code:** the output is a **behaviour spec** in our own words. No copying of proprietary source, minified bundles, prompts, assets or text into the repo.
4. **Terms of service:** note the relevant ToS clause in the finding. If automated access is prohibited, the integration stays **personal-only** and is excluded from distributed builds (ADR-020).
5. **Data hygiene:** captures (HAR files, logs) contain your financial data. Keep them in an encrypted folder outside the repo, scrub them before any fixture is committed, and delete raw captures after the spec is written.
6. **Evidence labels:** every statement in the finding is tagged **[seen]** (directly observed), **[inferred]** (reasoned from evidence) or **[unknown]**.

## 3. Finding template — `docs/re/<target>.md`

```markdown
# RE finding: <target>
- Date / REA version / analyst: Claude Code session <id>
- Question: what we need to know and why (link the milestone)
- Legal basis: own account | interoperability with lawfully held file | public behaviour
- ToS notes: <clause, implication: personal-only? distributable?>
## Observations
- [seen] ...
- [inferred] ...
- [unknown] ...
## Behaviour spec (clean-room, our words)
Inputs → behaviour → outputs, edge cases, error states
## Implementation plan for DollarGuru
Which context/engine/adapter, interfaces, tests (fixtures to record, scrubbed)
## Risks & fallbacks
```

## 4. Planned investigations

| ID | Target | Question | Legal basis | Feeds | Phase |
|---|---|---|---|---|---|
| REA-1 | my Sun Life web (your account) | Where transaction history, fund holdings, unit prices and tax documents live; what can be exported; stable steps for a user-present export when Plaid does not cover the plan | Own account, interoperability | M1.6 | 1 |
| REA-2 | Recurring/subscription features of leading PFM web apps (your own trial accounts) | How variable amounts, annual renewals, price changes, cancellations and "not a subscription" feedback are handled, as **UX and behaviour only** | Public/own-account behaviour | M1.11 | 1 |
| REA-3 | Your chosen NETFILE-certified tax software: its import/export files | Can DollarGuru produce a file the software imports (slip data, prior-year carry-forwards), or is a line-by-line worksheet the right interface? | Interoperability with files you lawfully hold | M4.9 | 4 |
| REA-4 (optional) | RBC, Scotiabank and Tangerine online-banking statement and transaction export flows (web) | Stable steps to download CSV/OFX for a semi-automated, user-present "fetch my statements" helper when Plaid breaks | Own account | M1.2 fallback | 1 |
| REA-5 (optional) | Bank alert email formats (your inbox) | Stable fields and variants across alert types | Own data | M1.7 | 1 |
| REA-6 (later) | Categorization behaviour of leading PFM apps (your trial accounts) | Default taxonomy edge cases (refunds, transfers to investment accounts, e-Transfers) to improve our rules, as behaviour only | Public/own-account behaviour | M1.8 iteration | 1–3 |

**Not REA targets:** anything that would require bypassing access controls, collecting other users' data, or copying a competitor's ML models, prompts or proprietary datasets.

## 5. How Claude Code should run an investigation

1. Open a fresh Claude Code session from the REA working directory (outside the repo), with REA's MCP connected.
2. Prompt: *"Investigate <target> for question <Q> under the rules in `docs/08-reverse-engineering-playbook.md`. Produce `docs/re/<target>.md` using the template. Label every finding seen/inferred/unknown. Do not copy code or text."*
3. Review the finding yourself, especially the ToS note and anything marked [unknown].
4. Only then start the implementation milestone, in the main repo session, with the finding linked in `docs/specs/M<id>.md`.
