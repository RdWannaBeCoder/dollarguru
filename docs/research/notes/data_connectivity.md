# Financial Data Connectivity Options for "Personal CFO" (Canada-first, then US), as of Dec 2026

Note on method: ~30 search/fetch calls. Many search results returned only titles. Where a fact depends on a vendor's own marketing page, it is flagged. Several sub-questions (MX, Akoya, Inverite, Quiltt pricing, GIC rate feeds, FX/securities pricing APIs, HouseSigma/Wahi APIs, Wallet order tracking) were not researched in depth and are listed under Gaps.

## 1. Canadian open banking (Consumer-Driven Banking framework): status, timelines, accreditation, screen scraping

### Takeaway
Canada's framework is legislated but not live. Statutes are complete: the CDB Act was enacted June 2024, and Bill C-15 got Royal Assent in March 2026. The Bank of Canada is the overseer. Draft regulations were pre-published June 27, 2026. FDX was designated as the technical standard body in November 2026. But final regulations, accreditation of third parties, and go-live dates are not yet set. Screen scraping is legally prohibited in principle, but that prohibition is not yet in force. In 2026–2027, a Canada-first app still has to rely on aggregators that use a mix of scraping and bilateral bank APIs.

### Cited Findings
- The Consumer-Driven Banking Act was enacted June 20, 2024, in Bill C-69 (Budget 2024 implementation). Bill C-15 received Royal Assent March 26, 2026, completing the legislative framework. — [Open Banking Tracker – Canada](https://www.openbankingtracker.com/country/canada)
- Budget 2025 (November 4, 2025) named the Bank of Canada to oversee the framework. The Bank accredits third parties, supervises participants and keeps a public registry. — [Open Banking Tracker – Canada](https://www.openbankingtracker.com/country/canada). Flinks also says the Bank of Canada replaces FCAC as the overseer. — [Flinks blog](https://www.flinks.com/blog/open-banking-canada-2026-launch-fintech-institutions). For background on FCAC's earlier role, see the [FCAC Senate briefing, May 2024](https://www.canada.ca/en/financial-consumer-agency/corporate/transparency/briefing-packages-parliamentary-committee-appearances/standing-committee-finance-may-28-2024/fcac-role-consumer-driven-banking-framework.html).
- On March 5, 2026, a Bank of Canada payments head said no launch date had been committed. — [Open Banking Tracker – Canada](https://www.openbankingtracker.com/country/canada)
- Proposed regulations were pre-published in Canada Gazette Part I on June 27, 2026, with a 60-day comment period (closing August 26, 2026). Phase 1 is read-only (balances, transactions, account details). Payment initiation comes later. — [Open Banking Tracker](https://www.openbankingtracker.com/country/canada); [Flinks blog](https://www.flinks.com/blog/open-banking-canada-2026-launch-fintech-institutions)
- Phase 1 read access is to be phased by account type: deposit and payment accounts first, then lending, then investment accounts. The full framework is expected within about one year of final publication. Budget 2025 targeted Phase 2 (write/payments) for mid-2027, contingent on the Real-Time Rail, but the June 2026 draft does not restate that date. — [Flinks blog](https://www.flinks.com/blog/open-banking-canada-2026-launch-fintech-institutions)
- On November 13, 2026, the Minister of Finance designated FDX (through a new FDX Canada Council) as the technical standards body and OBSI as the external complaints body. The designation orders were published November 21, 2026. — [Open Banking Tracker – Canada](https://www.openbankingtracker.com/country/canada). (Flinks' earlier post says the standards body was "not yet named". That post predates this designation.)
- Mandatory participants are large banks above a retail-volume threshold, expected to be the Big Six. Credit unions and smaller institutions may opt in. — [Open Banking Tracker](https://www.openbankingtracker.com/country/canada); [Flinks blog](https://www.flinks.com/blog/open-banking-canada-2026-launch-fintech-institutions)
- Accreditation:
  - Third parties must be accredited by the Bank of Canada.
  - If consent, authentication or data movement is outsourced, it must go through an accredited third-party service provider (ATPSP).
  - Payment service providers registered under the Retail Payment Activities Act get a streamlined pathway.
  - Detailed ATPSP criteria are expected in follow-up guidance.
  - "Common rules and assessment fees" will follow, with no amounts published.
  - Penalties are up to $1M for individuals and $10M for entities.
  - Source: [Flinks blog](https://www.flinks.com/blog/open-banking-canada-2026-launch-fintech-institutions)
- Liability split: the requesting party must obtain consent and receive data securely. The data provider must authenticate the consumer (including MFA) and transmit data securely. — [Flinks blog](https://www.flinks.com/blog/open-banking-canada-2026-launch-fintech-institutions)
- Screen scraping: the Act prohibits it, but the prohibition takes effect only after further consultation, so scraping remains permitted during the initial rollout. — [Flinks blog](https://www.flinks.com/blog/open-banking-canada-2026-launch-fintech-institutions). Open Banking Tracker notes there is no regulated alternative yet. — [Open Banking Tracker](https://www.openbankingtracker.com/country/canada)
- Next steps: final regulations, then third-party accreditation, then go-live by product. No dates are set as of November 23, 2026. — [Open Banking Tracker](https://www.openbankingtracker.com/country/canada)

### Inferences
- Realistic earliest regulated read access for deposit accounts is likely 2027. Investment accounts (Wealthsimple, Questrade, bank brokerages) come last in the phasing, so a Canada-first net-worth app should not count on regulated investment-data access before roughly 2028.
- Direct accreditation would add a regulatory and security-compliance workstream that is probably unrealistic for an early-stage consumer app. Using an aggregator that becomes an accredited entity or ATPSP is the likely path. This is the key "buy, don't build" argument for the data layer.
- The phase-in of the scraping ban is a medium-term risk for any credential-based connections, which matters most for credit unions and smaller brokerages that are not mandatory participants.

### Gaps
- Exact accreditation criteria (security standards, insurance, capital) for fintechs are not yet published.
- No source found giving a firm Phase 1 go-live date.
- The amounts of assessment fees for accredited participants have not been disclosed.
- No primary Department of Finance or Bank of Canada page was fetched. Findings rely on Open Banking Tracker and Flinks, both secondary sources.

## 2. Aggregators covering Canada and US: coverage, pricing, reliability

### Takeaway
Canadian coverage options are Flinks (Canada-native, strongest for banks and credit unions), Plaid (direct API deals with TD and RBC, weaker on investments), MX and Finicity (used as fallbacks by US PFM apps), Wealthica (Canadian investment and brokerage specialist, names Wealthsimple and Questrade), and SnapTrade (brokerage connectivity with public pricing). Public pricing is scarce: SnapTrade publishes rates, Flinks figures come from a third party, and Plaid's are by sales contract. Reliability complaints concentrate on RBC, Wealthsimple, Questrade and Desjardins connections.

### Cited Findings
**Flinks**
- Flinks claims coverage of all major Canadian banks and credit unions. A competitor page cites about 15,000+ North American institutions. — [SnapTrade "Flinks vs Plaid"](https://snaptrade.com/blogs/flinks-vs-plaid) (competitor marketing)
- Flinks' help centre publishes CA and US banking-coverage spreadsheets (files dated 2026-11-13) and points to the /Institutions API for live coverage. It gives no investment, GIC or mortgage detail. — [Flinks Coverage (CA and US)](https://help.flinks.com/support/solutions/articles/43000735785-flinks-coverage-ca-and-us-)
- Reported pricing: about $0.20 per API connection (Connect) and $0.25 per connection (Enrich), on one-year terms, with no free tier beyond sandbox. — [SnapTrade "Flinks vs Plaid"](https://snaptrade.com/blogs/flinks-vs-plaid) (third-party claim, unverified with Flinks)

**Plaid (Canada)**
- TD signed a North American (Canada and US) API data-access agreement with Plaid. TD already had similar deals with Finicity and Envestnet | Yodlee. — [Finextra](https://finextra.com/newsarticle/43447/td-inks-data-access-deal-with-plaid). A deal titled "RBC connects with Plaid" is also reported. — [Finextra](https://www.finextra.com/pressarticle/93056/rbc-connects-with-plaid) (not fetched)
- Plaid cites over 12,000 institutions across the US, Canada and Europe. It offers a free plan with 200 live API calls per product, and custom pricing via sales. — [SnapTrade](https://snaptrade.com/blogs/flinks-vs-plaid)
- A Wealthica comparison claims Plaid is strong for major Canadian banks but weaker for investments: boutique brokerages often error, and data often lacks cost basis and book value. Investment connections are in premium pricing tiers. — [Wealthica blog](https://wealthica.com/blog/plaid-vs-wealthica/) (competitor marketing)

**Wealthica**
- Wealthica claims 150+ Canadian institutions including Questrade and Wealthsimple, with position-level data (ticker, quantity, valuation, historical performance). It has no free tier and publishes no figures. — [Wealthica blog](https://wealthica.com/blog/plaid-vs-wealthica/) (vendor marketing)

**SnapTrade (brokerages)**
- Pricing:
  - Build: free.
  - Launch: $100/month including the first 100 connected users, then $1/user/month.
  - Manual sync: $0.05 per connection per sync.
  - Real-time: +$2 per connected user per month.
  - Source: [SnapTrade](https://snaptrade.com/blogs/flinks-vs-plaid)
- Coverage named: Fidelity, E*TRADE, Interactive Brokers, Robinhood, Webull, Public, Trading 212, Degiro ("20+" or "35+" brokerages). It claims over 95% connection success. Wealthsimple and Questrade are not named on that page. — [SnapTrade](https://snaptrade.com/blogs/flinks-vs-plaid)

**Yodlee**
- Envestnet completed the sale of Yodlee to private-equity firm STG (press release dated September 2, 2025). — [Envestnet press release](https://newsroom.envestnet.com/2025-09-02-ENVESTNET%2C-INC-COMPLETES-SALE-OF-YODLEE%2C-INC-TO-STG); [Banking Dive](https://www.bankingdive.com/news/envestnet-sells-yodlee-stg-private-equity/752168/)

**Reliability evidence (Monarch Money connection-status page)**
- RBC Canada via Plaid: a September 2025 break caused by RBC changes, still unresolved. The only workarounds are disabling MFA or re-entering credentials before each sync.
- RBC via Finicity: transactions appeared inverted (November 2024).
- TD Canada Trust via Plaid: an August 2025 outage, resolved.
- Wealthsimple via Plaid: inverted transactions in August 2025, resolved. Wealthsimple and Questrade via MX: connection problems in March 2024.
- Rogers Bank via MX: blocked by captcha (September 2025).
- National Bank via Plaid: no loan or liability accounts.
- Desjardins via Plaid: transactions returned in USD (November 2025).
- Source for all of the above: [Monarch help centre](https://help.monarch.com/hc/en-us/articles/21805499595156)
- Monarch routes Canadian institutions across Plaid, Finicity and MX, offering fallbacks per institution. — [Monarch help centre](https://help.monarch.com/hc/en-us/articles/21805499595156)

### Inferences
- No single aggregator reliably covers Canadian banks, credit unions and brokerages. A multi-aggregator abstraction (for example Flinks or Plaid for banks plus SnapTrade or Wealthica for brokerages), as Monarch does, is the realistic architecture. Building that routing and normalisation layer is the main "build" piece. The connections themselves should be bought.
- Indicative unit economics: per-connection fees of about $0.20–0.25 (Flinks, unverified) and $1–3 per user per month for brokerage sync (SnapTrade) imply a data-layer cost of a few dollars per active user per month. That needs to fit within subscription pricing.
- GICs and mortgages are poorly covered by any aggregator in the sources found. Expect manual entry or document upload for these.

### Gaps
- No verified data on MX, Finicity/Mastercard, Akoya, Inverite or Quiltt Canadian coverage or pricing. (Akoya is US-only per general knowledge; unverified here.)
- No primary Plaid pricing figures. No confirmation of Wealthsimple or Questrade support via Flinks or SnapTrade.
- No independent uptime or success-rate statistics.
- Yodlee's product and Canada strategy after the sale was not researched.

## 3. US: CFPB Section 1033 status and bank data-access fees

### Takeaway
The October 2024 Section 1033 rule is codified but enjoined by a Kentucky federal court. The CFPB is rewriting it: an ANPR was issued in August 2025, and an NPRM was sent to OIRA on August 6, 2026, but as of the latest sources had not been published. The rewrite is expected (not confirmed) to allow data-access fees. Meanwhile, JPMorgan has already signed fee-bearing contracts with Plaid, Yodlee, Morningstar and Akoya. US data-access costs are rising and the rules remain unsettled.

### Cited Findings
- The litigation was brought by the Bank Policy Institute, Kentucky Bankers Association and Forcht Bank in the Eastern District of Kentucky. Key dates:
  - May 23, 2025: the CFPB told the court it viewed the rule as unlawful.
  - July 29, 2025: the CFPB sought a stay pending new rulemaking, which was granted.
  - About October 29, 2025: a preliminary injunction barred enforcement until reconsideration ends.
  - Tiered compliance dates (April 1, 2026–2030) are effectively suspended.
  - Source: [Open Banking Tracker – 1033 status](https://www.openbankingtracker.com/guides/section-1033-status)
- The August 22, 2025 ANPR reopened four areas: authorized third parties, data security, data privacy, and whether data providers may charge fees. — [Open Banking Tracker](https://www.openbankingtracker.com/guides/section-1033-status); [CFPB ANPR PDF](https://files.consumerfinance.gov/f/documents/cfpb_personal-financial-data-rights-reconsideration_anpr_2025-08.pdf)
- On August 6, 2026, the CFPB sent the NPRM "Personal Financial Data Rights Reconsideration" to OIRA. Its substance is unpublished. — [Consumer Finance Monitor (Ballard Spahr)](https://www.consumerfinancemonitor.com/2026/08/06/cfpb-sends-new-section-1033-open-banking-proposal-to-oira-for-review/)
- Analysts expect the rewrite to allow some data-access fees and possibly a stricter "authorized representative" (fiduciary-like) standard. They estimate publication in late 2026 or early 2027 and a final rule in mid-to-late 2027. All of this is speculative. — [RiskTemplate analysis, Sept 2026](https://risktemplate.com/blog/2026-09-28-cfpb-section-1033-rewrite-data-access-fees-open-banking-fintech-2026/)
- JPMorgan fees: Plaid agreed to pay JPMorgan for data (September 2025). — [Bloomberg](https://www.bloomberg.com/news/articles/2025-09-15/plaid-to-pay-jpmorgan-for-customer-data-amid-open-banking-feud). By November 2025, JPMorgan had updated contracts with Plaid, Yodlee, Morningstar and Akoya, which account for more than 95% of data requests to its systems. — [eMarketer](https://www.emarketer.com/content/jpmorgan-open-banking-fees-plaid-yodlee-morningstar)
- Fee amounts are undisclosed. Fees reportedly vary by use case and scale with volume. CNBC speculated the cost to Plaid could reach $300M per year, which Plaid reportedly absorbs. — [eMarketer](https://www.emarketer.com/content/jpmorgan-open-banking-fees-plaid-yodlee-morningstar)

### Inferences
- For the US expansion, aggregator prices may rise as bank fees get passed through. PFM (personal financial management) use cases, as opposed to lending or payments, may be priced differently by banks. Budget for higher US per-user data costs than in Canada.
- Regulatory uncertainty argues for buying, not building, US connectivity. Direct bank integrations are not viable for a startup.

### Gaps
- No confirmed publication of the NPRM in the Federal Register as of the sources reviewed (latest: September 2026 analysis). Verify before finalising.
- Exact JPMorgan fee levels and whether PFM apps are charged differently are unknown.

## 4. Apple FinanceKit and Wallet

### Takeaway
FinanceKit is available only in the US (Apple Card, Apple Cash, Savings) and the UK (open-banking data from major UK banks). It is not available in Canada, so it offers no help for a Canada-first launch. It is a possible free supplement for US iOS users.

### Cited Findings
- FinanceKit countries: US (iOS 17.4+) and UK (iOS 18.4+). Canada is not mentioned. — [Apple Developer – FinanceKit](https://developer.apple.com/financekit)
- US data: Apple Card (excluding Family participants), Apple Cash and Savings. UK data: open-banking data from Barclays, HSBC, Lloyds, Monzo, Nationwide, NatWest, Santander and others. — [Apple Developer](https://developer.apple.com/financekit)
- Entitlement requirements:
  - An entitlement request is granted per bundle ID.
  - The app must be in the Finance category and distributed in the US or UK App Store.
  - It must offer financial management tools (net worth, spending trends, budgeting).
  - Apps offering financial products must allow them to be connected to Wallet.
  - Source: [Apple Developer](https://developer.apple.com/financekit)

### Inferences
- FinanceKit is a "free integration" only for US iOS users, and only for Apple Card/Cash/Savings. Treat it as a later-phase nice-to-have.

### Gaps
- Wallet order tracking (FinanceKit orders and email order import) was not covered in the fetched page. Not researched.

## 5. Alternative asset data: property valuation, securities, FX, GIC rates, credit scores

### Takeaway
Canadian property AVMs exist, notably Teranet, but are sold to lenders through account managers with no public API pricing. Credit-score display in Canada runs through bilateral bureau partnerships (for example Borrowell–Equifax). There is no self-serve credit API. Securities, FX and GIC-rate sources were not verified in this pass.

### Cited Findings
- Teranet's AVM gives current market estimates for residential properties across Canada, from its national property database. It targets financial institutions and lending. A "Home Value Range" product reaches homeowners via portals or lender sites. Pricing is through an account manager; no API is mentioned. Accuracy: more than 80% of properties nationally and more than 90% in urban centres fall within its stated accuracy band. — [Teranet AVM](https://www.teranet.ca/financial-solutions/dataconnect/avm/)
- Teranet also co-offers ValueProtect AVM with FNF Canada. — [Teranet ValueProtect](https://www.teranet.ca/financial-solutions/valueprotect-avm/) (not fetched in detail)
- Borrowell–Equifax Canada partnership (June 20, 2016): free Equifax credit score (Equifax Risk Score, educational), updated every three months, monetised through product offers. — [Borrowell](https://borrowell.com/blog/borrowell-equifax-partner-credit-scores-for-free/)
- Equifax Canada's partnerships page lists no self-serve fintech score-display program, only sales contact. — [Equifax Canada](https://equifax.ca/about-equifax/partnerships)

### Inferences
- Home value: for a consumer app, the likely options are manual entry plus an index adjustment, or a negotiated Teranet or other AVM deal. Requiring a lender relationship is a barrier. HouseSigma and Wahi are consumer portals; no evidence was found that they offer public APIs.
- Credit score: a bureau partnership would require a negotiated commercial deal and likely compliance obligations. Defer, or let users upload or enter scores.
- FX (from general knowledge, unverified here): the Bank of Canada publishes daily exchange rates via its Valet API at no cost. Confirm before relying on this.

### Gaps
- No verified sources on HouseSigma, Wahi or other APIs, Canadian securities pricing APIs (TSX coverage, costs), GIC rate aggregation sources, the Bank of Canada Valet FX API, or TransUnion Canada partner programs.

## 6. Receipt/document OCR and email-receipt parsing

### Takeaway
Receipt OCR is cheap and commoditised. AWS Textract AnalyzeExpense costs about $0.01 per page, and Veryfi about $0.08 per receipt with 100 free documents per month. Mindee uses subscription credits. This should be bought, not built. LLM-based extraction is a further alternative.

### Cited Findings
- AWS Textract: Detect Document Text costs $0.0015 per page (first 1M pages per month), then $0.0006. AnalyzeExpense costs $0.01 per page. New customers get a 3-month free tier of 1,000 pages per month. — [Rework OCR API comparison 2026](https://resources.rework.com/tools/ai-data-infra/best-ocr-apis-2026)
- Google Cloud Vision text detection is $1.50 per 1,000 units, falling to $0.60 above 5M. Azure Read is $1.50 per 1,000 pages. Receipt-specific Google and Azure prices were not given. — [Rework](https://resources.rework.com/tools/ai-data-infra/best-ocr-apis-2026)
- Mindee: Starter is 44/month and Pro 116/month (currency unspecified), credit-based, with a 14-day trial only. — [Rework](https://resources.rework.com/tools/ai-data-infra/best-ocr-apis-2026)
- Veryfi: receipts $0.08, invoices $0.16, bank statements $0.25 per document on Starter ($500/month in credits). Free plan covers up to 100 documents per month. — [Rework](https://resources.rework.com/tools/ai-data-infra/best-ocr-apis-2026)

### Inferences
- At consumer volumes (for example 20 receipts per user per month), the cost is roughly $0.20 per user per month on Textract and about $1.60 on Veryfi.

### Gaps
- Email-receipt parsing APIs (Gmail or Outlook inbox parsing services) were not researched.
- Google Document AI and Azure receipt-model prices were not verified.

## 7. Emerging: MCP connectors and agent integrations from financial data providers

### Takeaway
Plaid's MCP server (May 2025) is a developer-dashboard tool (usage, Link conversion, support diagnostics). It does not give access to consumer financial data. Plaid also has a Core Exchange "data partner MCP" docs page. Third-party platforms (Composio, Merge, Truto) wrap Plaid APIs for agents.

### Cited Findings
- Plaid's MCP server (May 1, 2025) serves developers and support teams. Its tools cover usage monitoring, Link conversion analytics and connection diagnostics. Claude "does not have access to consumer financial data". It rolled out first to Claude Enterprise, Team and Max. — [Plaid blog](https://plaid.com/blog/plaid-mcp-ai-assistant-claude/)
- Plaid announced related integrations: an OpenAI integration (May 21, 2025) and an AI development toolkit (June 11, 2025). — [Plaid blog – OpenAI](https://plaid.com/blog/openai-plaid-mcp/); [Plaid AI toolkit](https://plaid.com/en-gb/blog/ai-development-toolkit/) (titles only, not fetched)
- Plaid has a "Data Partner MCP" page under Core Exchange docs. — [Plaid Core Exchange docs](https://plaid.com/core-exchange/docs/data-partner-mcp/) (not fetched)
- Third-party agent connectors for Plaid exist from Composio, Merge and Truto. — [Composio](https://composio.dev/toolkits/plaid); [Merge](https://www.merge.dev/connectors/plaid)

### Inferences
- MCP from data providers is currently a developer-productivity layer, not a consumer data channel. For an AI "Personal CFO", the app would still pull data through standard aggregator APIs and expose it to its own LLM layer, which is a build item.

### Gaps
- Whether Flinks, MX, Finicity or SnapTrade offer MCP servers was not checked.
- "Connect your apps" personal-data platforms were not researched.
