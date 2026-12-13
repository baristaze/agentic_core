"""A product's attachment store, given to every process that builds a root:
the API, the session runner, and the maintenance worker. A person's file
the API keeps through it is the one the runner's call carries, and the
sweep's purge of the session takes it through that store. Each process's
entry point hands the store down to its managers."""

import asyncio
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from runner_support import ABSENT, TOOLS, answers

from acme.infra.impl.local import InfraLocalImpl
from acme.integrations.identity.absent import IdentityProviderAbsentImpl
from acme.integrations.impl.configured import IntegrationsOverImpl
from acme.integrations.model_providers import ModelProvidersInterface
from acme.integrations.model_providers.registry import scripted_model_providers
from acme.integrations.model_providers.types import ProviderName
from acme.om.agent_sessions.types.agent_session import AgentSessionStatus
from acme.om.agent_steps.rules import message_step
from acme.om.agent_steps.types.content import Attachment, Children, ImageBlock
from acme.om.agents.types.request import Start
from acme.om.base import new_id, utcnow
from acme.om.context import AppContext, AppType, RequestContext, TenantContext
from acme.om.exceptions import NotFound
from acme.om.storage.impl.memory import StorageMemoryImpl
from acme.om.tools.attachments import AttachmentStoreInterface
from acme.services.api import container as api_container
from acme.services.api.app import create_app
from acme.services.api.container import AppContainer
from acme.services.api.settings import ApiSettings
from acme.workers.agent_session_runner.container import RunnerContainer
from acme.workers.agent_session_runner.main import build_runner
from acme.workers.agent_session_runner.settings import AgentSessionRunnerSettings
from acme.workers.maintenance import container as worker_container
from acme.workers.maintenance import main as worker_main
from acme.workers.maintenance.container import WorkerContainer
from acme.workers.maintenance.main import build_loop
from acme.workers.maintenance.settings import MaintenanceSettings

PNG = b"\x89PNG\r\n\x1a\n" + b"a picture of a login form" * 40

APP = AppContext(type=AppType.PORTAL, version="portal@test")


class ProductStore(AttachmentStoreInterface):
    """A product's own store, in one memory: each file's bytes under the
    tenant and the session that holds it, and each session it purged."""

    def __init__(self) -> None:
        self.held: dict[tuple[UUID, UUID, UUID], bytes] = {}
        self.purged: list[tuple[UUID, UUID]] = []

    async def read_bytes(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> bytes:
        data = self.held.get((ctx.org_id, agent_session_id, attachment.id))
        if data is None:
            raise NotFound(f"attachment {attachment.id} not found")
        return data

    async def keep(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment, data: bytes
    ) -> None:
        self.held[(ctx.org_id, agent_session_id, attachment.id)] = data

    async def purge(self, org_id: UUID, agent_session_id: UUID) -> int:
        self.purged.append((org_id, agent_session_id))
        gone = [key for key in self.held if key[:2] == (org_id, agent_session_id)]
        for key in gone:
            del self.held[key]
        return len(gone)


def no_identity(providers: ModelProvidersInterface | None = None) -> IntegrationsOverImpl:
    return IntegrationsOverImpl(
        IdentityProviderAbsentImpl(),
        IdentityProviderAbsentImpl(),
        providers or scripted_model_providers(),
    )


async def settled(container: RunnerContainer, ctx: TenantContext, agent_session_id: UUID) -> None:
    for _ in range(500):
        session = await container.managers.agent_sessions.get_agent_session(ctx, agent_session_id)
        if session.status in (AgentSessionStatus.IDLE, AgentSessionStatus.PARKED):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"session {agent_session_id} never settled")


