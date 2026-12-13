"""Pure rules of a loop: which loop a session has open, what of it is still
unanswered, which controls ask something of it, how long a provider's
error or a workspace no host can give yet is waited on, when a call that
keeps failing earns a notice, and the steps the engine writes of its own. Values in, values out; no clock, no
storage.

A loop's history is read the same way by the run that writes it and by a
run that takes it up after a crash, so the loop never needs to remember
where it was: the steps say it."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import ValidationError

from acme.integrations.model_providers.calls import (
    ModelCall,
    ModelReply,
    TextDelta,
    ThinkingDelta,
    ToolSpec,
    ToolUseDelta,
)
from acme.integrations.model_providers.calls import StreamPart as ProviderPart
from acme.integrations.model_providers.failures import ModelCallFailed
from acme.integrations.model_providers.types import ErrorKind, StopReason
from acme.om.agent_sessions.rules import held_private
from acme.om.agent_sessions.types.agent_session import AgentSession
from acme.om.agent_steps.rules import arrives, completes
from acme.om.agent_steps.types.agent_step import (
    Actor,
    AgentStep,
    AgentStepType,
    Origin,
    switches_standing,
)
from acme.om.agent_steps.types.content import Children, Content, TextBlock, ToolUseBlock
from acme.om.agent_steps.types.header import (
    ControlCommand,
    ControlHeader,
    InputHeader,
    JobPark,
    LoopEndedHeader,
    LoopOutcome,
    MarkHeader,
    ModelRequestHeader,
    ModelResponseHeader,
    Park,
    ParkedHeader,
    ParkReason,
    SnapshotHeader,
    SnapshotHolds,
    ToolRequestHeader,
    ToolResponseHeader,
    ToolsetSwitch,
)
from acme.om.agent_steps.types.stream import StreamPart, TextPart, ThinkingPart, ToolInputPart
from acme.om.agents.types.kind import AgentKind
from acme.om.agents.types.report import Report
from acme.om.attribution.rules import principal_authored
from acme.om.attribution.types.principal import Principal
from acme.om.tools.native.ask_person import ASK_PERSON
from acme.om.tools.native.load_toolset import description as load_toolset_description
from acme.om.tools.native.wait_for_sub_agents import WAIT_FOR_SUB_AGENTS
from acme.om.tools.registry import ToolRegistry
from acme.om.tools.types.call import JobCompletion
from acme.om.tools.types.toolset import LOAD_TOOLSET
from acme.om.windows.rules import exchanges
from acme.om.windows.types.kind import KindPrompts
from acme.timing import RetryPolicy

NUDGE = (
    "Your turn ended without a tool call. Go on with the work, or submit your "
    "result through {tool}."
)
"""The engine's notice to a kind that ends its loops through a result tool,
when a turn neither continued nor submitted."""

PAUSED = "Your turn was paused before it ended. Go on from where it stopped."
"""The engine's notice after a provider paused a long turn."""

CUT = (
    "Your last reply reached its output limit and was cut before it ended, so "
    "it was not kept. Answer again within the limit: more briefly, or in parts "
    "over several turns."
)
"""The engine's notice after a reply was cut by its output bound: the reply
is kept truncated and never acted on, and the next request differs from the
one that was cut."""

HANDED_BACK = (
    "A person held this environment and worked in it by hand. It may not be "
    "as you last saw it. Their account follows as their message."
)
"""The engine's notice when a person gives the environment back."""

REWOUND = (
    "Your workspace was restored from a snapshot it was in before. What changed "
    "in it since that snapshot is gone: check the state of what you need again."
)
"""The engine's notice when a workspace starts from an earlier snapshot of its
own session."""

FORKED = (
    "Your workspace starts as a copy of your parent's, as it stood when you "
    "were spawned. What you write there never reaches your parent's workspace."
)
"""The engine's notice when a child's workspace starts from its parent's
snapshot."""

FROM_BASE = (
    "Only your workspace's directory was kept: what you installed or changed "
    "outside it comes from the workspace's base again. Check that the tools you "
    "need are still there before you use them."
)
"""The engine's notice when a workspace starts from a snapshot of its
directory alone: its files are as they were kept, and the rest is its
base's."""

LOST = (
    "Your workspace could not be restored from its snapshot: the snapshot is "
    "gone, or no longer matches what was kept. It goes on as it stood instead, "
    "and may lack what the snapshot held: check the state of what you need again."
)
"""The engine's notice when a restore cannot load and a person lets the loop
go on without it."""

REPEATED = (
    "The call {tool} failed {count} times in a row with the same input, and "
    "the same call will fail the same way again. Read its last error, then "
    "change the input, use another tool, or check what you assumed first."
)
"""The engine's notice when the model repeats a call that keeps failing.
The error streak still bounds the loop; the notice comes first."""

