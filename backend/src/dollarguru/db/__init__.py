"""Shared database plumbing used by every context's infrastructure (docs/specs/M0.3.md §4.3).

Not a bounded context: it holds no tables of its own. `core`, `engines` and every context's
`domain` layer are forbidden from importing it (import-linter).
"""
