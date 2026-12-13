# ADR 1050: A call carries its files within its provider's limits, read at the call

**Status**: accepted (2026-12-12); its decision that the store is the
adopter's is superseded by
[ADR 1051](1051-the-engine-keeps-an-attachments-bytes-sealed-under-its-sessions-key-in-the-tenants-bucket.md)

## Context

An attachment sits in a step as a placeholder (id, name, media type,
size, keyed hash). Its bytes live in the tenant's own store, sealed under
the session's key, and the adopter's reader turns them into text for the
engine's read tool. The window rendered an image or a document block for
each file a step held, but the call carried no bytes, so each adapter
failed the call. A tool's result could hold only text, though the content
model lets it hold an image or a document.

A provider refuses a whole call over one file it cannot read: a media
type it does not take, a file past its size, a PDF past its pages, bytes
that are not of the type they name, or a request past its bytes. A
render is a pure function of the steps, so the same window renders the
same call and the provider's cache stays warm. The bytes are not at hand
there.

A provider bills an image by its pixels, downscaled to a ceiling, and a
PDF by its pages, each an image and its text. A file's bytes tell
neither: a 3 MB photo bills a few thousand tokens at most, and a sparse
100-page PDF of 30 KB bills more than 150,000. No provider names a
ceiling for a page's text, and a PDF's pages can be written so that a
count from its bytes misses them.

## Decision

**A call's files are judged at the render, by their placeholders.** Each
provider has its file limits (`model_providers.files.FILE_LIMITS`): the
media types it takes as an image and as a document, the most bytes one
image and one file hold, the most files and bytes one call carries, and
the most pages one PDF holds. Each sits under what the provider
documents, which leaves room for the call's text. The render judges each
file once, where the request first names it, against those limits and
the files before it alone. A file
past them is in its place as its label and the reason, and the call goes
on. A file's place in one request is its place in the next, so a
request's prompt stays the prefix of the next one's. A later file past
the count waits for a compaction, which starts the window again.

**The bytes are read at the call, once a run.** The loop reads the bytes
of the files a rendered call carries, before the gate holds the call. It
reads them through the store a root wires
(`tools.attachments.AttachmentStoreInterface`), under the call's own
session, so only that session's key opens them. A run keeps what it
read for its later calls, and each call keeps only the files it carries.
A file the store cannot give, whose bytes are not the size its
placeholder holds or not of the type it names, or a PDF whose pages
cannot be counted or are past the most its provider reads, is in its
place as the reason, and the call goes on. A PDF's pages are counted
from its bytes: its page objects, in the file and in its object streams,
each object stream read from where the one before it ended, so the count
takes time linear in the file. A PDF whose pages the count misses is the
provider's to refuse. Reading adds no model call.

**The hold counts a file at the most its provider bills for it.** Each
provider's row names the most one image bills, whatever its size. The
gate holds an image at it, and a text at its bytes, never a file's bytes
as tokens. An image is held at 4,784 tokens on Anthropic, its
high-resolution tier's most, and at 36,000 on OpenAI, which keeps an
image's size up to 30,000 patches, at 1.2 tokens a patch, and refuses a
larger one. A call that carries a PDF holds its prompt at the model's
whole window: no provider names a ceiling for a page's text, and a call
past the window is refused unbilled, so the window is the most such a
call bills. The page count never sets a hold. A PDF is refused past 100
pages, Anthropic's limit under a window of 1M tokens; OpenAI names none.

**A file a provider refused is never sent again.** A call its provider
refuses whole, as an invalid request or as past its window, before
anything streamed, while it carries files, closes with those files named
on its response (`ModelResponseHeader.refused_files`, with the
refusal's kind). Every later render of the session shows each as the
refusal, and the call is made once more without them. A refusal of a
call that carries no file is answered by its kind, as before.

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
  for one call, and the gate holds each at the most its provider bills
  for it. A session that keeps many files in its window spends that on
  every call until a compaction folds them.
- A small image is held at its provider's ceiling, many times what it
  bills: 36,000 tokens for an icon on OpenAI. A call that carries a PDF
  holds a whole window, many times what a short PDF bills, so a session
  budget below a window's price refuses it.
- An adopter that attaches files implements the store beside its reader.
  A root that wires none still runs: its files show as the reason.
- The reason a call shows for a file never echoes its media type or its
  name, which come from outside the engine. The label before it quotes
  both as data, and a tool's refused file is named inside its result,
  which is data too.
- A file past a provider's other limits, such as an image's dimensions
  or an encrypted PDF, fails one call. The render does not read the
  bytes, so it cannot judge them. The refusal marks it, and the call is
  made once more without it, so it never ends a run.
- A refusal marks every file its call carried, the ones that did not
  cause it too: a session loses those files to a refusal they share.
