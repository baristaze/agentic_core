"""A step's header: its shape, typed per type, readable while its content is
sealed. Each header names its `kind`, and a step holds the one its type
fixes (`agent_steps.types.agent_step.HEADER_KINDS`). A header carries ids, names,
counts, flags, and the cause of a loop's end or park, which names what a
kind declares; never what a person typed into a session or a tool
returned.

An input and a tool request name their principal, and a model request its
spender: the attribution the audit reads, typed where the step is made, so
no step is stored without it."""

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, model_validator

from acme.integrations.model_providers.files import MOST_CALL_FILES
from acme.integrations.model_providers.types import ErrorKind, StopReason, Usage
from acme.om.agent_steps.types.content import MAX_NAME, Stored
from acme.om.attribution.types.authority import AuthorityMode, Visibility
from acme.om.attribution.types.principal import AgentRef, Principal
from acme.om.base import OmBase
from acme.om.context import Role
from acme.om.language_models.types.fill import FillSwitch


class ControlCommand(StrEnum):
    """What a `control` step records: a command that travels out of band."""

    PAUSE = "pause"  # parks the loop at its next safe point
    RESUME = "resume"  # clears a pause
    CANCEL = "cancel"  # ends the loop `cancelled`, and its children's
    INTERRUPT = "interrupt"  # stops a tool that can be stopped
    COMPACT = "compact"  # asks for a compaction before the next call
    APPROVE = "approve"  # a person's decision on one exact tool call
    DENY = "deny"
    UNLOCK = "unlock"  # clears any park, such as by a raised budget
    RESTORE = "restore"  # the workspace's next prepare starts from a snapshot the history names


MAX_CAUSE = 500
"""The most characters of a cause: a longer one, such as a long setup
command, is cut to it, never refused, so the step that ends or parks a loop
is always written."""


def _clipped(value: object) -> object:
    """A cause past `MAX_CAUSE` cut to it, its last character an ellipsis."""
    if isinstance(value, str) and len(value) > MAX_CAUSE:
        return value[: MAX_CAUSE - 1] + "…"
    return value


Cause = Annotated[Stored, BeforeValidator(_clipped), Field(min_length=1, max_length=MAX_CAUSE)]
"""Why a loop ended or parked, as a person reads it: composed from what the
kind declares, such as a setup command and its exit code, or what a
provider cannot meet. Never a command's output, a process's environment, or
the host's state, which reach the log alone."""


class ParkReason(StrEnum):
    """Why a loop waits, and so what clears it."""

    PERSON = "person"  # a question, an approval, a deadline, a principal to reassign
    PROVIDER = "provider"  # an outage, a rate limit, a billing or credential error
    SPEND_BUDGET = "spend_budget"  # the gate refused
    LEASABLE_RESOURCE = "leasable_resource"  # a leasable resource or a workspace, in line
    JOB = "job"  # a long-running tool job is working
    CHILDREN = "children"  # sub-agents have not reported
    HANDOVER = "handover"  # a person holds the environment
    PAUSE = "pause"  # a principal paused


class ToolFailure(StrEnum):
    """The class of a tool failure, decided where the failure happens. The
    model reads it with advice on what to do next."""

    INVALID_INPUT = "invalid_input"  # the input failed its schema; the model can correct it
    TRANSIENT = "transient"  # worth retrying
    TIMEOUT = "timeout"  # ran out of time
    DENIED = "denied"  # policy or a person said no
    INTERRUPTED = "interrupted"  # stopped mid-run, or its outcome is unknown
    PERMANENT = "permanent"  # will not work as asked


class LoopOutcome(StrEnum):
    """The five ways a loop ends. A park is none of them."""

    SUCCEEDED = "succeeded"  # the kind's done rule was met and its result gate accepted
    FAILED = "failed"  # a conclusion, with evidence, that the objective cannot be met
    INCONCLUSIVE = "inconclusive"  # stopped without a conclusion
    CANCELLED = "cancelled"  # a principal cancelled it
    ERRORED = "errored"  # an error no park can clear


