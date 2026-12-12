# Build-from-scratch vs integrate-and-unify: tax filing, regulation and architecture for "Personal CFO" (Canada-first, then US). Notes as of Dec 2026

Scope note: these notes are from a time-boxed pass (about 20 tool calls). Several items in the brief could not be verified with sources in that time. They are listed under Gaps, and some of them carry the researcher's prior knowledge, clearly marked as UNVERIFIED. The report writer should not state UNVERIFIED items as fact without checking them.

## 1. Canadian (and US) tax filing: certification burden, build vs partner

### Takeaway
To file T1 returns electronically, software must pass CRA certification every year. Filing Quebec returns also needs a separate, test-case-based authorization and certification from Revenu Québec. Only about 17 consumer products hold NETFILE certification, which shows how high the barrier is. A real embeddable option now exists in Canada: CloudTax sells a white-label and API product with NETFILE filing. However, it does **not** support Quebec provincial returns, so a "buy" route leaves a Quebec gap. In the US, the embedded-tax vendors (Column Tax, April) are established, and IRS Direct File is gone for 2026. Together these make the US "partner" route the default.

### Cited Findings
**CRA NETFILE / EFILE**
- The CRA certifies third-party tax software **each year**. Certified software can calculate and electronically file a return. The CRA disclaims responsibility for calculation errors caused by software omissions or programming errors. — [CRA: Find certified tax software (NETFILE)](https://www.canada.ca/en/revenue-agency/services/e-services/e-services-individuals/netfile-overview/certified-software-netfile-program.html)
- The 2025 NETFILE-certified list has about 17 providers: AdvTax, Better Tax, CloudTax, EachTax, FastnEasyTax, FutureTax, GenuTax, H&R Block, myTaxExpress, StudioTax, Tax Chopper, TaxFreeway, TaxTron, TurboTax, UFile, Wealthsimple Tax and WebTax4U. Each is offered online, as a download or as a mobile app. Most are also certified for earlier years, back to 2018. — [CRA NETFILE certified list](https://www.canada.ca/en/revenue-agency/services/e-services/e-services-individuals/netfile-overview/certified-software-netfile-program.html)
- The CRA keeps a separate "EFILE certified software for the 2026 EFILE program" list. EFILE is the channel for professional preparers, separate from consumer NETFILE. It lists vendors such as Thomson Reuters, Wolters Kluwer, Xero and CloudTax. — [CRA EFILE certified software](https://www.canada.ca/en/revenue-agency/services/e-services/e-services-businesses/efile-electronic-filers/efile-certified-software-efile-program.html); [CRA EFILE: CloudTax details](https://www.canada.ca/en/revenue-agency/services/e-services/e-services-businesses/efile-electronic-filers/detailed-information-cloudtax.html)
- Auto-fill my return is a CRA service used through certified software, with a separate version for professional preparers. — [CRA Auto-fill My Return](https://www.canada.ca/en/services/taxes/income-tax/personal-income-tax/how-file/tax-software/complete-return/auto-fill.html); [AFR for professional preparers](https://www.canada.ca/auto-fill-my-return)

**Revenu Québec**
- Software developers need **authorization first**: register as a partner, register products in "My Account for partners", build to spec IN-413-V (*Requirements for Computer-Generated Forms: Individuals*), submit test-case results, fix issues, provide hardware and documentation for follow-up tests, and complete any supplemental test cases. **Certification** for online transmission (NetFile Québec) is a second step. It needs an authorization number and repeats the test-case cycle. — [Revenu Québec: Authorization and Certification, Personal Income Tax](https://www.revenuquebec.ca/en/partners/product-developers/fields-of-activity/income-tax-product-developers/personal-income-tax/authorization-and-certification-personal-income-tax/)
- Revenu Québec publishes separate authorized-software lists for individuals and for tax preparers. — [RQ authorized software, individuals](https://www.revenuquebec.ca/en/partners/authorized-products/authorized-software/personal-income-tax-return-individuals/)

**Canadian partner / white-label options**
- **CloudTax API ("Embed Personal Tax")** is aimed at digital banks, credit unions, fintechs, wealth platforms and gig platforms. Users file under the partner's brand while CloudTax runs the CRA-certified engine and submits via NETFILE. Partners can pre-fill forms with their own user data. **Quebec provincial filing is not supported.** It comes in three tiers: affiliate/referral, co-branded low-code (hosted on the partner's subdomain, with optional SSO) and fully embedded (REST API plus SDK, full UI control). Pricing models are a revenue share on filings or upgrades, prepaid filing credits, or a flat platform fee. The page states inconsistent timelines: "5–10 days" in one place and "4–8 weeks" in the FAQ. No prices are published. — [CloudTax API](https://cloudtax.ca/api); [CloudTax API docs](https://cloudtax.readme.io/reference/api)

**US**
- The IRS told states that Direct File "will not be available in Filing Season 2026" and that "no launch date has been set for the future" (email dated Nov 5, 2025). About 296,500 taxpayers used it in 2025. The 2025 tax law directed the IRS to set up a task force on public-private partnerships to replace it. Free File reaches only about 3% of eligible taxpayers. — [Route Fifty](https://www.route-fifty.com/digital-government/2025/11/direct-file-wont-happen-2026-irs-tells-states/409322/)
- Column Tax and April sell embedded tax preparation and filing that partners put inside their own apps. The software pre-fills from customer data and adapts the flow to each user. Challenger banks MoneyLion, Acorns and Moves have partnered with "taxtech" vendors. — [American Banker](https://americanbanker.com/news/fintechs-are-embedding-tax-prep-help-in-their-apps-banks-may-be-next)
- Column Tax partnered with Taxfyle to add full-service (human preparer) filing to its embedded product. — [CPA Practice Advisor](https://www.cpapracticeadvisor.com/2024/10/09/column-tax-and-taxfyle-partner-on-end-to-end/151826); [PR Newswire](https://prnewswire.com/news-releases/taxfyle-and-column-tax-launch-first-ever-full-service-embedded-tax-solution-302265582.html)
- Origin, a US AI-first PFM, offers tax filing "in partnership with April". This is a direct case of a vertical PFM buying the tax engine rather than building it. — [Origin taxes page](https://useorigin.com/products/taxes)

### Inferences
- "Build the T1 engine" means: rules for federal plus 12 provinces and territories, a **separate Quebec TP-1 engine** with its own authorization and certification, annual CRA recertification, Auto-fill my return integration, and multi-year support. Incumbents support back to 2018. This is a permanent annual compliance cycle, not a one-off build. Only about 17 consumer vendors clear it, and many are small single-purpose firms.
- The fastest Canadian path is to embed CloudTax (or another certified engine, if one will license) for the rest of Canada, then handle Quebec in one of three ways: send Quebec users to a third-party product, build a TP-1 module later, or find a second partner. A buy route cannot cover Quebec today.
- The US is clearly "buy": embedded vendors exist, and with Direct File gone, private software is the default channel.
- Owning the tax engine is defensible (high barrier, annual moat), but the cost hits before product-market fit. A hybrid is usually better: own the tax **data model** (slips, carryforwards, RRSP/TFSA room, optimization logic) and rent filing.

### Gaps
- No primary source found for CRA NETFILE developer onboarding: the annual certification window, test suites, fees, limits on returns per account, or the rules for Auto-fill my return API access. The developer materials appear to sit behind CRA's software developer program, not public pages. UNVERIFIED prior knowledge: vendors must recertify every season, CRA software developer contacts and test cycles run in the fall and winter, and NETFILE caps the number of returns filed per software account (EFILE is the route for paid preparers).
- Not confirmed whether Wealthsimple Tax or UFile (Intuit Canada) offer white-label or embeddable APIs. No public API was found. UNVERIFIED: neither is publicly known to offer one.
- No source found for the cost or headcount to build and maintain a Canadian T1 engine.
- US details not verified: IRS MeF Authorized e-file Provider requirements (EFIN application, suitability check), state e-file coverage of Column Tax and April, and TaxAct or TaxSlayer white-label terms.

## 2. Regulation of personalized financial advice and AI recommendations

### Takeaway
In Canada, CSA Staff Notice 11-348 (Dec 2024) adds no new rules. It makes clear that existing registration and suitability duties apply to AI and that AI cannot replace the advising representative. A tool that gives personalized investment recommendations therefore falls inside the registration perimeter (adviser or portfolio manager, or dealer). In the US, Origin shows the opposite strategy: register an RIA and market the AI as "SEC-regulated", which turns compliance into a selling point. The SEC's predictive-analytics conflicts rule was withdrawn in June 2025, so US AI-specific rules are lighter than they were.

### Cited Findings
- CSA Staff Notice 11-348 creates no new legal requirements and clarifies how existing securities law applies to AI. Registrants must disclose AI use if it materially changes their services, keep records, not outsource registrable activities, and manage conflicts. Advisers and dealers using AI need human oversight, explainability and regular testing. The CSA said it would be "challenging" to use AI to manage portfolios autonomously while staying compliant, and that AI cannot replace an advising representative as decision-maker while meeting suitability duties. — [McCarthy Tétrault summary](https://www.mccarthy.ca/en/insights/publications/csas-recent-guidance-ai-capital-markets); [CSA Staff Notice 11-348 (OSC PDF)](https://www.osc.ca/sites/default/files/2024-12/csa_20241205_11-348_artificial-intelligence-systems-capital-markets.pdf); [BCSC 11-348](https://www.bcsc.bc.ca/securities-law/law-and-policy/instruments-and-policies/1-procedure-related-matters/current/11-348)
- The notice was issued Dec 5, 2024 together with a consultation. Comments, for example from PMAC and Canadian consumer advocates, were filed by Mar 31, 2025. — [AMF news](https://lautorite.qc.ca/en/general-public/media-centre/news/fiche-dactualites/canadian-securities-administrators-issue-guidance-and-consult-on-use-of-ai-systems-in-capital-markets); [PMAC comment](https://osc.ca/sites/default/files/2025-04/com_20250331_11-348_pmac.pdf)
- **Ontario title protection:** since Mar 28, 2022, individuals who use the title "Financial Planner" or "Financial Advisor" must hold a credential from an FSRA-approved credentialing body. The rule page covers individuals, not firms or apps. — [FSRA FPTP Rule](https://www.fsrao.ca/regulation/rules/financial-planners-and-advisors-rules/financial-professionals-title-protection-rule)
- FSRA has reviewed the title-protection framework, and FSRA and CIRO have published "Enhancing investor protection in Ontario". — [FSRA framework review](https://www.fsrao.ca/industry/financial-planners-and-financial-advisors/publications/financial-professionals-title-protection-framework-review); [CIRO](https://www.ciro.ca/news-room/publications/enhancing-investor-protection-ontario)
- **SEC:** on June 12, 2025 the SEC withdrew the Aug 2023 proposal on conflicts from broker-dealers' and advisers' use of predictive data analytics, along with 13 other proposals. — [Proskauer](https://www.proskauer.com/alert/sec-withdraws-fourteen-rule-proposals)
- **Origin (US case):** on Sep 9, 2025 Origin launched an AI financial advisor offered through Origin Investment Advisory LLC, an SEC-registered RIA. Advice is non-discretionary and needs a suitability questionnaire first. Outputs are checked against "100+ fiduciary, privacy, and accuracy standards", AI vendors are under zero-retention agreements, and users are encouraged to consult a human planner on major decisions. — [Origin blog](https://useorigin.com/resources/blog/introducing-the-first-sec-regulated-ai-financial-advisor); [BusinessWire](https://www.businesswire.com/news/home/20250909759834/en/Origin-Unveils-First-AI-Financial-Advisor-Regulated-by-the-SEC-Outsmarts-Every-Leading-AI-Model-on-the-CFP-Exam)
- Origin markets the difference between an "AI finance tool" and a "regulated AI financial advisor", which shows that regulatory status is being used for differentiation. — [Origin: tool vs regulated advisor](https://useorigin.com/resources/blog/whats-the-difference-between-an-ai-finance-tool-and-a-regulated-ai-financial-advisor)
- InvestmentNews called Origin's product a low-fee AI "robo-planner". — [InvestmentNews](https://www.investmentnews.com/advisor-tech/origin-debuts-low-fee-ai-robo-planner-that-still-wont-threaten-human-advisors/264739)

### Inferences
- For a Canadian "proactive AI agent", the line falls between general or tax and budgeting guidance and recommendations about specific securities or portfolios. The first can be run as education or information. The second triggers registration and, per 11-348, a human advising representative. The safe early design limits the agent to cash flow, budgeting, tax and account-type mechanics (RRSP, TFSA, FHSA room), and sends security-specific advice to a registered partner (a registered robo-adviser or PM) or a future registered subsidiary.
- In Ontario, avoid calling the app or agent a "financial planner" or "financial advisor". The rule targets individuals, but marketing should still not suggest credentialed status.
- The integrate model helps here: partnering with a registered dealer or PM for investment advice moves the registrable activity to that partner.

### Gaps
- No source found for: CSA robo-advice guidance (for example the 2015 Staff Notice 31-342 on online advisers), CIRO rules for order-execution-only firms versus advice, AMF title rules for "planificateur financier" (Quebec reserves the title for IQPF-certified planners; UNVERIFIED), or insurance-advice licensing triggers.
- How existing Canadian PFMs word "education not advice" disclaimers was not checked.
- SEC 2025–26 exam-priority language on AI was not checked.

## 3. Privacy, security and open banking

### Takeaway
Canada's consumer-driven banking (open banking) framework is now concrete. Draft regulations were published June 27, 2026, the consultation closed Aug 26, 2026, and accreditation starts first, targeted within a year of final regulations. Accreditation is affordable in fees but carries real obligations: Canadian presence, insurance, integrity policy and technical standards. In the near term, the build-or-buy question for connectivity turns into "accredit yourself" versus "use an accredited aggregator".

### Cited Findings
- Draft Consumer-Driven Banking Regulations appeared in Canada Gazette Part I, Vol. 160, No. 26 (June 27, 2026). — [Canada Gazette](https://gazette.gc.ca/rp-pr/p1/2026/2026-06-27/html/reg3-eng.html)
- The 60-day consultation ended Aug 26, 2026. Implementation is staggered, with accreditation first, targeted within one year of final publication in Gazette Part II. Non-bank accreditation requires a place of business in Canada, insurance or an equivalent guarantee, organization and operation information, an integrity and good-character policy for key personnel, and compliance with technical standards. In-scope data covers deposit, payment, investment and lending accounts. Fees: a one-time $2,500 accreditation fee and a flat $10,000 per year for accredited third-party providers. Data holders cannot charge consumers. APIs must be available 99.5% of the time each month, with 24 months of history. Penalties reach $10M for entities. — [DLA Piper, Aug 14, 2026](https://www.dlapiper.com/en-ca/insights/publications/2026/08/preparing-for-open-banking-key-takeaways-from-canadas-draft-consumer-driven-banking-regulations)
- Earlier steps included draft accreditation guidelines and the designation of FDX as the technical standards body and OBSI as the complaints body. — [McCarthy Tétrault](https://www.mccarthy.ca/en/insights/blogs/techlex/canada-s-consumer-driven-banking-framework-advances-draft-accreditation-guidelines-and-fdx-obsi-designations)
- The Bank of Canada has published implementation planning material (May 2026). — [Bank of Canada discussion note](https://www.bankofcanada.ca/wp-content/uploads/2026/06/discussion-note-deliverables-dependencies-may-12-2026.pdf.pdf)
- Osler: "the framework is in place, the work begins now". — [Osler 2026 Legal Outlook](https://www.osler.com/en/insights/reports/2026-osler-legal-outlook/open-banking-in-canada-the-framework-is-in-place-the-work-begins-now/)

### Inferences
- Accreditation costs little in fees ($2,500 plus $10k a year) but requires insurance, governance and FDX compliance. Since investment accounts are in scope, wealth tracking can eventually use regulated APIs instead of screen scraping. Until the framework goes live (realistically 2027 or later), connectivity has to come from commercial aggregators, which favours "buy" for connectivity in the near term.

### Gaps
- Not researched with sources: PIPEDA obligations, Quebec Law 25 specifics (privacy impact assessments before transferring data outside Quebec, privacy-by-default, automated-decision disclosure, penalties up to $25M or 4% of revenue: UNVERIFIED), the status of the proposed CPPA (Bill C-27 died when Parliament was prorogued in Jan 2025: UNVERIFIED; check for any 2026 reintroduction), SOC 2 expectations of aggregator and bank partners, and data residency.
- Whether screen scraping will be banned or phased out under the framework, and the final go-live date, were not confirmed.

## 4. Case studies: vertical build vs aggregation

### Takeaway
The sources gathered point to a market where even well-funded PFMs **partner** for tax and connectivity. Origin uses April for tax and Plaid, MX and Mastercard for data. Tax engines change hands as standalone assets: Credit Karma Tax was divested to Square. The main differentiator these companies build themselves is the advice or AI layer and its regulatory wrapper.

### Cited Findings
- On Nov 25, 2020 the DOJ required Intuit to divest Credit Karma Tax to Square, including its software and IP, as a condition of the $7.1B Credit Karma deal. About 2M people filed federal returns with Credit Karma Tax in 2020, against about 41M with TurboTax. — [DOJ](https://www.justice.gov/opa/pr/justice-department-requires-divestiture-credit-karma-tax-intuit-proceed-acquisition-credit); [FinTech Futures](https://www.fintechfutures.com/m-a/credit-karma-secures-7-1bn-intuit-acquisition-sells-tax-ops-to-square)
- Origin: tax via April, aggregation via Plaid, MX and Mastercard, an in-house multi-agent AI advisor, and its own SEC-registered RIA. — [Origin taxes](https://useorigin.com/products/taxes); [Origin blog](https://useorigin.com/resources/blog/introducing-the-first-sec-regulated-ai-financial-advisor)
- MoneyLion, Acorns and Moves embed third-party tax prep rather than building it. — [American Banker](https://americanbanker.com/news/fintechs-are-embedding-tax-prep-help-in-their-apps-banks-may-be-next)
- In Canada, Wealthsimple Tax is a NETFILE-certified product run inside a wealth and banking platform, a vertical integration example. — [CRA NETFILE list](https://www.canada.ca/en/revenue-agency/services/e-services/e-services-individuals/netfile-overview/certified-software-netfile-program.html)

### Inferences
- The pattern is to build the differentiating intelligence and own the regulated relationship, and to buy commodity rails (aggregation, tax engine, OCR). Wealthsimple is the Canadian counter-example: it owns the tax engine. It got there by acquiring SimpleTax (UNVERIFIED, 2019), not by building from zero.

### Gaps
- Not researched with sources: Mint's shutdown (Intuit closed it in Mar 2024 and moved users to Credit Karma: UNVERIFIED), Monarch and Copilot team sizes and funding, Rocket Money (Truebill, acquired by Rocket Companies for about $1.275B in 2021: UNVERIFIED), the Cash App Taxes outcome, and engineering team sizes or time-to-market for any vertical tax build.

## 5. Connectors and MCP in the AI-agent era, and the recommended hybrid pattern

### Takeaway
The best-documented current architecture (Origin) is a multi-agent LLM layer over aggregated data, with deterministic engines doing the math. That is a hybrid: the intelligence and orchestration are owned, while data, tax and models are rented. Connector-only designs carry partner, ToS and freshness risks. In Canada the regulated open-banking rails are still about a year or more away.

### Cited Findings
- Origin's architecture: multi-agent orchestration that routes queries to specialised agents, and "hybrid reasoning" in which LLMs (Claude 4.1 Opus, GPT, Gemini 2.5 Flash, Perplexity Sonar Pro) interpret scenarios while deterministic engines handle calculations. AI vendors are under zero-retention agreements. — [Origin blog](https://useorigin.com/resources/blog/introducing-the-first-sec-regulated-ai-financial-advisor); [Origin technical overview](https://useorigin.com/resources/blog/technical-overview)
- CloudTax offers a REST API and SDK with consent-based "tax insights" in its top tier. An embedded tax partner can therefore feed verified tax data back into the host app's data model. — [CloudTax API](https://cloudtax.ca/api)
- Under 11-348, registrants using third-party AI need specialised staff, tailored policies and confidentiality safeguards, and must not outsource registrable activities. — [McCarthy Tétrault](https://www.mccarthy.ca/en/insights/publications/csas-recent-guidance-ai-capital-markets)

### Inferences
- Recommended hybrid for Personal CFO:
  - (a) Own the canonical financial data model, the tax profile (slips, room, carryforwards), the recommendation and agent layer, and evaluation and compliance guardrails.
  - (b) Buy aggregation now and move to CDB accreditation once live.
  - (c) Buy the tax filing engine (CloudTax for the rest of Canada; April or Column Tax for the US), and plan the Quebec gap.
  - (d) Buy OCR and LLMs behind zero-retention terms.
  - (e) Keep deterministic calculators for tax and projections, and do not let LLMs do the math.
- Risks of connector-heavy designs: dependence on partner APIs and pricing (margin compression), partner churn or acquisition (as with Credit Karma Tax), ToS limits on reusing data for AI, data freshness, and coverage holes (CloudTax has no Quebec). Pre-accreditation aggregation relies on scraping, and how that will be treated under the framework is unconfirmed.

### Gaps
- No sources found on: public Wealthsimple or Questrade APIs (UNVERIFIED: Questrade has long offered a personal or partner OAuth API; Wealthsimple has no general public API), MCP-based financial connectors in production, or a16z or analyst writing on "super-app aggregator" economics. These need a separate pass.
