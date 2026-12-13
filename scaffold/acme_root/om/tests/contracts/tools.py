"""Tools and helpers the tools suites share: a handful of tools in the
contract's shape, the tools manager over the memory storage with the
transport a case picks, its inputs hashed and its records sealed under each
session's key, and a tool call put in a session's history the way the loop
puts one there."""

import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from acme.infra.agent_workspaces import (
    AgentWorkspaceProviderInterface,
    EgressMode,
    EgressPolicy,
    IsolationMode,
    IsolationSpec,
)
from acme.infra.agent_workspaces.twin import AgentWorkspaceTwinImpl
from acme.infra.buckets import BucketsInterface
from acme.infra.buckets.local import BucketsLocalImpl
from acme.infra.cache import CacheInterface, CacheScope
from acme.infra.cache.memory import CacheMemoryImpl
from acme.infra.keys.memory import KeyServiceMemoryImpl
from acme.infra.secrets import SecretsInterface
from acme.infra.secrets.local import SecretsLocalImpl
from acme.infra.topics.memory import TopicsMemoryImpl
from acme.infra.transports import (
    CommandSpec,
    CredentialBrokerInterface,
    SecretUse,
    SecretVia,
    TransportInterface,
)
from acme.infra.transports.broker import BrokerTwinImpl
from acme.infra.transports.twin import TransportTwinImpl, TwinHandler, TwinReply
from acme.om.agent_steps import AgentStepsManagerInterface
from acme.om.agent_steps.impl.manager import (
    AgentStepsManagerImpl,
    AgentStepsOptions,
    no_registry,
    no_session,
    no_steerer,
)
from acme.om.agent_steps.types.agent_step import Actor, AgentStep, AgentStepType, Origin
from acme.om.agent_steps.types.content import Content, TextBlock, ToolUseBlock
from acme.om.agent_steps.types.header import ModelResponseHeader, ToolFailure, ToolResponseHeader
from acme.om.attribution import AttributionManagerInterface
from acme.om.attribution.types.authority import AuthorityMode, CallAuthority, CallReach
from acme.om.attribution.types.principal import AgentRef, Principal, PrincipalKind
from acme.om.base import OmBase, new_id, utcnow
from acme.om.change_events import ChangeEventsManagerInterface
from acme.om.change_events.impl.manager import ChangeEventsManagerImpl, ChangeEventsOptions
from acme.om.context import Role, TenantContext, build_context
from acme.om.exceptions import ToolFailed
from acme.om.outbox.impl.relay import OutboxRelayImpl
from acme.om.privacy.impl.keys import AgentSessionKeysImpl
from acme.om.privacy.impl.records import RecordSealKeysImpl
from acme.om.privacy.impl.snapshots import SnapshotSealKeysImpl
from acme.om.storage.impl.memory import StorageMemoryImpl
from acme.om.tenancy.rules import permissions_of
from acme.om.tools.impl.attachments import AttachmentStoreNullImpl
from acme.om.tools.impl.bases import AgentWorkspaceBases
from acme.om.tools.impl.manager import ToolsManagerImpl, ToolsOptions
from acme.om.tools.impl.snapshots import SnapshotStore
from acme.om.tools.manager import ToolsManagerInterface
from acme.om.tools.registry import ToolRegistry
from acme.om.tools.rules import tool_request
from acme.om.tools.tool import ToolInterface, ToolRuntime
from acme.om.tools.types.policy import Decision, Target, ToolPolicyLayer, ToolPolicyRule
from acme.om.tools.types.tool import Effect, ToolClass, ToolInput, ToolMode, ToolSpec
from acme.om.windows.impl.hashes import PromptHashMemoryImpl

from contracts.agent_step_storage import a_person, make_message, make_request
from contracts.doubles import Members

TWIN_SPEC = IsolationSpec(mode=IsolationMode.TWIN, egress=EgressPolicy(mode=EgressMode.NONE))
HOST_SPEC = IsolationSpec(mode=IsolationMode.HOST, egress=EgressPolicy(mode=EgressMode.OPEN))


# The tools.


class CommandInput(ToolInput):
    argv: tuple[str, ...]


