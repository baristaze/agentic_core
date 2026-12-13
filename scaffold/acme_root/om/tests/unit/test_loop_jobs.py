"""A job over the memory storage and the scripted provider: its call parks
the loop on the job, holding nothing; its completion, checked against the
park, wakes the loop, which answers the call from it before any model call;
a completion that never comes ends at the job's deadline, never past the
tree's; cancelling the loop, or any other end of it, cancels the job; a
completion that names another session's job, or one settled already, is
refused and wakes nothing; a job that spends passes the budget gate
before it starts, and its hold is released only when its start was refused
before any work began; a run lost after it wrote a job's request is
recovered by one start under one hold, parked on that job, and a budget
that refuses the recovered call parks the loop on the gate's one answer;
the lost run's calls after that job are settled by their effect before
the loop parks on it, and a cancel met there cancels the job too; and a
completion that reports more than any job costs is refused as
invalid input."""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from acme.infra.exceptions import InfraException
from acme.om.agent_sessions.types.agent_session import AgentSessionStatus
from acme.om.agent_steps.types.agent_step import Actor, AgentStep, AgentStepType, Origin
from acme.om.agent_steps.types.header import (
    ControlCommand,
    ControlHeader,
    LoopOutcome,
    ParkReason,
    ToolFailure,
)
from acme.om.agents.types.run import RunEnd
from acme.om.base import OmBase, new_id
from acme.om.context import Role, TenantContext
from acme.om.exceptions import JobRefused, NotFound, UnresolvedRole
from acme.om.spend_budgets.types.amount import Amount
from acme.om.spend_budgets.types.spend_budget import SpendBudgetScopeKind
from acme.om.spend_budgets.types.spend_hold import SpendTally
from acme.om.tools.tool import ToolRuntime
from acme.om.tools.types.call import MAX_JOB_COST_MICROS, JobCompletion
from acme.om.tools.types.policy import Decision, ToolPolicyLayer, ToolPolicyRule
from acme.om.tools.types.tool import Effect, ToolClass, ToolInput

from contracts.doubles import context
from contracts.factories import make_org
from contracts.loops import (
    ASSISTANT,
    BUILDER,
    DELIVERY,
    Lookup,
    Loop,
    call,
    loop_over,
    reply,
    said,
)
from contracts.spend_budget_storage import make_spend_budget


def builder_loop(tmp_path: Path) -> Loop:
    return loop_over(tmp_path, kinds=(ASSISTANT, DELIVERY, BUILDER))


async def parked_on_a_job(loop: Loop, tool: str = "build") -> tuple[UUID, AgentStep]:
    """A session whose loop called `tool` and parked on its job, with the
    call's request."""
    agent_session_id = await loop.start("builder")
    await loop.say(agent_session_id, "Start it.")
    loop.anthropic.add(reply(call(tool, q="everything")))
    run = await loop.loops.run(loop.owner, agent_session_id)
    assert run.end is RunEnd.PARKED and run.park is not None
    assert run.park.reason is ParkReason.JOB, run.park
    (request,) = of_type(await loop.history(agent_session_id), AgentStepType.TOOL_REQUEST)
    return agent_session_id, request


def of_type(steps: list[AgentStep], *types: AgentStepType) -> list[AgentStep]:
    return [step for step in steps if step.type in types]


def answer_to(steps: list[AgentStep], request: AgentStep) -> AgentStep:
    return next(step for step in steps if step.responds_to == request.id)


def text_of(step: AgentStep) -> str:
    return step.as_tool_response().parts[0].text  # ty: ignore[missing-union-attribute]


def cancel(loop: Loop, agent_session_id: UUID) -> AgentStep:
    return AgentStep(
        id=new_id(),
        created_at=loop.clock(),
        agent_session_id=agent_session_id,
        loop_id=new_id(),
        type=AgentStepType.CONTROL,
        actor=Actor.PERSON,
        origin=Origin.PORTAL,
        header=ControlHeader(command=ControlCommand.CANCEL),
    )