async def test_a_persons_file_the_api_keeps_is_the_one_the_runner_reads_and_the_sweep_purges(
    tmp_path: Path,
) -> None:
    store = ProductStore()
    storage = StorageMemoryImpl()
    infra = InfraLocalImpl(tmp_path)
    providers = scripted_model_providers()
    api = AppContainer.for_tests(
        storage, infra, agent_kinds=ABSENT, tool_catalog=TOOLS, attachment_store=store
    )
    runner = RunnerContainer.over(
        AgentSessionRunnerSettings.model_validate(
            {"_env_file": None, "environment": "test", "runner_id": "runner-test"}
        ),
        storage,
        infra,
        no_identity(providers),
        agent_kinds=ABSENT,
        tool_catalog=TOOLS,
        attachment_store=store,
    )
    worker = WorkerContainer.for_tests(storage, infra, attachment_store=store)
    for process in (api, runner, worker):
        assert process.managers.attachment_store is store

    owner, _ = await api.managers.tenancy.bootstrap(
        RequestContext(request_id=new_id(), app=APP), "Ajax", "ajax", "ann@example.test", "Ann"
    )
    session = await api.managers.agents.start_agent_session(
        owner, Start(id=new_id(), kind="assistant", title="the login form")
    )
    form = Attachment(
        id=new_id(), name="login.png", media_type="image/png", size=len(PNG), hash="k:1"
    )
    # The product keeps the file through the API's root, then makes the step
    # that names it.
    await api.managers.attachment_store.keep(owner, session.id, form, PNG)
    said = message_step(new_id(), utcnow(), session.id, owner, "What does the form ask for?")
    said = said.model_copy(
        update={
            "content": said.content.model_copy(
                update={"blocks": (*said.content.blocks, ImageBlock(attachment_id=form.id))}
            ),
            "children": Children(attachments=(form,)),
        }
    )
    await api.managers.agent_sessions.receive(owner, session.id, [said])
    twin = providers.get(ProviderName.ANTHROPIC)
    twin.add(answers("An email and a password."))  # pyright: ignore[reportAttributeAccessIssue]

    loop = build_runner(runner)
    running = asyncio.create_task(loop.run())
    try:
        await settled(runner, owner, session.id)
    finally:
        loop.stop()
        await running

    (call,) = twin.calls  # pyright: ignore[reportAttributeAccessIssue]
    assert {file.attachment_id: file.data for file in call.files} == {form.id: PNG}

    sessions = storage.get_agent_session_storage()
    held = await sessions.read_agent_session(owner.org_id, session.id)
    assert held is not None
    days = worker.settings.agent_session_retention_days + 1
    marked = held.model_copy(
        update={"deleted_at": utcnow() - timedelta(days=days), "version": held.version + 1}
    )
    await sessions.write_agent_session(owner.org_id, marked, held.version, ())
    await build_loop(worker)._sweep_once()  # pyright: ignore[reportPrivateUsage]

    assert await sessions.read_agent_session(owner.org_id, session.id) is None
    assert store.purged == [(owner.org_id, session.id)], "the purge went through the given store"
    assert store.held == {}, "the session's file went with it"


class Quiet:
    """The probe's server, the claim loop, and the deliveries' consumer,
    each answering at once: `main` returns as soon as it has built them."""

    def __init__(self, *_: object, **__: object) -> None:
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    async def run(self) -> None:
        pass


def test_the_maintenance_workers_main_hands_the_products_store_to_its_managers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the roots are memory ones, and the probe binds no port."""
    store = ProductStore()
    built: list[WorkerContainer] = []

    def looping(container: WorkerContainer, lane: str | None = None) -> Quiet:
        built.append(container)
        return Quiet()

    monkeypatch.setattr(
        worker_main,
        "MaintenanceSettings",
        lambda: MaintenanceSettings.model_validate(
            {
                "_env_file": None,
                "environment": "test",
                "worker_id": "maintenance-test",
                "database_purge_url": "postgresql+asyncpg://acme_purge@127.0.0.1/acme",
            }
        ),
    )
    monkeypatch.setattr(worker_main, "boot", lambda _: None)
    monkeypatch.setattr(worker_main, "WorkerHttpServer", Quiet)
    monkeypatch.setattr(worker_main, "build_loop", looping)
    monkeypatch.setattr(worker_main, "build_consumer", lambda _: Quiet())
    monkeypatch.setattr(
        worker_container, "StoragePostgresImpl", lambda *_, **__: StorageMemoryImpl()
    )
    monkeypatch.setattr(worker_container, "InfraConfiguredImpl", lambda _: InfraLocalImpl(tmp_path))
    monkeypatch.setattr(worker_container, "IntegrationsConfiguredImpl", lambda *_: no_identity())

    assert worker_main.main(["serve"], attachment_store=store) == 0

    (container,) = built
    assert container.managers.attachment_store is store


def test_the_apis_container_hands_the_products_store_to_its_managers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A product's app factory builds the container with its store and hands
    it to `create_app`. Only the roots are memory ones."""
    store = ProductStore()
    monkeypatch.setattr(api_container, "postgres_storage", lambda _: StorageMemoryImpl())
    monkeypatch.setattr(api_container, "InfraConfiguredImpl", lambda _: InfraLocalImpl(tmp_path))
    monkeypatch.setattr(api_container, "IntegrationsConfiguredImpl", lambda *_: no_identity())
    settings = ApiSettings.model_validate({"_env_file": None, "environment": "test"})

    app = create_app(AppContainer.build(settings, attachment_store=store))

    assert app.state.container.managers.attachment_store is store
