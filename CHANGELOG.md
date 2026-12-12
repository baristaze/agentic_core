# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.31.1 (2026-12-12)

The engine's base moves to the guideline's v0.67.1: a copy's own gate
passes where it used to fail on a valid copy, one that has filled its
deployment's names and one checked in a tree with no git history.
Patch: tests only.

To move, a platform takes the scaffold's tests in place of any it
changed to pass with its own names.

### Fixed

- From the base, a copy that fills its deployment's names keeps its
  gate green. The site's tests expect the links the copy's own
  `deployment/cloud/environments.json` names; the create script's
  placeholder tests run on a tree of their own holding the shipped
  placeholders, so a real run on placeholders still refuses and names
  each; the WorkOS desired-state test derives each application's
  addresses from the hosts `environments.json` names (#157).
- From the base, the migration-inputs test passes in a tree with no git
  history: it lists the migration files from git where the tree has
  history, and from the tree on disk where git cannot answer (#157).

### Changed

- The spec cites the guideline at v0.67.1 (#157).