PERSON_ONLY = frozenset({ParkReason.PERSON, ParkReason.HANDOVER, ParkReason.PAUSE})
"""The reasons only a person clears: a question, a hand-over, a pause."""


class JobPark(OmBase):
    """The job a loop parks on: its key, the id of the call's request; the
    tool's own name for the work; the budget hold it started under, when it
    spends; and the request in line whose grant starts it, when its tool
    asked in line, kept past the grant so the tool's cancel ends its lease.
    Ids and a name, never what the work said."""

    key: UUID
    handle: Stored = Field(min_length=1, max_length=MAX_NAME)
    spend_hold_id: UUID | None = None
    request_id: UUID | None = None


class WaitLinePark(OmBase):
    """The wait line a loop stands in for a leasable resource: the request it
    waits on, what it asked for (a kind, and the leasable resource when it
    named one), and where it stood when the loop parked, its place (1 is next
    in some wait line it stands in) and the estimate of its wait. Ids, a
    kind, and numbers, never what the work said."""

    request_id: UUID
    kind: Stored = Field(min_length=1, max_length=MAX_NAME)
    leasable_resource_id: UUID | None = None
    place: int | None = Field(default=None, ge=1)
    estimate_seconds: float | None = Field(default=None, ge=0)


class Park(OmBase):
    """What a parked loop waits on: its reason, what clears it, and when it
    tries again by itself. No retry time means only a person can unblock it,
    so a park only a person clears carries none, except a park in line,
    which the grant or its request's end without one clears. A park on a
    started job names it, and tries again at the job's deadline. A park in
    line for the job its grant starts names both, and tries again at the
    job's deadline too."""

    reason: ParkReason
    unlock: Stored = Field(min_length=1, max_length=MAX_NAME)
    """What clears the park, named as a kind or an id (`approval`, a job's
    id), never as content."""
    retry_at: datetime | None = None
    unsettled: bool = False
    """Written before its run settled the calls a lost run left open, so a
    call open at it may have started: the run that resumes it settles each
    by its effect."""
    job: JobPark | None = None
    wait_line: WaitLinePark | None = None
    cause: Cause | None = None
    """Why it waits, when the engine can name it: a workspace's refusal,
    such as a base still being built, or a key or an account a provider
    refused, and who must act on it. None says no more than its reason."""
    holder: UUID | None = None
    """The user who holds the environment, on a hand-over alone: only they
    give it back, or unlock it in person. A hand-over parked before the
    engine named its holder names none."""

    @model_validator(mode="after")
    def _a_person_sets_no_clock(self) -> Self:
        if self.retry_at is not None and self.reason in PERSON_ONLY:
            raise ValueError(f"a {self.reason.value} park is cleared by a person, never by a time")
        if self.holder is not None and self.reason is not ParkReason.HANDOVER:
            raise ValueError("only a hand-over names the person who holds it")
        waits_for = ParkReason.JOB if self.wait_line is None else ParkReason.LEASABLE_RESOURCE
        if self.job is not None and (self.reason is not waits_for or self.retry_at is None):
            raise ValueError(
                "only a job park names a job, or a park in line for the job its grant "
                + "starts, and it tries again at the job's deadline"
            )
        if self.wait_line is not None and (
            self.reason is not ParkReason.LEASABLE_RESOURCE
            or (self.retry_at is not None and self.job is None)
        ):
            raise ValueError(
                "only a resource park names a line, and a grant clears it, not a time, "
                + "but for the deadline of the job the grant starts"
            )
        return self


class ToolOutputRef(OmBase):
    """The handle of a text kept whole as a tool output, outside the step: a
    tool result, or a child's report to its parent. It holds the tool output's
    id and how many characters it holds. The step keeps the text's head and
    tail; `read_tool_output` pages through the rest by the id."""

    id: UUID
    characters: int = Field(gt=0)


HASH_SCHEME = "hmac-sha256:"
"""The scheme of a snapshot's hash: its bytes, hashed under a key of its
session's."""

SNAPSHOT_HASH = re.compile(rf"^{HASH_SCHEME}[0-9a-f]{{64}}$")


