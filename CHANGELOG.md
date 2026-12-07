# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.30.0 (2026-12-06)

The engine's base moves to the guideline's v0.66.0: operators sign in
through an identity-provider project that holds operators alone, and
the app keeps no second factor of its own. A process holds only the
credentials its work uses. Minor, with the guideline's reversals: the
app's own second factor for operators and its wrong-code delay go.

To move, each environment adds the operators' identity-provider
application (the scaffold's `docs/runbooks/providers/workos.md`): its
client id (`workos_operators_client_id`), its API key and its webhook
signing secret in the secret store, and its session bounds, an hour of
length and an hour of inactivity, set by hand. After the deploy, every
operator is granted again, once (`acme-api grant-operator`).

### Added

- From the base, the operators' identity-provider project (ADR 0109).
  An operator signs in by its device sign-in
  (`/v1/auth/operator/device`, `/v1/auth/operator/device/token`), with
  its second factor at every sign-in, and is found by issuer and
  subject, never by email. Its token carries the permission asked,
  never wider than the allowlist entry, for an hour at most.
  `acme-api grant-operator` creates the operator's user there and links
  it with the entry. `/webhooks/identity/operators` checks that
  project's signing secret, and the worker ends the tokens a revoked
  session or a deleted user held (#153).

### Changed

- The operator plane admits an operator token alone, minted from the
  device sign-in of the operators' project. The engine's root over
  providers already built takes that project beside the customers',
  its model providers last:
  `IntegrationsOverImpl(identity, operator_identity, model_providers)`,
  a twin beside a twin and an absent project beside an absent one. The
  engine's core migration `202610150049` takes the guideline's
  `202612061200` as its parent. The spec and the lens index link the
  guideline at v0.66.0 (#153).

### Removed

- From the base, the app's own second factor for operators, a reversal:
  TOTP enrolment and its check (`/v1/admin/me/totp`,
  `/v1/admin/me/totp/confirm`, `/v1/auth/second-factor`), the minting
  of a token from a sign-in (`POST /v1/admin/me/tokens`), the sealed
  TOTP secrets, and their key (`ACME_TOTP_ENCRYPTION_KEY`). The
  migration clears the secrets; their columns drop a release later, as
  ADR 0038 times it (#153).
- From the base, the wrong-code delay, a reversal, with
  `ACME_SIGN_IN_FREE_FAILURES` and `ACME_SIGN_IN_DELAY_*`. The migration
  empties its table, which drops a release later (#153).
