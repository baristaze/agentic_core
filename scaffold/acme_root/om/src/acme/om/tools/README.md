# Tools

Where an agent touches the world: what it may do, who must agree first,
and what may be done again after a crash. This is one of the kinds of
thing [Acme is made of](../../../../README.md).

## What it holds

- **Tool**: one thing an agent can do, such as run a command or push a
  branch. It says what it is called, what it does, what input it takes,
  and how long it may run. It names its **class**, the kind of power it
  uses (reading, writing files, running code, reaching the network,
  acting on a bound system, starting other agents, changing
  configuration or credentials, or something that cannot be undone), and
  its **effect**: whether doing it twice is harmless. A tool comes from
  the product's own code, from a server over the Model Context Protocol,
  or from another agent, and all three say the same things.
- **Registry**: the tools one kind of agent has. An agent can do only
  what its registry holds, whatever the model asks for.
- **Toolset**: a named, versioned group of tools with a one-line
  summary. A kind names its toolsets, or its tools one by one, and the
  same tools make the same registry either way. A kind may defer a
  toolset it seldom needs: its tools stay out of the registry until the
  agent loads it.
- **Policy**: who must agree to a call. It looks at the tool, its class,
  its effect, and what the call acts on (whether a branch is protected),
  and never at what the model says about the call. The agent's kind sets
  the defaults, the org narrows or loosens them, and the platform's
  ceilings hold above both: what cannot be undone, or acts outside, waits
  for a person. A session that has read outside data and holds private
  data or credentials waits for a person before any call that acts
  outside, whatever policy says. A command run in a workspace whose
  network is open acts outside too.
- **Approval**: a person's yes or no to one exact call, the tool and its
  input. It expires.
- **Job**: work that outlives a run, such as a long build. Its tool
  starts it and names it, and the agent waits for it without holding
  anything. It has a deadline of its own, never later than the whole
  task's. A job that costs money by the hour says how much, at most.
- **The engine's own tools**: seven a kind may name. Six act on nothing
  outside the session: asking its person, writing its plan, reading part
  of a file attached to the session, reading a result the window keeps
  whole outside a step, waiting on its sub-agents, and loading a
  deferred toolset, which every kind that defers one holds. They read
  and keep the session's own records, so their class is reading. The
  seventh starts a sub-agent, and its class is `spawn`.

## What can happen

- **Ask.** A call that needs a person waits. Whoever the org lets approve
  that class of call says yes or no; a no comes back to the agent with
  the person's note, and the agent changes its plan.
- **Run.** An allowed call runs in the session's workspace, by the
  shortest of its own time, the engine's limit, and what is left of the
  whole task's time. Everything it started stops when its time is up.
- **Fail.** A failure says what kind it is (bad input, worth retrying,
  out of time, refused, cut off, will not work), with advice the agent
  reads. A test that fails is not a failure of the tool: it is the
  result. A call worth retrying, of a tool that is safe to repeat, is run
  again once by the engine before the agent hears of it. An input the
  agent wrote that is not one JSON object is bad input, and never runs.
- **Recover.** After a crash, a call that is safe to repeat runs again; one
  that is not is never repeated: the workspace's own record says how it
  ended, or the agent is told its outcome is unknown. The record keeps
  what the command printed sealed under the session's key.
- **Wait on a job.** A job's call starts the work and the agent's loop
  waits on it. The system the job runs on reports how it ended, naming
  the job; the report wakes the agent, which reads it as the call's
  answer before anything else. A job that costs money is checked against
  the budgets before it starts, and a job that would pass one never
  starts. A job with no report by its deadline is stopped and answered
  as out of time, and so is one whose agent is stopped or whose loop
  ends any other way (ADR 1013). A job whose work runs on a scarce
  resource waits in line for it first, and the grant starts it; the
  agent's loop waits in line, then on the job, with no model call
  between (ADR 1026).
- **Ask the person.** The agent asks its person a question, or stops
  and says what it needs. Its loop waits, holding nothing, and the
  person's next message is the answer it goes on with.
- **Keep a plan.** Each plan the agent writes is kept in the session's
  history as one more version. The latest is shown to the agent at the
  end of each request, and a person reads it among the session's steps.
- **Load a toolset.** The agent names a toolset its kind defers, one of
  those its load tool lists, and the toolset's tools are its to call
  from its next turn on, for the rest of the session. The load is a step
  in the history that names the tools it added, and they come after
  every tool the agent had, so what came before reads as it did. A
  toolset the kind does not defer is the call's bad input; one already
  loaded adds nothing (ADR 1031).