class SnapshotHolds(StrEnum):
    """What a workspace's snapshot holds."""

    WORKSPACE = "workspace"  # everything its commands could write, as one archive
    DIRECTORY = "directory"  # its directory's files alone, in parts; the rest is its base's


class AgentWorkspaceSnapshot(OmBase):
    """A workspace's snapshot as the history names it: its id, the hash of
    its bytes keyed by its session, so once the key is revoked nothing can
    confirm what it held, its size, the workspace it was taken from (the
    session's own, or its parent's when a child started from it), and what
    it holds. The bytes live in the store, sealed under the session's key.
    One that holds a directory alone is kept in parts, each sealed on its
    own; its hash is that of the manifest that names them, and its size
    the directory's archive's."""

    id: UUID
    hash: str = Field(pattern=SNAPSHOT_HASH.pattern)
    size: int = Field(ge=0)
    agent_workspace_id: UUID
    holds: SnapshotHolds = SnapshotHolds.WORKSPACE


class InputHeader(OmBase):
    """A `message` or an `event`. `waking` is set when the input arrives, by
    the adopter's routing: a waking input starts a loop on an idle session.
    Left None, it takes its type's default when the step is built
    (`agent_steps.types.agent_step.WAKES_BY_DEFAULT`): a principal's message wakes, and
    an event from outside does not.

    `principal` is the authority it arrives on: the person or program that
    wrote a message, the principal a child's spawn ran under for its
    parent's message, or the one the adopter's routing delivers an event
    under. `agent` names the agent that wrote it, when its actor is an
    agent. `untrusted` carries that agent's session's mark to the session
    it reaches, and is set on any input that carries a file, which is data
    whoever attached it (`agent_steps.types.agent_step.AgentStep`). `holds_private` carries
    whether that agent's session holds private data, so a child's report
    makes its parent hold what the child held. `tool_output` is the handle of a
    child's report above the size bound, whose head and tail are the step's
    two text blocks.

    `participant` is set by the history on a message from a person who
    takes part in the session and does not steer it: it is data, labelled
    with its author, and it never instructs, wakes, or pays
    (`attribution.rules.principal_authored`)."""

    kind: Literal["input"] = "input"
    waking: bool | None = None
    principal: Principal
    agent: AgentRef | None = None
    untrusted: bool = False
    holds_private: bool = False
    tool_output: ToolOutputRef | None = None
    participant: bool = False


class DecidedCall(OmBase):
    """The tool call a person's approve or deny decides: its tool and its
    input's hash, as its request recorded them, and who decided, with the
    role they held in the tenant then. The history writes both in the name
    of the context that appends the decision (`attribution.rules.decided_by`),
    and a decision counts only while the tenant's policy lets that role
    decide the call's class (`tools.rules.decides`). The control step
    references that request. An approval holds until `expires_at`; a
    denial holds for good and carries none."""

    tool: Stored = Field(min_length=1, max_length=MAX_NAME)
    input_hash: Stored = Field(min_length=1, max_length=MAX_NAME)
    decided_by: UUID
    role: Role
    expires_at: datetime | None = None


class ControlHeader(OmBase):
    """`call` is the decided call of an approve or a deny, and of nothing
    else. `snapshot` is what a restore starts the workspace from, and is
    named by nothing else. `principal` is who sent it: a principal's control
    names them, and the engine's own names none."""

    kind: Literal["control"] = "control"
    command: ControlCommand
    call: DecidedCall | None = None
    snapshot: AgentWorkspaceSnapshot | None = None
    principal: Principal | None = None

    @model_validator(mode="after")
    def _a_decision_names_its_call(self) -> Self:
        decides = self.command in (ControlCommand.APPROVE, ControlCommand.DENY)
        if decides != (self.call is not None):
            raise ValueError(
                "an approve or a deny names the call it decides, and nothing else does"
            )
        if (self.command is ControlCommand.RESTORE) != (self.snapshot is not None):
            raise ValueError("a restore names the snapshot it starts from, and nothing else does")
        if self.call is not None and (
            (self.command is ControlCommand.APPROVE) != (self.call.expires_at is not None)
        ):
            raise ValueError("an approval expires, and a denial does not")
        return self


