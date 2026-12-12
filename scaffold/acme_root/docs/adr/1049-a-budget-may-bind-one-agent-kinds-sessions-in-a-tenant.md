# ADR 1049: A budget may bind one agent kind's sessions in a tenant

**Status**: accepted (2026-12-12)

## Context

A budget's scope is a key ([ADR 1006](1006-a-hold-is-held-before-the-call-and-written-once.md)).
The gate charges each model call and each spending job to its session,
its tree, the person who pays, and the tenant, and a project or a team
is the platform's to add. A system that runs several kinds of agent in
one tenant may want one kind bounded apart from the rest: a kind that
answers questions on a budget of its own, beside kinds that do long
work. No scope says "this kind's sessions". A tenant's budget binds
every kind, and a session's or a tree's binds one session or one tree,
made anew for each.

## Decision

**A kind's sessions in a tenant are a scope.** `agent_kind` names it.
Its key is the tenant's id, a slash, and the kind's name
(`spend_budgets.rules.agent_kind_scope`). A platform makes a budget on
that key, and the gate charges a call to the same key.

**The gate charges every call of a session to its kind.** `scopes_of`
reads the kind off the session, beside its id and its tree. A model
call of any role, compaction and side roles included, and a spending
job are charged alike. A sub-agent is charged to its own kind, and to
its tree as before. The key holds the kind's name and never its
version, so a new version of a kind spends from the same budget.

**The key names the tenant.** The budgets are read within the tenant
already, so a key without it would bind no other tenant's sessions
either. But every other key the gate charges is an id no other tenant
shares, and a kind's name is not one. With the tenant in it, a kind's
key is one too, and a breach or a hold's line that names the scope
says whose kind it binds.

**A scope's key is longer than a name.** A tenant's id and a slash
before a kind's name of up to 200 characters make 237. So a scope's key
is bounded at `MAX_SCOPE_KEY`, 37 more than the names beside it. The
column is text, so no migration follows.

## Consequences

- Every call reads the budgets of one more scope, in the same statement
  as the others. A tenant with no budget on a kind finds none there.
- A call is charged to five scopes, within the sixteen one request may
  name, and a kind's budget counts toward the budgets one call may read
  ([ADR 1036](1036-a-budget-closes-once-and-a-closed-one-binds-nothing.md)).
- A kind renamed is another kind: its budget does not follow the name.
