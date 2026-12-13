"""The tool contract: what every tool declares, whether it comes from native
code, from an MCP server, or from a sub-agent. The model sees the name, the
description, and the input schema. Policy keys on the class and the target;
the effect decides what may be repeated. A tool's input is a typed model
that refuses unknown fields, and its output is a typed model, rendered to
the model within a bound. An output may carry files (`WithFiles`): each is
kept as an attachment of its response, and the model reads it as an image
or a document beside the output's text."""

from datetime import timedelta
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from acme.infra.transports import SecretUse
from acme.om.base import FrozenMapping, OmBase

TOOL_NAME = r"^[a-z][a-z0-9_]{0,63}$"
CLASS_NAME = r"^[a-z][a-z0-9_]{0,63}$"


class Effect(StrEnum):
    """What a repeat of a call may do."""

    READ_ONLY = "read_only"  # reads
    IDEMPOTENT = "idempotent"  # safe to repeat, natively or under the idempotency key
    UNSAFE = "unsafe"  # a repeat may duplicate a side effect

    @property
    def repeatable(self) -> bool:
        return self is not Effect.UNSAFE


class ToolMode(StrEnum):
    SYNC = "sync"  # answers within the run
    JOB = "job"  # starts work that outlives the run, and answers when it completes


class ToolClass(StrEnum):
    """The authorization classes every engine knows. An adopter adds domain
    classes of its own by declaring them to the registry; a class is a name
    either way, and policy keys on it."""

    READ = "read"  # reading the workspace, records, or tool outputs
    WRITE = "write"  # changing files in the workspace
    EXECUTE = "execute"  # running code in the workspace; a build script runs anything
    NETWORK = "network"  # reaching an arbitrary external endpoint
    INTEGRATION = "integration"  # acting on a bound external system
    SPAWN = "spawn"  # starting sessions: sub-agents and handoffs
    CONFIGURATION = "configuration"  # changing project or platform configuration
    CREDENTIALS = "credentials"  # creating, rotating, or binding secret references
    DESTRUCTIVE = "destructive"  # irreversible changes outside the workspace


class ToolInput(OmBase):
    """The root of every tool's input: frozen, and refusing a field it does
    not declare, so the schema the model reads is the one the call holds."""

    def reaches_workspace(self, declared: bool) -> bool:
        """Whether the call this input asks for reaches the session's
        workspace, so its run prepares the workspace before the call is
        gated: what its tool `declared`, unless the input says more, as a
        spawn that forks does."""
        return declared


class ToolFile(OmBase):
    """A file a tool answers with, such as an image it read: its name, its
    media type, and its bytes."""

    name: str = Field(min_length=1, max_length=200)
    media_type: str = Field(min_length=1, max_length=200)
    data: bytes


class WithFiles(OmBase):
    """The root of an output that carries files. The model reads the rest of
    the output as its text, and each file after it, within the model's
    limits; a file no model could read is refused, with its cause, beside
    that text."""

    files: tuple[ToolFile, ...] = ()


class ToolSpec(OmBase):
    """What a tool declares. `secrets` names what its process may be given,
    by name, never by value; a call that uses one is audited by its name.
    `rate_micros_per_hour` is what a job that spends (compute, a leased
    machine) costs an hour at most, at reference cost: its hold is that
    rate until its deadline. A job that spends nothing, and every `sync`
    tool, declares none. `workspace` says whether its calls reach the
    session's workspace through their runtime: a call that does waits for
    the workspace to be prepared, and one that does not is given none, so
    the first model call and a call that runs nothing there never wait for
    one. A tool that does not say reaches it."""

    name: str = Field(pattern=TOOL_NAME)
    description: str = Field(min_length=1)
    input_model: type[ToolInput]
    output_model: type[OmBase]
    timeout: timedelta = Field(gt=timedelta(0))
    authorization_class: str = Field(pattern=CLASS_NAME)
    effect: Effect
    interruptible: bool
    mode: ToolMode = ToolMode.SYNC
    secrets: tuple[SecretUse, ...] = ()
    rate_micros_per_hour: int | None = Field(default=None, ge=0)
    workspace: bool = True

    @model_validator(mode="after")
    def _only_a_job_spends_by_the_hour(self) -> Self:
        if self.rate_micros_per_hour is not None and self.mode is not ToolMode.JOB:
            raise ValueError(f"{self.name}: only a job declares a rate")
        return self


class ToolDefinition(OmBase):
    """A tool as the model reads it: the registry renders these in a fixed
    order, so the prompt prefix stays stable."""

    name: str
    description: str
    input_schema: FrozenMapping
