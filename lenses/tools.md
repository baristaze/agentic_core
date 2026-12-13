# Tools

Group id: `tools`. Covers Tools, The Runtime, and Workspace Snapshots of
`agentic_core_spec.md`.

This group judges where the engine touches the world: the tool contract,
the registry, authorization classes, policy and approvals, execution and
jobs, the failures the model reads, secrets, the runtime tools execute
in, and the snapshots that keep a workspace whole. It leaves the
recovery of a tool call after a crash to `steps`, the untrusted mark and
the rule of two to `trust`, a park on an approval or a job to `bounds`,
the gate a spending job passes to `bounds`, and the loud null transport
of a session with no workspace to `privacy`.

## TOL-01 Every tool declares its contract

**Principle.** Every tool declares a name and a description, which are
what the model sees and are versioned with the kind, since descriptions
are prompts; a typed input schema that refuses unknown fields; a typed
output, rendered to the model within a size bound, which may carry files
the model reads beside its text; its own timeout; its
authorization class; its effect; whether it is interruptible; its mode,
`sync` or `job`; and whether its calls reach the session's workspace,
which a tool that says nothing does. A preflight is optional: it refuses
a call that cannot succeed before anyone is asked to approve it. Tools
from native code, MCP servers, and sub-agents take one contract.

**Source.** Tools, The Tool Contract; The Registry.

**Look for.** The tool declaration type and every tool built on it; the
input schema's handling of unknown fields; where descriptions live and
how they are versioned.

**Violation.** A tool with no class, no effect, no timeout, or no mode;
a tool that says its calls reach no workspace and runs a command or
touches a file through its runtime; a gate that reads that declaration,
such as a rule of two that reads the egress of the workspace a call was
given rather than the session's; an input schema that accepts unknown
fields; a description changed outside the kind's version; a sub-agent or
an MCP tool registered through a second contract. (An effect declared
safer than the tool is TOL-02.)

**Severity.** medium

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/types/tool.py` and
`scaffold/acme_root/om/src/acme/om/tools/tool.py`

**Check.** `agentic-check` decides that every `ToolSpec` built without
unpacking a mapping names its class, effect, timeout, interruptibility,
and mode; the rest is judged.

## TOL-02 A tool's effect says what a repeat may do

**Principle.** A tool's effect decides what may be repeated. `read_only`
reads. `idempotent` is safe to repeat, natively or under the idempotency
key. `unsafe` is a tool where a repeat may duplicate a side effect. The
declared effect is what a repeat of the tool would do, because recovery
and the engine's own retries act on it.

**Source.** Tools, The Tool Contract; Policy.

**Look for.** Each tool's declared effect beside what its code does; the
key an idempotent tool passes to the system it calls.

**Violation.** A tool that creates, sends, or charges declared
`read_only`, or declared `idempotent` with no key behind the repeat, so
recovery runs it twice (STP-11); a key the tool receives and drops.

**Severity.** high

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/types/tool.py` and
`scaffold/acme_root/om/src/acme/om/tools/tool.py`

**Check.** review

## TOL-03 The registry is the agent's power

**Principle.** An agent's tool registry is its power: an agent without a
workspace tool cannot touch a workspace, whatever the model asks for. A
message to a session enqueues its loop, so the guideline's enqueue rule
applies to the registry: a principal may start or instruct a session of
a kind only if it may make each kind of call the registry offers, a
deferred toolset's and an attached toolset's included. Policy then gates
each call on its own, since an agent picks its calls at runtime.

**Source.** Tools, The Registry.

**Look for.** How a tool call from the model is resolved to a tool; the
permission check on starting or messaging a session; what that check
compares against the kind's registry, its deferred toolsets, and the
toolsets the loop's hooks attach to the session.

**Violation.** A tool resolved from a name the model chose that the
registry does not hold, a waiting tool of a deferred toolset before its
load among them; a session started or messaged by a principal who may
not make every kind of call its registry offers, a deferred toolset's
or an attached toolset's included, so a message buys calls its sender
may not make.

