"""A loop over the memory storage, the scripted provider of each provider, a
fake clock, and a sleep that only moves it: what the loop suites share.
Nothing here reaches a network, and no case waits on the wall clock."""

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from acme.infra.base import SYSTEM_SCOPE
from acme.infra.cache import CacheScope
from acme.infra.impl.local import InfraLocalImpl
from acme.infra.outages import OutageSignalInterface
from acme.infra.outages.cache import OutageSignalCacheImpl
from acme.integrations.identity.absent import IdentityProviderAbsentImpl
from acme.integrations.impl.configured import IntegrationsOverImpl
from acme.integrations.model_providers.calls import ModelCall, ModelReply
from acme.integrations.model_providers.registry import ModelProvidersOverImpl
from acme.integrations.model_providers.scripted import ModelProviderScriptedImpl, ScriptedFailure
from acme.integrations.model_providers.types import ErrorKind, ProviderName, StopReason, Usage
from acme.om.agent_root import AgentRootOptions
from acme.om.agent_sessions.impl.manager import AgentSessionsOptions
from acme.om.agent_steps.types.agent_step import Actor, AgentStep, AgentStepType, Origin
from acme.om.agent_steps.types.content import TextBlock, ToolResultBlock, ToolUseBlock
from acme.om.agent_steps.types.header import (
    ControlCommand,
    ControlHeader,
    LoopOutcome,
    ParkReason,
)
from acme.om.agents.hooks import LoopHooksInterface
from acme.om.agents.impl.hooks import LoopHooksNullImpl
from acme.om.agents.impl.loop import LoopManagerImpl, LoopOptions
from acme.om.agents.impl.sink import StreamSinkMemoryImpl
from acme.om.agents.types.kind import AgentKind, AgentKindCatalog, DoneRule, Starter, TreeLimits
from acme.om.agents.types.request import Start
from acme.om.agents.types.result import Claim
from acme.om.agents.types.run import RunEnd
from acme.om.attribution.types.authority import AuthorityMode
from acme.om.attribution.types.principal import Principal, PrincipalKind
from acme.om.base import OmBase, new_id, utcnow
from acme.om.context import CredentialKind, RequestContext, Role, TenantContext, build_context
from acme.om.language_models.impl.credentials import CallCredentialsPlatformImpl
from acme.om.language_models.layer import LanguageModelsLayer
from acme.om.root import Managers, build_managers
from acme.om.spend_budgets.types.amount import Amount
from acme.om.storage.impl.memory import StorageMemoryImpl
from acme.om.storage.root import StorageInterface
from acme.om.tenancy.rules import permissions_of
from acme.om.tools.attachments import AttachmentReaderInterface, AttachmentStoreInterface
from acme.om.tools.impl.attachments import AttachmentReaderNullImpl, AttachmentStoreNullImpl
from acme.om.tools.impl.manager import ToolsOptions
from acme.om.tools.native import native_tools
from acme.om.tools.tool import JobToolInterface, ToolInterface, ToolRuntime
from acme.om.tools.types.call import JobHandle, JobStarted
from acme.om.tools.types.policy import Decision, Target, ToolPolicyLayer, ToolPolicyRule
from acme.om.tools.types.tool import Effect, ToolClass, ToolInput, ToolMode, ToolSpec
from acme.om.windows.gate import CallGateInterface
from acme.om.windows.impl.gate import CallGateSpendBudgetImpl

from contracts.agent_step_storage import make_message
from contracts.doubles import APP, context
from contracts.factories import make_org

SONNET = "claude-sonnet-5-5"
"""The main role's model in the resolver's default table."""

ALLOWED = ToolPolicyLayer(
    rules=(
        ToolPolicyRule(authorization_class=ToolClass.READ, decision=Decision.ALLOW),
        ToolPolicyRule(authorization_class=ToolClass.WRITE, decision=Decision.ALLOW),
        ToolPolicyRule(authorization_class=ToolClass.INTEGRATION, decision=Decision.ALLOW),
    )
)


class Asked(ToolInput):
    q: str = "the total"


class Found(OmBase):
    text: str


