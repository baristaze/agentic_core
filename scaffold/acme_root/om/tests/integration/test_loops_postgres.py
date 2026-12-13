"""The loop over Postgres: model, tool, model, each step persisted before it
is acted on and its content sealed at rest; a lost run's open call
settled by a new run, whose epoch refuses the old one; a child's report
in its parent's inbox, whole or by its handle; and sub-agents a model
starts and waits on through the engine's own tools (`contracts.
sub_agents`)."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from acme.infra.impl.configured import InfraConfiguredImpl
from acme.infra.impl.settings import InfraSettings
from acme.om.agent_sessions.storage.impl.postgres import AgentSessionStoragePostgresImpl
from acme.om.agent_steps.types.agent_step import AgentStepType
from acme.om.agent_steps.types.content import TextBlock
from acme.om.agent_steps.types.header import InputHeader, LoopOutcome, ParkReason
from acme.om.agents.types.request import Spawn
from acme.om.agents.types.run import RunEnd
from acme.om.base import new_id
from acme.om.context import AppContext, AppType, RequestContext, TenantContext
from acme.om.root import build_managers
from acme.om.storage.impl.pg_base import LoginSessions
from acme.om.storage.impl.postgres import StoragePostgresImpl
from acme.om.storage.roles import DatabaseRole
from acme.om.storage.settings import MigrationSettings
from acme.om.tools.types.call import JobCompletion

from contracts import sub_agents
from contracts.loops import (
    ASSISTANT,
    BUILDER,
    DELIVERY,
    LEAD,
    WORKER,
    Loop,
    call,
    loop_over,
    reply,
    said,
    use,
)

pytestmark = pytest.mark.integration

APP = AppContext(type=AppType.PORTAL, version="portal@test")


@pytest.fixture
async def storage(
    migration_settings: MigrationSettings, migrated: object
) -> AsyncIterator[StoragePostgresImpl]:
    root = StoragePostgresImpl(
        migration_settings.role_urls(),
        migration_settings.role_pools(),
        system_urls=migration_settings.system_role_urls(),
    )
    yield root
    await root.close()


async def an_owner(storage: StoragePostgresImpl, tmp_path: Path) -> TenantContext:
    settings = InfraSettings.model_validate(
        {"environment": "local", "buckets_root": tmp_path / "buckets"}
    )
    managers = build_managers(storage, InfraConfiguredImpl(settings))
    slug = f"ajax-{new_id().hex[-8:]}"
    owner, _ = await managers.tenancy.bootstrap(
        RequestContext(request_id=new_id(), app=APP),
        "Ajax",
        slug,
        f"ann-{slug}@example.test",
        "Ann",
    )
    return owner


async def test_a_loop_over_postgres_persists_each_step_first_and_seals_what_it_says(
    storage: StoragePostgresImpl, tmp_path: Path, migration_settings: MigrationSettings
) -> None:
    owner = await an_owner(storage, tmp_path)
    loop = loop_over(tmp_path, storage=storage, owner=owner)
    agent_session_id = await loop.start()
    await loop.say(agent_session_id, "What is the quarterly total?")
    loop.anthropic.add(reply(said("Looking."), use("lookup")), reply(said("The total is 12.")))

    run = await loop.loops.run(owner, agent_session_id)

    assert (run.end, run.outcome) == (RunEnd.ENDED, LoopOutcome.SUCCEEDED)
    steps = await loop.history(agent_session_id)
    assert [step.type for step in steps] == [
        AgentStepType.MESSAGE,
        AgentStepType.MODEL_REQUEST,
        AgentStepType.MODEL_RESPONSE,
        AgentStepType.TOOL_REQUEST,
        AgentStepType.TOOL_RESPONSE,
        AgentStepType.MODEL_REQUEST,
        AgentStepType.MODEL_RESPONSE,
        AgentStepType.LOOP_ENDED,
    ]
    assert [step.seq for step in steps] == list(range(1, 9))
    assert steps[-2].as_text() == "The total is 12."
    # The master's URL on activity's database, where the steps live: the local
    # stack runs each role on an instance of its own.
    activity = migration_settings.under_login(migration_settings.master_url())
    engine = create_async_engine(activity[DatabaseRole.ACTIVITY])
    try:
        async with engine.connect() as connection:
            plain = await connection.scalar(
                text(
                    "SELECT count(*) FROM activity.agent_steps WHERE agent_session_id = :s "
                    "AND content::text LIKE '%total%'"
                ),
                {"s": agent_session_id},
            )
    finally:
        await engine.dispose()
    assert plain == 0, "a database reader sees ciphertext"


async def test_a_new_run_over_postgres_refuses_the_lost_one_and_settles_its_call(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    owner = await an_owner(storage, tmp_path)
    loop = loop_over(tmp_path, storage=storage, owner=owner)
    agent_session_id = await loop.start()
    await loop.say(agent_session_id, "Note the fix.")
    loop.anthropic.add(
        reply(use("slow", use_id="use_slow"), use("note", use_id="use_note")),
        reply(said("The note did not finish; I checked.")),
    )
    slow, note = loop.tools["slow"], loop.tools["note"]
    lost = asyncio.ensure_future(loop.loops.run(owner, agent_session_id))
    await slow.started.wait()

    run = await loop.loops.run(owner, agent_session_id)
    slow.release.set()
    stale = await lost

    assert run.outcome is LoopOutcome.SUCCEEDED and stale.end is RunEnd.STALE
    assert note.ran_as == [] and len(slow.ran_as) == 2
    answers = [
        s for s in await loop.history(agent_session_id) if s.type is AgentStepType.TOOL_RESPONSE
    ]
    assert len(answers) == 2


async def test_a_job_park_and_its_completion_round_trip_through_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    """The park keeps the job in the stored step and the session's row, and
    the completion read back answers the call."""
    owner = await an_owner(storage, tmp_path)
    loop = loop_over(tmp_path, storage=storage, owner=owner, kinds=(ASSISTANT, DELIVERY, BUILDER))
    agent_session_id = await loop.start("builder")
    await loop.say(agent_session_id, "Start it.")
    loop.anthropic.add(reply(call("build", q="everything")), reply(said("It is done.")))

    parked = await loop.loops.run(owner, agent_session_id)

    assert parked.park is not None and parked.park.reason is ParkReason.JOB
    (request,) = [
        s for s in await loop.history(agent_session_id) if s.type is AgentStepType.TOOL_REQUEST
    ]
    session = await loop.managers.agent_sessions.get_agent_session(owner, agent_session_id)
    assert session.park == parked.park
    job = parked.park.job
    assert job is not None and (job.key, job.handle) == (request.id, "build-1")
    completion = JobCompletion(key=request.id, handle="build-1", text="3 targets built")
    await loop.loops.complete_job(owner, agent_session_id, completion)
    done = await loop.loops.run(owner, agent_session_id)

    assert done.outcome is LoopOutcome.SUCCEEDED
    steps = await loop.history(agent_session_id)
    answer = next(s for s in steps if s.responds_to == request.id)
    assert answer.as_tool_response().parts[0].text == "3 targets built"  # ty: ignore[missing-union-attribute]


async def test_a_childs_report_wakes_its_parent_over_postgres_whole_or_by_its_handle(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    """A report within the bound lands whole; one above it lands as its
    head, its tail, and the handle of a tool output of the parent's session,
    which holds it whole and which the parent's next request names."""
    owner = await an_owner(storage, tmp_path)
    loop = loop_over(tmp_path, storage=storage, owner=owner, kinds=(LEAD, WORKER))
    parent_id = await loop.start(LEAD.name)
    await loop.say(parent_id, "What are the quarterly totals?")
    loop.anthropic.add(reply(said("Two sub-agents will find them.")))
    await loop.loops.run(owner, parent_id)
    middle = "the middle of the ledger"
    long = "A" * 15_000 + middle + "B" * 15_000
    reports = []
    for answer in ("The total is 12.", long):
        before = len(await loop.history(parent_id))
        child = await loop.managers.agents.spawn(
            owner, parent_id, Spawn(id=new_id(), kind="worker", title="a total", objective="Sum.")
        )
        (objective,) = await loop.history(child.id)
        evidence = [str(objective.id)]
        loop.anthropic.add(
            reply(said(answer), call("submit", claim="succeeded", evidence=evidence))
        )

        run = await loop.loops.run(owner, child.id)

        assert run.outcome is LoopOutcome.SUCCEEDED
        (report,) = (await loop.history(parent_id))[before:]
        header = report.header
        assert isinstance(header, InputHeader) and header.waking is True
        assert header.agent is not None and header.agent.agent_session_id == child.id
        reports.append(report)

    whole, kept = reports
    assert isinstance(whole.header, InputHeader) and whole.header.tool_output is None
    assert "ended succeeded" in whole.as_text() and "The total is 12." in whole.as_text()
    assert isinstance(kept.header, InputHeader) and kept.header.tool_output is not None
    handle = kept.header.tool_output
    head, tail = kept.content.blocks
    assert isinstance(head, TextBlock) and isinstance(tail, TextBlock)
    assert head.text.startswith("Sub-agent") and tail.text.endswith("B" * 100)
    assert middle not in kept.as_text(), "the parent's step holds the preview alone"
    read, offset, more = "", 0, True
    while more:
        page = await loop.managers.windows.get_tool_output(
            owner, parent_id, handle.id, offset, 24_000
        )
        read, offset, more = read + page.text, offset + len(page.text), page.has_more
    assert len(read) == handle.characters and middle in read and long in read

    loop.anthropic.add(reply(said("The totals are in.")))
    await loop.loops.run(owner, parent_id)

    sent = "\n".join(
        block.text
        for message in loop.anthropic.calls[-1].messages
        for block in message.blocks
        if isinstance(block, TextBlock)
    )
    assert f"The whole report is tool output {handle.id}" in sent and middle not in sent


