"""Agent workspaces: the place an agent works, a capability, not a domain. A
provider prepares, releases, and purges a workspace to an isolation spec: a
mode, an egress policy, and resource limits. The transport runs commands
there (`acme.infra.transports`).

Isolation is chosen up front and never weakened. A provider meets a spec
whole or refuses it with `IsolationRefused`, before it creates anything, and
never hands back a weaker place in its stead. It says so up front too: its
`check` refuses a spec it can never meet and makes nothing, so a session
learns it before its first model call, and a workspace is made only when a
call needs one. A released workspace keeps its
files and loses its instance: the next prepare under the same id finds the
files again. A purged one keeps nothing.

A workspace is a cache. A provider that can also snapshots one: everything
its commands could write, as one archive its own `prepare` starts a
workspace from. A spec that asks for a workspace that can be kept so
(`Durability.SNAPSHOT`) is refused by a provider that cannot, before
anything is made, and is never met by a cache in its stead. A provider
whose every instance starts from its base, such as a VM's, keeps its
directory alone (`keeps_directory`): measured and packed where the instance
runs, read out in parts the caller seals and keeps, and brought back into a
new instance on the base, so nothing too large ever passes as bytes whole
(ADR 1045).

A spec may name a base: an image, and the commands that set it up, run once
with the setup's own egress. A base with setup is a snapshot of a workspace
its setup ran in, so only a provider that snapshots can serve one. A
workspace on it starts from that snapshot and runs with its spec's egress,
never the setup's.

What a workspace is rebuilt from may be gone for good, such as the branch a
checkout tracks. A layer that prepares one then raises `AgentWorkspaceLost`, and
the loop parks, loudly, for a person."""

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Collection
from datetime import timedelta
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from acme.infra.base import InfraModel
from acme.infra.exceptions import InfraException, InfraValidationFailed

__all__ = [
    "AgentWorkspace",
    "AgentWorkspaceBase",
    "AgentWorkspaceLost",
    "AgentWorkspaceProviderInterface",
    "BaseSetupFailed",
    "DirectoryPack",
    "Durability",
    "EgressMode",
    "EgressPolicy",
    "IsolationMode",
    "IsolationRefused",
    "IsolationSpec",
    "KeepsWholeMixin",
    "ResourceLimits",
    "SnapshotRefused",
    "refusal",
]


class IsolationMode(StrEnum):
    VM = "vm"
    CONTAINER = "container"
    HOST = "host"  # a directory on a host
    ACCOUNT = "account"  # a directory on a host, its commands run as an account of its own
    TWIN = "twin"  # the twin, for tests
    NONE = "none"  # no workspace at all: every transport refuses it


class EgressMode(StrEnum):
    NONE = "none"  # nothing leaves
    ALLOWLIST = "allowlist"  # only the hosts named
    OPEN = "open"  # anywhere


class EgressPolicy(InfraModel):
    mode: EgressMode
    hosts: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _hosts_name_an_allowlist(self) -> Self:
        if (self.mode is EgressMode.ALLOWLIST) != bool(self.hosts):
            raise ValueError("an allowlist names its hosts, and no other egress does")
        return self


class Durability(StrEnum):
    CACHE = "cache"  # its files outlive a release, and may be lost
    SNAPSHOT = "snapshot"  # a snapshot can keep it whole: what a provider that cannot refuses


class ResourceLimits(InfraModel):
    """What a workspace may use of its host. None asks for no limit."""

    cpus: float | None = Field(default=None, gt=0)
    memory_mb: int | None = Field(default=None, gt=0)
    processes: int | None = Field(default=None, gt=0)

    def asked(self) -> frozenset[str]:
        return frozenset(name for name, value in self if value is not None)


class AgentWorkspaceBase(InfraModel):
    """What a workspace starts from: an image, and the commands that set it
    up, run in order, in the workspace's directory, with `egress` alone, such
    as a package registry's. A setup runs commands a person declared and no
    model, is given no secret, and reads no session's content, so its
    workspace holds what a system's package manager needs and nothing
    privileged; every workspace a session uses on the base holds no such
    power. A base with no setup is the image alone."""

    image: str = Field(min_length=1)
    setup: tuple[str, ...] = ()
    egress: EgressPolicy = EgressPolicy(mode=EgressMode.NONE)


class IsolationSpec(InfraModel):
    mode: IsolationMode
    egress: EgressPolicy
    limits: ResourceLimits = ResourceLimits()
    durability: Durability = Durability.CACHE
    base: AgentWorkspaceBase | None = None  # None: the provider's own image


