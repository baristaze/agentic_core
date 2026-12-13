# Agents

The kinds of agent a product offers, the loop every one of them runs,
and how sessions relate: sub-agents in a tree, and work handed from one
kind to another. This is one of the kinds of thing [Acme is made
of](../../../../README.md).

## What it holds

- **Agent kind**: a profile over the one loop every agent runs: the
  tools it may call, one by one or in toolsets, some of which wait until
  the agent loads them, when its work is done, the tool it reports a result
  through, how its calls are allowed, how large a tree it may grow, and
  what one of its sessions may spend as a sub-agent, and who may start
  it: a person, an agent as its sub-agent, or both.
  A product declares its kinds; each is versioned, and a session keeps
  the version it started on. Each kind is a folder of its own: a module
  holds a constant for each version, and each version's prompt is a
  Markdown file beside it. A released version's prompt never changes: a
  lock pins it, and a changed prompt is a new version.
- **Request kind**: a kind whose loop runs in the request that asks it,
  not in a worker. It has no workspace, starts no sub-agent and no job,
  and makes no call a person must approve, in at most 10 model calls and
  30 seconds; a kind that breaks any of these is refused when the
  product declares it. Asked a question, it answers in the same request,
  as a stream, and where another loop would wait, its loop ends.
- **Done rule**: an assistant is done when it answers without calling a
  tool; an agent that delivers work is done only when it submits a
  result.
- **Result gate**: a check a submitted result passes. A claim with no
  evidence is refused. With no gate supplied, a result is accepted and
  marked unverified.
- **Tree**: a session and the sub-agents below it. It has a height (how
  deep it may go), a count (how many sub-agents it may hold), and one
  deadline every session in it shares. Its budget is the top session's.
  A kind that names no tree of its own roots one three levels deep, a
  session, its sub-agents, and theirs, that holds ten sub-agents.
- **Hand-off**: work one kind passes to another, as a new session of its
  own.
- **Loop**: what an agent does from what woke its session to how the
  loop ended. The model chooses; the loop does. It has no record of its
  own: it is a span of the session's [steps](../agent_steps/README.md), its id
  is its first step's, and a closing step names its outcome.
- **Run**: one stretch of a loop in one process. A run takes the
  session's next writer epoch before it reads anything, so a run that
  lost its claim can write nothing more.
- **Stream part**: a live piece of what a step will hold, numbered and
  naming its step, handed to a carrier for whoever watches and never
  kept.
- **Loop hooks**: where a layer above the engine extends a run without
  editing the loop: the toolsets it attaches to a session beyond its
  kind's, held or deferred, the steps it appends before a run's first
  model call, which no workspace precedes, and those it appends once
  the workspace is prepared for the run's first call that reaches it,
  before that call runs. With no hooks supplied, a session holds its
  kind's tools and nothing is appended.

## What can happen

- **Start** a session on a kind. Its tree starts with it. Its maker may
  pin standing text on it, as on a sub-agent or a hand-off: instructions
  every request carries whole, after the kind's prompts.
- **Switch the standing text** of a session. The switch is recorded, and
  the session's next loop renders the new text; the loop running now
  keeps the text it began with.
- **Spawn** a sub-agent. It starts from a self-contained objective of
  bounded size, never its parent's history, one level down the tree.
  An agent spawns through the engine's spawn tool, which names the
  child's title, its objective, and its kind, the agent's own unless
  it names another, and whether the child's workspace forks the
  agent's as it stands at the call. The child's id is the call's, so a call asked again
  finds the child it made. A bound the spawn reaches is the call's
  failure, which the agent reads and acts on. Each call of the child is
  decided under its own kind's policy and under every kind's above it,
  a deleted session's among them, and the strictest decision holds. A
  child whose ancestor is past its purge runs no loop.
- **Wait** on sub-agents. Through the engine's wait tool, an agent with
  a child running parks on its children. A report that wakes it clears
  the park; with no child running, the call is refused. Past the tree's
  deadline it parks on the deadline instead.
- **Move the deadline** of a tree, for every session in it at once. A
  session that waited on the old one goes on.
- **Cancel.** Cancelling a parent cancels every session below it that is
  not idle, one about to begin its next loop included.
- **Report.** A child's report reaches its parent's inbox when its loop
  ends, and a note when it parks on a person. It names the child, says
  how its loop stands and what it said last, and wakes the parent. A
  report above the size bound a tool result has arrives as its head, its
  tail, and the handle of the tool output that keeps it whole.
- **Hand off.** The new session holds the objective and where it came
  from, and starts only when its person speaks to it.