class ModelRequestHeader(OmBase):
    """One call of one model role. Its content is empty: it references the
    inputs it delivered, and records the window it read by reference: the
    fill it was sized for and the fill set's version that named it, its left
    edge (the first step it reads verbatim), and the summary it reads before
    them. `prompt_hash` is a hash of the rendered prompt keyed by the
    session, so a cache regression is a query and a replay is checked by it.
    `speaker` is the principal behind the latest principal-authored input
    the model has received, this request's included: the person a delegated
    call it leads to runs under. `spender` pays for the call. `spend_hold_id` is
    the budget hold the call's worst case was reserved by before the
    request was written, so a run that finds the request unanswered after
    a crash settles that hold rather than leaving it held."""

    kind: Literal["model_request"] = "model_request"
    role: Stored = Field(min_length=1, max_length=MAX_NAME)
    spender: Principal
    speaker: Principal | None = None
    fill: Stored = Field(min_length=1, max_length=MAX_NAME)  # provider/model
    fill_set_version: int = Field(ge=1)
    left_edge: int = Field(ge=1)
    summary_id: UUID | None = None
    prompt_hash: Stored = Field(min_length=1, max_length=MAX_NAME)
    spend_hold_id: UUID | None = None


class ModelResponseHeader(OmBase):
    """A response saved once, whole, when its stream ends. `truncated` marks
    a stream that broke, or a reply cut by its output bound, holding what
    arrived; `abandoned` marks the close of a request that never got its
    response, written by the run that saw its call fail or by a new run
    that found it open. `stop_reason` is why the provider stopped, when it
    said. `refused_files` names, by attachment id, the files a call carried
    when its provider refused it whole, and `refusal` the kind of that
    refusal: no later request carries them."""

    kind: Literal["model_response"] = "model_response"
    truncated: bool = False
    abandoned: bool = False
    usage: Usage | None = None  # what the provider reported the call used
    stop_reason: StopReason | None = None
    refused_files: tuple[UUID, ...] = Field(default=(), max_length=MOST_CALL_FILES)
    refusal: ErrorKind | None = None


class ToolRequestHeader(OmBase):
    """One tool call, referencing the tool-use block of the response that
    asked for it (`tool_use_id`, with that response among the step's
    `refs`) and carrying its input's hash, never its input, and the class
    of power its tool exercises, which decides who may approve it. The
    agent acts (`agent`); the call runs under `principal`, whom `authority`
    chose and the adopter's transition answered for on this call.
    `workspace` says whether the call reaches the session's workspace: its
    run prepares the workspace before it, and a snapshot taken before it
    no longer holds the workspace once it may have run."""

    kind: Literal["tool_request"] = "tool_request"
    tool: Stored = Field(min_length=1, max_length=MAX_NAME)
    tool_use_id: Stored = Field(min_length=1, max_length=MAX_NAME)
    input_hash: Stored = Field(min_length=1, max_length=MAX_NAME)
    principal: Principal
    authority: AuthorityMode
    agent: AgentRef
    authorization_class: Stored = Field(min_length=1, max_length=MAX_NAME)
    workspace: bool = True


class AcceptedResult(OmBase):
    """A result the kind's result gate accepted: the outcome its loop ends
    with, and whether a gate that knows the evidence judged it."""

    outcome: LoopOutcome
    verified: bool = False


class ToolResponseHeader(OmBase):
    """A result, or the class of the failure the call met. `interrupted`
    marks a call stopped before it answered, its outcome unknown, so the
    model verifies before it retries. `tool_output` is the handle of a result
    above the size bound, whose head and tail are the first two parts of the
    step's result. `accepted` is the verdict on a result submitted through
    the kind's result tool, kept in the history so the loop ends on it even
    after a park or a lost run. `unstarted` marks a call answered before
    any run started it, as a refused workspace answers one: it touched
    nothing, so the latest snapshot still holds the workspace."""

    kind: Literal["tool_response"] = "tool_response"
    failure: ToolFailure | None = None
    tool_output: ToolOutputRef | None = None
    accepted: AcceptedResult | None = None
    unstarted: bool = False

    @model_validator(mode="after")
    def _a_failure_accepts_nothing(self) -> Self:
        if self.accepted is not None and self.failure is not None:
            raise ValueError("an accepted result is no failure")
        return self

    @property
    def interrupted(self) -> bool:
        return self.failure is ToolFailure.INTERRUPTED