class AgentWorkspace(InfraModel):
    """A prepared workspace: its id, its tenant, the spec it was prepared to,
    and where its transport finds it (a directory, a container's name)."""

    id: UUID
    org_id: UUID
    spec: IsolationSpec
    location: str

    @classmethod
    def absent(cls, org_id: UUID, agent_workspace_id: UUID) -> Self:
        """The workspace of a session that has none: every transport refuses
        it, loudly."""
        spec = IsolationSpec(mode=IsolationMode.NONE, egress=EgressPolicy(mode=EgressMode.NONE))
        return cls(id=agent_workspace_id, org_id=org_id, spec=spec, location="")


class IsolationRefused(InfraValidationFailed):
    """A provider cannot meet a spec. Refused before anything is created,
    never met with something weaker. A refusal that `clears` waits for a
    workspace that may come, and the loop that asked parks on the resource
    and asks again. Any other, such as a spec the provider does not
    support, never clears, and the loop that asked ends `errored`. A
    refusal that clears may say, in `ready_in`, how long the provider
    expects before the workspace can come, such as the rest of a start it
    knows the length of: the loop asks again then, within its own bounds.

    The message is the log's. `cause` is what a person reads on the step
    that ends or parks the loop: text composed from what the spec declares,
    such as a mode or a limit the provider cannot meet, or a setup command
    and how it ended. It never holds a command's output, an environment, or
    the host's own state, so a refusal whose why is the host's names
    none."""

    code = "isolation_refused"

    def __init__(
        self,
        message: str | None = None,
        *,
        clears: bool = False,
        cause: str | None = None,
        ready_in: timedelta | None = None,
    ) -> None:
        super().__init__(message)
        self.clears = clears
        self.cause = cause
        self.ready_in = ready_in


_CAUSE_COMMAND = 300
"""The most characters of a setup command in a cause, so that how it ended
always fits the bound a cause is stored within."""


class BaseSetupFailed(IsolationRefused):
    """A command of a base's setup ended without success: the workspace on
    the base is refused, named by the command and how it ended, its cause
    for a person too, and nothing of the build is kept, so the next prepare
    builds it again. Nothing the command wrote is named."""

    def __init__(self, index: int, command: str, exit_code: int | None) -> None:
        ended = "ran out of time" if exit_code is None else f"exited {exit_code}"
        why = f"the base's setup command {index + 1}, {command!r}, {ended}"
        shown = command if len(command) <= _CAUSE_COMMAND else command[: _CAUSE_COMMAND - 1] + "…"
        super().__init__(why, cause=f"the base's setup command {index + 1}, {shown!r}, {ended}")
        self.command = command
        self.exit_code = exit_code


class SnapshotRefused(InfraValidationFailed):
    """A provider cannot snapshot a workspace: its mode cannot be kept whole,
    or the workspace holds no instance to take one from. Refused before
    anything runs, and never answered with less than the whole."""

    code = "snapshot_refused"


class AgentWorkspaceLost(InfraException):
    """What a workspace is rebuilt from is gone, or cannot be brought in, and
    nothing says how, such as a branch deleted under it or one that moved
    on both sides: never rebuilt from something else in its stead, and the
    loop that asked parks, loudly, for a person."""

    http_status = 409
    code = "agent_workspace_lost"


def refusal(
    spec: IsolationSpec,
    *,
    mode: IsolationMode,
    egress: Collection[EgressMode],
    limits: Collection[str],
    unkept: str | None = None,
) -> str | None:
    """Why a provider of `mode`, which enforces the egress modes and the
    limits named, cannot meet `spec`; None when it meets every part.
    `unkept` says why the provider cannot snapshot a workspace, and is None
    when it can: one that cannot also starts none from a base. A base's
    setup is held to the egress modes named, as the workspace is."""
    if spec.mode is not mode:
        return f"a {mode.value} provider cannot prepare a {spec.mode.value} workspace"
    if spec.egress.mode not in egress:
        return f"a {mode.value} workspace cannot hold egress to {spec.egress.mode.value}"
    if unmet := sorted(spec.limits.asked() - set(limits)):
        return f"a {mode.value} workspace cannot enforce {', '.join(unmet)}"
    if spec.durability is Durability.SNAPSHOT and unkept is not None:
        return f"a {mode.value} workspace cannot be snapshotted: {unkept}"
    if spec.base is not None and unkept is not None:
        return f"a {mode.value} workspace cannot start from a base: {unkept}"
    if spec.base is not None and spec.base.egress.mode not in egress:
        setup = spec.base.egress.mode.value
        return f"a {mode.value} workspace's setup cannot hold egress to {setup}"
    return None


