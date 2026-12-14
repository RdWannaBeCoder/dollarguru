# DollarGuru docs

| Folder / file | What it is |
|---|---|
| `prd/DollarGuru PRD v2.2.pdf` | Current product requirements (27 modules, 24 screen mockups). The `.html` version is the editable source render. |
| `archive/DollarGuru PRD v2.1.*` | Previous PRD version (agent called "AI CFO") |
| `prd/Personal CFO PRD v1.0.pdf` | Original PRD (working title "Personal CFO") |
| `research/Personal CFO market and PRD review.md` | Market research: competitors, feature gaps, build vs integrate |
| `research/notes/` | The research notes behind that report |
| `00-overview.md` … `10-deployment-modes.md` | Engineering Foundations: domain model, architecture, ADRs, tech and infra, AI agent, security, phase plan, REA playbook, testing |
| `10-deployment-modes.md` | Local Mac and AWS deployment modes, with monthly costs |
| `runbooks/README.md` | Owner runbooks by situation: set up the Mac server, add an iPhone, deploy after code changes, restarts, backups, moving hosts, troubleshooting |
| `schema/001_core.sql` | Starter PostgreSQL DDL for the Phase 0–1 core |
| `DollarGuru Engineering Foundations v1.2.pdf` | The engineering docs rendered as one PDF with diagrams (v1.2; the Markdown files are v1.3 and are the source of truth) |

Claude Code's standing instructions are in `/CLAUDE.md` at the repo root. Start with `00-overview.md`. To begin building, open Claude Code in the repo and ask it to read `CLAUDE.md` and `docs/00-overview.md`, then write the spec for milestone M0.1.
