# Feature gaps vs. leading personal finance apps and AI money assistants (US/Canada, late 2026)

Scope note: About 23 search and fetch calls. Several primary pages could not be fetched: the Copilot App Store listing, lunchmoney.app (blocked by the allowlist), and richify.ai. Where a claim below has no source, it is in Inferences or Gaps, not Cited Findings. Priorities (must/should/could) are this researcher's judgement for a Canada-first launch within the PRD's stated scope (no money movement or product sales).

## Q1. What are competitors shipping in 2026 that the Personal CFO PRD does not cover?

### Takeaway
Monarch's 2026 releases show where the leaders are heading. They connect to outside AI tools through MCP. They added a "savings found" assistant, receipt capture by email forwarding, plan-success probability, year-to-date budgets, business/side-hustle separation, tax-lot gains/losses, and estate planning through a partner. YNAB also shipped an MCP server, credit-card interest handling, and bulk triage UX. Of these, the clearest PRD gaps are: (a) an outbound AI interoperability layer (MCP/API); (b) separating business or side-income from personal finances; (c) capturing transactions and receipts by email; (d) a probability-of-success output for plans; and (e) fast bulk-review UX.

### Cited Findings
- Monarch release log (newest first): Nov 30 2026 "Chance of Success", Year-to-Date Budgets, Demo Mode on web, Recurring in open beta. Nov 2 2026 "Savings Found for You" (an assistant that spots ways to save) and exclude filters. Oct 21 2026 Monarch MCP (connects Monarch to Claude, ChatGPT, and other AI tools). Sep 29 2026 activity log on mobile. Aug 28 2026 new Reports with a treemap view, plus early-retirement forecasting. Jul 29 2026 email forwarding, side-by-side forecasting, and a full transaction activity log. Jun 16 2026 receipt scanning. Apr 20 2026 Monarch Plus plan. — [Monarch What's New](https://monarch.com/whats-new)
- Monarch reported $100M ARR and welcomed the HMBradley team (Oct 1 2026). — [Monarch What's New](https://monarch.com/whats-new)
- Monarch Plus (annual billing) includes: Forecasting ("when can I retire?", modelling life events, web only); Business Tracking (separate businesses, with accounts and transactions assigned to each); Gains & Losses with optional tax-lot detail; Fund Analysis using Morningstar data to break holdings down by asset class; and a complimentary couple's will through Trust & Will ($299 value, which can be applied toward a trust instead). Plus is not available through advisor sponsorship, which shows that Monarch has an advisor-sponsored channel. — [Monarch Help: Monarch Plus Tier](https://help.monarch.com/hc/en-us/articles/48349699981972-Monarch-Plus-Tier); see also [Trust & Will free will benefit](https://help.trustandwill.com/hc/en-us/articles/45062705858829-Free-Will-Benefit-for-Monarch-Plus-Annual-Members)
- YNAB, recently shipped:
  - MCP server (Nov 19 2026). It is opt-in, and the user chooses read-only or allows changes.
  - Batch filters (Nov 23): group transactions by payee or uncategorized items and approve them in bulk.
  - Credit-card interest (Oct 7): interest gets its own category, and the user can set a payoff target.
  - Card Mode (Sep 22): swipe-based review of transactions.
  - QFX/OFX/QIF import on iOS (Dec 3).
  - Testing a new auto-assign mode.
  — [YNAB Up Next](https://www.ynab.com/up-next)
- YNAB has a Loan Planner product (debt payoff and what-if extra payments). — [YNAB Loan Planner](https://www.ynab.com/ynab-loan-planner/) (search result only; page not fetched)
- Copilot Money features:
  - Real-time Apple Card and Apple Card Savings via FinanceKit.
  - Custom connections for Venmo and Amazon.
  - Cash Flow view (income, spending, net income).
  - "Copilot Intelligence" goal suggestions based on cash flow and yearly recurring payments.
  - Support for variable income.
  - Tagging.
  - Runs on iPhone, iPad, Mac, and web.
  - Positions itself as having no ads, no data selling, and no hidden partnerships.
  - App Store rating of 4.8 from about 25k reviews.
  The source is a sponsored post. — [9to5Mac (sponsored), Jan 2026](https://9to5mac.com/2026/01/01/copilot-money-brings-clarity-to-your-finances-now-on-the-web/)
- Copilot's site nav lists a "Money assistant" that "asks before it acts", selectable assistant "Personalities", and Households. Copilot's Cash Flow launched Aug 2024 (v4.4.0) with week-over-week and month-over-month comparisons, plus an option to include excluded transactions. — [Copilot Dispatch: Cash Flow](https://www.copilot.money/dispatch/cash-flow)

### Inferences
- **MCP / open API for third-party AI assistants (should).** Monarch and YNAB both shipped MCP servers in Oct–Nov 2026, so "bring your own AI" is now table stakes for power users. A read-only MCP with scoped tokens fits the PRD's out-of-scope rules (no money movement).
- **Business / side-income / self-employed separation (should).** Canadian freelancers, gig workers, and landlords need T2125 or T776 views. The PRD has rental tracking but no general sole-proprietor or HST view.
- **Email-forwarding ingestion (should).** Forwarded receipts, e-statements, and bills feed the document vault and transaction matching. Monarch shipped this in Jul 2026. The PRD's OCR vault covers uploads but not email ingestion or automatic matching to transactions.
- **Monte Carlo "chance of success" output (should).** The PRD has scenarios but no stated probability output.
- **Savings opportunity finder (must, low effort).** This builds on the PRD's subscription detection and can be framed as insight only, with no negotiation.
- **Bulk triage UX (should):** card or swipe review, batch categorize, and an activity or audit log of edits.
- **Tax-lot gains/losses with Canadian ACB, superficial-loss flags, and fund look-through (should).** The PRD has cost basis but not explicit ACB-per-security across accounts. That is a distinctly Canadian need.
- **Estate partner (could).** Partnering with a Canadian will provider is a plausible equivalent to Trust & Will. Note that selling a will may conflict with "no product sales"; a records-only version is in scope.

### Gaps
- Could not verify Copilot's late-2026 AI features (AI-generated rules, Amazon item matching details, widgets, Apple Watch) because the App Store page fetch failed.
- Could not fetch Lunch Money's feature page (multi-currency, crypto, API), so its features are unverified here.

## Q2. Credit score monitoring and debt tools in Canada

### Takeaway
Free Equifax or TransUnion scores are commoditized in Canada (Borrowell, Credit Karma CA, KOHO, ClearScore, and the big banks). Users therefore expect to see a credit score in any "CFO" app. Debt payoff planning appears in YNAB (Loan Planner, credit-card interest payoff target) and Rocket Money (credit report alerts).

### Cited Findings
- Borrowell: free Equifax score and full report, updated weekly, with monitoring alerts. It uses soft checks only. Rent Advantage reports rent, including up to 24 months of past payments. Credit Karma CA: free TransUnion score and report, weekly. KOHO: Equifax score, monthly, some features on paid plans. ClearScore: Equifax score, monthly. Big banks (RBC, Scotiabank, CIBC, BMO): some offer free scores, often monthly and with fewer alerts. Source is a Borrowell blog, so the comparison may be biased. — [Borrowell blog](https://borrowell.com/blog/best-credit-score-app-canada)
- Rocket Money Premium includes credit report access and alerts about score-affecting events. Bill negotiation costs 35–60% of first-year savings and is now in Premium+ ($15/mo). The review's own pricing and tier statements conflict. The review does not mention Canadian availability. — [Penny Hoarder Rocket Money review](https://www.thepennyhoarder.com/budgeting/rocket-money-review/)
- YNAB added credit-card interest categorization with a payoff target (Oct 2026). — [YNAB Up Next](https://www.ynab.com/up-next)

### Inferences
- **Credit score and report view (should, via partnership or user-uploaded report).** Direct bureau integration in Canada is commercially gated (Equifax/TransUnion contracts). Two cheaper routes for launch: (a) let users import or OCR their free Borrowell or Credit Karma report, or (b) read-only display through a partner. Monitoring alerts (new inquiry, new account) also feed fraud detection.
- **Debt payoff planner, avalanche/snowball (must).** It is cheap to build on the existing loans data and scenario simulator, it is a well-established feature (YNAB Loan Planner), and it stays within scope because it plans payments without moving money.
- **Bill negotiation (exclude, or "could" as insight-only).** It requires acting on the user's behalf, which conflicts with the PRD's out-of-scope rules. An alternative: show "your rate is above typical for your provider" plus a negotiation script.

### Gaps
- No Canadian-specific evidence found on how much users value a credit score inside an aggregator app compared with standalone apps.

## Q3. What users ask for on feature-request boards and Reddit

### Takeaway
Monarch's public complaints and requests centre on connection reliability (Apple Card, Fidelity, TIAA, inverted transactions), reporting flexibility (balance-over-time reports, subcategory visibility in group budgets), nested tags, Amazon sync, and bill-sync suggestions. Reliability and reporting depth matter more to users than novel features.

### Cited Findings
- Recent r/MonarchMoney threads (from a mirror page, with no vote counts):
  - Requests: "Report of account balance over time", "Nested tags", "Recurring tab & Bill Sync suggestions", "Budget by Group but want to see expenses of the category", "clean up hidden transactions", and an itemized receipt-scanning idea.
  - Complaints: Apple Card not syncing or not showing, TIAA disconnects, unable to connect Fidelity Roth IRA, "15 months later I still have inverted transactions", a paid-off loan still showing a balance, mobile logouts, Amazon/Monarch sync.
  — [r/MonarchMoney via mirror](https://axebps-redlib.hf.space/r/MonarchMoney/hot)
- Simplifi has an active community board tagged "feature-request" (many pages). Contents were not reviewed. — [Simplifi community](https://community.simplifimoney.com/discussions/tagged/Feature-Request/p10)

### Inferences
- **Connection health dashboard (must).** Show per-institution sync status, last refresh, a one-tap repair flow, and an explanation of stale balances. Connection failures are the dominant complaint.
- **Flexible custom reports (must):** balance-over-time, treemap, Sankey, and drill-down from groups to subcategories. The PRD lists net worth and ratios but no ad hoc report builder.
- **Hierarchical tags and categories (should).**
- **Item-level splitting of Amazon and other retailer orders (should, Canada).** This can be done through email-forwarded order confirmations, since the Amazon.ca API is not available.

### Gaps
- Could not access Monarch's, Copilot's, or Lunch Money's own feature-request boards with vote counts. The Reddit data is a single snapshot without votes.

## Q4. Canada-specific market and behaviour evidence

### Takeaway
The Canadian budgeting-app shortlist (CPABC, Jan 2026) is Goodbudget, YNAB, Monarch, Fudget, KOHO, and spreadsheets. Envelope and zero-based methods (Goodbudget, YNAB) and manual or privacy-first options (Fudget, spreadsheets) are mainstream choices. FCAC data shows young Canadians rely on informal advice, and FCAC flags AI advice and fraud as emerging risks.

### Cited Findings
- CPABC (Jan 27 2026), prices in CAD:
  - Goodbudget: envelope budgeting shared with family; $13.84/mo.
  - YNAB: zero-based; $20.80/mo or $151.25/yr.
  - Monarch: $20.80/mo or $138.75/yr; includes manual real estate.
  - Fudget: manual, no bank sync.
  - KOHO: prepaid card with RoundUps; Extra plan $18/mo.
  - Spreadsheets: CPABC notes that avoiding bank linking helps privacy.
  — [CPABC](https://www.bccpa.ca/news-events/cpabc-newsroom/2026/january/top-budgeting-apps-for-canadians-in-2026/)
- FCAC 2024 Canadian Financial Capability Survey (nearly 8,000 respondents):
  - 35% of Canadians sought financial advice in the past 12 months, and 76% of those got free advice.
  - Among 18–34-year-olds: 57% used family or friends, 18% social media, and only 20% a professional advisor.
  - Lower-income Canadians, people with less education, and people with disabilities were least likely to seek advice.
  - FCAC flags AI-driven advice, finfluencers, and fraud as emerging risks.
  — [FCAC news release, Nov 2025](https://www.canada.ca/en/financial-consumer-agency/news/2025/11/survey-findings-offer-glimpse-into-how-canadians-seek-financial-advice.html)
- FCAC runs longitudinal research showing that budgeting via mobile technology can sustain behaviour change. Title only; content not read. — [FCAC budgeting longitudinal study](https://www.canada.ca/en/financial-consumer-agency/programs/research/financial-education-budgeting-mobile-technology-follow-up-study.html)

### Inferences
- **Zero-based / envelope budgeting mode (should).** The PRD has period and event budgets but no "give every dollar a job" mode. YNAB and Goodbudget are top Canadian recommendations.
- **Privacy-first options (should):** manual-only or local-first mode, no ads and no data sale (Copilot markets this), and explicit data export. These address the privacy-minded segment CPABC identifies.
- **Explainability and fraud/scam guardrails (must).** FCAC flags both AI advice and fraud. Credible responses are transaction-level scam and anomaly alerts (unusual merchant, duplicate charge, card testing) and clear "this is not advice" boundaries.
- **Accountant or advisor read-only sharing (should).** Only 20% of young Canadians use professional advisors, but Monarch's advisor-sponsored channel shows a B2B2C path. Read-only, time-boxed share links for accountants at tax time fit the scope.

### Gaps
- No found Canadian survey data on specific app feature demand (for example, the share wanting credit scores or contribution-room tracking). The full FCAC Spotlight report was not read.
- J.D. Power and Cornerstone surveys were not reached within the tool budget.

## Q5. Candidate missing-feature catalog (consolidated)

### Takeaway
The consolidated catalog is below. Items marked [evidence] are backed by a cited source in Q1–Q4. Items marked [unverified] are drawn from the task's question list and general domain knowledge, without a source in this research. Treat them as hypotheses to validate.

### Cited Findings
(Evidence for each [evidence] item appears in Q1–Q4. Repeated here with sources.)

| # | Feature | Competitors (cited) | Priority (Canada-first) |
|---|---|---|---|
| 1 | Connection health and repair center | Implied by Monarch user complaints — [Reddit](https://axebps-redlib.hf.space/r/MonarchMoney/hot) | Must [evidence] |
| 2 | Debt payoff planner (avalanche/snowball, interest category, payoff target) | YNAB Loan Planner and CC interest — [YNAB](https://www.ynab.com/up-next) | Must [evidence] |
| 3 | Custom reports: balance-over-time, treemap, Sankey, cash-flow trends | Monarch Reports/treemap — [Monarch](https://monarch.com/whats-new); Copilot Cash Flow — [Copilot](https://www.copilot.money/dispatch/cash-flow) | Must [evidence] |
| 4 | Savings opportunity finder (insight only) | Monarch "Savings Found for You" — [Monarch](https://monarch.com/whats-new) | Must [evidence] |
| 5 | Read-only MCP / API for external AI assistants | Monarch MCP, YNAB MCP — [Monarch](https://monarch.com/whats-new), [YNAB](https://www.ynab.com/up-next) | Should [evidence] |
| 6 | Email forwarding of receipts, bills, and orders, with auto-matching to transactions | Monarch email forwarding and receipt scanning — [Monarch](https://monarch.com/whats-new) | Should [evidence] |
| 7 | Plan "chance of success" (Monte Carlo) | Monarch — [Monarch](https://monarch.com/whats-new) | Should [evidence] |
| 8 | Business / side-hustle separation | Monarch Plus — [Monarch Help](https://help.monarch.com/hc/en-us/articles/48349699981972-Monarch-Plus-Tier) | Should [evidence] |
| 9 | Tax-lot gains/losses and fund look-through (Canadian ACB) | Monarch Plus (Morningstar) — [Monarch Help](https://help.monarch.com/hc/en-us/articles/48349699981972-Monarch-Plus-Tier) | Should [evidence] |
| 10 | Credit score and report view or monitoring | Borrowell, Credit Karma CA, KOHO, ClearScore, banks — [Borrowell](https://borrowell.com/blog/best-credit-score-app-canada); Rocket Money — [Penny Hoarder](https://www.thepennyhoarder.com/budgeting/rocket-money-review/) | Should [evidence] |
| 11 | Zero-based / envelope budgeting mode | YNAB, Goodbudget — [CPABC](https://www.bccpa.ca/news-events/cpabc-newsroom/2026/january/top-budgeting-apps-for-canadians-in-2026/) | Should [evidence] |
| 12 | Bulk triage UX (swipe review, batch categorize) and edit activity log | YNAB Card Mode and batch filters; Monarch activity log — [YNAB](https://www.ynab.com/up-next), [Monarch](https://monarch.com/whats-new) | Should [evidence] |
| 13 | Variable-income / pay-cycle budgeting | Copilot variable income — [9to5Mac](https://9to5mac.com/2026/01/01/copilot-money-brings-clarity-to-your-finances-now-on-the-web/) | Should [evidence] |
| 14 | Apple Card / FinanceKit, Venmo, and Amazon custom connectors | Copilot — [9to5Mac](https://9to5mac.com/2026/01/01/copilot-money-brings-clarity-to-your-finances-now-on-the-web/) | Could for Canada (Apple Card is US-only, an inference) [evidence] |
| 15 | Estate / will records and beneficiary tracking | Monarch Plus with Trust & Will — [Monarch Help](https://help.monarch.com/hc/en-us/articles/48349699981972-Monarch-Plus-Tier) | Could (records only, given the no-product-sales rule) [evidence] |
| 16 | Advisor / accountant read-only access | Monarch advisor sponsorship — [Monarch Help](https://help.monarch.com/hc/en-us/articles/48349699981972-Monarch-Plus-Tier) | Should [evidence] |
| 17 | Privacy-first positioning (no ads, no data sale, manual/local mode) | Copilot; Fudget/spreadsheets — [9to5Mac](https://9to5mac.com/2026/01/01/copilot-money-brings-clarity-to-your-finances-now-on-the-web/), [CPABC](https://www.bccpa.ca/news-events/cpabc-newsroom/2026/january/top-budgeting-apps-for-canadians-in-2026/) | Should [evidence] |
| 18 | AI assistant personality / tone settings | Copilot "Personalities" — [Copilot](https://www.copilot.money/dispatch/cash-flow) | Could [evidence] |
| 19 | Demo mode / sample data for onboarding | Monarch — [Monarch](https://monarch.com/whats-new) | Could [evidence] |
| 20 | Contribution room tracking (RRSP/TFSA/FHSA) and over-contribution alerts | Not verified | Must [unverified]. Check whether the PRD's "Canadian tax intelligence" already covers it |
| 21 | CRA My Account notice / NOA ingestion | Not verified | Should [unverified] |
| 22 | Cash-flow calendar (upcoming bills and paydays, low-balance forecast) | Not verified (Copilot shows upcoming recurrings on its dashboard — [9to5Mac](https://9to5mac.com/2026/01/01/copilot-money-brings-clarity-to-your-finances-now-on-the-web/)) | Must [partially evidenced] |
| 23 | Weekly / monthly AI digest | Not verified | Must [unverified]; low cost given the PRD's proactive notifications |
| 24 | AI-generated categorization rules from user corrections | Not verified | Should [unverified] |
| 25 | Insurance policy tracking (renewals, coverage gaps) | Not verified | Should [unverified] |
| 26 | Emergency / legacy access (trusted contact, dead-man switch) | Not verified | Could [unverified] |
| 27 | Employer equity (RSU/ESPP/options) with vesting and tax | Monarch "equity tracking" in Dec 2025 release — [Monarch](https://www.monarch.com/whats-new?p=2) | Should [evidence] |
| 28 | Crypto and alternative assets (vehicle values, collectibles) | Not verified | Could [unverified] |
| 29 | Multi-currency / FX (USD accounts, snowbirds, US property) | Not verified (Lunch Money page not fetched) | Should for Canada [unverified] |
| 30 | Fraud / scam anomaly alerts | FCAC flags fraud as an emerging risk — [FCAC](https://www.canada.ca/en/financial-consumer-agency/news/2025/11/survey-findings-offer-glimpse-into-how-canadians-seek-financial-advice.html) | Must [partially evidenced] |
| 31 | Widgets, Apple Watch, Wear OS | Not verified | Could [unverified] |
| 32 | Gamification / streaks | Not verified | Could [unverified] |
| 33 | Refund / price-drop / return-window tracking | Not verified | Could [unverified] |
| 34 | Loyalty / travel points as assets (Aeroplan, Scene+, PC Optimum) | Not verified | Could [unverified]; strong Canadian angle |
| 35 | Kids' accounts / allowance / RESP tracking | Not verified | Could [unverified]. RESP fits Canada |
| 36 | Rent reporting / credit-building insights | Borrowell Rent Advantage — [Borrowell](https://borrowell.com/blog/best-credit-score-app-canada) | Could (partner referral may breach the no-product-sales rule) [evidence] |
| 37 | Bill negotiation / subscription cancellation | Rocket Money — [Penny Hoarder](https://www.thepennyhoarder.com/budgeting/rocket-money-review/) | Exclude (acting on the user's behalf is out of scope) or insight-only |

### Inferences
- The highest-leverage gaps for a Canada-first launch are #1, #2, #3, #4, #20, #22, #23, and #30. They reuse data the PRD already ingests, need no money movement, and address the top complaints (sync reliability, reporting) and the risks FCAC flags.
- AI interoperability (#5) is a fast-moving 2026 trend. Monarch and YNAB both shipped it within roughly a month of each other.

### Gaps
- Items marked [unverified] need competitor confirmation, especially:
  - contribution-room tracking in Canadian apps (Wealthica, Hardbacon, bank apps);
  - multi-currency (Lunch Money, Wealthica);
  - widgets and Apple Watch (Copilot, Monarch);
  - weekly digests (Monarch, Copilot);
  - AI-generated rules.
- No J.D. Power, Cornerstone, or App Store review-mining data was gathered, so the user-demand evidence for most items is thin.