class Lookup(ToolInterface):
    """A read-only lookup that runs nothing. It keeps who it ran as, and
    holds its first call until `release` is set when `holds` is. When
    `remote` is, it reads its target from the system it acts on, an await
    that suspends. It declares that it reaches the workspace, as a tool
    that says nothing does, unless `workspace` is False."""

    def __init__(
        self,
        name: str = "lookup",
        *,
        effect: Effect = Effect.READ_ONLY,
        authorization_class: str = ToolClass.READ,
        holds: bool = False,
        workspace: bool = True,
    ) -> None:
        self._spec = ToolSpec(
            name=name,
            description=f"The {name} tool.",
            input_model=Asked,
            output_model=Found,
            timeout=timedelta(minutes=1),
            authorization_class=authorization_class,
            effect=effect,
            interruptible=True,
            workspace=workspace,
        )
        self.holds = holds
        self.remote = False
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.ran_as: list[UUID] = []

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def target(self, ctx: TenantContext, call_input: ToolInput) -> Target:
        if self.remote:
            await asyncio.sleep(0)
        return Target()

    async def preflight(
        self, ctx: TenantContext, call_input: ToolInput, runtime: ToolRuntime
    ) -> None:
        return None

    async def run(self, ctx: TenantContext, call_input: ToolInput, runtime: ToolRuntime) -> OmBase:
        assert isinstance(call_input, Asked)
        self.ran_as.append(ctx.user_id)
        if self.holds and len(self.ran_as) == 1:
            self.started.set()
            await self.release.wait()
        return Found(text=f"{self._spec.name} found {call_input.q}")


class Build(JobToolInterface):
    """A job: its run starts work under the call's key and answers at once,
    and starting it again under that key attaches to the same work. It
    keeps each start and each cancel; the work itself is the test's to end.
    `rate` makes it a job that spends."""

    def __init__(self, name: str = "build", *, rate: int | None = None) -> None:
        self._spec = ToolSpec(
            name=name,
            description=f"Starts the {name} job.",
            input_model=Asked,
            output_model=JobStarted,
            timeout=timedelta(hours=2),
            authorization_class=ToolClass.WRITE,
            effect=Effect.IDEMPOTENT,
            interruptible=True,
            mode=ToolMode.JOB,
            rate_micros_per_hour=rate,
        )
        self.started: dict[UUID, str] = {}
        self.deadlines: list[datetime] = []
        self.cancelled: list[JobHandle] = []

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def target(self, ctx: TenantContext, call_input: ToolInput) -> Target:
        return Target()

    async def preflight(
        self, ctx: TenantContext, call_input: ToolInput, runtime: ToolRuntime
    ) -> None:
        return None

    async def run(self, ctx: TenantContext, call_input: ToolInput, runtime: ToolRuntime) -> OmBase:
        handle = self.started.setdefault(runtime.key, f"{self._spec.name}-{len(self.started) + 1}")
        self.deadlines.append(runtime.deadline)
        return JobStarted(handle=handle)

    async def cancel(self, ctx: TenantContext, job: JobHandle) -> None:
        self.cancelled.append(job)


class Submitted(ToolInput):
    claim: Claim
    evidence: tuple[UUID, ...] = ()


class Submit(Lookup):
    """A delivery kind's result tool: what the model submits is judged by the
    loop, and this tool never runs."""

    def __init__(self) -> None:
        super().__init__("submit")
        self._spec = self._spec.model_copy(update={"input_model": Submitted})


ASSISTANT = AgentKind(
    name="assistant",
    version=1,
    tools=("lookup", "slow", "note", "send"),
    done_rule=DoneRule.ANSWER,
    authority=AuthorityMode.DELEGATED,
    tree=TreeLimits(height=2, count=4),
    share=Amount(tokens=1_000_000),
    started_by=frozenset(Starter),
    prompts=("You answer questions about the records.",),
    policy=ALLOWED,
)
DELIVERY = AgentKind(
    name="delivery",
    version=1,
    tools=("lookup", "submit", "send"),
    done_rule=DoneRule.RESULT_TOOL,
    result_tool="submit",
    max_nudges=3,
    authority=AuthorityMode.STEADY,
    tree=TreeLimits(height=2, count=4),
    prompts=("You deliver the work, and submit it with its evidence.",),
    policy=ALLOWED,
)

BUILDER = AgentKind(
    name="builder",
    version=1,
    tools=("lookup", "build", "compute"),
    done_rule=DoneRule.ANSWER,
    authority=AuthorityMode.DELEGATED,
    tree=TreeLimits(height=2, count=4),
    prompts=("You start the work the person asks for, and say how it ended.",),
    policy=ALLOWED,
)
"""A kind that starts jobs: `build`, and `compute`, which spends."""

HELPER = AgentKind(
    name="helper",
    version=1,
    tools=("lookup", "ask_person", "write_agent_plan", "read_attachment"),
    done_rule=DoneRule.ANSWER,
    authority=AuthorityMode.DELEGATED,
    tree=TreeLimits(height=1, count=0),
    prompts=("You work on the records, and ask your person what you cannot find.",),
    policy=ALLOWED,
)
"""A kind that names the engine's own tools."""

