# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.31.0 (2026-12-11)

The engine's base moves to the guideline's v0.67.0: a tunable number
has one home, and every other place reads it there; where the identity
provider's twin runs, a browser signs in through the twin's own page.
Minor, with no reversal.

To move, a platform whose settings give a numeric default that repeats
the options field it fills reads it from that field (`option_default`),
as CON-07 now refuses the repeat. A copy that runs the twin locally
sets `ACME_IDENTITY_PROVIDER=twin` in `.env`, and `make up` takes it.

### Added

- From the base, a tunable number has one home (Configuration), held by
  lens CON-07: `arch-check` refuses a setting whose numeric default
  repeats the options field it fills. A setting that overrides an
  options field reads its default from that class (`option_default`)
  and keeps its bounds, and the portal's deletion lines read
  `GET /v1/retention` (#155).
- From the base, the twin's sign-in page (ADR 0110). With
  `ACME_IDENTITY_PROVIDER=twin` on a local or test stack, the portal's
  sign-in leads to `/v1/identity-twin/authorize` on the API's own
  origin, and the portal's real callback finishes the sign-in.
  Elsewhere the pages answer `404`, and a deployed stack still refuses
  the twin (#155).

### Changed

- The agent session runner's capacity, lease, heartbeat, sweep, and
  poll settings read their defaults from `LoopOptions`, and the
  maintenance worker's session retention from the agent sessions'
  options; no default value moves (#155).
- The local stack's compose defaults, its README's port table, and the
  infrastructure's default Valkey address use the engine's own ports,
  the ones `.env.example` already shows (#155).
- From the base: the stack `make up` runs takes the identity provider
  from `.env`; the benchmark runtime's image is `python:3.15-slim`, and
  CI's `astral-sh/setup-uv` is 10.4.0. The spec cites the guideline at
  v0.67.0 (#155).
