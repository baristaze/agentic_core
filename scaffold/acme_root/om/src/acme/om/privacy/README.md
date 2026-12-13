# Privacy

Where an agent session's content lives, the key it is sealed under, and
how it is erased. This is one of the kinds of thing [Acme is made
of](../../../../README.md).

## What it holds

- **Content and shape**: what a step says is its content: the messages,
  the tool inputs and outputs, the model's thinking, the attachments'
  names. A tool's result kept whole as an
  [tool output](../windows/README.md) is content too. Everything else is its
  shape: its ids, its type, its place in
  the history, who wrote it, and its header. Content is sealed; shape is
  not.
- **Session key**: one per session, in versions. Each version is a key
  kept wrapped by the tenant's key service, never in the clear. New
  content is sealed under the newest version, and what was sealed before
  keeps its own.
- **Storage policy**: chosen once per session, before its history
  begins. **Sealed** is the default: content is kept, sealed. **Memory
  only** keeps content in the running process alone; the shape is still
  kept when the policy allows, so the audit survives. A memory-only
  session's title is kept at rest, sealed under its title key, since it
  is written when the session is made, before its policy is chosen; a
  revoke makes it absent. A call's cost survives in every mode, in its
  usage record (`spend_budgets`).
- **Title key**: one per session, the key its title is sealed under,
  kept on its privacy record wrapped under its tenant's title key, which
  the tenant's key service wraps. A page of titles opens with one call
  to the key service, whatever its size.
- **Privacy record**: one per session: its policy, its title key, and
  when its key was revoked and by whom. The session's title writes it,
  with the default policy not yet chosen.

## What can happen

- **Choose a policy.** Once, before anything is written to the history:
  the history's first write fixes the default.
- **Seal and open.** Each step that says something is sealed on its way
  into storage and opened on its way out. Nothing else in the engine
  sees it happen. A tool output's text is sealed the same way, under the
  same key, before it reaches the object store, and so is each file the
  session keeps. What a command printed is sealed too, in its
  transport's record of how it ended.
- **Seal and open a title.** A title is sealed under its title key on
  its way into storage, and a page of them opens at once where it is
  shown: one read of their title keys and one unwrap of the tenant's.
- **Add a version.** What comes after is sealed under it.
- **Revoke the key.** Every version is destroyed at once, and the title
  key with them. The content becomes unreadable and the shape stays:
  every step keeps its place, its type, and its cost, and reads as
  absent, and so does the title. A tool output keeps its record, and
  its text is noise, and so is every file the session keeps. A command's
  record still says how it ended, and what it printed is noise. So is
  every snapshot, each part
  of a VM's directory included; what a provider keeps of one outside the
  seal is destroyed with the key. A fork's copy is its child's, and
  stays. It cannot be undone, and the
  session takes no content again.
- **Rotate the tenant's key.** Each version, and the tenant's title key,
  is wrapped again under the new one. No content is read or rewritten.
- **Purge.** A deleted tenant's records and keys go with the tenant, its
  title key last.

## The rules

- **A database reader sees ciphertext.** Opening content takes the
  session's key, and using the tenant's key is the running service's
  permission alone.
- **A sealed step opens only as itself.** Moved to another step, another
  session, or another tenant, it opens nothing.
- **A hash in the shape is keyed by the session**, so once the key is
  revoked a hash confirms nothing about what it stood for.
- **A memory-only session leaves nothing it said at rest**, sealed or
  not, but its title, which is written with the session before a policy
  is chosen, and is kept sealed. Its tool output and its files are sealed
  like any other and held in the memory of the runtime that holds the
  session, so revoking its key erases them there too.
- **Every record and key belongs to one org.** Another org that names a
  session finds nothing of it.
- **A run holds what it read, for the run alone.** The loop keeps the
  history it read, opened, and the steps it appended, so it reads back
  none of what it wrote. None of it outlives the run, so any runner
  takes any session. A session's head, a request's attribution, and the
  status at a run's end still read the run's steps from storage.
- **Another tenant opens no title.** A title key is read by the tenant
  that asks, and the tenant's title key is bound to its tenant at the
  key service.
- **A key is in the clear only inside the call that uses it.** Each use
  reads the key ring first, so a revocation reaches a run under way at
  its next use of the key: its next append of content, or its next model
  request, is refused.

<!-- agents-only
The title's seal is `impl/titles.py`, which the root wires behind the
sessions' `TitleSealInterface`; the title keys are made and opened in
`impl/keys.py`. The sealing layer is `impl/sealed_agent_steps.py`, the
memory-only layer `impl/memory_only_agent_steps.py`, and the router
`impl/routed_agent_steps.py`; `root.private_history` wires all three
over the one history. The tool outputs' seal is `impl/tool_outputs.py`,
which the root wires behind the windows' `ToolOutputSealInterface`, and
the files' seal is `impl/attachments.py`, which the root wires behind
the tools' `AttachmentSealInterface` in the engine's attachment store. A
command's record takes the same blob form (`impl/blobs.py`) through
`impl/records.py`, which the root wires behind the tools'
`RecordSealInterface`; each call binds it to its session and key as the
transport's `RecordSeal`. A data key is in the clear only inside
`impl/keys.py`. Revocation is `PrivacyStorageInterface.revoke`, one
commit (ADR 1004); the root binds the manager's `revoked` to the tools'
`erase_snapshots`, which destroys what a session's snapshots keep
outside the seal.
-->

## How another namespace composes it

The root wires the sealing layer under the [steps](../agent_steps/README.md),
so every append and read of the history passes through it by the
session's policy. A tool that records a hash of its input asks for one
keyed by the session.
