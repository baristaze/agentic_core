# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.34.0 (2026-12-13)

The engine keeps an attachment's bytes itself, sealed under its
session's key in the tenant's bucket, and the roots wire its store by
default. Minor, with a reversal: ADR 1051 supersedes ADR 1050's
decision that the store is the adopter's. Lenses STP-06 and PRV-04 hold
the store.

To move, a deployment creates the new `attachments` bucket in each
environment (the Terraform environment names it, and the Makefile's
`BUCKETS` locally). A layer that gives its own store implements `purge`
and passes the store to the API, the session runner, and the maintenance
worker alike.

### Added

- The engine's attachment store (`AttachmentStoreSealedImpl`): a file's
  bytes in the tenant's `attachments` bucket, sealed under its session's
  key and bound to the tenant, the session, and the attachment, read for
  that session alone. A session that keeps no content at rest holds its
  files sealed in memory. ADR 1051 (#163).
- A session's erasure leaves its files unreadable, and its purge, a
  tenant's included, removes them through the store's `purge` (#163).
- `AgentManagers.attachment_store`: an adopter keeps a person's file
  through it, then makes the step that names it (#163).

### Changed

- The roots wire the engine's store in place of the null when none is
  given. The API and the maintenance worker take a given store, as the
  session runner does (#163).
- `AttachmentStoreInterface` gains `purge` (#163).
