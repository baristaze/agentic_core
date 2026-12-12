"""A budget on one agent kind's sessions in a tenant: the gate charges every
call of a session, a model call and a spending job alike, to its kind's
scope in its tenant, so the budget binds that kind there, and no other kind,
and no other tenant (ADR 1049)."""

from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest

from acme.integrations.model_providers.types import Usage
from acme.om.agent_steps.types.header import ParkReason
from acme.om.agents.types.run import RunEnd
from acme.om.attribution.types.principal import MAX_KIND
from acme.om.base import new_id
from acme.om.exceptions import SpendBudgetRefused
from acme.om.spend_budgets.rules import agent_kind_scope
from acme.om.spend_budgets.types.spend_budget import SpendBudget, WindowKind
from acme.om.spend_budgets.types.spend_hold import SpendTally
from acme.om.windows.impl.gate import CallGateSpendBudgetImpl

from contracts.loops import ASSISTANT, BUILDER, Loop, loop_over, person, reply, said
from contracts.spend_budget_storage import make_spend_budget

KINDS = (ASSISTANT, BUILDER)
USED = Usage(input=1_200, output=45)
SPENT = 1_000_000
"""A builder's job's cost for an hour, and the whole of its kind's budget."""
ROOM = 10**9


async def kind_budget(loop: Loop, kind: str, cost_micros: int) -> SpendBudget:
    scope = agent_kind_scope(loop.owner.org_id, kind)
    return await loop.managers.spend_budgets.create_spend_budget(
        loop.owner,
        make_spend_budget(scope.kind, scope.key, window=WindowKind.LIFE, cost_micros=cost_micros),
    )


async def tally(loop: Loop, budget: SpendBudget) -> SpendTally:
    return await loop.managers.spend_budgets.get_spend(loop.owner, budget.id)


def gate_of(loop: Loop) -> CallGateSpendBudgetImpl:
    managers = loop.managers
    return CallGateSpendBudgetImpl(
        managers.spend_budget_gate,
        managers.pricing,
        managers.agent_sessions,
        managers.spend_budgets,
        loop.clock,
    )


async def answered(loop: Loop, kind: str) -> UUID:
    """A session of `kind` whose loop makes one model call and answers."""
    session = await loop.start(kind)
    await loop.say(session, "What is the total?")
    loop.anthropic.add(reply(said("The total is 12.")).model_copy(update={"usage": USED}))
    ran = await loop.loops.run(loop.owner, session)
    assert (ran.end, ran.park) == (RunEnd.ENDED, None)
    return session


async def test_a_kinds_budget_binds_its_kinds_calls_in_its_tenant_and_no_other(
    tmp_path: Path,
) -> None:
    here = loop_over(tmp_path / "here", kinds=KINDS)
    there = loop_over(tmp_path / "there", kinds=KINDS, storage=here.storage)
    builders = await kind_budget(here, BUILDER.name, SPENT)
    assistants = await kind_budget(here, ASSISTANT.name, ROOM)
    builders_there = await kind_budget(there, BUILDER.name, ROOM)
    gate, payer = gate_of(here), person(here.owner.user_id)
    deadline = here.clock() + timedelta(hours=1)

    first = await here.start(BUILDER.name)
    hold = await gate.authorize_job(here.owner, first, payer, "compute", SPENT, deadline)
    await gate.settle_job(here.owner, hold, SPENT, started=True)
    spent = await tally(here, builders)
    assert spent.spent_cost_micros == SPENT, "a builder's job is charged to its kind"

    second = await here.start(BUILDER.name)
    await here.say(second, "What is the total?")
    refused = await here.loops.run(here.owner, second)
    assert refused.park is not None and refused.park.reason is ParkReason.SPEND_BUDGET
    with pytest.raises(SpendBudgetRefused) as job:
        await gate.authorize_job(here.owner, second, payer, "compute", 1, deadline)
    assert [b.spend_budget_id for b in job.value.refusal.breaches] == [builders.id]

    await answered(here, ASSISTANT.name)
    await answered(there, BUILDER.name)
    assert (await tally(here, assistants)).spent_cost_micros > 0, "charged to its own kind"
    assert (await tally(there, builders_there)).spent_cost_micros > 0, "to its own tenant's"
    assert await tally(here, builders) == spent, "neither touched the builders' budget"


def test_a_kinds_key_names_its_tenant_and_holds_the_longest_kind() -> None:
    org, other = new_id(), new_id()
    longest = "k" * MAX_KIND
    scope = agent_kind_scope(org, longest)
    assert scope.key == f"{org}/{longest}"
    assert agent_kind_scope(other, longest) != scope
    assert make_spend_budget(scope.kind, scope.key).scope == scope