APPROVAL_UNLOCK = "approval"
SPENDER_UNLOCK = "spender"
"""What a person-park the loop writes waits on: a decision on a call, a
principal who can pay. A principal who holds the calls is attribution's
(`PRINCIPAL_PARK`)."""
AGENT_WORKSPACE_UNLOCK = "agent_workspace"
"""What a park on the session's workspace waits on: one no host can give
yet, on the resource, or one that was lost, for a person."""

LONGEST_BACKOFF = timedelta(days=1)
"""Where the loop's own wait between a provider's errors stops growing. It
lies past the retry cap, so it moves no wait the loop spends: a wait past
the cap parks the run, and the retry count stops the growth long before."""


OPERATOR = "an operator of the platform"
ADMIN = "an admin of the org"
"""Who fixes a key or an account a provider refused: an operator for the
platform's own key, an admin for a key the org saved."""

FIXES = {
    "billing": "{provider} refused the call for its account's billing: {who} settles it",
    "credential": "{provider} did not take the key: {who} replaces it",
    "permission": (
        "the key lacks what this call needs, a permission, a region, or a model: {who} grants it"
    ),
    "key": "the org holds no {provider} key: {who} saves one",
}
"""What a provider park on a key or an account says, by the cause its
unlock names, and who must act on it. The engine's own words: a provider's
message may hold what a request carried, and reaches the log alone."""


def fix_cause(provider: str, cause: str, tenants: bool) -> str | None:
    """Why a provider park on a key or an account waits, and who must act:
    `tenants` when the key is one the org saved, so an admin of the org
    fixes it; an operator fixes the platform's own. None for a cause the
    table does not hold."""
    text = FIXES.get(cause)
    who = ADMIN if tenants or cause == "key" else OPERATOR
    return None if text is None else text.format(provider=provider, who=who)


JOB_DEADLINE = "the job did not complete by its deadline, and was cancelled"
"""What a job's call answers when its deadline passes with no completion."""

JOB_UNSTARTED = "the job did not start by its deadline: no grant came, and it was cancelled"
"""What a job's call answers when its deadline passes while it waits in
line for the grant that starts it."""

JOB_GONE = "the job did not start: its request in line is gone"
"""What a job's call answers when the request whose grant would start it
is past its retention."""


@dataclass(frozen=True)
class StartedJob:
    """A job a loop parked on whose call no response answers yet: the
    call's request, the last park that names the job (in line until the
    grant starts it, on the job from then), and the first completion that
    names it by its key and handle, when one arrived."""

    request: AgentStep
    park: Park
    completion: JobCompletion | None

    @property
    def job(self) -> JobPark:
        assert self.park.job is not None
        return self.park.job


def started_jobs(steps: Sequence[AgentStep], loop_id: UUID) -> dict[UUID, StartedJob]:
    """Each job the loop parked on whose call is still open, by its key. A
    completion counts only when it is the event that names the call's
    request, and what it holds names the same key and the handle the park
    keeps: anything else that claims to end the job ends nothing."""
    requests: dict[UUID, AgentStep] = {}
    answered: set[UUID] = set()
    parks: dict[UUID, Park] = {}
    reports: dict[UUID, list[AgentStep]] = {}
    for step in steps:
        header = step.header
        if isinstance(header, ToolRequestHeader) and step.loop_id == loop_id:
            requests[step.id] = step
        elif step.type is AgentStepType.TOOL_RESPONSE and step.responds_to is not None:
            answered.add(step.responds_to)
        elif isinstance(header, ParkedHeader) and step.loop_id == loop_id:
            if header.park.job is not None:
                parks[header.park.job.key] = header.park
        else:
            ended = completes(step)
            if ended is not None:
                reports.setdefault(ended, []).append(step)
    found: dict[UUID, StartedJob] = {}
    for key, park in parks.items():
        request = requests.get(key)
        if request is None or key in answered or park.job is None:
            continue
        handle = park.job.handle
        completion = next(
            (
                said
                for said in (_completion(step) for step in reports.get(key, ()))
                if said is not None and said.key == key and said.handle == handle
            ),
            None,
        )
        found[key] = StartedJob(request, park, completion)
    return found


def _completion(step: AgentStep) -> JobCompletion | None:
    try:
        return JobCompletion.model_validate_json(step.as_text())
    except ValidationError:
        return None