- **Submit** a result through the gate.
- **Run** a loop. A run takes up the loop an input woke, or one a park
  let go. It checks the session's isolation spec first, renders a
  request, reads the bytes of the files it carries from the engine's
  store under the session, once a run, passes the budget gate, writes
  the request, calls the model, and writes the response. A file the store
  cannot give, whose bytes are not of its type, or a PDF past the pages
  its provider reads, is shown as the reason, and the call goes on. A
  call its provider refuses over the files it carries marks each of them,
  and is made once more without them (ADR 1050).
  Then it runs each tool call the model asked
  for, one after another in the order the model made them (ADR 1047),
  through policy and the transport, writing every request before any is
  decided. A call that waits for a person is put off: the calls after it
  run in order, the loop parks once they are answered, and the call is
  answered once the person decides. The workspace is
  prepared at the first call that reaches it, and only that call waits
  for it; a run whose calls reach none prepares none (ADR 1043). A kind
  that prepares early starts the prepare beside the run's first model
  call, and that call takes it; a run of it that reaches none lets the
  instance go at its end, with no snapshot, and counts it by kind (ADR
  1048).
- **End, park, or yield.** A loop ends on the kind's done rule, a bound,
  a principal's cancel, or an error no park can clear. It parks when it
  cannot go on yet, holding no workspace while it waits: on its person,
  when the agent asked them, until a message answers; on a job its tool
  started, until the job's report arrives or its deadline passes; on
  its children, when the agent waits on them, until a report arrives. A
  run whose time is up yields, and the next run goes on.
- **Steer.** A message that lands while the loop runs is delivered by its
  next request. A cancel or a pause cuts in between steps, and a cancel
  or an interrupt stops a running tool.
- **Take over.** A person who takes part in the session, its steerer or
  a participant, in person, takes the session's environment to
  work by hand: the running run is fenced, and the loop parks on a
  hand-over that names them. Only they give it back, which tells the
  model a person worked there, and their account arrives as their
  message. No one else's unlock clears it, nor a program's on an API key;
  a cancel ends the loop (ADR 1039).
- **Clear a park.** Each park a person clears has an operation that
  clears it and wakes the session: a moved deadline, an assigned
  principal, a hand-over given back, a job's completion. The API routes
  each (ADR 1039).

## The rules

- **A sub-agent holds no more than its parent.** Its tools are cut to
  its parent's, it runs under its parent's person, pays as its parent
  pays, and carries its parent's mark.
- **A tree is bounded.** A spawn past its height or its count is
  refused, and two spawns at once never pass the count.
- **A tree shares one budget and one deadline.** A sub-agent draws on
  what the tree has left, and never gets a deadline of its own. Its
  spawn gives it a budget on its own session, its kind's share, which
  only caps its share and never adds to the tree's. A kind that names
  no share is never spawned.
- **A child's report is data in its parent.** It carries the child's
  mark, and it marks the parent as data does. A child that holds private
  data makes its parent hold them, so the rule of two holds the parent's
  outward calls. Being no principal's message, it answers no question the
  parent asked and brings back no archived parent. The parent never
  polls: it wakes on each report, its run asked for as a person's message
  asks, except the note of a cancel it sent down itself, so a parent whose
  loop was cancelled never starts again on its children's word. The report of a loop's end is written before the loop
  closes, under an id derived from the loop, so a run that ends the loop
  again writes it once.
- **The agent that hands work over cannot steer it.** The objective it
  wrote is data in the new session.
- **Every tree belongs to one org,** and goes when the last of its
  sessions is purged, or with the org's sessions when the org is.
- **Persist before you proceed.** A request is written before its call,
  a response before anything acts on it, a tool's request before it is
  decided, and its answer before the next call.
- **The history says where the loop is.** A run that finds a lost run's
  request with no response closes it and settles its hold in full. A
  tool call a lost run left open is settled, before anything else, by
  what repeating it may do: one that only reads, or is safe to repeat,
  runs again; one that is not is never repeated, and its answer says its
  outcome is unknown. An accepted result is recorded in its answer, and
  the loop ends on it from there.
- **A stale run is refused.** Every step a run writes names its epoch,
  and each tool answer's id is the run's own, so a run that lost its
  claim stops at its next write (ADR 1009).
- **Every model call passes the gate first,** and records who spoke and
  who pays as [attribution](../attribution/README.md) answers. A gate
  that parks the call parks the loop where it says, and one that cannot
  tell who pays parks it for a person; nothing is spent either way.
- **Each call runs on the key it resolves.** The key is asked for before
  every call, and a call whose key cannot be had parks on its provider
  until one is saved. A key the provider refuses is that key's alone: it
  is offered to no call again, and no outage is marked. A park on a key
  or an account error says who must fix it, an operator for the
  platform's key or an admin for the org's, and tries again after a
  wait, so the fix wakes it (ADR 1039).
- **A provider error is handled by its kind.** One worth retrying is
  retried in the process, after a wait that grows and is partly random,
  never sooner than the provider asks. Then the loop marks the provider
  failing for that key on the outage signal
  ([ADR 0088](../../../../../docs/adr/0088-a-providers-outage-is-a-shared-signal.md)):
  every session that reads the mark parks on the provider, with no call,
  until its retry time, and this one falls back to its next declared
  fallback when it has one. A call that answers clears the mark
  (ADR 1025).