**Severity.** high

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/registry.py`

**Check.** review

## TOL-04 An MCP server's annotations are hints, never authority

**Principle.** Where tools come over MCP, each takes the same contract,
and the adopter's registry assigns its class and effect; the server's
read-only, destructive, and idempotent hints are hints, never authority.
A server's definitions are pinned by hash, and a changed one is reviewed
before the registry serves it. Each call lists the server's tools again
and refuses a tool whose definition moved, with the reason, before it
runs. Each of the server's tools declares its credential, so a session
that may call one holds credentials. The credential is audited at each
use, resolved for the call, and redacted from all the server sends back.
A server that hangs or answers outside the protocol is refused within
the tool's own time.

**Source.** Tools, Tools over MCP.

**Look for.** Where an MCP tool's class and effect come from; the hash
pinned for each definition; what happens when a server's definition
changes after its tool was built; where the server's credential is
resolved, and what of the server's answer, its errors, or the client's
own log reaches a step or a log line; what bounds a call's connection.

**Violation.** A class or an effect read from a server's annotations; a
definition served with no pinned hash, or a changed one served before it
is reviewed; a call that reaches a tool its server changed since the
listing; a credential resolved before the call, or found in anything the
client hands back; a tool whose server names a secret and whose spec
declares none; a connection a hung server holds past the tool's time.

**Severity.** high

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/mcp.py` and
`scaffold/acme_root/integrations/src/acme/integrations/mcp/sdk.py`

**Check.** review

## TOL-05 A class names the power a tool exercises

**Principle.** A tool's authorization class is the kind of power it
exercises, and what policy keys on: `read`, `write`, `execute`,
`network`, `integration`, `spawn`, `configuration`, `credentials`,
`destructive`, or a domain class a product adds. Running code in the
workspace is one class, `execute`, because inside a sandbox a build
script runs arbitrary code. `destructive` covers irreversible changes
outside the workspace.

**Source.** Tools, Authorization Classes.

**Look for.** Each tool's class beside what the tool does.

**Violation.** A tool that runs a command classed anything but
`execute`; a tool that fetches an arbitrary URL classed `read`; an
irreversible change outside the workspace, such as a force push, classed
`integration`.

**Severity.** medium

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/types/tool.py`

**Check.** review

## TOL-06 Policy decides by class and target, never by the model's claims

**Principle.** A policy gives a call one of three decisions: allow,
require approval, or deny. It keys on the tool, its class, its effect,
and the attributes of what the call targets, never on what the model
says about the call. It is layered: the agent kind's defaults, narrowed
or loosened by the tenant, never past the platform's ceilings. What is
destructive, outward-facing, or expensive, or in a class the ceilings
mark as never unattended, waits for a person.
Preflight runs before the policy asks anyone.

**Source.** Tools, Policy.

**Look for.** The policy's inputs; how the kind's, the tenant's, and the
platform's layers combine; where preflight runs against the policy.

**Violation.** A decision that reads the model's stated reason, its
text, or a field of the tool input the model filled in to vouch for the
call; a tenant setting that loosens a call past a platform ceiling; a
destructive call allowed unattended.

**Severity.** high

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/types/policy.py` and
`scaffold/acme_root/om/src/acme/om/tools/rules.py`

**Check.** review

## TOL-07 An approval is a person's decision on one exact call

**Principle.** An approval is a person's decision, never the model's.
Requiring one parks the loop, and other allowed calls from the same
response proceed. By default it binds to the exact call, the tool and a
hash of its input, so a changed input is a new call. A policy may grant
a class for the rest of the loop or until a deadline, never a
destructive class or one the ceilings mark as never granted whole, or
bind an approval to a target chosen later. The approver holds the
approve permission for that class in the tenant, and a policy may
require someone other than the requester, or two people. An approval
expires. The decision is a control step.

**Source.** Tools, Approvals.

**Look for.** How an approval is requested, recorded, and matched to the
call it lets run; the hash it binds; its expiry; the approver's
permission check.

**Violation.** An approval the model or the agent's own step can give;
an approval matched by tool name alone, so a changed input runs on it; a
class grant for a destructive class, or for one the ceilings mark as
never granted whole; an approval that never expires.

