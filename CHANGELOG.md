# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.35.0 (2026-12-13)

The engine's base moves to the guideline's v0.68.0, so the engine's
copies type-check with ty in place of pyright: on a fresh copy,
`make typecheck` takes about 0.3 s where pyright took about 11 s, at
about a quarter of the memory. A session waiting for its workspace asks
again soon after it parks, then less often. Minor.

To move, a layer or a copy ports its own `pyrightconfig.json` entries
into `ty.toml`, and each of its own `# pyright: ignore[...]` and
`# type: ignore[...]` comments to a `# ty: ignore[<rule>]` where ty
still flags its line, removing the rest, as the guideline's v0.68.0
notes say.

### Changed

- **The base is the guideline's v0.68.0, and the type check runs ty**
  (#166). The engine's own entries move into `ty.toml`. Of the engine's
  71 suppressions, the 29 lines ty still flags name their ty rule, and
  the rest go. Context managers return `Generator` and
  `AsyncGenerator`. The spec and the lenses cite the guideline at
  v0.68.0.
- **A session waiting for its workspace asks again after 2 s, then at
  waits that double up to the minute** (#165). `LoopOptions` gains
  `agent_workspace_first_wait` and `agent_workspace_growth`, and
  `agent_workspace_wait` is now the cap. The count is read from the
  loop's own parks since its latest model response. A workspace ready
  10 s after the first refusal runs its call 14 s in, where the fixed
  minute held it 60 s. ADR 1043.

### Added

- **A refusal that clears may say how long the provider expects**
  (#165): `IsolationRefused`'s `ready_in`. The loop waits that long,
  clamped between the first wait and the cap.