async def a_sub_agent_loop(storage: StoragePostgresImpl, tmp_path: Path) -> Loop:
    owner = await an_owner(storage, tmp_path)
    return loop_over(tmp_path, storage=storage, owner=owner, kinds=sub_agents.KINDS)


async def test_a_root_holds_ten_sub_agents_and_the_eleventh_is_refused_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_root_holds_ten_sub_agents_and_the_eleventh_is_refused(loop)


async def test_a_third_level_starts_and_a_fourth_is_refused_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_third_level_starts_and_a_fourth_is_refused(loop)


async def test_children_together_spend_no_more_than_the_trees_budget_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.children_together_spend_no_more_than_the_trees_budget(loop)


async def test_a_parent_parks_on_its_children_and_a_report_wakes_it_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_parent_parks_on_its_children_and_a_report_wakes_it(loop)


async def test_a_root_waits_after_each_of_seven_reports_and_reads_them_all_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_root_waits_after_each_of_seven_reports_and_reads_them_all(loop)


async def test_the_deadline_ends_a_wait_on_children_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.the_deadline_ends_a_wait_on_children(loop)


async def test_a_looser_kind_runs_no_call_its_parents_kind_would_hold_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_looser_kind_runs_no_call_its_parents_kind_would_hold(loop)


async def test_a_report_that_lands_before_the_park_still_wakes_the_parent_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_report_that_lands_before_the_park_still_wakes_the_parent(loop, monkeypatch)


async def test_a_spawn_asked_twice_starts_one_child_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_spawn_asked_twice_starts_one_child(loop, monkeypatch)


async def test_a_session_with_a_sub_agent_at_work_below_it_is_not_deleted_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_session_with_a_sub_agent_at_work_below_it_is_not_deleted(loop)


async def test_a_deleted_session_still_holds_the_sub_agents_below_it_to_its_kind_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_deleted_session_still_holds_the_sub_agents_below_it_to_its_kind(loop)


async def test_a_sub_agent_whose_ancestor_is_purged_runs_no_loop_over_postgres(
    storage: StoragePostgresImpl, pg_sessions: LoginSessions, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    purging = AgentSessionStoragePostgresImpl(pg_sessions)
    await sub_agents.a_sub_agent_whose_ancestor_is_purged_runs_no_loop(loop, purging)


async def test_a_cancel_reaches_a_child_past_a_deleted_sibling_over_postgres(
    storage: StoragePostgresImpl, tmp_path: Path
) -> None:
    loop = await a_sub_agent_loop(storage, tmp_path)
    await sub_agents.a_cancel_reaches_a_child_past_a_deleted_sibling(loop)