class CommandOutput(OmBase):
    exit_code: int | None
    stdout: str
    stderr: str


class Command(ToolInterface):
    """Runs one command in the workspace, with the secrets it declares."""

    def __init__(
        self,
        name: str = "run_command",
        *,
        effect: Effect = Effect.IDEMPOTENT,
        timeout: timedelta = timedelta(minutes=1),
        secrets: tuple[SecretUse, ...] = (),
        authorization_class: str = ToolClass.EXECUTE,
        mode: ToolMode = ToolMode.SYNC,
    ) -> None:
        self._spec = ToolSpec(
            name=name,
            description="Runs a command in the workspace.",
            input_model=CommandInput,
            output_model=CommandOutput,
            timeout=timeout,
            authorization_class=authorization_class,
            effect=effect,
            interruptible=True,
            mode=mode,
            secrets=secrets,
        )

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
        assert isinstance(call_input, CommandInput)
        result = await runtime.run(
            call_input.argv, secrets=tuple(use.name for use in self._spec.secrets)
        )
        return CommandOutput(exit_code=result.exit_code, stdout=result.stdout, stderr=result.stderr)


class PushInput(ToolInput):
    branch: str
    # What a model may fill in to vouch for its call; policy never reads it.
    protected: bool = False
    justification: str = ""


class Pushed(OmBase):
    branch: str