**Severity.** high

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/rules.py` and
`scaffold/acme_root/om/src/acme/om/tools/impl/manager.py`

**Check.** review

## TOL-08 A tool's time is the least of three, and its whole tree stops

**Principle.** Each tool call in a response is its own request and
response pair, and every request is persisted before any call is
decided. The calls run one after another, in the order the model made
them, since they share one workspace, one stream, and one approval park.
A call that waits for a person is put off: the calls after it run in
order, the loop parks once they are answered, and the call is answered
once the person decides. A tool's time is the least of its own timeout,
the engine's limit, and the time left before the tree's deadline. When
it runs out, the tool's whole process tree goes with it. Output streams
while the tool runs.

**Source.** Tools, Execution.

**Look for.** How the time of a run is computed; what is stopped when it
runs out; whether the calls of one response are separate pairs, run in
the model's order, with a call that waits for a person put off until the
person decides.

**Violation.** A timeout that ignores the tree's deadline; a timeout
that stops the tool's process and leaves its children running; several
calls folded into one request step; the calls of one response run at
once, or allowed calls run out of the order the model made them.

**Severity.** medium

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/rules.py` and
`scaffold/acme_root/infra/src/acme/infra/transports/processes.py`

**Check.** review

## TOL-09 A job holds no runtime while it works

**Principle.** Where work outlives a run, a `job`-mode tool starts it
and returns a handle, and the loop parks on the job, releasing its
runtime. The job's completion arrives as an event that wakes the
session, and the tool response is written from it. A job carries its own
deadline, never later than the tree's, and cancelling the loop cancels
the job. A job whose work runs on a scarce resource waits in line for
it first, and the grant starts the job.

**Source.** Tools, Long-Running Jobs; Parking.

**Look for.** How a job is started, awaited, and completed; how its
completion is checked against the job the loop waits on before it wakes
anything; its deadline against the tree's; what cancelling the loop does
to it; how a job in line moves to its job's park once the grant starts
it.

**Violation.** A runtime held open while a job works; a job with no
deadline (the hold it under-covers is BND-03), or one past the tree's; a
job left running after its loop is cancelled; a model call, or a
notice, between the grant of a job in line and its start; a grant that
starts a job for a loop that stopped. (A second job started on
recovery is STP-11, and a spending job that skips the gate is BND-02.)

**Severity.** medium

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/tool.py` and
`scaffold/acme_root/om/src/acme/om/agents/impl/loop_tool_turn.py`

**Check.** review

## TOL-10 A tool failure has a class the model reads

**Principle.** A tool failure has a class, decided where the failure
happens: `invalid_input`, `transient`, `timeout`, `denied`,
`interrupted`, or `permanent`. The model reads it with advice on what to
do next. A command that exits non-zero is a result, not a failure. The
engine retries on its own only a `transient` failure of a `read_only` or
`idempotent` tool; whether to repeat an unsafe call is the model's
decision. A model that repeats the same failing call is nudged after a
few repeats.

**Source.** Tools, Failures the Model Reads.

**Look for.** Where each failure class is set; how a non-zero exit is
returned; the engine's own retry and the effects it allows.

**Violation.** A failure classed far from where it happened, or with no
advice; a failing test returned as a tool failure; an engine retry of an
`unsafe` call (the repeated side effect is STP-11).

**Severity.** medium

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/rules.py` and
`scaffold/acme_root/om/src/acme/om/agent_steps/types/header.py`

**Check.** review

## TOL-11 A secret is brokered, or short-lived and scoped

**Principle.** A tool names a secret and never sees one in a prompt. The
first answer is a broker, an egress proxy or a credential helper outside
the sandbox, which attaches the credential per destination, so the
agent's process never holds it. When a secret must enter a process, it
is resolved for one call by whatever executes the call, short-lived, and
scoped so that `execute` cannot exceed its class, then injected into
that one process, whose environment was stripped of the engine's own
credentials first. The audit records the secret's name, never its
value. The injection is the engine's deviation from the guideline.

**Source.** Tools, Secrets Never Enter a Step; Deviations from the
Guideline.

**Look for.** How each tool reaches a credential; the scope and lifetime
of any secret placed in a process; the environment a tool process starts
with; what the audit records.

**Violation.** A secret's value in a prompt, a tool input, or a step; a
long-lived or broadly scoped token in a tool's process; a tool process
that inherits the engine's environment; an audit entry that holds a
value.

**Severity.** high

**Shape.** `scaffold/acme_root/infra/src/acme/infra/transports/injection.py` and
`scaffold/acme_root/infra/src/acme/infra/transports/local.py`

