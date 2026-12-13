# ADR 1050: A call carries its files within its provider's limits, read at the call

**Status**: accepted (2026-12-12)

## Context

An attachment sits in a step as a placeholder (id, name, media type,
size, keyed hash). Its bytes live in the tenant's own store, sealed under
the session's key, and the adopter's reader turns them into text for the
engine's read tool. The window rendered an image or a document block for
each file a step held, but the call carried no bytes, so each adapter
failed the call. A tool's result could hold only text, though the content
model lets it hold an image or a document.

A provider refuses a whole call over one file it cannot read: a media
type it does not take, a file past its size, or a request past its bytes.
A render is a pure function of the steps, so the same window renders the
same call and the provider's cache stays warm. The bytes are not at hand
there.

## Decision

**A call's files are judged at the render, by their placeholders.** Each
provider has its file limits (`model_providers.files.FILE_LIMITS`): the
media types it takes as an image and as a document, the most bytes one
image and one file hold, and the most files and bytes one call carries.
Each sits under what the provider documents, which leaves room for the
call's text. The render judges each file once, where the request first
names it, against those limits and the files before it alone. A file
past them is in its place as its label and the reason, and the call goes
on. A file's place in one request is its place in the next, so a
request's prompt stays the prefix of the next one's. A later file past
the count waits for a compaction, which starts the window again.

**The bytes are read at the call, once a run.** The loop reads the bytes
of the files a rendered call carries, before the gate holds the call, so
the hold counts every byte. It reads them through the store a root
wires (`tools.attachments.AttachmentStoreInterface`), under the call's
own session, so only that session's key opens them. A run keeps what it
read for its later calls, and each call keeps only the files it carries.
A file the store cannot give, or whose bytes are not the size its
placeholder holds, is in its place as the reason, and the call goes on.
Reading adds no model call.

**A tool's output may carry files.** An output that inherits `WithFiles`
holds them apart from its text. Each is kept through the same store, as
an attachment of the response, and the result shows it after the text,
as an image or a document by its media type. A file no provider takes,
by its media type or its size, one whose first bytes are not of the type
it names, one past the output's count (`max_answer_files`), or one the
store refuses is not kept. Its cause goes before the text, which still
reaches the model.

**The store is the adopter's.** The engine keeps no store of its own for
attachments. A person's file reaches a session through the adopter, which
keeps its bytes and makes its step. The null store reads and keeps
nothing, so each file shows as the reason.

## Consequences

- A step with an attached image or document reaches its model, on either
  provider, instead of failing its call.
- Each call grows with the files it carries, up to its provider's bytes
  for one call, and the gate holds those bytes. A session that keeps many
  files in its window spends that on every call until a compaction folds
  them.
- An adopter that attaches files implements the store beside its reader.
  A root that wires none still runs: its files show as the reason.
- The reason a call shows for a file never echoes its media type or its
  name, which come from outside the engine. The label before it quotes
  both as data, and a tool's refused file is named inside its result,
  which is data too.
- A file past a provider's other limits, such as an image's dimensions
  or a document's pages, still fails its call. The render does not read
  the bytes, so it cannot judge them.