class SummaryHeader(OmBase):
    """The range of the history a summary stands for when a model reads it."""

    kind: Literal["summary"] = "summary"
    first_seq: int = Field(ge=1)
    last_seq: int = Field(ge=1)

    @model_validator(mode="after")
    def _a_range(self) -> Self:
        if self.last_seq < self.first_seq:
            raise ValueError("a summary's range ends before it starts")
        return self


class ParkedHeader(OmBase):
    """A `parked` step writes no outcome: the loop is suspended, not ended."""

    kind: Literal["parked"] = "parked"
    park: Park


class LoopEndedHeader(OmBase):
    """A loop's outcome, and its cause when the engine can name it, such as
    the setup command that failed and its exit code. None says no more than
    the outcome."""

    kind: Literal["loop_ended"] = "loop_ended"
    outcome: LoopOutcome
    cause: Cause | None = None


class ToolsetSwitch(OmBase):
    """What a `switched` step says of a load: the toolset, its version, and
    the tools the load added to the session's registry, in the order they
    render, after every tool the registry held before."""

    name: Stored = Field(min_length=1, max_length=MAX_NAME)
    version: int = Field(ge=1)
    tools: tuple[Stored, ...] = Field(min_length=1)


class StandingSwitch(OmBase):
    """What a `switched` step says of the session's standing text: how many
    characters it holds. The text is the step's content, sealed at rest as
    every step's is; a switch to none holds no text."""

    chars: int = Field(ge=0)


class SteerSwitch(OmBase):
    """What a `switched` step says of the session's steer: the principal who
    steers it from here, and who moved it there, the history's to write
    (`attribution.rules.switched_by`): the steerer who handed it over, or a
    holder of `manage_agent_sessions` who took it."""

    steerer: Principal
    by: Principal


class VisibilitySwitch(OmBase):
    """What a `switched` step says of who sees the session: org-wide or
    private from here, and who switched it, the history's to write. Only
    its creator's switch counts (`agent_sessions.rules.projected`)."""

    visibility: Visibility
    by: Principal


class SwitchedHeader(OmBase):
    """A switch, explicit: the fill set's new version and both fills it
    names, a toolset a load added to the session's registry, with the
    tools it added, the session's standing text, its steerer, or who sees
    it. A switch is never silent, so no fill changes, no tool joins a
    request, no standing text changes, and no steer or sight of the session
    moves, without one."""

    kind: Literal["switched"] = "switched"
    fills: FillSwitch | None = None
    toolset: ToolsetSwitch | None = None
    standing: StandingSwitch | None = None
    steer: SteerSwitch | None = None
    visibility: VisibilitySwitch | None = None

    @model_validator(mode="after")
    def _one_switch(self) -> Self:
        named = (self.fills, self.toolset, self.standing, self.steer, self.visibility)
        if sum(each is not None for each in named) != 1:
            raise ValueError(
                "a switch names one of a fill switch, a toolset, standing text, a steer, "
                "or a visibility"
            )
        return self


class SnapshotHeader(OmBase):
    """A `snapshotted` step: the snapshot the session now holds."""

    kind: Literal["snapshot"] = "snapshot"
    snapshot: AgentWorkspaceSnapshot


class MarkHeader(OmBase):
    """A lifecycle mark with nothing of its own to say: `resumed`,
    `environment_changed`."""

    kind: Literal["mark"] = "mark"


StepHeader = Annotated[
    InputHeader
    | ControlHeader
    | ModelRequestHeader
    | ModelResponseHeader
    | ToolRequestHeader
    | ToolResponseHeader
    | SummaryHeader
    | ParkedHeader
    | LoopEndedHeader
    | SwitchedHeader
    | SnapshotHeader
    | MarkHeader,
    Field(discriminator="kind"),
]