LEAD = AgentKind(
    name="lead",
    version=1,
    tools=("lookup", "ask_person", "submit"),
    done_rule=DoneRule.ANSWER,
    authority=AuthorityMode.DELEGATED,
    tree=TreeLimits(height=2, count=4),
    prompts=("You split the work among sub-agents and answer from their reports.",),
    policy=ALLOWED,
)
"""A root that spawns `worker`s: it holds every tool a worker may hold."""

WORKER = AgentKind(
    name="worker",
    version=1,
    tools=("lookup", "ask_person", "submit"),
    done_rule=DoneRule.RESULT_TOOL,
    result_tool="submit",
    max_nudges=3,
    authority=AuthorityMode.DELEGATED,
    tree=TreeLimits(height=2, count=4),
    share=Amount(tokens=1_000_000),
    started_by=frozenset(Starter),
    prompts=("You do the part you are given, and submit it with its evidence.",),
    policy=ALLOWED,
)
"""A sub-agent kind: it asks its person, and submits a result."""


class Clock:
    def __init__(self) -> None:
        self.now = utcnow()

    def __call__(self) -> datetime:
        return self.now


async def live(rctx: RequestContext, org_id: UUID, principal: Principal) -> TenantContext:
    """The adopter's transition: every principal still holds a member's
    place in the tenant."""
    return build_context(
        rctx,
        user_id=principal.id,
        org_id=org_id,
        role=Role.MEMBER,
        permissions=permissions_of(Role.MEMBER),
        credential_kind=CredentialKind.AUTH_SESSION_TOKEN,
    )


def tools() -> dict[str, Lookup]:
    return {
        "lookup": Lookup(),
        "slow": Lookup("slow", holds=True),
        "note": Lookup("note", effect=Effect.UNSAFE, authorization_class=ToolClass.WRITE),
        "send": Lookup("send", effect=Effect.IDEMPOTENT, authorization_class=ToolClass.INTEGRATION),
        "submit": Submit(),
    }


@dataclass
class Loop:
    infra: InfraLocalImpl
    storage: StorageInterface
    managers: Managers
    loops: LoopManagerImpl
    anthropic: ModelProviderScriptedImpl
    openai: ModelProviderScriptedImpl
    sink: StreamSinkMemoryImpl
    clock: Clock
    owner: TenantContext
    tools: dict[str, Lookup]
    jobs: dict[str, Build]
    outages: OutageSignalInterface
    credential: str  # the name of the platform's own key, as the signal keys it

    async def start(self, kind: str = "assistant") -> UUID:
        session = await self.managers.agents.start_agent_session(
            self.owner, Start(id=new_id(), kind=kind, title="a question")
        )
        return session.id

    async def say(
        self, agent_session_id: UUID, text: str, ctx: TenantContext | None = None
    ) -> AgentStep:
        """A principal's message, durable when this returns."""
        ctx = ctx or self.owner
        person = Principal(kind=PrincipalKind.PERSON, id=ctx.user_id)
        message = make_message(agent_session_id, text, principal=person)
        (stored,) = await self.managers.agent_steps.append_inputs(ctx, agent_session_id, [message])
        return stored

    async def history(self, agent_session_id: UUID) -> list[AgentStep]:
        steps: list[AgentStep] = []
        while True:
            after = steps[-1].seq if steps else 0
            page = await self.managers.agent_steps.get_agent_steps(
                self.owner, agent_session_id, after, 200
            )
            steps.extend(page.items)
            if not page.has_more or not page.items:
                return steps

    def colleague(self) -> TenantContext:
        """A second member of the owner's tenant."""
        return build_context(
            RequestContext(request_id=new_id(), app=APP),
            user_id=new_id(),
            org_id=self.owner.org_id,
            role=Role.MEMBER,
            permissions=permissions_of(Role.MEMBER),
            credential_kind=CredentialKind.AUTH_SESSION_TOKEN,
        )


def _tools_options(
    options: ToolsOptions | None, ceilings: ToolPolicyLayer | None
) -> ToolsOptions | None:
    if ceilings is None:
        return options
    return (options or ToolsOptions()).model_copy(update={"ceilings": ceilings})


