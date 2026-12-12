# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.32.0 (2026-12-12)

A budget's scope may be one agent kind's sessions in a tenant, and the
gate charges every call to its session's kind. Minor: the spec's
Budgets section gains a scope, and lens BND-01 holds that every call
is charged to it.

To move, a platform that edits the gate's `scopes_of` takes its new
signature: it takes the session, and reads the kind off it.

### Added

- A scope kind, `agent_kind`, keyed by the tenant and the kind's name
  (`spend_budgets.rules.agent_kind_scope`). The gate charges each call
  of a session, compaction, side roles, and a job that spends included,
  to its kind's scope beside the ones it charged before. A new version
  of a kind spends from the same budget. ADR 1049 (#159).

### Changed

- `scopes_of` takes the session in place of its parts (#159).
- A scope's key has a bound of its own, `MAX_SCOPE_KEY`, which a
  kind's key, the tenant's id and the kind's name, fits (#159).
- Lens BND-01 asks that every call is charged to its kind's scope, and
  that the key names the tenant; ADR 1040 names the scope (#159).