def asked_by(steps: Sequence[AgentStep], request: AgentStep) -> Principal | None:
    """Who pays for a job a call starts: the spender of the model request
    whose response asked for the call. None when the history holds no
    such request."""
    by_id = {step.id: step for step in steps}
    for ref in request.refs:
        response = by_id.get(ref)
        if response is None or response.responds_to is None:
            continue
        asked = by_id.get(response.responds_to)
        if asked is not None and isinstance(asked.header, ModelRequestHeader):
            return asked.header.spender
    return None


@dataclass(frozen=True)
class OpenLoop:
    """The loop a session has open: its id, the seq of its first step, and
    the park it waits on when its latest mark is one."""

    loop_id: UUID
    start_seq: int
    park: Park | None


def engine_written(step: AgentStep) -> bool:
    """Whether a run wrote the step as part of its loop: everything but what
    arrives through the inbox, an input, a control, or the standing text a
    maker pins, and the engine's own notices among the inputs. A snapshot's
    step is written whenever its caller takes one, after a loop's end
    included, so it says nothing of which loop is open or what a loop did."""
    if step.type is AgentStepType.SNAPSHOTTED:
        return False
    if step.type.is_input():
        return step.actor is Actor.ENGINE
    return not arrives(step)


def open_loop(steps: Sequence[AgentStep]) -> OpenLoop | None:
    """The loop a run wrote steps of and no `loop_ended` closed, or None.
    Inputs and controls carry ids of their own, so only what a run writes
    says which loop is open."""
    loop_id: UUID | None = None
    park: Park | None = None
    for step in steps:
        if not engine_written(step):
            continue
        if step.type is AgentStepType.LOOP_ENDED:
            loop_id, park = None, None
            continue
        if step.loop_id != loop_id:
            loop_id, park = step.loop_id, None
        if isinstance(step.header, ParkedHeader):
            park = step.header.park
        elif step.type is AgentStepType.RESUMED:
            park = None
    if loop_id is None:
        return None
    return OpenLoop(loop_id, start_seq(steps, loop_id), park)


def start_seq(steps: Sequence[AgentStep], loop_id: UUID) -> int:
    """The seq of a loop's first step: its trigger, whose id is the loop's,
    else the first step that names the loop."""
    for step in steps:
        if step.id == loop_id or step.loop_id == loop_id:
            return step.seq
    return 0


def latest_response(steps: Sequence[AgentStep], loop_id: UUID) -> AgentStep | None:
    """The loop's latest complete response of the main model role: neither
    cut short nor abandoned."""
    ex = exchanges(steps)
    found = [response for response in ex.responses.values() if response.loop_id == loop_id]
    return max(found, key=lambda step: step.seq, default=None)


def open_calls(
    steps: Sequence[AgentStep], response: AgentStep
) -> list[tuple[ToolUseBlock, AgentStep | None]]:
    """Each tool use of `response` that no tool response answers yet, in the
    order the model made them, with its request when one was written."""
    requests: dict[str, AgentStep] = {}
    answered: set[UUID] = set()
    for step in steps:
        header = step.header
        if isinstance(header, ToolRequestHeader) and response.id in step.refs:
            requests[header.tool_use_id] = step
        elif step.type is AgentStepType.TOOL_RESPONSE and step.responds_to is not None:
            answered.add(step.responds_to)
    calls: list[tuple[ToolUseBlock, AgentStep | None]] = []
    for use in response.as_tool_uses():
        request = requests.get(use.id)
        if request is None or request.id not in answered:
            calls.append((use, request))
    return calls


def accepted_outcome(steps: Sequence[AgentStep], response: AgentStep) -> LoopOutcome | None:
    """The outcome a result submitted in `response` was accepted with, as
    its answer in the history records it, or None."""
    asked = {
        step.id
        for step in steps
        if step.type is AgentStepType.TOOL_REQUEST and response.id in step.refs
    }
    for step in steps:
        header = step.header
        if (
            isinstance(header, ToolResponseHeader)
            and step.responds_to in asked
            and header.accepted is not None
        ):
            return header.accepted.outcome
    return None


def report_of(
    steps: Sequence[AgentStep],
    loop: OpenLoop,
    *,
    outcome: LoopOutcome | None = None,
    park: Park | None = None,
) -> Report:
    """What a child tells its parent of `loop` as `steps` hold it, from its
    first step: the outcome it ended with, or the park it waits on; the
    result its gate accepted with that outcome; the text of its latest
    complete response that said something; and whether the cancel that
    ended it came down from its parent."""
    ex = exchanges(steps)
    responses = sorted(
        (step for step in ex.responses.values() if step.loop_id == loop.loop_id),
        key=lambda step: step.seq,
        reverse=True,
    )
    answer = next((text for step in responses if (text := step.as_text().strip())), None)
    accepted = None
    for step in steps:
        header = step.header
        if (
            outcome is not None
            and step.loop_id == loop.loop_id
            and isinstance(header, ToolResponseHeader)
            and header.accepted is not None
            and header.accepted.outcome is outcome
        ):
            accepted = header.accepted
    cancel = asked(steps, loop, ControlCommand.CANCEL)
    by_parent = (
        outcome is LoopOutcome.CANCELLED and cancel is not None and cancel.origin is Origin.PARENT
    )
    return Report(
        loop_id=loop.loop_id,
        outcome=outcome,
        park=park,
        accepted=accepted,
        answer=answer,
        cancelled_by_parent=by_parent,
    )