class DirectoryPack(InfraModel):
    """A workspace's directory packed as one archive where its instance runs,
    beside the directory: the instance it sits in (`location`), where it
    sits there (`path`), and its size in bytes, measured before any byte of
    it leaves."""

    location: str = Field(min_length=1)
    path: str = Field(min_length=1)
    size: int = Field(ge=0)


class AgentWorkspaceProviderInterface(ABC):
    @abstractmethod
    async def prepare(
        self,
        org_id: UUID,
        agent_workspace_id: UUID,
        spec: IsolationSpec,
        snapshot: bytes | None = None,
        base: bytes | None = None,
        *,
        building: bool = False,
    ) -> AgentWorkspace:
        """The workspace under `agent_workspace_id`, prepared to `spec`: made, or
        found again with its files after a release. `IsolationRefused`, with
        nothing created, when this provider cannot meet every part of the
        spec or cannot reach what it would prepare it on; it `clears` only
        when a workspace may come for the spec later.

        With `snapshot`, an archive this provider's `snapshot` made, the
        workspace starts from it: what it held before is replaced whole. A
        provider that cannot snapshot refuses it with `IsolationRefused`;
        one that cannot bring it in, such as an archive of another
        provider's or one whose image is gone, raises `AgentWorkspaceLost`. A
        restore that fails part way leaves no workspace behind, never a
        half-restored one.

        With `base`, the archive this provider's `snapshot` made of a
        workspace once the setup of `spec.base` ran in it, each instance
        this prepare starts starts from it, and the files it holds are the
        workspace's only when it has none yet: a workspace found again keeps
        its own. `snapshot` wins over it. A spec whose base has setup is
        refused without its archive, never started on the bare image. One
        this provider cannot bring in raises `AgentWorkspaceLost`, and nothing of
        the workspace's own files is lost.

        With `building`, the workspace is the one a base's setup runs in,
        on commands a person declared: its instance holds what a system's
        package manager needs, such as changing a file's owner, and nothing
        privileged. Every other workspace, each one a session uses, holds
        no such power. A provider whose instances hold none ignores it, and
        so does one whose wall is the VM, whose commands hold their
        guest whole."""
        ...

    @abstractmethod
    async def check(self, spec: IsolationSpec) -> None:
        """Refuses a spec this provider can never meet, with
        `IsolationRefused` and its cause, as `prepare` refuses it, and makes
        nothing: what a loop learns before its first model call. A spec it
        meets passes, whatever this host holds now: whether a workspace can
        be made yet, and from what, is `prepare`'s to say. A refusal here
        never clears."""
        ...

    @abstractmethod
    def keeps_directory(self) -> bool:
        """Whether a session's snapshot here keeps the workspace's directory
        alone (`pack`, `read`, `drop`, `restore`), since every instance this
        provider starts starts from the workspace's base: what its commands
        wrote outside the directory comes from the base again. False when
        `snapshot` keeps a workspace whole; a provider that keeps the
        directory takes `snapshot` of a base's build alone. What the parts
        are sealed under, and where they are kept, is the caller's (ADR
        1045)."""
        ...

    @abstractmethod
    async def pack(self, workspace: AgentWorkspace, bound: int) -> DirectoryPack:
        """The workspace's directory packed as one archive beside it, while
        nothing of the run runs in it, and measured: nothing of it has left
        the instance yet. `SnapshotRefused`, before anything is packed, when
        this provider keeps no directory alone, the workspace holds no
        instance, or its files hold more than `bound` bytes, naming the
        size and the bound. A pack that fails, or outlasts the time this
        provider gives one, leaves no pack in the instance."""
        ...

    @abstractmethod
    def read(self, pack: DirectoryPack, part_bytes: int) -> AsyncGenerator[bytes]:
        """The pack's bytes, in order, in parts of `part_bytes`, the last one
        shorter. A pack gone, or a channel that stalls, is an error."""
        ...

    @abstractmethod
    async def drop(self, pack: DirectoryPack) -> None:
        """The pack removed from its instance, once it is kept or refused.
        Dropping one already gone, or whose instance is gone, does nothing."""
        ...

    @abstractmethod
    async def restore(
        self,
        org_id: UUID,
        agent_workspace_id: UUID,
        spec: IsolationSpec,
        parts: AsyncIterable[bytes],
        base: bytes | None = None,
    ) -> AgentWorkspace:
        """The workspace under `agent_workspace_id` on a new instance started
        from `base`, the archive this provider's `snapshot` made of the
        spec's base, or from the spec's image, its directory holding what
        `parts` hold, a pack's bytes in order: what it held before is
        replaced whole. Refused (`IsolationRefused`) as `prepare` refuses,
        before anything is made; a base this provider cannot bring in, or a
        provider that keeps no directory alone, raises `AgentWorkspaceLost`.
        The instance the workspace stood on goes only once the new one holds
        the whole directory. A restore that fails part way, an error `parts`
        raises included, leaves no instance of its own, never a
        half-restored one, and the one it would replace as it stood."""
        ...

    @abstractmethod
    async def snapshot(self, workspace: AgentWorkspace) -> bytes:
        """Everything the workspace's commands could write, as one archive
        `prepare` starts a workspace from, taken while nothing runs in it.
        The workspace keeps its instance. `SnapshotRefused`, before anything
        runs, when this provider cannot snapshot or the workspace holds no
        instance."""
        ...

    @abstractmethod
    def held(self, snapshot: bytes) -> AsyncIterator[bytes]:
        """What an archive this provider's `snapshot` made holds, in parts,
        for a scan for a secret's value: the archive itself, for a provider
        whose archive holds its bytes. One whose archive names bytes it
        keeps elsewhere, such as a disk, reads those."""
        ...

    @abstractmethod
    async def keep(self, snapshot: bytes, org_id: UUID, agent_workspace_id: UUID) -> bytes:
        """An archive this provider's `snapshot` made, kept as the workspace
        under `agent_workspace_id`'s own, such as a fork's copy or a base: one
        whose bytes outlive the purge of the workspace it was taken of, and
        go with the purge of `agent_workspace_id`. An archive that holds its bytes
        is its own copy. One that names bytes kept elsewhere copies them,
        and a copy kept already is answered again."""
        ...

    @abstractmethod
    async def discard(self, snapshot: bytes) -> None:
        """What an archive this provider's `snapshot` made keeps outside the
        archive, such as a disk, removed, when the archive is not kept: one
        refused, or one whose store failed. An archive that holds its bytes
        keeps nothing elsewhere."""
        ...

    @abstractmethod
    async def erase_snapshots(self, org_id: UUID, agent_workspace_id: UUID) -> None:
        """What the snapshots kept under the workspace `agent_workspace_id` hold
        outside their archives, such as disks, removed, and the workspace's
        instance and files kept: what a revocation of the key that seals
        those archives erases with them. A copy kept under another
        workspace, such as a fork's or a base, stays. A provider whose
        archives hold their bytes keeps nothing elsewhere."""
        ...

    @abstractmethod
    async def release(self, workspace: AgentWorkspace) -> None:
        """Lets the instance go and keeps the files. Releasing one that holds
        no instance does nothing."""
        ...

    @abstractmethod
    async def purge(self, org_id: UUID, agent_workspace_id: UUID) -> None:
        """Lets the instance and the files of the workspace under
        `agent_workspace_id` go, and every snapshot this provider keeps elsewhere
        under it, found by the ids `prepare` names it by, so a purge needs
        no workspace in hand. Purging one already gone, or never made,
        does nothing; one this provider cannot remove is an error."""
        ...

    @abstractmethod
    def describe(self) -> str: ...

    @abstractmethod
    async def start(self) -> None:
        """Opened by the infra root at boot. An impl that holds no connection
        of its own returns None."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Closed by the infra root at shutdown, in reverse order of start."""
        ...


class KeepsWholeMixin:
    """What a provider whose snapshot keeps a workspace whole answers for
    the directory alone: it keeps none, so it packs nothing, and starts no
    workspace from a directory's parts."""

    def keeps_directory(self) -> bool:
        return False

    async def pack(self, workspace: AgentWorkspace, bound: int) -> DirectoryPack:
        raise SnapshotRefused(f"a {workspace.spec.mode.value} workspace keeps no directory alone")

    async def read(self, pack: DirectoryPack, part_bytes: int) -> AsyncGenerator[bytes]:
        raise SnapshotRefused("this provider keeps no directory alone, so it reads no pack")
        yield b""  # an async generator, as the interface reads

    async def drop(self, pack: DirectoryPack) -> None:
        return None

    async def restore(
        self,
        org_id: UUID,
        agent_workspace_id: UUID,
        spec: IsolationSpec,
        parts: AsyncIterable[bytes],
        base: bytes | None = None,
    ) -> AgentWorkspace:
        raise AgentWorkspaceLost(
            f"a {spec.mode.value} workspace starts from no directory's parts, only a whole archive"
        )
