# ADR 1051: The engine keeps an attachment's bytes, sealed under its session's key in the tenant's bucket

**Status**: accepted (2026-12-12)

## Context

A model call carries the bytes of the files its window names, and a
tool's output may carry files, kept as attachments of its response
(ADR 1050). Both go through one store
(`tools.attachments.AttachmentStoreInterface`). ADR 1050 left that store
to the adopter, and a root given none wired the null, which reads and
keeps nothing. So a tool's image never reached its model unless each
system built on the engine wrote a store of its own.

The engine already holds every part of one. A tool output's text is
sealed under its session's key, bound to the session and the tool
output, and kept in the tenant's bucket. A session that keeps no content
at rest holds it sealed in the runtime's memory. Revoking the session's
key leaves it noise, and the session's purge removes it. A file a person
or a tool gives a session is content of the same kind.

## Decision

**The engine keeps an attachment's bytes.** This supersedes ADR 1050's
decision that the store is the adopter's. The engine's store
(`tools.impl.attachments.AttachmentStoreSealedImpl`) seals each file's
bytes under its session's key, in the blob form a tool output takes,
bound to the tenant, the session, the attachment, and the key's version.
It keeps the blob in the tenant's `attachments` bucket, under the
session and the attachment. A read under another session finds nothing
there, and a blob copied there opens nothing. The bucket holds no plain
byte of a file.

**A session that keeps no content at rest keeps its files as it keeps
its tool outputs.** Each is sealed the same way and held in the
runtime's memory alone. Nothing of it reaches the bucket.

**Erasure and purge reach a session's files.** Revoking the session's
key leaves each file noise, in the bucket and in memory, and a read of
it raises `KeyRevoked`. The session's purge, its tenant's included,
takes its files through the store's `purge`, with its tool outputs. A
store a root is given implements `purge` too.

**The root wires the engine's store unless it is given one.**
`AgentRootOptions.attachment_store` None wires it, and the managers'
`attachment_store` is the store wired. Every process that builds a root
takes the store at its entry point: the session runner, the API, and the
maintenance worker. An adopter gives each the same one, so a person's
file the API keeps is the one the runner reads, and the session's purge,
which the maintenance worker runs, takes it. An adopter keeps a person's
file through that store, then makes the step that names it. A person's upload
in the `media` namespace is not that file: it sits in the clear, outside
the session's key and its purge, so the adopter keeps its bytes through
the store, sealed for the session. The null store stays, for a root
given it on purpose.

**Turning a file into text stays the adopter's.** The reader behind the
engine's read tool (`AttachmentReaderInterface`) is the adopter's, and
its null refuses.

## Consequences

- A tool's file reaches its model on every system built on the engine,
  with no store of its own.
- A person's file kept for a session is a copy of their upload. The
  session's copy is erased with the session's key and purged with the
  session; the upload follows its own lifetime.
- Each session's purge lists the bucket under the session, a page at a
  time, whether or not it kept a file.
- A memory-only session's files live in the runtime that kept them, as
  its steps' content does.
- A store of an adopter's own implements `purge`.