async def test_a_job_parks_its_loop_holding_nothing_and_its_completion_answers_the_call_first(
    tmp_path: Path,
) -> None:
    loop = builder_loop(tmp_path)
    build = loop.jobs["build"]

    agent_session_id, request = await parked_on_a_job(loop)

    # The run has returned while the work goes on: nothing of the loop waits
    # on the job, and the park names it by its key and the tool's handle.
    session = await loop.managers.agent_sessions.get_agent_session(loop.owner, agent_session_id)
    assert session.status is AgentSessionStatus.PARKED and session.park is not None
    assert session.park.job is not None
    assert (session.park.job.key, session.park.job.handle) == (request.id, "build-1")
    assert build.started == {request.id: "build-1"} and not build.cancelled
    assert len(loop.anthropic.calls) == 1

    woken = await loop.loops.complete_job(
        loop.owner,
        agent_session_id,
        JobCompletion(key=request.id, handle="build-1", text="3 targets built"),
    )
    assert woken.status is AgentSessionStatus.PENDING
    loop.anthropic.add(reply(said("It is done.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    steps = await loop.history(agent_session_id)
    answer = answer_to(steps, request)
    assert text_of(answer) == "3 targets built"
    later = [s for s in of_type(steps, AgentStepType.MODEL_REQUEST) if s.seq > request.seq]
    assert answer.seq < later[0].seq, "answered before the next model call"
    sent = str(loop.anthropic.calls[1].model_dump())
    assert sent.count("3 targets built") == 1, "the completion reaches the model once"
    assert build.started == {request.id: "build-1"}, "never started again"


async def test_a_job_that_never_completes_ends_at_its_deadline_never_past_the_trees(
    tmp_path: Path,
) -> None:
    loop = builder_loop(tmp_path)
    build = loop.jobs["build"]
    agent_session_id = await loop.start("builder")
    tree_deadline = loop.clock.now + timedelta(hours=1)  # before the tool's own two hours
    await loop.managers.agents.set_deadline(loop.owner, agent_session_id, tree_deadline)
    await loop.say(agent_session_id, "Start it.")
    loop.anthropic.add(reply(call("build", q="everything")), reply(said("It timed out.")))

    first = await loop.loops.run(loop.owner, agent_session_id)

    assert first.park is not None and first.park.retry_at == tree_deadline
    assert build.deadlines == [tree_deadline], "the work was started to end by it"
    loop.clock.now = tree_deadline
    await loop.managers.agent_sessions.wake_agent_session(loop.owner, agent_session_id, first.park)
    second = await loop.loops.run(loop.owner, agent_session_id)

    (request,) = of_type(await loop.history(agent_session_id), AgentStepType.TOOL_REQUEST)
    answer = answer_to(await loop.history(agent_session_id), request)
    assert getattr(answer.header, "failure", None) is ToolFailure.TIMEOUT
    assert [job.key for job in build.cancelled] == [request.id]
    # The tree's deadline has passed with the job's: the loop waits for a
    # person, and no model call was made after the job's.
    assert second.park is not None and second.park.unlock == "deadline"
    assert len(loop.anthropic.calls) == 1


async def test_cancelling_a_loop_parked_on_a_job_cancels_the_job(tmp_path: Path) -> None:
    loop = builder_loop(tmp_path)
    build = loop.jobs["build"]
    agent_session_id, request = await parked_on_a_job(loop)

    await loop.managers.agent_steps.append_inputs(
        loop.owner, agent_session_id, [cancel(loop, agent_session_id)]
    )
    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.CANCELLED
    assert [job.key for job in build.cancelled] == [request.id]
    answer = answer_to(await loop.history(agent_session_id), request)
    assert getattr(answer.header, "failure", None) is ToolFailure.INTERRUPTED
    assert "the job was cancelled" in text_of(answer)


async def test_a_loop_that_ends_any_other_way_while_its_job_works_cancels_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop that cannot go on when it is woken ends `errored` before any
    call: the job it parked on goes with it."""
    loop = builder_loop(tmp_path)
    build = loop.jobs["build"]
    agent_session_id, request = await parked_on_a_job(loop)

    async def unresolved(*args: object, **kwargs: object) -> None:
        raise UnresolvedRole("the main role resolves no fill")

    monkeypatch.setattr(loop.managers.language_models, "resolve_fill_set", unresolved)
    await loop.managers.agent_sessions.receive(
        loop.owner, agent_session_id, [unlock(loop, agent_session_id)]
    )
    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.ERRORED
    assert [job.key for job in build.cancelled] == [request.id]
    answer = answer_to(await loop.history(agent_session_id), request)
    assert "the loop ended errored" in text_of(answer)


def unlock(loop: Loop, agent_session_id: UUID) -> AgentStep:
    return cancel(loop, agent_session_id).model_copy(
        update={"header": ControlHeader(command=ControlCommand.UNLOCK)}
    )


async def test_a_completion_of_another_sessions_job_or_one_settled_is_refused_and_wakes_nothing(
    tmp_path: Path,
) -> None:
    loop = builder_loop(tmp_path)
    mine, request = await parked_on_a_job(loop)
    theirs, other = await parked_on_a_job(loop)
    before = await loop.history(mine)

    refused = [
        # Another session's job, by its own key and handle.
        (loop.owner, JobCompletion(key=other.id, handle="build-2", text="done")),
        # This session's key with a handle that is not the job's.
        (loop.owner, JobCompletion(key=request.id, handle="build-2", text="done")),
        # Another tenant.
        (context(Role.OWNER, make_org()), JobCompletion(key=request.id, handle="build-1")),
    ]
    for ctx, completion in refused:
        with pytest.raises(NotFound):
            await loop.loops.complete_job(ctx, mine, completion)
    assert await loop.history(mine) == before, "nothing written"
    session = await loop.managers.agent_sessions.get_agent_session(loop.owner, mine)
    assert session.status is AgentSessionStatus.PARKED, "nothing woken"

    completion = JobCompletion(key=request.id, handle="build-1", text="built")
    await loop.loops.complete_job(loop.owner, mine, completion)
    reported = await loop.history(mine)
    with pytest.raises(NotFound):
        await loop.loops.complete_job(loop.owner, mine, completion)
    assert await loop.history(mine) == reported, "a second report adds nothing"
    loop.anthropic.add(reply(said("It is built.")))
    await loop.loops.run(loop.owner, mine)
    settled = await loop.history(mine)
    with pytest.raises(NotFound):
        await loop.loops.complete_job(loop.owner, mine, completion)
    assert await loop.history(mine) == settled, "a settled job takes no report"
    assert text_of(answer_to(settled, request)) == "built"
    still = await loop.managers.agent_sessions.get_agent_session(loop.owner, theirs)
    assert still.status is AgentSessionStatus.PARKED, "the other session waits on its own job"


async def test_a_spending_job_passes_the_budget_gate_first_and_a_refusal_starts_nothing(
    tmp_path: Path,
) -> None:
    loop = builder_loop(tmp_path)
    compute = loop.jobs["compute"]  # 3.6 units an hour, for two hours at most
    agent_session_id = await loop.start("builder")
    line = await loop.managers.spend_budgets.create_spend_budget(
        loop.owner,
        make_spend_budget(
            SpendBudgetScopeKind.AGENT_SESSION, str(agent_session_id), cost_micros=5_000_000
        ),
    )
    await loop.say(agent_session_id, "Start it.")
    loop.anthropic.add(reply(call("compute", q="everything")), reply(said("It is done.")))

    refused = await loop.loops.run(loop.owner, agent_session_id)

    assert refused.park is not None and refused.park.reason is ParkReason.SPEND_BUDGET
    assert compute.started == {}, "no job started"
    (request,) = of_type(await loop.history(agent_session_id), AgentStepType.TOOL_REQUEST)
    assert not [s for s in await loop.history(agent_session_id) if s.responds_to == request.id]

    raised = Amount(cost_micros=50_000_000)
    await loop.managers.spend_budgets.change_amount(loop.owner, line.id, raised, line.version)
    await loop.managers.agent_sessions.wake_parked(loop.owner, ParkReason.SPEND_BUDGET)
    started = await loop.loops.run(loop.owner, agent_session_id)

    assert started.park is not None and started.park.job is not None
    assert started.park.job.spend_hold_id is not None
    held = await loop.managers.spend_budgets.get_spend(loop.owner, line.id)
    assert held.held_cost_micros >= 7_200_000, "held at its rate until its deadline"
    await loop.loops.complete_job(
        loop.owner,
        agent_session_id,
        JobCompletion(key=request.id, handle="compute-1", text="done", cost_micros=1_234),
    )
    done = await loop.loops.run(loop.owner, agent_session_id)
    assert done.outcome is LoopOutcome.SUCCEEDED
    spent = await loop.managers.spend_budgets.get_spend(loop.owner, line.id)
    assert spent.held_cost_micros == 0, "the hold settled"
    assert spent.spent_cost_micros >= 1_234


async def failed_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raised: Exception, *, began: bool
) -> tuple[SpendTally, AgentStep]:
    """A spending job whose tool raised `raised`, after it began the work
    when `began`: the spend of the session's budget once the loop answered
    the call, and that answer."""
    loop = builder_loop(tmp_path)
    compute = loop.jobs["compute"]  # 3.6 units an hour, for two hours: 7.2 held
    begin = compute.run

    async def run(ctx: TenantContext, call_input: ToolInput, runtime: ToolRuntime) -> OmBase:
        if began:
            await begin(ctx, call_input, runtime)
        raise raised

    monkeypatch.setattr(compute, "run", run)
    agent_session_id = await loop.start("builder")
    line = await loop.managers.spend_budgets.create_spend_budget(
        loop.owner,
        make_spend_budget(
            SpendBudgetScopeKind.AGENT_SESSION, str(agent_session_id), cost_micros=50_000_000
        ),
    )
    await loop.say(agent_session_id, "Start it.")
    loop.anthropic.add(reply(call("compute", q="everything")), reply(said("It failed.")))

    ended = await loop.loops.run(loop.owner, agent_session_id)

    assert ended.outcome is LoopOutcome.SUCCEEDED
    assert bool(compute.started) is began
    (request,) = of_type(await loop.history(agent_session_id), AgentStepType.TOOL_REQUEST)
    answer = answer_to(await loop.history(agent_session_id), request)
    return await loop.managers.spend_budgets.get_spend(loop.owner, line.id), answer


async def test_a_spending_job_whose_tool_failed_after_it_began_keeps_its_whole_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The system the work runs on dropped its answer after it took the
    work: the tool ran, so the work may be running, and the hold counts
    whole whatever class the failure has."""
    dropped = InfraException("the job system dropped its answer")  # a 500

    spend, answer = await failed_start(tmp_path, monkeypatch, dropped, began=True)

    assert getattr(answer.header, "failure", None) is ToolFailure.PERMANENT
    assert spend.held_cost_micros == 0, "the hold settled"
    assert spend.spent_cost_micros >= 7_200_000, "counted at its whole hold"


async def test_a_spending_job_its_tool_refused_before_it_began_releases_its_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = JobRefused(ToolFailure.TRANSIENT, "the cluster has no machine free")

    spend, answer = await failed_start(tmp_path, monkeypatch, refused, began=False)

    assert getattr(answer.header, "failure", None) is ToolFailure.TRANSIENT
    assert "the cluster has no machine free" in text_of(answer)
    assert spend.held_cost_micros == 0, "the hold settled"
    assert spend.spent_cost_micros < 7_200_000, "released: nothing ran"


class Lost(Exception):
    """The process a run lives in ends where this is raised."""


def lose_once(monkeypatch: pytest.MonkeyPatch, manager: object, method: str) -> None:
    """The next call of `manager.method` loses its run; the one after runs."""
    real = getattr(manager, method)

    async def lost(*args: object, **kwargs: object) -> None:
        monkeypatch.setattr(manager, method, real)
        raise Lost(method)

    monkeypatch.setattr(manager, method, lost)


async def lost_after_its_request(
    loop: Loop, monkeypatch: pytest.MonkeyPatch, manager: object, method: str, cost_micros: int
) -> tuple[UUID, UUID, AgentStep]:
    """A session whose run wrote a spending job's request and was lost at
    the first call of `manager.method`, with its budget line and the open
    request."""
    agent_session_id = await loop.start("builder")
    line = await loop.managers.spend_budgets.create_spend_budget(
        loop.owner,
        make_spend_budget(
            SpendBudgetScopeKind.AGENT_SESSION, str(agent_session_id), cost_micros=cost_micros
        ),
    )
    await loop.say(agent_session_id, "Start it.")
    loop.anthropic.add(reply(call("compute", q="everything")), reply(said("It is done.")))
    lose_once(monkeypatch, manager, method)
    with pytest.raises(Lost):
        await loop.loops.run(loop.owner, agent_session_id)
    steps = await loop.history(agent_session_id)
    (request,) = of_type(steps, AgentStepType.TOOL_REQUEST)
    assert not [step for step in steps if step.responds_to == request.id], "left open"
    return agent_session_id, line.id, request


@pytest.mark.parametrize(
    ("manager", "method"),
    [("tools", "gate"), ("agent_sessions", "park")],
    ids=["before-its-hold", "before-its-park"],
)
async def test_a_run_lost_before_its_jobs_park_is_recovered_by_one_start_and_one_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manager: str, method: str
) -> None:
    """The run that recovers the call starts the job once, under one hold
    of its own, and parks on it; the job's completion settles that hold.
    A hold the lost run took stays open."""
    loop = builder_loop(tmp_path)
    compute = loop.jobs["compute"]  # 3.6 units an hour, for two hours: 7.2 held
    agent_session_id, line_id, request = await lost_after_its_request(
        loop, monkeypatch, getattr(loop.managers, manager), method, 100_000_000
    )
    starts = len(compute.deadlines)
    held = (await loop.managers.spend_budgets.get_spend(loop.owner, line_id)).held_cost_micros

    recovered = await loop.loops.run(loop.owner, agent_session_id)

    assert recovered.park is not None and recovered.park.job is not None
    assert recovered.park.job.key == request.id, "parked on the job it started"
    assert recovered.park.job.spend_hold_id is not None
    assert len(compute.deadlines) == starts + 1, "started once"
    spend = await loop.managers.spend_budgets.get_spend(loop.owner, line_id)
    assert spend.held_cost_micros == held + 7_200_000, "under one hold of its own"
    session = await loop.managers.agent_sessions.get_agent_session(loop.owner, agent_session_id)
    assert session.park == recovered.park

    completion = JobCompletion(key=request.id, handle="compute-1", text="done", cost_micros=1_234)
    await loop.loops.complete_job(loop.owner, agent_session_id, completion)
    done = await loop.loops.run(loop.owner, agent_session_id)

    assert done.outcome is LoopOutcome.SUCCEEDED
    settled = await loop.managers.spend_budgets.get_spend(loop.owner, line_id)
    assert settled.held_cost_micros == held, "its own hold settled"
    assert len(compute.deadlines) == starts + 1, "never started again"


async def test_a_budget_park_met_while_recovering_a_call_is_kept_and_its_gate_asked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run that recovers a spending job's call, on a budget too small
    for it, parks on the gate's refusal without asking it again; a raise
    then starts the job once."""
    loop = builder_loop(tmp_path)
    compute = loop.jobs["compute"]
    agent_session_id, line_id, request = await lost_after_its_request(
        loop, monkeypatch, loop.managers.tools, "gate", 5_000_000
    )
    gate = loop.managers.spend_budget_gate
    authorize = gate.authorize
    asked: list[object] = []

    async def counted(*args: Any, **kwargs: Any) -> Any:
        answer = await authorize(*args, **kwargs)
        asked.append(answer)
        return answer

    monkeypatch.setattr(gate, "authorize", counted)

    parked = await loop.loops.run(loop.owner, agent_session_id)

    assert parked.park is not None and parked.park.reason is ParkReason.SPEND_BUDGET
    assert len(asked) == 1, "the gate is asked once"
    assert compute.started == {}, "no job started"
    session = await loop.managers.agent_sessions.get_agent_session(loop.owner, agent_session_id)
    assert session.park == parked.park

    line = await loop.managers.spend_budgets.get_spend_budget(loop.owner, line_id)
    raised = Amount(cost_micros=50_000_000)
    await loop.managers.spend_budgets.change_amount(loop.owner, line_id, raised, line.version)
    await loop.managers.agent_sessions.wake_parked(loop.owner, ParkReason.SPEND_BUDGET)
    started = await loop.loops.run(loop.owner, agent_session_id)

    assert started.park is not None and started.park.job is not None
    assert started.park.job.key == request.id
    assert len(compute.deadlines) == 1, "started once"


APPROVER = BUILDER.model_copy(
    update={
        "name": "approver",
        "tools": ("build", "compute", "poke"),
        "policy": ToolPolicyLayer(
            rules=(
                ToolPolicyRule(authorization_class=ToolClass.WRITE, decision=Decision.ALLOW),
                ToolPolicyRule(tool="build", decision=Decision.APPROVE),
                ToolPolicyRule(tool="compute", decision=Decision.APPROVE),
            )
        ),
    }
)
"""A kind whose jobs wait for a person's approval, and whose `poke` runs."""


async def handed_over_mid_turn(
    tmp_path: Path, job: str, cost_micros: int = 100_000_000
) -> tuple[Loop, Lookup, UUID, UUID, AgentStep, AgentStep]:
    """A session whose run asked about `job` and was running `poke`, an
    unsafe call, when a person took the environment over, with the job then
    approved and the environment given back: its loop, `poke`, its budget
    line, and the two open requests."""
    poke = Lookup("poke", effect=Effect.UNSAFE, authorization_class=ToolClass.WRITE, holds=True)
    loop = loop_over(tmp_path, kinds=(APPROVER,), extra=(poke,))
    agent_session_id = await loop.start("approver")
    line = await loop.managers.spend_budgets.create_spend_budget(
        loop.owner,
        make_spend_budget(
            SpendBudgetScopeKind.AGENT_SESSION, str(agent_session_id), cost_micros=cost_micros
        ),
    )
    await loop.say(agent_session_id, "Start it, and poke it.")
    loop.anthropic.add(reply(call(job, q="everything"), call("poke", q="once")))
    running = asyncio.ensure_future(loop.loops.run(loop.owner, agent_session_id))
    await poke.started.wait()
    await loop.loops.take_over(loop.owner, agent_session_id)
    poke.release.set()
    assert (await running).end is RunEnd.STALE
    steps = await loop.history(agent_session_id)
    asked, poked = of_type(steps, AgentStepType.TOOL_REQUEST)
    assert not [step for step in steps if step.responds_to in (asked.id, poked.id)], "both open"
    assert len(poke.ran_as) == 1
    await loop.managers.tools.decide_call(loop.owner, agent_session_id, asked.seq, approve=True)
    await loop.loops.give_back(loop.owner, agent_session_id, "Approved it.")
    return loop, poke, agent_session_id, line.id, asked, poked


async def test_a_lost_runs_call_after_the_job_it_recovers_is_settled_by_its_effect_and_run_once(
    tmp_path: Path,
) -> None:
    """The run that recovers the turn parks on the job it starts only once
    the unsafe call after it is settled from what the lost run left: the
    call never runs again, and the job never starts again."""
    loop, poke, agent_session_id, _, asked, poked = await handed_over_mid_turn(tmp_path, "build")
    build = loop.jobs["build"]

    recovered = await loop.loops.run(loop.owner, agent_session_id)

    assert recovered.park is not None and recovered.park.job is not None
    assert recovered.park.job.key == asked.id, "parked on the job it started"
    answer = answer_to(await loop.history(agent_session_id), poked)
    assert getattr(answer.header, "failure", None) is ToolFailure.INTERRUPTED, "outcome unknown"
    assert len(poke.ran_as) == 1, "never run again"

    completion = JobCompletion(key=asked.id, handle="build-1", text="built")
    await loop.loops.complete_job(loop.owner, agent_session_id, completion)
    loop.anthropic.add(reply(said("It is done.")))
    done = await loop.loops.run(loop.owner, agent_session_id)

    assert done.outcome is LoopOutcome.SUCCEEDED
    assert len(poke.ran_as) == 1, "never run again"
    assert len(build.deadlines) == 1, "started once"


async def test_a_cancel_met_while_recovering_cancels_the_job_the_recovery_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A spending job the recovery started, which it has not yet parked on,
    is cancelled with the loop when a later call of the turn meets a
    cancel, and its hold counts whole."""
    loop, _, agent_session_id, line_id, asked, poked = await handed_over_mid_turn(
        tmp_path, "compute"
    )
    compute = loop.jobs["compute"]  # 3.6 units an hour, for two hours: 7.2 held
    held = (await loop.managers.spend_budgets.get_spend(loop.owner, line_id)).held_cost_micros

    async def cancelled(*args: Any, **kwargs: Any) -> Any:
        await loop.managers.agent_steps.append_inputs(
            loop.owner, agent_session_id, [cancel(loop, agent_session_id)]
        )
        return ControlCommand.CANCEL

    monkeypatch.setattr(loop.managers.tools, "recover", cancelled)

    ended = await loop.loops.run(loop.owner, agent_session_id)

    assert ended.outcome is LoopOutcome.CANCELLED
    assert compute.started == {asked.id: "compute-1"}
    assert [job.key for job in compute.cancelled] == [asked.id], "the job is cancelled"
    steps = await loop.history(agent_session_id)
    assert "the job was cancelled" in text_of(answer_to(steps, asked))
    assert answer_to(steps, poked)
    spend = await loop.managers.spend_budgets.get_spend(loop.owner, line_id)
    assert spend.held_cost_micros == held, "its hold settled"
    assert spend.spent_cost_micros >= 7_200_000, "counted whole"


async def test_a_completion_past_the_most_a_job_costs_is_refused_and_the_session_runs_on(
    tmp_path: Path,
) -> None:
    """A cost no tally can count is refused before it reaches the loop; a
    cost at the bound is counted, and the session goes on."""
    loop = builder_loop(tmp_path)
    agent_session_id = await loop.start("builder")
    line = await loop.managers.spend_budgets.create_spend_budget(
        loop.owner,
        make_spend_budget(
            SpendBudgetScopeKind.AGENT_SESSION,
            str(agent_session_id),
            cost_micros=2 * MAX_JOB_COST_MICROS,
        ),
    )
    await loop.say(agent_session_id, "Start it.")
    loop.anthropic.add(reply(call("compute", q="everything")))
    parked = await loop.loops.run(loop.owner, agent_session_id)
    assert parked.park is not None and parked.park.job is not None
    key = parked.park.job.key

    with pytest.raises(ValidationError):
        JobCompletion.model_validate({"key": str(key), "handle": "compute-1", "cost_micros": 2**63})
    session = await loop.managers.agent_sessions.get_agent_session(loop.owner, agent_session_id)
    assert session.status is AgentSessionStatus.PARKED, "nothing woken"

    most = JobCompletion(key=key, handle="compute-1", text="done", cost_micros=MAX_JOB_COST_MICROS)
    await loop.loops.complete_job(loop.owner, agent_session_id, most)
    loop.anthropic.add(reply(said("It is done.")))
    done = await loop.loops.run(loop.owner, agent_session_id)

    assert done.outcome is LoopOutcome.SUCCEEDED
    spend = await loop.managers.spend_budgets.get_spend(loop.owner, line.id)
    assert spend.spent_cost_micros >= MAX_JOB_COST_MICROS