def ended_turn(response: AgentStep) -> bool:
    """Whether the model ended its turn in `response`: it called no tool,
    and its provider did not pause it."""
    header = response.header
    paused = isinstance(header, ModelResponseHeader) and header.stop_reason is StopReason.PAUSE
    return not response.as_tool_uses() and not paused


def judged(steps: Sequence[AgentStep], response: AgentStep) -> bool:
    """Whether a turn that called no tool was acted on: a step a run wrote
    in its loop follows it, such as a nudge."""
    return any(
        step.seq > response.seq and step.loop_id == response.loop_id and engine_written(step)
        for step in steps
    )


def nudges_before(steps: Sequence[AgentStep], response: AgentStep) -> int:
    """How many turns of the loop in a row, before `response`, neither
    called a tool nor were cut short."""
    count = 0
    for step in steps:
        header = step.header
        if step.seq >= response.seq or step.loop_id != response.loop_id:
            continue
        if not isinstance(header, ModelResponseHeader) or header.truncated or header.abandoned:
            continue
        called = any(block.kind == "tool_use" for block in step.content.blocks)
        count = 0 if called else count + 1
    return count


def asked(steps: Sequence[AgentStep], loop: OpenLoop, command: ControlCommand) -> AgentStep | None:
    """The latest `command` control since the loop began, or None."""
    found = None
    for step in steps:
        header = step.header
        if (
            step.seq > loop.start_seq
            and isinstance(header, ControlHeader)
            and header.command is command
        ):
            found = step
    return found


def pause_waits(steps: Sequence[AgentStep], loop: OpenLoop) -> bool:
    """Whether a principal's pause waits for the loop's next safe point: a
    pause since the loop began, since its last pause-park, and not undone
    by a resume after it."""
    since = loop.start_seq
    for step in steps:
        header = step.header
        if isinstance(header, ParkedHeader) and header.park.reason is ParkReason.PAUSE:
            since = max(since, step.seq)
    latest: ControlCommand | None = None
    for step in steps:
        header = step.header
        if step.seq > since and isinstance(header, ControlHeader):
            if header.command in (ControlCommand.PAUSE, ControlCommand.RESUME):
                latest = header.command
    return latest is ControlCommand.PAUSE


def question_waits(steps: Sequence[AgentStep], response: AgentStep) -> bool:
    """Whether the agent asked its person in `response` and waits for the
    answer: the history answers an `ask_person` call of the response
    without a failure, and no principal's message has landed since the
    request the response answers, so none is one the model read."""
    if not answered_call(steps, response, ASK_PERSON):
        return False
    return not any(principal_authored(step) for step in woken_since(steps, response))


def children_wait(steps: Sequence[AgentStep], response: AgentStep) -> bool:
    """Whether the agent waits on its sub-agents after `response`: the
    history answers a `wait_for_sub_agents` call of the response without a
    failure, and no waking input has landed since the request the response
    answers, a child's report or a principal's message, so the model has
    read everything that has come."""
    if not answered_call(steps, response, WAIT_FOR_SUB_AGENTS):
        return False
    return not woken_since(steps, response)


def answered_call(steps: Sequence[AgentStep], response: AgentStep, tool: str) -> bool:
    """Whether the history answers a call of `tool` that `response` made
    without a failure."""
    made = {
        step.id
        for step in steps
        if isinstance(step.header, ToolRequestHeader)
        and step.header.tool == tool
        and response.id in step.refs
    }
    return any(
        isinstance(step.header, ToolResponseHeader)
        and step.header.failure is None
        and step.responds_to in made
        for step in steps
    )


def woken_since(steps: Sequence[AgentStep], response: AgentStep) -> list[AgentStep]:
    """The waking inputs that landed after the request `response` answers,
    which the model has not read."""
    since = next((step.seq for step in steps if step.id == response.responds_to), response.seq)
    return [
        step
        for step in steps
        if step.seq > since and isinstance(step.header, InputHeader) and step.header.waking
    ]