def loop_over(
    tmp_path: Path,
    *,
    outages: OutageSignalInterface | None = None,
    options: LoopOptions | None = None,
    kinds: tuple[AgentKind, ...] = (ASSISTANT, DELIVERY),
    storage: StorageInterface | None = None,
    owner: TenantContext | None = None,
    sink: StreamSinkMemoryImpl | None = None,
    jitter: Callable[[], float] = random.random,
    call_gate: Callable[[Managers, Clock], CallGateInterface] | None = None,
    language_models_layer: LanguageModelsLayer | None = None,
    reader: AttachmentReaderInterface | None = None,
    store: AttachmentStoreInterface | None = None,
    extra: tuple[ToolInterface, ...] = (),
    ceilings: ToolPolicyLayer | None = None,
    sessions: AgentSessionsOptions | None = None,
    infra: InfraLocalImpl | None = None,
    hooks: LoopHooksInterface | None = None,
    tools_options: ToolsOptions | None = None,
) -> Loop:
    """`storage` None is the memory storage, and `owner` None a fresh
    tenant's owner; a suite over Postgres hands in both. `jitter` is what
    the loop draws its retry waits from. The loop's catalog holds the
    engine's tools before the suite's, over `reader`, None the null, and
    `extra` after them; `store` holds the bytes of the session's files, None
    the null: a product's own tool, which a kind of `kinds`
    names. `call_gate` None is the budgets' gate behind the call gate; a
    suite of a gate of its own builds it from the managers and the clock.
    `language_models_layer` goes to the root as a layer's root hands it in, and the
    loop takes the layer's call credentials. `ceilings` None keeps the
    platform's, and `sessions` None is the sessions' own options;
    `tools_options` None is the tools' own, with `ceilings`. `infra`
    None is the local root over `tmp_path`; a suite on real Docker hands in
    one whose workspaces are containers. `hooks` None is the null hooks; a
    suite of a layer's hooks hands in its own."""
    infra = infra or InfraLocalImpl(tmp_path)
    anthropic = ModelProviderScriptedImpl(ProviderName.ANTHROPIC)
    openai = ModelProviderScriptedImpl(ProviderName.OPENAI)
    providers = ModelProvidersOverImpl(
        {ProviderName.ANTHROPIC: anthropic, ProviderName.OPENAI: openai}
    )
    integrations = IntegrationsOverImpl(
        IdentityProviderAbsentImpl(), IdentityProviderAbsentImpl(), providers
    )
    catalog = tools()
    jobs = {"build": Build(), "compute": Build("compute", rate=3_600_000)}
    every = (*catalog.values(), *jobs.values(), *extra)
    storage = storage or StorageMemoryImpl()
    reader = reader or AttachmentReaderNullImpl()
    store = store or AttachmentStoreNullImpl()
    managers = build_managers(
        storage,
        infra,
        integrations=integrations,
        agent_root_options=AgentRootOptions(
            agent_kinds=kinds,
            principal_context=live,
            tool_catalog=every,
            attachment_reader=reader,
            attachment_store=store,
            language_models_layer=language_models_layer,
            tools_options=_tools_options(tools_options, ceilings),
            agent_sessions_options=sessions,
            loop_hooks=hooks,
        ),
    )
    clock = Clock()
    # The sessions of one case share one signal, as a fleet's do on Valkey:
    # the local root's is the null one.
    signal = outages or OutageSignalCacheImpl(infra.get_cache(CacheScope.OUTAGE))

    async def sleep(seconds: float) -> None:
        clock.now += timedelta(seconds=seconds)
        await asyncio.sleep(0)

    sink = sink or StreamSinkMemoryImpl()
    options = options or LoopOptions(control_poll=timedelta(milliseconds=1))
    loops = LoopManagerImpl(
        managers.agent_steps,
        managers.agent_sessions,
        managers.agents,
        AgentKindCatalog(kinds=kinds),
        managers.attribution,
        managers.language_models,
        managers.windows,
        managers.tools,
        (
            CallGateSpendBudgetImpl(
                managers.spend_budget_gate,
                managers.pricing,
                managers.agent_sessions,
                managers.spend_budgets,
                clock,
            )
            if call_gate is None
            else call_gate(managers, clock)
        ),
        (
            CallCredentialsPlatformImpl(providers, options.credential)
            if language_models_layer is None
            else language_models_layer.credentials(providers)
        ),
        signal,
        sink,
        native_tools(
            managers.agent_steps,
            managers.agent_sessions,
            reader,
            managers.windows,
            lambda: managers.agents,
        )
        + every,
        options,
        clock,
        sleep,
        leases=managers.leases,
        hooks=hooks or LoopHooksNullImpl(),
        jitter=jitter,
        attachments=store,
    )
    owner = owner or context(Role.OWNER, make_org())
    return Loop(
        infra,
        storage,
        managers,
        loops,
        anthropic,
        openai,
        sink,
        clock,
        owner,
        catalog,
        jobs,
        signal,
        options.credential,
    )