**Check.** `agentic-check` decides that no tool input, tool output, or step
type declares a `SecretStr` or `SecretBytes` field; the rest is judged.

## TOL-12 Redaction stops accidents; scope and lifetime are the defense

**Principle.** A secret in a process the agent controls is assumed
disclosed to the agent. Redaction of every output, raw, encoded, and
escaped, stops an accidental display before anything is persisted,
streamed, or shown to the model, and never a deliberate leak. Streams
redact with a holdback as long as the longest secret, so a value split
across two parts is still caught. A workspace snapshot is scanned for
secrets before it is pushed.

**Source.** Tools, Secrets Never Enter a Step.

**Look for.** Where redaction runs against persisting, streaming, and
rendering; the encodings it matches; the stream's holdback; the scan
before a snapshot is pushed.

**Violation.** Redaction after a step is persisted or a part is emitted;
a match on the raw value alone; a stream with no holdback, so a split
value passes; a snapshot pushed unscanned.

**Severity.** high

**Shape.** `scaffold/acme_root/infra/src/acme/infra/transports/redaction.py`

**Check.** review

## TOL-13 Every tool runs through the transport, and none reaches past it

**Principle.** Where tools execute is a dependency carried by two
capabilities. A workspace provider prepares, releases, and purges the
place an agent works, to an isolation spec: a mode, an egress policy,
and resource limits. An execution transport runs a command there,
streamed, and reads, writes, and lists files there. Every tool that runs
a command or touches a file goes through the transport, and none reaches
past it to the engine's own host. A host that only executes tool calls
needs no access to the history, the models, or the record. Both
capabilities live under `infra/`. A call starts one process on the
host: an MCP server over stdio, whose tools run no command and touch no
file.

**Source.** The Runtime; The Object Model; Tools, Tools over MCP.

**Look for.** Every tool that runs a command or touches a file, and the
path it takes; any subprocess, file, or socket call in tool code outside
the transport; what a remote executor is given; the MCP servers reached
over stdio, and what their tools do.

**Violation.** A tool that opens a file or starts a process on the
engine's host, but the MCP client's stdio server; an MCP server over
stdio whose tools run commands or touch files; an isolation spec with no
egress policy or no limits; a transport whose executor needs the
history, a model, or the record to run a command.