def stops_call(
    steps: Sequence[AgentStep], request: AgentStep, interruptible: bool
) -> ControlCommand | None:
    """The control that stops a running call: a cancel since its request,
    or, when its tool may be stopped, an interrupt that names this call's
    request. An interrupt binds to the call it names, so it stops no call
    after it."""
    for step in steps:
        header = step.header
        if step.seq <= request.seq or not isinstance(header, ControlHeader):
            continue
        if header.command is ControlCommand.CANCEL:
            return ControlCommand.CANCEL
        if header.command is ControlCommand.INTERRUPT and interruptible and request.id in step.refs:
            return ControlCommand.INTERRUPT
    return None


def retry_wait(
    retry_after: float | None, attempt: int, base: timedelta, jitter: float
) -> timedelta:
    """How long the loop waits before it asks a provider again: a backoff
    from `base` that doubles with each attempt (0 is the first retry), half
    of it fixed and half drawn from `jitter`, a number in [0, 1), so
    sessions that failed together do not ask again together; and never
    less than the provider's own retry-after, however long. The fixed half
    keeps the growth. A wait past the retry cap parks the run, so the
    retry-after is not cut to a cap here."""
    policy = RetryPolicy(base=base.total_seconds(), cap=LONGEST_BACKOFF.total_seconds(), jitter=0.5)
    backoff = timedelta(seconds=policy.wait(attempt + 1, draw=lambda: jitter))
    if retry_after is None:
        return backoff
    return max(backoff, timedelta(seconds=retry_after))


def workspace_refusals(steps: Sequence[AgentStep], loop_id: UUID) -> int:
    """How many times in a row the loop has parked on the resource for a
    workspace no host could give it yet: its parks on it since its latest
    model response, or since it began, after its latest park of any other
    kind. Each holds the same calls open."""
    count = 0
    for step in steps:
        if step.loop_id != loop_id:
            continue
        header = step.header
        if step.type is AgentStepType.MODEL_RESPONSE:
            count = 0
        elif isinstance(header, ParkedHeader):
            park = header.park
            waits = (
                park.reason is ParkReason.LEASABLE_RESOURCE
                and park.unlock == AGENT_WORKSPACE_UNLOCK
            )
            count = count + 1 if waits else 0
    return count


def workspace_wait(
    refusals: int, ready_in: timedelta | None, *, first: timedelta, growth: float, cap: timedelta
) -> timedelta:
    """How long a loop no host can give its workspace waits before it asks
    again, after `refusals` in a row (1 is the first): `first`, grown by
    `growth` with each refusal in a row, up to `cap`. A refusal that says
    how long the provider expects, `ready_in`, is asked again after that
    long, never sooner than `first` nor later than `cap`, so no hint asks
    a full provider at once or leaves a session parked for hours."""
    if ready_in is not None:
        return min(max(ready_in, first), cap)
    policy = RetryPolicy(base=first.total_seconds(), cap=cap.total_seconds(), growth=growth)
    return timedelta(seconds=policy.wait(refusals))


def repeated_failure(steps: Sequence[AgentStep], loop_id: UUID, every: int) -> str | None:
    """The notice the loop writes when its latest tool answers are the same
    call failing `every` times in a row, or a multiple of it, and no notice
    of the engine's followed the latest of them yet; else None. The same
    call is the same tool with the same input, by its hash."""
    calls: dict[UUID, tuple[str, str]] = {}
    last: tuple[str, str] | None = None
    count = answered_at = noticed_at = 0
    for step in steps:
        if step.loop_id != loop_id:
            continue
        header = step.header
        call = calls.get(step.responds_to) if step.responds_to is not None else None
        if isinstance(header, ToolRequestHeader):
            calls[step.id] = (header.tool, header.input_hash)
        elif step.type is AgentStepType.TOOL_RESPONSE and call is not None:
            if step.as_tool_response().is_error:
                count, last = (count + 1 if call == last else 1), call
            else:
                count, last = 0, None
            answered_at = step.seq
        elif step.type is AgentStepType.MESSAGE and step.actor is Actor.ENGINE:
            noticed_at = step.seq
    if last is None or count % every or noticed_at > answered_at:
        return None
    return REPEATED.format(tool=last[0], count=count)


def holds_private(
    session: AgentSession, kind: AgentKind, registry: ToolRegistry, history: Sequence[AgentStep]
) -> bool:
    """Whether a session holds private data or credentials, for the rule of
    two: its kind says it holds private data, a tool it may call is given a
    secret, it took the mark from a session it came from that holds either,
    or its history holds a child's report that carries it, one that landed
    after the run read its session included."""
    return (
        held_private(session.holds_private, history)
        or kind.private_data
        or any(tool.spec.secrets for tool in registry.tools())
    )


