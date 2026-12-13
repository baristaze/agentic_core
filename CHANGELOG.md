# Changelog

The latest release is listed here; every release's notes, older ones
included, stay on its GitHub release. Releases are tagged
`vMAJOR.MINOR.PATCH`; see `CONTRIBUTING.md` for what bumps which
number.

## 0.33.0 (2026-12-13)

A model call carries the bytes of the files its window names, within
its provider's limits, and a tool's output may carry files. Minor: the
spec's Content and Children, What a Step Carries, and The Tool Contract
say what a call carries, and lenses STP-06 and BND-03 hold it.

To move, a layer that keeps attachments wires its store into the root
and the session runner (`attachment_store`, an
`AttachmentStoreInterface`). With none, the null store reads and keeps
no file, and a call shows each file as its label with the reason.

### Added

- Each call carries the bytes of the files its window names, read from
  the attachment store for the call's own session. A file past its
  provider's limits (the count, the size, the media types, a PDF's
  pages, bytes that are not of the type they name) is rendered as its
  label with the reason, and the call goes on. ADR 1050 (#161).
- A tool's output may carry files (`WithFiles`, `ToolFile`). Each is
  kept as an attachment of its response step, within the same bounds,
  and the next call carries it in the tool's result beside its text
  (#161).
- A call its provider refuses over the files it carried, as an invalid
  request or past its window, marks each of them with the refusal and is
  made once more; later calls never send them (#161).
- Every provider has a row of file limits (`model_providers/files.py`),
  and the provider-adapter skill names the file (#161).

### Changed

- The gate holds a call's files at the most their provider bills: an
  image at its provider's ceiling for one image, a text file at its
  bytes, and a call that carries a PDF at its model's window (#161).