- **Call a server's tool.** A tool from a server over MCP is built from
  the server's listing only when its definition is the one a person
  reviewed, pinned by its hash; the product's binding gives its class
  and its effect. Each call lists the server's tools again and refuses
  a tool that changed since, with the reason, until someone reviews it
  and moves the pin. The server's credential, the org's secret, is
  declared by each of its tools, audited by its name at each call,
  fetched for the one call, and kept out of everything the server sends
  back, and the server's answer is data. A server that hangs, or answers
  outside the protocol, is refused within the tool's own time
  (ADR 1034).
- **Answer with a file.** A tool's output may carry files, such as an
  image it read. Each is kept as an attachment of the response, and the
  model reads it beside the output's text. A file no model could read,
  by its type, its size, its pages, or bytes that are not of its type,
  or one past the output's count, is refused, and the model reads why
  (ADR 1050).
- **Keep a file.** A session's files, a tool's and a person's alike, are
  kept in the engine's store: sealed under the session's key in the
  tenant's bucket, or held sealed in the runtime's memory for a session
  that keeps no content at rest. A product keeps a person's file through
  the same store, then makes the step that names it. A root given a store
  of its own wires that one instead, and the product gives the same one
  to every process: the session runner, the API, and the maintenance
  worker, whose purge of a session takes its files (ADR 1051).
- **Read an attachment** a range of lines or pages at a time, at most a
  bounded amount a call. A line or page longer than one read is read on
  from the offset the read before stopped at. How a file turns into text
  is the product's.
- **Start a sub-agent** with a title, an objective that stands on its
  own, and a kind, the agent's own unless it names another. The child
  takes the call's id, so a call asked again finds the child it made,
  and a bound the tree sets is the call's failure. With `fork`, the
  child's workspace starts from a copy of the agent's as it stands at
  the call, taken whole by the call's run before anything of the tree
  is spent.
- **Snapshot a workspace.** A kind that asks for `snapshot` durability
  has its workspace kept whole at the end of each run, live: everything
  its commands wrote, sealed under the session's key and named by a step
  in its history, and the next run starts from it. A VM keeps its
  directory alone, in parts each sealed on its own, and the next run's
  VM starts on its base and takes it back (ADR 1045). A credential is never
  in it, and a workspace that holds an injected secret's value keeps
  none. A released workspace, and a directory on a host, cannot be kept
  whole, so they refuse, before anything runs (ADR 1027).
- **Start from a base.** A kind's workspace may name a base: an image
  and the commands that set it up, with the egress they may use. The
  setup runs once per tenant, in a workspace of its own, given no
  secret, and is kept as a snapshot every workspace on the base starts
  from, with its own egress. A changed base is built again; a setup
  command that fails keeps nothing, and its refusal's cause names the
  command and how it ended, never what it wrote (ADR 1028, ADR 1035).
- **Restore, rewind, fork.** A restore names a snapshot the history
  holds, and the next loop starts from it, its bytes trusted only by
  their hash; one that does not match loses the workspace before it
  starts, and parks the loop once, until a person lets it go on as it
  stands. A person's restore rewinds the session, and nothing is
  deleted. A child's fork is a copy of its own, and a fork whose
  snapshot is refused spends nothing (ADR 1030).
- **Wait on sub-agents.** The call answers the children still running,
  and the agent's loop waits, holding nothing, until one reports. With
  none running, it is refused.
- **Purge.** When a deleted session is purged, its files, its
  workspace, the records of its commands, and its snapshots go with its
  history. A tenant's bases go with the tenant.

## The rules

- **The model's words decide nothing.** Policy reads the call's facts,
  never its explanation.
- **A message buys no power.** A person starts or talks to an agent only
  if the org lets them make every kind of call it has (ADR 1012).
- **An approval is for one call.** A different input is a different call,
  and asks again. The call is known by a hash of its input keyed by the
  session ([privacy](../privacy/README.md)), so the same input hashes
  apart in two sessions, and confirms nothing once the key is revoked.
- **A secret never enters a step.** A tool names the secrets it may use.
  Each use is recorded by name, the value is kept out of everything the
  agent sees, and the engine's own credentials never reach a tool.
- **Isolation is never weakened.** A workspace that cannot be had as the
  session asks is refused, never swapped for something weaker.
- **A report wakes only its own job.** A job's report counts only when
  it names a job the agent waits on, by the tool's name for it, in the
  session it is sent to, and only the first one does. Any other is
  refused, with nothing written and nothing woken.
- **A call reads its own session.** A tool that reads the session's
  records reads the one the call was made in, never one its input names:
  a file another session holds answers as one that does not exist.
- **A file opens only for its session.** It is bound to its session and
  its attachment, so a read under another session finds nothing, and
  once the session's key is revoked it is noise.
- **Every policy belongs to one org.**

## How another namespace composes it

The agent's loop asks where each call stands, runs it, and writes the
response it gets back into the session's [steps](../agent_steps/README.md). A
person's decision lands in the same history. Where a tool runs, the
workspace and the commands in it, is the infrastructure's
([infra](../../../../../infra/README.md)).