def standing_text(steps: Sequence[AgentStep], start: int) -> str:
    """The standing text a loop renders: the latest its session pinned
    before `start`, the seq of the input the loop began from, and none when
    it pinned none. A switch recorded after that input waits for the next
    loop, so a session's instructions never change under the work it is
    doing, and a replay reads what its run read."""
    pinned = [step for step in steps if step.seq < start and switches_standing(step)]
    return pinned[-1].as_text() if pinned else ""


def kind_prompts(
    kind: AgentKind,
    registry: ToolRegistry,
    loaded: Sequence[ToolsetSwitch] = (),
    standing: str = "",
) -> KindPrompts:
    """The first two layers of every request the kind renders: its prompts,
    the session's `standing` text, and the tools its registry holds: those
    it held before any load, in the registry's fixed order, then those each
    of the history's loads (`loaded`) added, in the order the loads
    happened. `load_toolset` describes the toolsets the kind defers, one
    line each."""
    specs = {
        tool.name: ToolSpec(
            name=tool.name,
            description=(
                load_toolset_description(kind.deferred)
                if tool.name == LOAD_TOOLSET
                else tool.description
            ),
            input_schema=tool.input_schema,
        )
        for tool in registry.render()
    }
    added = tuple(dict.fromkeys(tool for load in loaded for tool in load.tools if tool in specs))
    return KindPrompts(
        kind=kind.name,
        version=kind.version,
        prompts=kind.prompts,
        standing=standing,
        tools=tuple(spec for name, spec in specs.items() if name not in added),
        loaded=tuple(specs[name] for name in added),
    )


def stream_part(
    agent_session_id: UUID, agent_step_id: UUID, n: int, part: ProviderPart
) -> StreamPart | None:
    """A provider's part as the loop emits it, numbered in its stream and
    naming the response it adds up to; None for the last part, the reply
    itself, which is stored and never streamed."""
    match part:
        case TextDelta():
            return TextPart(
                agent_session_id=agent_session_id,
                agent_step_id=agent_step_id,
                n=n,
                index=part.index,
                text=part.text,
            )
        case ThinkingDelta():
            return ThinkingPart(
                agent_session_id=agent_session_id,
                agent_step_id=agent_step_id,
                n=n,
                index=part.index,
                text=part.text,
            )
        case ToolUseDelta():
            return ToolInputPart(
                agent_session_id=agent_session_id,
                agent_step_id=agent_step_id,
                n=n,
                index=part.index,
                tool_use_id=part.id,
                tool=part.name,
                text=part.partial_input,
            )
        case _:
            return None


# What the engine writes.


def response_step(
    agent_step_id: UUID, at: datetime, request: AgentStep, reply: ModelReply
) -> AgentStep:
    """A model's reply as its request's response, saved once, whole, when its
    stream ends; a reply cut short is saved truncated, holding what arrived,
    and its tool uses are never run."""
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=request.agent_session_id,
        loop_id=request.loop_id,
        type=AgentStepType.MODEL_RESPONSE,
        actor=Actor.MODEL,
        origin=Origin.ENGINE,
        responds_to=request.id,
        header=ModelResponseHeader(
            truncated=reply.truncated, usage=reply.usage, stop_reason=reply.stop_reason
        ),
        content=Content(blocks=reply.blocks),
        children=Children(thinking=reply.thinking),
    )


def abandoned_step(
    agent_step_id: UUID,
    at: datetime,
    request: AgentStep,
    *,
    refused: tuple[UUID, ...] = (),
    refusal: ErrorKind | None = None,
) -> AgentStep:
    """The close of a request that never got its response: its call failed
    before the provider answered, or a run that made it was lost. A call its
    provider refused over the files it carried marks them, by `refused`,
    with that refusal."""
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=request.agent_session_id,
        loop_id=request.loop_id,
        type=AgentStepType.MODEL_RESPONSE,
        actor=Actor.ENGINE,
        origin=Origin.ENGINE,
        responds_to=request.id,
        header=ModelResponseHeader(abandoned=True, refused_files=refused, refusal=refusal),
    )


FILE_REFUSALS = frozenset({ErrorKind.INVALID_REQUEST, ErrorKind.CONTEXT_OVERFLOW})
"""The refusals of a whole call that its files may cause: a file its
provider cannot read, or files that carry it past the model's window."""


def refused_files(failed: ModelCallFailed, call: ModelCall) -> tuple[UUID, ...]:
    """The files a failed call marks refused: every file it carried, when
    its provider refused it whole, before anything streamed, as an invalid
    request or as past its window; none otherwise. Once they are marked, no
    request carries them, so one file never ends every run of a session."""
    if failed.partial is not None or failed.kind not in FILE_REFUSALS:
        return ()
    return tuple(file.attachment_id for file in call.files)