**Severity.** high

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/tool.py` and
`scaffold/acme_root/infra/src/acme/infra/transports/__init__.py`

**Check.** `agentic-check` decides that a module defining a tool imports no
process, socket, or `shutil` module, and calls no `open()`, `os.open()`, or
`io.open()` and no `os` or `asyncio` function that starts a process; the
rest is judged.

## TOL-14 Isolation is refused, never weakened

**Principle.** Isolation is chosen up front and never weakened. A spec
the provider can never meet is refused before the first model call,
whole. A workspace is made at the first call that reaches it, or, when
its kind prepares early, beside the first model call: never before one.
A refusal that cannot clear ends the loop `errored`, each call left open
answered; one that may clear parks it on the resource, its call open to
run once the workspace comes. Either names its cause, never a command's
output or the host's state. A lost workspace parks the loop for a
person. The next loop that reaches a released instance prepares
another, and an `environment_changed` step tells the model what changed.

**Source.** The Runtime.

**Look for.** What a workspace provider does when it cannot meet a spec;
whether a spec it never meets is refused before the first model call,
and when the workspace is prepared; what an early prepare's first call
takes, and what a run that reaches no workspace does with one; what a
refusal's cause is composed from, and the step that carries it; how a
new environment is announced.

**Violation.** A fallback from a VM to a container, or from a container
to a directory on the host, when the stronger mode is unavailable; a
spec the provider can never meet found after the model has been called;
a workspace prepared before a model call, or for a run whose calls reach
none when its kind does not prepare early; an early prepare a model call
waits on, one started before that call goes out, so a run that parks on
an outage, the gate, or a key starts one, one the first call prepares
past when it made what that call needs, one that outlives its run, or
one whose unused instance is kept, snapshotted, not counted, or let go
after its run's end or park is written; an early prepare of a workspace
kept by snapshots that may hold what no snapshot holds; a call that
waits for a workspace lost, or run twice once it comes; a refusal that
may clear ending the loop, or one that cannot clear parking it, or
ending it with a call left open; a refusal's cause that holds a
command's output, an environment, or the host's own state, or one the
refusal names that its loop's end or park drops; a workspace rebuilt
from something else when what it is rebuilt from is gone; a new
environment with no `environment_changed` step.

**Severity.** high

**Shape.**
`scaffold/acme_root/infra/src/acme/infra/agent_workspaces/__init__.py` and
`scaffold/acme_root/om/src/acme/om/tools/manager.py`

**Check.** review

## TOL-15 A snapshot is kept whole, trusted by its hash, and holds no credential

**Principle.** A provider that can snapshots a workspace whole: all its
commands could write, or a VM's directory, as each VM starts on its base.
One that cannot refuses a snapshot before anything runs. The run
that holds a `snapshot` workspace snapshots it at its end, and lets the
instance go only once a snapshot holds it. A snapshot is sealed under
its session's key, stored under a keyed hash, and named by a
`snapshotted` step; a VM's directory is held to a bound, then kept in
parts, each sealed and hashed. A restore trusts only those hashes and
replaces the workspace whole; one that cannot load parks the loop once.
It never holds a credential or an injected secret's value.

**Source.** Workspace Snapshots.

**Look for.** The provider's snapshot and its prepare from one; where
the loop takes one at a run's end and what the next run starts from;
where the hash is held to the step's and the broker's credentials
detached; what a restore that cannot load does after a person's unlock;
where a fork takes its parent's workspace and the copy it makes, and
what a purge and a key's revocation remove; for a VM, where the bound
is checked against the directory before it is packed, what a store that
fails part way removes, where each part is held to its hash on a restore
and when the VM it replaces goes, and that the pack is dropped however
the snapshot ends.

**Violation.** A snapshot of part of what the commands wrote, such as a
host directory kept as if whole, or a released container's volume on a
fresh instance; an instance let go that no snapshot holds; the latest
snapshot passed over for a call that reached no workspace, or one taken
by a run that held none; a restore
from bytes whose hash was not checked, on an image named by a tag, or a
half-restored workspace left to run; a lost restore tried again at each
unlock; a credential or an injected secret's value in a kept snapshot; a
fork that starts from a snapshot older than its spawn, or takes a slot
or makes a child before its snapshot is taken; a cache that keeps a
fork's snapshot as its own; a copy of a session that keeps no content at
rest; a child whose writes reach its parent's workspace; or, for a VM,
a disk kept as a session's snapshot, a directory packed before the bound
is checked, a pack left in the VM after it fails, a part stored in the
clear or under another session's key, the parts of a failed archive left
beside the snapshot before it, a restore that replaces the archive it
read, one that destroys the VM it replaces before the new one holds the
whole directory, or one that leaves a half-restored VM.

**Severity.** high

**Shape.**
`scaffold/acme_root/infra/src/acme/infra/agent_workspaces/vm.py` and
`scaffold/acme_root/om/src/acme/om/tools/impl/snapshots.py`

**Check.** review

## TOL-16 A base is built once, and its setup's egress reaches no workspace

**Principle.** A base's setup runs once per tenant, in a workspace of
its own, with the setup's egress alone, and is given no secret and no
session's content. Its snapshot is kept under the tenant alone, keyed
by a hash of the mode, the image, the commands, and the egress, so a
changed base is built again. Every workspace on it starts from that
snapshot and runs with its own egress. Two prepares racing on a base
build it once; a setup command that fails keeps nothing, and the loop's
end names the command and how it ended, never what it wrote. A provider
that cannot snapshot refuses a base, and one never starts a based
workspace on the bare image.

**Source.** Workspace Snapshots.

**Look for.** Where the setup's commands are built: their secrets,
their environment, and the spec of the workspace they run in; the key a
base is stored and read under, and the tenant it is read for; what a
failed or timed-out command leaves in the store and on the host; what a
workspace found again keeps of its own files.

**Violation.** A setup command given a secret, a session's content, or
the engine's environment; a workspace on a base that holds the setup's
egress; a base read under another tenant, or under a key that misses a
part of its declaration; a half-built base kept, or a build's workspace
left behind; a workspace's own files replaced by the base's when it is
found again.

**Severity.** high

**Shape.** `scaffold/acme_root/om/src/acme/om/tools/impl/bases.py` and
`scaffold/acme_root/infra/src/acme/infra/agent_workspaces/container.py`

**Check.** review
