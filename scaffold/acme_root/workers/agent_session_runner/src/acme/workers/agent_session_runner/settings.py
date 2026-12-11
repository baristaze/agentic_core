"""The one settings object of the session runner.

The runner reads the same `.env` the other processes do, so its own knobs
carry a prefix of their own, `ACME_RUNNER_`: the maintenance worker's
`ACME_WORKER_*` and its metrics port never reach it, and two processes on
one host never bind one port."""

import os
import socket

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from acme.infra.impl.settings import SECOND, InfraSettings, option_default
from acme.integrations.settings import IntegrationsSettings
from acme.om.agent_sessions.kinds import LOOP_LANE
from acme.om.storage.settings import StorageSettings
from acme.workers.maintenance.loop import LoopOptions


def default_runner_id() -> str:
    return f"agent-session-runner-{socket.gethostname()}-{os.getpid()}"


class AgentSessionRunnerSettings(StorageSettings, InfraSettings, IntegrationsSettings):
    model_config = SettingsConfigDict(env_prefix="ACME_", env_file=".env", extra="ignore")
    # A setting that overrides an options field takes its default from the
    # options class, that number's one home; the bounds stay here.

    service_name: str = "agent-session-runner"
    version: str = "0.1.0"
    # The runner serves no HTTP but its metrics and its probe; containers
    # bind 0.0.0.0.
    metrics_host: str = "127.0.0.1"
    runner_metrics_port: int = 9465
    runner_id: str = Field(default_factory=default_runner_id)
    # The loops' own lane, the one their kind is registered on, where the
    # relay lands them, so a cap on the maintenance worker's lane counts
    # none of a tenant's loops.
    runner_lane: str = LOOP_LANE
    # Each is a count or a duration the claim loop divides or waits on, so
    # zero is a broken setting, refused at start, as the maintenance
    # worker's are. A loop runs for minutes, so a runner holds few at once;
    # its lease is renewed while the loop runs, and a runner that dies
    # leaves its loop to the next claim once the lease runs out.
    runner_capacity: int = Field(default=option_default(LoopOptions, "capacity"), gt=0)
    runner_lease_seconds: int = Field(default=option_default(LoopOptions, "lease", SECOND), gt=0)
    runner_heartbeat_seconds: int = Field(
        default=option_default(LoopOptions, "heartbeat_interval", SECOND), gt=0
    )
    runner_sweep_seconds: int = Field(
        default=option_default(LoopOptions, "sweep_interval", SECOND), gt=0
    )
    runner_poll_seconds: int = Field(
        default=option_default(LoopOptions, "poll_interval", SECOND), gt=0
    )