def notice_step(
    agent_step_id: UUID,
    at: datetime,
    agent_session_id: UUID,
    loop_id: UUID,
    principal: Principal,
    text: str,
) -> AgentStep:
    """The engine's notice to the model, a nudge among them: a message the
    engine writes under the run's epoch, on the authority the session's
    calls run under. It instructs, wakes nothing, and never pays, so the
    next request carries it between two of the model's turns."""
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=agent_session_id,
        loop_id=loop_id,
        type=AgentStepType.MESSAGE,
        actor=Actor.ENGINE,
        origin=Origin.ENGINE,
        header=InputHeader(waking=False, principal=principal),
        content=Content(blocks=(TextBlock(text=text),)),
    )


def nudge_text(kind: AgentKind) -> str:
    return NUDGE.format(tool=kind.result_tool or "your result tool")


def ended_step(
    agent_step_id: UUID,
    at: datetime,
    agent_session_id: UUID,
    loop_id: UUID,
    outcome: LoopOutcome,
    *,
    cause: str | None = None,
) -> AgentStep:
    """The step that closes a loop with its outcome, and its cause when the
    engine names one."""
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=agent_session_id,
        loop_id=loop_id,
        type=AgentStepType.LOOP_ENDED,
        actor=Actor.ENGINE,
        origin=Origin.ENGINE,
        header=LoopEndedHeader(outcome=outcome, cause=cause),
    )


def changed_step(
    agent_step_id: UUID, at: datetime, agent_session_id: UUID, loop_id: UUID
) -> AgentStep:
    """The notice that the world under the model changed: a person worked in
    its environment by hand."""
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=agent_session_id,
        loop_id=loop_id,
        type=AgentStepType.ENVIRONMENT_CHANGED,
        actor=Actor.ENGINE,
        origin=Origin.ENGINE,
        header=MarkHeader(),
        content=Content(blocks=(TextBlock(text=HANDED_BACK),)),
    )


def pending_restore(steps: Sequence[AgentStep]) -> AgentStep | None:
    """The restore the workspace's next prepare starts from: the latest
    `restore` control, unless a notice after it says it was done, or lost. A
    later restore takes the place of an earlier one that was never done."""
    done: set[UUID] = set()
    for step in reversed(steps):
        if step.type is AgentStepType.ENVIRONMENT_CHANGED:
            done.update(step.refs)
        header = step.header
        if isinstance(header, ControlHeader) and header.command is ControlCommand.RESTORE:
            return None if step.id in done else step
    return None


def kept_snapshot(steps: Sequence[AgentStep], *, settled: bool) -> AgentStep | None:
    """The `snapshotted` step a workspace kept by snapshots starts from when
    no restore is pending: the latest, when nothing touched the workspace
    after it. A call that ran in the workspace after it, as a run lost
    before its end leaves, or a change a notice records, such as a person's
    work by hand or a restore that was lost, leaves the workspace newer than
    any snapshot: None, and it is prepared as it stands.

    A call ran in it after the snapshot when its request says it reaches
    the workspace and it may have run there since: it was answered after
    the snapshot, unless the answer says no run started it (`unstarted`),
    or its request came after the snapshot and it is still open and not
    `settled`. A job's call ran in the run that started its job, whatever
    run made its request: the run that wrote the first park naming the
    job. That run's snapshot at the park, written just before it, with
    nothing between them but what arrived, holds what the start wrote. The
    job runs once the instance is released, so its answer, written by
    whichever run the job's end wakes, touches nothing. A call that reaches
    nothing never touched it, so a run that made only such calls leaves the
    snapshot whole. `settled` when no run may have started a call still
    open: a park the loop wrote held it back, or the run asking wrote it."""
    reaching: set[UUID] = set()
    answered: set[UUID] = set()
    jobs: set[UUID] = set()
    starts: set[UUID] = set()  # the first park naming each job a reaching call started
    for step in steps:
        header = step.header
        if isinstance(header, ToolRequestHeader) and header.workspace:
            reaching.add(step.id)
        elif step.type is AgentStepType.TOOL_RESPONSE and step.responds_to is not None:
            answered.add(step.responds_to)
        elif isinstance(header, ParkedHeader) and header.park.job is not None:
            key = header.park.job.key
            if key in reaching and key not in jobs:
                starts.add(step.id)
            jobs.add(key)
    started = False
    for step in reversed(steps):
        if step.type is AgentStepType.SNAPSHOTTED:
            return step
        if step.type is AgentStepType.ENVIRONMENT_CHANGED:
            return None
        if started:
            # A run that starts a job parks on it at once: behind the park
            # lies the snapshot it took there, or, when it took none, a step
            # written before the start.
            if arrives(step):
                continue
            return None
        header = step.header
        if (
            isinstance(header, ToolResponseHeader)
            and step.responds_to in reaching
            and step.responds_to not in jobs
            and not header.unstarted
        ):
            return None
        if step.id in reaching and step.id not in jobs and step.id not in answered and not settled:
            return None
        started = step.id in starts
    return None