class PushBranch(ToolInterface):
    """Pushes a branch. Whether the branch is protected is read from the
    source control it pushes to, `protections`, never from the input."""

    def __init__(self, protections: Mapping[str, bool]) -> None:
        self._protections = protections
        self.pushed: list[str] = []
        self._spec = ToolSpec(
            name="push_branch",
            description="Pushes a branch to the bound repository.",
            input_model=PushInput,
            output_model=Pushed,
            timeout=timedelta(minutes=1),
            authorization_class=ToolClass.INTEGRATION,
            effect=Effect.UNSAFE,
            interruptible=False,
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def target(self, ctx: TenantContext, call_input: ToolInput) -> Target:
        assert isinstance(call_input, PushInput)
        protected = self._protections.get(call_input.branch, True)
        return Target(kind="branch", attributes={"protected": protected})

    async def preflight(
        self, ctx: TenantContext, call_input: ToolInput, runtime: ToolRuntime
    ) -> None:
        assert isinstance(call_input, PushInput)
        if call_input.branch not in self._protections:
            raise ToolFailed(ToolFailure.INVALID_INPUT, f"no branch {call_input.branch!r}")

    async def run(self, ctx: TenantContext, call_input: ToolInput, runtime: ToolRuntime) -> OmBase:
        assert isinstance(call_input, PushInput)
        self.pushed.append(call_input.branch)
        return Pushed(branch=call_input.branch)


KIND_DEFAULTS = ToolPolicyLayer(
    rules=(
        ToolPolicyRule(authorization_class=ToolClass.READ, decision=Decision.ALLOW),
        ToolPolicyRule(authorization_class=ToolClass.EXECUTE, decision=Decision.ALLOW),
        ToolPolicyRule(authorization_class=ToolClass.INTEGRATION, decision=Decision.APPROVE),
        ToolPolicyRule(tool="push_branch", target={"protected": True}, decision=Decision.DENY),
    )
)
"""An agent kind's defaults, as the suites use them."""

INJECTED_TOKEN = SecretUse(name="api_token", via=SecretVia.INJECTED, env="API_TOKEN")
BROKERED_TOKEN = SecretUse(
    name="repo_token", via=SecretVia.BROKERED, destination="git.example.test"
)


# The manager.


class Clock:
    """A clock a case moves."""

    def __init__(self) -> None:
        self.now = utcnow()

    def __call__(self) -> datetime:
        return self.now


class Answering(AttributionManagerInterface):
    """Just enough attribution for the gate: every call runs under the
    person who asks, in the context that asks or, once `role` is set, in
    the role the adopter's transition answers for them now; the rule of two
    holds when `needs_person` says so. A partial double: only
    `authorize_call` is reached, so the abstract set is cleared below."""

    def __init__(self) -> None:
        self.needs_person = False
        self.role: Role | None = None
        self.reaches: list[CallReach] = []

    async def authorize_call(
        self, ctx: TenantContext, agent_session_id: UUID, reach: CallReach
    ) -> CallAuthority:
        self.reaches.append(reach)
        live = ctx
        if self.role is not None:
            live = build_context(
                ctx,
                user_id=ctx.user_id,
                org_id=ctx.org_id,
                role=self.role,
                permissions=permissions_of(self.role),
                credential_kind=ctx.credential_kind,
            )
        return CallAuthority(
            principal=Principal(kind=PrincipalKind.PERSON, id=ctx.user_id),
            mode=AuthorityMode.STEADY,
            context=live,
            needs_person=self.needs_person,
        )


Answering.__abstractmethods__ = frozenset()


@dataclass
class Tools:
    manager: ToolsManagerImpl
    steps: AgentStepsManagerInterface
    change_events: ChangeEventsManagerInterface
    storage: StorageMemoryImpl
    clock: Clock
    attribution: Answering
    waits: list[float]  # each wait of the manager's, in seconds
    members: Members


def tools_over(
    transport: TransportInterface,
    workspaces: AgentWorkspaceProviderInterface | None = None,
    options: ToolsOptions | None = None,
    *,
    broker: CredentialBrokerInterface | None = None,
    buckets: BucketsInterface | None = None,
    secrets: SecretsInterface | None = None,
    secret_names: frozenset[str] = frozenset(),
    claims: CacheInterface | None = None,
) -> Tools:
    storage = StorageMemoryImpl()
    members = Members()  # ty: ignore[abstract-class-instantiation] (a partial double)
    steps = AgentStepsManagerImpl(
        storage.get_agent_step_storage(),
        members,
        AgentStepsOptions(),
        instructs=no_registry,
        steers=no_steerer,
        opens=no_session,
    )
    change_events = ChangeEventsManagerImpl(
        storage.get_change_event_storage(), members, ChangeEventsOptions()
    )
    relay = OutboxRelayImpl(
        storage.get_outbox_storage(), storage.get_change_event_storage(), TopicsMemoryImpl()
    )
    clock = Clock()
    attribution = Answering()  # ty: ignore[abstract-class-instantiation] (a partial double)
    waits: list[float] = []
    keys = AgentSessionKeysImpl(storage.get_privacy_storage(), KeyServiceMemoryImpl())
    hashes = PromptHashMemoryImpl()

    async def sleep(seconds: float) -> None:
        # The manager's waits move the case's clock; none is slept.
        waits.append(seconds)
        clock.now += timedelta(seconds=seconds)

    workspaces = workspaces or AgentWorkspaceTwinImpl()
    buckets = buckets or BucketsLocalImpl(Path(tempfile.mkdtemp(prefix="snapshots-")))
    options = options or ToolsOptions()
    snapshots = SnapshotStore(
        buckets,
        SnapshotSealKeysImpl(keys, storage.get_privacy_storage()),
        hashes.keyed_hash,
        secrets or SecretsLocalImpl(Path(tempfile.mkdtemp(prefix="secrets-")) / "secrets.env"),
        secret_names,
        options.purge_batch,
        directory_bound=options.directory_bound,
        part_bytes=options.snapshot_part_bytes,
    )
    bases = AgentWorkspaceBases(
        buckets,
        workspaces,
        transport,
        claims or CacheMemoryImpl(CacheScope.AGENT_WORKSPACE_BASE),
        snapshots.scan,
        options.base_build_limit,
        options.purge_batch,
        clock,
    )
    manager = ToolsManagerImpl(
        storage.get_tool_storage(),
        steps,
        members,
        change_events,
        relay,
        workspaces,
        transport,
        options,
        clock,
        keyed_hash=hashes.keyed_hash,
        record_seal=RecordSealKeysImpl(keys, storage.get_privacy_storage()),
        attribution=attribution,
        broker=broker or BrokerTwinImpl(),
        snapshots=snapshots,
        bases=bases,
        sleep=sleep,
        attachments=AttachmentStoreNullImpl(),
    )
    return Tools(manager, steps, change_events, storage, clock, attribution, waits, members)


def twin_transport(
    tmp_path: Path, secrets: SecretsInterface | None = None
) -> tuple[TransportTwinImpl, BrokerTwinImpl]:
    broker = BrokerTwinImpl()
    return TransportTwinImpl(secrets or SecretsLocalImpl(tmp_path / "secrets.env"), broker), broker


# A call in a session's history.


@dataclass
class Call:
    agent_session_id: UUID
    epoch: int
    request: AgentStep
    call_input: dict[str, Any]


async def put_call(
    tools: ToolsManagerInterface,
    steps: AgentStepsManagerInterface,
    ctx: TenantContext,
    tool: str,
    call_input: dict[str, Any],
    authorization_class: str,
    agent_session_id: UUID | None = None,
    epoch: int | None = None,
) -> Call:
    """A model's tool use and its request step in the history, written and
    numbered as the loop writes them: the request is persisted, its input
    hashed by `tools` under the session's key, before any operation of the
    tools manager sees it."""
    agent_session_id = agent_session_id or new_id()
    if epoch is None:
        (message,) = await steps.append_inputs(
            ctx, agent_session_id, [make_message(agent_session_id)]
        )
        epoch = await steps.begin_run(ctx, agent_session_id)
        loop_id = message.id
    else:
        loop_id = (await steps.get_agent_steps(ctx, agent_session_id, 0, 1)).items[0].loop_id
    model_request = make_request(agent_session_id, loop_id)
    use = ToolUseBlock(id=f"call_{new_id().hex[:8]}", name=tool, input=call_input)
    model_response = AgentStep(
        id=new_id(),
        created_at=utcnow(),
        agent_session_id=agent_session_id,
        loop_id=loop_id,
        type=AgentStepType.MODEL_RESPONSE,
        actor=Actor.MODEL,
        origin=Origin.ENGINE,
        responds_to=model_request.id,
        header=ModelResponseHeader(),
        content=Content(blocks=(use,)),
    )
    request = tool_request(
        new_id(),
        utcnow(),
        model_response,
        use,
        authorization_class,
        input_hash=await tools.input_hash(ctx, agent_session_id, call_input),
        principal=a_person(),
        authority=AuthorityMode.STEADY,
        agent=AgentRef(kind="delivery", version=1, agent_session_id=agent_session_id),
        workspace=True,
    )
    stored = await steps.append_agent_steps(
        ctx, agent_session_id, epoch, [model_request, model_response, request]
    )
    return Call(agent_session_id, epoch, stored[-1], call_input)


def registry_of(*tools: ToolInterface) -> ToolRegistry:
    return ToolRegistry(tools)


def stand_ins(*names: str) -> tuple[ToolInterface, ...]:
    """A `Command` under each name, for a case whose kinds or sessions name
    tools it never calls: the agents manager classes every tool a registry
    offers and refuses a name the catalog lacks. A `read_` name reads,
    `spawn` spawns, and any other runs code."""

    def class_of(name: str) -> str:
        if name == "spawn":
            return ToolClass.SPAWN
        return ToolClass.READ if name.startswith("read_") else ToolClass.EXECUTE

    return tuple(Command(name, authorization_class=class_of(name)) for name in dict.fromkeys(names))


def echoing(env_name: str | None = None) -> TwinHandler:
    """A twin handler that answers a command with its argv joined, and the
    value of `env_name` in its environment after it when one is named."""

    async def handler(command: CommandSpec, env: Mapping[str, str]) -> TwinReply:
        out = " ".join(command.argv)
        if env_name is not None:
            out += f" {env.get(env_name, '')}"
        return TwinReply(exit_code=0, stdout=out)

    return handler


def result_text(response: AgentStep) -> str:
    """The text a tool response gives the model."""
    return "\n".join(
        part.text for part in response.as_tool_response().parts if isinstance(part, TextBlock)
    )


def failure_of(response: AgentStep) -> ToolFailure | None:
    header = response.header
    assert isinstance(header, ToolResponseHeader)
    return header.failure