- **A stopped loop never restarts itself.** A loop that ended in an
  error, or that a principal cancelled, starts no new loop on an input
  it left undelivered.
- **A job ends with its loop.** A job's call is answered from its
  report before the next model call. A cancel, the job's deadline, and
  any other end of its loop stop the work, and the call says so.
- **A question waits for its answer.** Once the agent asks its person,
  the loop calls no model until a principal's message answers it, and
  the history says so, so a run that takes up a lost one waits too.
- **A wait on children holds until a report.** Once the agent waits on
  its sub-agents, the loop parks and calls no model until a child's
  report clears the park. An input that landed after the request the
  agent answered, a report or a person's message, ends the wait before
  it parks, and the run that parks reads its history once more, so a
  report that came just before the park is never missed. The tree's
  deadline ends the wait too: a child that parks on it wakes its waiting
  parent, which parks on it as well. A wait a report woke is no repeat,
  so the error streak never counts it (ADR 1019).
- **A wait in line holds until its answer.** A tool that answers
  `InLine` asks for a leased resource with the session as its waiter,
  and answers at once with its place. When the agent's turn ends while
  an ask waits, the loop parks on `leasable_resource`, naming the request, its
  place, and its estimate, and calls no model until a grant or the
  request's end clears the park. The run reads its asks once more after
  it parks, so an answer that came just before is never missed. The
  grant reaches the model as the engine's notice before its next call
  while its lease is active; the request's end, or the lease's end, is
  told once in its stead, in a later loop too. A loop that ends, or that
  parks on the tree's deadline, leaves every line, and one that parks on
  the deadline gives back each lease its asks hold (ADR 1024).
- **A job in line starts at its grant.** A job tool whose work runs on a
  leased resource asks in line and names the request in its
  `JobStarted`. Its call parks in line at once, naming the job, until
  the job's deadline. The grant starts the job in its own commit, and
  the park moves to the job's, so the job's report answers the call with
  no notice and no model call between. A request that ends without a
  lease answers the call, and its hold is released; a loop that stops
  leaves its lines before it cancels its jobs (ADR 1026).
- **A nudge is a step.** When a delivery agent's turn calls no tool, the
  engine's notice is written before the next request, so no request
  holds two of the model's turns in a row. A reply cut by its output
  bound is kept truncated, and the model is told so; a request sent again
  unchanged counts toward the error streak. A call that fails the same way
  a few times in a row earns a notice too, before the streak ends the
  loop.
- **An interrupt stops the call it names,** and no other.
- **Isolation is refused, never weakened.** A spec the provider can
  never meet ends the loop before its first model call, with nothing
  made. A prepare that cannot clear, a base whose setup failed say,
  ends the loop at the call that asked, each call left open answered
  with the cause. A prepare that waits for a workspace that may come parks the
  loop on `leasable_resource` with its call open, and it asks again
  after a wait that starts short and grows with each refusal in a row up
  to a cap, or after the time the refusal says the provider expects,
  within the same bounds; the call then runs once. A workspace whose durable state
  is gone parks the loop, loudly, for a person. The step that ends or parks the
  loop names its cause for a person: what the spec asks that the
  provider cannot meet, a setup command and how it ended, or what was
  lost, never what a command wrote (ADR 1035).
- **Emission never waits.** A part is handed to the carrier, and the
  loop goes on. The carrier is told when a stream opens and when it
  completes, also when its call fails.

## How another namespace composes it

The loop reads and writes through every engine namespace: the session's
status and parks, its steps, its fill set, the window a request reads,
the budget gate, policy and the transport, and attribution. It reads a
session's kind to know when its loop is done and passes a submitted
result through the gate; spawn and hand-off are called from the tools
that offer them. A child's loop hands its report to the agents manager,
which bounds it through the windows and writes it into the parent's
inbox. The session runner calls the loop's one operation with
the session and the context its claim built: once each time the session
turns pending, and again when a run's time is up. A kind whose loop runs
in the request that asks it is driven by that request instead: the API
calls the operation once per question, and where the loop would park or
yield, it ends (ADR 1044). Nothing else drives a loop. A job's report comes in through the loop too, from whatever the
product connects to the system the job runs on. A session waits in a
line of the [leases](../leases/README.md) as a waiter the root
registers, and a grant reaches it through the work queue. A layer above
the engine extends a run through the loop's hooks, which the root wires:
once a run, the loop asks them for the toolsets a session holds beyond
its kind, and, before any workspace is prepared, for the steps they
append before its first model call; once a call has prepared the
workspace, it gives them the workspace and asks for the steps they
append about it before that call runs. A hook that refuses the
session's workspace before the first model call stops the run as a
refused spec does, its cause on the step that ends or parks the loop.
Each session is an [agent session](../agent_sessions/README.md); what it
may do and who pays is [attribution](../attribution/README.md)'s.