def reply(*blocks: TextBlock | ToolUseBlock, model: str = SONNET) -> ModelReply:
    """A whole reply: a tool use stops it for the tool, text alone ends the
    turn."""
    calls = any(isinstance(block, ToolUseBlock) for block in blocks)
    return ModelReply(
        blocks=blocks,
        stop_reason=StopReason.TOOL_USE if calls else StopReason.END_TURN,
        usage=Usage(input=120, output=30),
        model=model,
    )


def use(name: str, q: str = "the total", use_id: str | None = None) -> ToolUseBlock:
    return ToolUseBlock(id=use_id or f"use_{name}_{new_id().hex[:8]}", name=name, input={"q": q})


def call(name: str, **call_input: object) -> ToolUseBlock:
    """A call of any tool, with the input the model wrote."""
    return ToolUseBlock(id=f"use_{name}_{new_id().hex[:8]}", name=name, input=call_input)


def said(text: str) -> TextBlock:
    return TextBlock(text=text)


async def outage_parks_at_once_and_resumes_at_the_retry_time(loop: Loop) -> None:
    """Shared with the suite over Valkey: two sessions on one credential, the
    platform's. One learns the provider is failing and marks the pair under
    the system scope; the other parks before it calls, until the mark's retry
    time, and its call that answers then clears the mark."""
    pair = (SYSTEM_SCOPE, "anthropic", loop.credential)
    learner = await loop.start()
    await loop.say(learner, "What is the total?")
    overloaded = ScriptedFailure(kind=ErrorKind.OVERLOADED, retry_after=2)
    loop.anthropic.add(overloaded, overloaded, overloaded)
    loop.openai.add(reply(said("The total is 12."), model="gpt-6.1-sol"))

    learned = await loop.loops.run(loop.owner, learner)

    assert learned.outcome is LoopOutcome.SUCCEEDED, "it fell back to its declared fallback"
    assert len(loop.anthropic.calls) == 3, "two retries in process, then the outage"
    mark = await loop.outages.current(*pair)
    assert mark is not None, "the spent retries marked the pair"

    second = await loop.start()
    await loop.say(second, "And the average?")
    parked = await loop.loops.run(loop.owner, second)

    assert parked.end is RunEnd.PARKED and parked.park is not None
    assert parked.park.reason is ParkReason.PROVIDER and parked.park.unlock == "anthropic"
    assert parked.park.retry_at == mark.retry_at, "it waits out the mark, no less"
    assert len(loop.anthropic.calls) == 3, "parked at once: no call, no retry"
    assert [s for s in await loop.history(second) if s.type is AgentStepType.MODEL_REQUEST] == []

    loop.clock.now = mark.retry_at
    await loop.managers.agent_sessions.wake_agent_session(loop.owner, second, parked.park)
    loop.anthropic.add(reply(said("The average is 3.")))
    resumed = await loop.loops.run(loop.owner, second)

    assert resumed.outcome is LoopOutcome.SUCCEEDED
    assert len(loop.anthropic.calls) == 4, "one call, at the retry time"
    assert await loop.outages.current(*pair) is None, "the call that answered cleared the mark"
    types = [step.type for step in await loop.history(second)]
    assert types.count(AgentStepType.RESUMED) == 1 and len(loop.anthropic.calls) == 4


def of_type(steps: list[AgentStep], *types: AgentStepType) -> list[AgentStep]:
    return [step for step in steps if step.type in types]


def person(user_id: UUID) -> Principal:
    return Principal(kind=PrincipalKind.PERSON, id=user_id)


def text_of(call: ModelCall) -> str:
    """Every text a call carries, its tool results' included."""
    texts: list[str] = []
    for message in call.messages:
        for block in message.blocks:
            parts = block.parts if isinstance(block, ToolResultBlock) else (block,)
            texts.extend(part.text for part in parts if isinstance(part, TextBlock))
    return "\n".join(texts)


async def ran_alone(loop: Loop, agent_session_id: UUID) -> list[AgentStep]:
    """The history once a run is done, after every step is checked to have
    a number of its own, in order."""
    steps = await loop.history(agent_session_id)
    assert [step.seq for step in steps] == list(range(1, len(steps) + 1))
    return steps


def control(loop: Loop, agent_session_id: UUID, command: ControlCommand) -> AgentStep:
    return AgentStep(
        id=new_id(),
        created_at=loop.clock(),
        agent_session_id=agent_session_id,
        loop_id=new_id(),
        type=AgentStepType.CONTROL,
        actor=Actor.PERSON,
        origin=Origin.PORTAL,
        header=ControlHeader(command=command),
    )


def answer_to(steps: list[AgentStep], request: AgentStep) -> AgentStep:
    return next(step for step in steps if step.responds_to == request.id)
