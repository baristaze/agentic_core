# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.36.0 (2026-12-15)

The engine's base moves to the guideline's v0.69.0: a signed-in person
reads the invitations sent to the address their sign-in proved, in any
org, and accepts one without the email's link. Minor.

To move, a layer or a copy applies the guideline's core migration
`202612151500`, which the engine's own core migration now follows: a
`proven_email` column on `core.auth_sessions` and an index on the
invited address. A session issued before the move proves no address,
and reads and accepts no invitation until its person signs in again. A
copy that wants its CI's pulls signed in sets the repository variable
`DOCKERHUB_USERNAME` and the secret `DOCKERHUB_TOKEN`, as the
guideline's v0.69.0 notes say.

### Changed

- **The base is the guideline's v0.69.0** (#168). The render merges
  with no conflict. The engine's core migration `202610150049` takes
  the core chain's new head, `202612151500`, as its parent. The spec
  and the lenses cite the guideline at v0.69.0.
- **The `scaffold` job of the engine's CI signs in to Docker Hub for
  its pulls alone** (#168), when the variable and the secret are set:
  it pulls the stack's images and signs out before any step that runs
  the repository's code.