def untouched(steps: Sequence[AgentStep]) -> bool:
    """Whether nothing has touched the session's workspace yet: no call that
    reaches it, no snapshot of it, and no notice that it changed. Its next
    prepare starts it from its base, so no instance of it holds anything a
    release would lose."""
    for step in steps:
        header = step.header
        if isinstance(header, ToolRequestHeader) and header.workspace:
            return False
        if step.type in (AgentStepType.SNAPSHOTTED, AgentStepType.ENVIRONMENT_CHANGED):
            return False
    return True


def lost_step(
    agent_step_id: UUID, at: datetime, agent_session_id: UUID, loop_id: UUID, source: AgentStep
) -> AgentStep:
    """The notice that the snapshot `source` names could not be loaded, and
    the workspace went on as it stood: the record that its restore was lost,
    which references it, so it is never tried again."""
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=agent_session_id,
        loop_id=loop_id,
        type=AgentStepType.ENVIRONMENT_CHANGED,
        actor=Actor.ENGINE,
        origin=Origin.ENGINE,
        refs=(source.id,),
        header=MarkHeader(),
        content=Content(blocks=(TextBlock(text=LOST),)),
    )


def restore_notice(
    agent_step_id: UUID, at: datetime, agent_session_id: UUID, loop_id: UUID, start: AgentStep
) -> AgentStep | None:
    """The notice a workspace's prepare from the snapshot `start` names
    writes, or None: a restore a control asked for is recorded as done
    (`restored_step`), and a start from a session's own latest snapshot
    tells the model only when that snapshot held its directory alone, since
    the rest of the workspace is its base's again."""
    if start.type is AgentStepType.CONTROL:
        return restored_step(agent_step_id, at, agent_session_id, loop_id, start)
    header = start.header
    if not isinstance(header, SnapshotHeader) or header.snapshot.holds is SnapshotHolds.WORKSPACE:
        return None
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=agent_session_id,
        loop_id=loop_id,
        type=AgentStepType.ENVIRONMENT_CHANGED,
        actor=Actor.ENGINE,
        origin=Origin.ENGINE,
        refs=(start.id,),
        header=MarkHeader(),
        content=Content(blocks=(TextBlock(text=FROM_BASE),)),
    )


def restored_step(
    agent_step_id: UUID, at: datetime, agent_session_id: UUID, loop_id: UUID, restore: AgentStep
) -> AgentStep:
    """The notice that the workspace started from the snapshot `restore`
    names: the record that the restore was done, which references it. A
    snapshot of a directory alone also says the rest is the base's again."""
    header = restore.header
    assert isinstance(header, ControlHeader) and header.snapshot is not None
    forked = header.snapshot.agent_workspace_id != agent_session_id
    text = FORKED if forked else REWOUND
    if header.snapshot.holds is SnapshotHolds.DIRECTORY:
        text = f"{text} {FROM_BASE}"
    return AgentStep(
        id=agent_step_id,
        created_at=at,
        agent_session_id=agent_session_id,
        loop_id=loop_id,
        type=AgentStepType.ENVIRONMENT_CHANGED,
        actor=Actor.ENGINE,
        origin=Origin.ENGINE,
        refs=(restore.id,),
        header=MarkHeader(),
        content=Content(blocks=(TextBlock(text=text),)),
    )


def called(steps: Sequence[AgentStep], loop_id: UUID) -> bool:
    """Whether the loop has made a model call: a request of any role names
    it. A loop that stopped before its first call, on a refusal of its
    hooks' or a lost claim say, is still new."""
    return any(
        step.type is AgentStepType.MODEL_REQUEST and step.loop_id == loop_id for step in steps
    )


def unanswered_requests(steps: Sequence[AgentStep], loop_id: UUID) -> list[AgentStep]:
    """The loop's model requests, of any role, that no response answers:
    what a lost run left, one per call it had in flight."""
    answered = {step.responds_to for step in steps if step.type is AgentStepType.MODEL_RESPONSE}
    return [
        step
        for step in steps
        if step.type is AgentStepType.MODEL_REQUEST
        and step.loop_id == loop_id
        and step.id not in answered
    ]
