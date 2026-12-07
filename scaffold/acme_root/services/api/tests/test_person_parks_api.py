"""Every park a person clears, cleared through the API by the person who
may clear it, and the session runs again: a loop runs here in-process,
over the memory storage and the scripted model, and parks the way it
does in use. A question is answered by a message, an approval by a
decision, a passed deadline by a later one, a principal who no longer
holds by an assignment, a hand-over by its holder's giving back, a job by
its completion, and the step guard, a spender, and a lost workspace by an
unlock. Each route answers the session pending, its park gone, with the
work that runs it queued, and the next run goes on to its end.

A hand-over is its holder's alone: no other member, and no program on an
API key, the holder's own included, unlocks it or gives it back. A
cancel still ends it."""

from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from api_support import add_member, build_container, seed_request, sign_in_as
from fastapi import FastAPI

from acme.integrations.identity.twin import IdentityProviderTwinImpl
from acme.integrations.impl.configured import IntegrationsOverImpl
from acme.integrations.model_providers import ModelProvidersInterface
from acme.integrations.model_providers.calls import ModelReply
from acme.integrations.model_providers.registry import scripted_model_providers
from acme.integrations.model_providers.scripted import ModelProviderScriptedImpl
from acme.integrations.model_providers.types import ProviderName
from acme.om.agent_sessions.kinds import AgentSessionWorkKind
from acme.om.agent_sessions.limits import Limits
from acme.om.agent_steps.types.header import LoopOutcome, Park, ParkReason
from acme.om.agents.types.kind import AgentKind, DoneRule, Starter, TreeLimits
from acme.om.agents.types.run import RunEnd
from acme.om.attribution.types.authority import AuthorityMode
from acme.om.base import new_id, utcnow
from acme.om.context import Role, TenantContext
from acme.om.spend_budgets.types.amount import Amount
from acme.om.tools.native.spawn_sub_agent import SPAWN_SUB_AGENT
from acme.om.tools.types.policy import Decision, ToolPolicyLayer, ToolPolicyRule
from acme.om.tools.types.tool import ToolClass
from acme.om.work.storage.impl.memory import WorkStorageMemoryImpl
from acme.services.api.container import AppContainer
from acme.services.api.gateway.admission import HolderCalls

from contracts.loops import Build, Lookup, call, reply, said, use
from contracts.sub_agents import spawn

POLICY = ToolPolicyLayer(
    rules=(
        ToolPolicyRule(authorization_class=ToolClass.READ, decision=Decision.ALLOW),
        ToolPolicyRule(authorization_class=ToolClass.WRITE, decision=Decision.ALLOW),
        ToolPolicyRule(tool="note", decision=Decision.APPROVE),
    )
)
STEWARD = AgentKind(
    name="steward",
    version=1,
    tools=("lookup", "note", "build", "ask_person"),
    done_rule=DoneRule.ANSWER,
    authority=AuthorityMode.STEADY,
    tree=TreeLimits(height=1, count=0),
    policy=POLICY,
)
"""A steady kind, so its calls run under one principal a person may have to
replace; `note` waits for a person's approval, and `build` is a job."""
GUARDED = STEWARD.model_copy(update={"name": "guarded", "limits": Limits(step_guard=1)})
"""A kind whose step guard trips at its second model call in a loop."""
HAND = STEWARD.model_copy(
    update={
        "name": "hand",
        "share": Amount(cost_micros=50_000_000),
        "started_by": frozenset({Starter.AGENT}),
    }
)
"""A steady kind a spawn may start, so it runs under its parent's principal."""
LEAD = STEWARD.model_copy(
    update={
        "name": "lead",
        "tools": (*STEWARD.tools, SPAWN_SUB_AGENT),
        "tree": TreeLimits(height=2, count=1),
        "policy": ToolPolicyLayer(
            rules=(
                *POLICY.rules,
                ToolPolicyRule(authorization_class=ToolClass.SPAWN, decision=Decision.ALLOW),
            )
        ),
    }
)
"""A steady kind that starts one sub-agent of its own."""


class Case:
    """A container whose loop calls the scripted model, and a person signed
    in on it: the owner, Ann."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        container: AppContainer,
        owner: dict[str, str],
        providers: ModelProvidersInterface,
    ) -> None:
        self.client = client
        self.container = container
        self.owner = owner
        provider = providers.get(ProviderName.ANTHROPIC)
        assert isinstance(provider, ModelProviderScriptedImpl)
        self.model = provider

    def say(self, *turns: ModelReply) -> None:
        self.model.add(*turns)

    async def started(self, headers: dict[str, str], kind: str = "steward") -> str:
        """A session on `kind`, spoken to: its loop waits for a run."""
        made = await self.client.post(
            "/v1/agent-sessions", headers=created(headers), json={"kind": kind, "title": "t"}
        )
        assert made.status_code == 201, made.text
        agent_session_id = made.json()["id"]
        said_ = await self.client.post(
            f"/v1/agent-sessions/{agent_session_id}/messages",
            headers=created(headers),
            json={"text": "Count the dropped objects."},
        )
        assert said_.status_code == 201, said_.text
        return agent_session_id

    async def ctx(self, headers: dict[str, str] | None = None) -> TenantContext:
        token = (headers or self.owner)["Authorization"].removeprefix("Bearer ")
        return await self.container.managers.tenancy.authenticate(seed_request(), token)

    async def run(self, agent_session_id: str) -> Any:
        return await self.container.managers.loop.run(await self.ctx(), UUID(agent_session_id))

    async def parked_on(self, agent_session_id: str) -> dict[str, Any]:
        """The park the session waits on, as the API reads it."""
        read = await self.client.get(f"/v1/agent-sessions/{agent_session_id}", headers=self.owner)
        assert read.status_code == 200, read.text
        assert read.json()["status"] == "parked", read.text
        return read.json()["park"]

    async def steps(self, agent_session_id: str) -> list[dict[str, Any]]:
        read = await self.client.get(
            f"/v1/agent-sessions/{agent_session_id}/steps", headers=self.owner
        )
        assert read.status_code == 200, read.text
        return read.json()["items"]

    def runs_of(self, agent_session_id: str) -> int:
        work = self.container.storage.get_work_storage()
        assert isinstance(work, WorkStorageMemoryImpl)
        items = [item for _, item in work._items.values()]  # pyright: ignore[reportPrivateUsage]
        return len(
            [
                i
                for i in items
                if i.kind == AgentSessionWorkKind.LOOP and str(i.target_id) == agent_session_id
            ]
        )

    async def runs_again(self, agent_session_id: str, cleared: httpx.Response, runs: int) -> None:
        """The route answered the session pending, its park gone, with one
        more run asked for; the next run goes on to the loop's end, and the
        model's last turn was read."""
        assert cleared.status_code in (200, 201), cleared.text
        session = await self.client.get(
            f"/v1/agent-sessions/{agent_session_id}", headers=self.owner
        )
        assert (session.json()["status"], session.json()["park"]) == ("pending", None)
        assert self.runs_of(agent_session_id) == runs + 1, (
            "the work that runs the session is queued"
        )
        run = await self.run(agent_session_id)
        assert (run.end, run.outcome) == (RunEnd.ENDED, LoopOutcome.SUCCEEDED), run
        assert self.model.remaining == 0


def created(headers: dict[str, str]) -> dict[str, str]:
    return {**headers, "Idempotency-Key": str(uuid4())}


@pytest.fixture
def providers() -> ModelProvidersInterface:
    return scripted_model_providers()


@pytest.fixture
def build() -> Build:
    return Build()


@pytest.fixture
def container(tmp_path: Path, providers: ModelProvidersInterface, build: Build) -> AppContainer:
    integrations = IntegrationsOverImpl(
        IdentityProviderTwinImpl(), IdentityProviderTwinImpl(project="operators"), providers
    )
    return build_container(
        tmp_path,
        integrations=integrations,
        agent_kinds=(STEWARD, GUARDED, HAND, LEAD),
        tool_catalog=(Lookup(), Lookup("note", authorization_class=ToolClass.WRITE), build),
    )


@pytest.fixture
def case(
    client: httpx.AsyncClient,
    container: AppContainer,
    owner: dict[str, str],
    providers: ModelProvidersInterface,
) -> Case:
    return Case(client, container, owner, providers)


async def org_of(case: Case) -> UUID:
    me = await case.client.get("/v1/orgs/current", headers=case.owner)
    return UUID(me.json()["id"])


async def member(case: Case, email: str = "mia@example.test") -> tuple[UUID, dict[str, str]]:
    org_id = await org_of(case)
    user = await add_member(case.container, org_id, email, Role.MEMBER)
    return user.id, await sign_in_as(case.client, case.container, email, org_id)


async def api_key_of(case: Case, headers: dict[str, str]) -> dict[str, str]:
    """A key the person mints for a program, which speaks in their name."""
    key = await case.client.post(
        "/v1/api-keys", headers=created(headers), json={"name": "ci", "role": "member"}
    )
    assert key.status_code == 201, key.text
    return {"Authorization": f"Bearer {key.json()['key']}"}


def request_seq(steps: Sequence[dict[str, Any]], tool: str) -> int:
    return next(s["seq"] for s in steps if s["type"] == "tool_request" and s["tool"] == tool)


# A question, an approval: their routes answer what the park waits on.


async def test_a_question_is_answered_by_a_message(case: Case) -> None:
    agent_session_id = await case.started(case.owner)
    case.say(reply(call("ask_person", question="Which shelf?")))
    await case.run(agent_session_id)
    assert (await case.parked_on(agent_session_id))["unlock"] == "answer"
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("Shelf two holds three.")))

    answered = await case.client.post(
        f"/v1/agent-sessions/{agent_session_id}/messages",
        headers=created(case.owner),
        json={"text": "The second shelf."},
    )

    await case.runs_again(agent_session_id, answered, runs)


async def test_an_approval_is_cleared_by_a_decision(case: Case) -> None:
    agent_session_id = await case.started(case.owner)
    case.say(reply(use("note")))
    await case.run(agent_session_id)
    assert (await case.parked_on(agent_session_id))["unlock"] == "approval"
    seq = request_seq(await case.steps(agent_session_id), "note")
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("Noted.")))

    decided = await case.client.post(
        f"/v1/agent-sessions/{agent_session_id}/calls/{seq}/decision",
        headers=created(case.owner),
        json={"approve": True},
    )

    await case.runs_again(agent_session_id, decided, runs)


# A passed deadline, a principal who no longer holds, a hand-over, a job:
# each has its own route.


async def test_a_passed_deadline_is_cleared_by_a_later_one(case: Case) -> None:
    agent_session_id = await case.started(case.owner)
    path = f"/v1/agent-sessions/{agent_session_id}/deadline"
    past = await case.client.put(
        path, headers=case.owner, json={"deadline": (utcnow() - timedelta(minutes=1)).isoformat()}
    )
    assert past.status_code == 200, past.text
    await case.run(agent_session_id)
    assert (await case.parked_on(agent_session_id))["unlock"] == "deadline"
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("Three dropped.")))

    moved = await case.client.put(
        path, headers=case.owner, json={"deadline": (utcnow() + timedelta(hours=1)).isoformat()}
    )

    await case.runs_again(agent_session_id, moved, runs)


async def test_a_deadline_with_no_offset_is_refused_and_the_one_set_stays(case: Case) -> None:
    """An instant with no offset names no moment: the route refuses it
    before anything is written, and the tree keeps the deadline it had."""
    agent_session_id = await case.started(case.owner)
    path = f"/v1/agent-sessions/{agent_session_id}/deadline"
    later = utcnow() + timedelta(hours=1)
    kept = await case.client.put(path, headers=case.owner, json={"deadline": later.isoformat()})
    assert kept.status_code == 200, kept.text

    naive = await case.client.put(
        path, headers=case.owner, json={"deadline": "2099-01-01T09:00:00"}
    )

    assert naive.status_code == 422, naive.text
    tree = await case.container.managers.agents.tree_of(await case.ctx(), UUID(agent_session_id))
    assert tree.deadline == later


async def test_a_principal_who_no_longer_holds_is_replaced_by_the_person_who_assigns_themselves(
    case: Case,
) -> None:
    """A steady session runs its calls under the member who made it. She
    leaves the org, so its call parks for a person; the owner assigns
    herself, and the call runs under her."""
    mia, as_mia = await member(case)
    agent_session_id = await case.started(as_mia)
    gone = await case.client.delete(f"/v1/memberships/{mia}", headers=case.owner)
    assert gone.status_code == 200, gone.text
    case.say(reply(use("lookup")))
    await case.run(agent_session_id)
    assert (await case.parked_on(agent_session_id))["unlock"] == "principal"
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("Three dropped.")))

    assigned = await case.client.put(
        f"/v1/agent-sessions/{agent_session_id}/principal", headers=case.owner
    )

    await case.runs_again(agent_session_id, assigned, runs)
    responses = [s for s in await case.steps(agent_session_id) if s["type"] == "tool_response"]
    assert [s["failure"] for s in responses] == [None], "the call ran under the new principal"


async def test_an_assignment_on_the_root_reaches_the_sub_agent_that_held_the_same_principal(
    case: Case,
) -> None:
    """A steady session Mia made starts a steady sub-agent, whose calls run
    under her too, and asks a question, which she answers. She leaves the
    org: the sub-agent's call parks for a person, and so does the root's.
    The owner assigns herself on the root, and both run under her."""
    mia, as_mia = await member(case)
    root_id = await case.started(as_mia, kind="lead")
    case.say(
        reply(spawn("the shelf", kind="hand")),
        reply(call("ask_person", question="Which shelf?")),
    )
    await case.run(root_id)
    page = await case.container.managers.agent_sessions.get_children(
        await case.ctx(), UUID(root_id), None, 10
    )
    child_id = str(page.items[0].id)
    answered = await case.client.post(
        f"/v1/agent-sessions/{root_id}/messages",
        headers=created(as_mia),
        json={"text": "The second shelf."},
    )
    assert answered.status_code == 201, answered.text
    gone = await case.client.delete(f"/v1/memberships/{mia}", headers=case.owner)
    assert gone.status_code == 200, gone.text
    case.say(reply(use("lookup")))
    await case.run(child_id)
    case.say(reply(use("lookup")))
    await case.run(root_id)
    tree = (child_id, root_id)
    assert [(await case.parked_on(s))["unlock"] for s in tree] == ["principal"] * 2
    runs = [case.runs_of(s) for s in tree]

    assigned = await case.client.put(f"/v1/agent-sessions/{root_id}/principal", headers=case.owner)

    assert assigned.status_code == 200, assigned.text
    for agent_session_id, before in zip(tree, runs, strict=True):
        read = await case.client.get(f"/v1/agent-sessions/{agent_session_id}", headers=case.owner)
        assert (read.json()["status"], read.json()["park"]) == ("pending", None), read.text
        assert case.runs_of(agent_session_id) == before + 1, "the work that runs it is queued"
    for agent_session_id, last in zip(tree, ("Two on it.", "Three dropped."), strict=True):
        case.say(reply(said(last)))
        run = await case.run(agent_session_id)
        assert (run.end, run.outcome) == (RunEnd.ENDED, LoopOutcome.SUCCEEDED), run
        steps = await case.steps(agent_session_id)
        asked = {s["id"] for s in steps if s["type"] == "tool_request" and s["tool"] == "lookup"}
        answers = [s["failure"] for s in steps if s["responds_to"] in asked]
        assert answers == [None], "the call ran under the new principal"
    assert case.model.remaining == 0


async def test_a_hand_over_is_cleared_by_its_holder_giving_it_back(case: Case) -> None:
    agent_session_id = await case.started(case.owner)
    path = f"/v1/agent-sessions/{agent_session_id}"
    taken = await case.client.post(f"{path}/take-over", headers=case.owner)
    assert taken.status_code == 200, taken.text
    park = await case.parked_on(agent_session_id)
    ann = (await case.ctx()).user_id
    assert (park["reason"], park["holder"]) == ("handover", str(ann))
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("Three dropped, and the shelf is fixed.")))

    given = await case.client.post(
        f"{path}/give-back",
        headers=created(case.owner),
        json={"summary": "I fixed the shelf by hand."},
    )

    await case.runs_again(agent_session_id, given, runs)


async def test_a_job_is_cleared_by_its_completion(case: Case, build: Build) -> None:
    agent_session_id = await case.started(case.owner)
    case.say(reply(use("build")))
    await case.run(agent_session_id)
    park = await case.parked_on(agent_session_id)
    assert park["reason"] == "job"
    handle = build.started[UUID(park["unlock"])]
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("The build passed.")))

    completed = await case.client.post(
        f"/v1/agent-sessions/{agent_session_id}/jobs/{park['unlock']}/completion",
        headers=created(case.owner),
        json={"handle": handle, "text": "passed"},
    )

    await case.runs_again(agent_session_id, completed, runs)


def test_a_jobs_completion_is_the_one_session_route_counted_as_a_holders_call(
    app: FastAPI,
) -> None:
    """A job's completion is admitted in the holds lane, as a lease's
    renewal is: the loop closes the job at its deadline, so a completion shed
    with the writes until then loses the job's work. A person's call that
    clears a park, the give-back of a hand-over included, holds nothing that
    expires, and stays in the write lane."""
    calls = HolderCalls.of(app.routes)
    session, key, user = new_id(), new_id(), new_id()
    path = f"/v1/agent-sessions/{session}"
    assert calls.match({"method": "POST", "path": f"{path}/jobs/{key}/completion"})
    for method, other in (
        ("POST", "/v1/agent-sessions"),
        ("POST", f"{path}/messages"),
        ("POST", f"{path}/controls"),
        ("POST", f"{path}/calls/1/decision"),
        ("PUT", f"{path}/deadline"),
        ("PUT", f"{path}/principal"),
        ("PUT", f"{path}/participants/{user}"),
        ("POST", f"{path}/take-over"),
        ("POST", f"{path}/give-back"),
    ):
        assert not calls.match({"method": method, "path": other}), other


# The step guard, a spender, a lost workspace: a person who looked unlocks.


async def test_the_step_guard_is_cleared_by_an_unlock(case: Case) -> None:
    agent_session_id = await case.started(case.owner, kind="guarded")
    case.say(reply(use("lookup")))
    await case.run(agent_session_id)
    assert (await case.parked_on(agent_session_id))["unlock"] == "step_guard"
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("Three dropped.")))

    unlocked = await case.client.post(
        f"/v1/agent-sessions/{agent_session_id}/controls",
        headers=created(case.owner),
        json={"command": "unlock"},
    )

    await case.runs_again(agent_session_id, unlocked, runs)


@pytest.mark.parametrize("unlock", ["spender", "agent_workspace"])
async def test_a_spender_or_a_lost_workspace_is_cleared_by_an_unlock(
    case: Case, unlock: str
) -> None:
    """Parks whose cause the API cannot bring about, a gate that cannot tell
    who pays or a snapshot gone from the store, written as the loop writes
    them."""
    agent_session_id = await case.started(case.owner)
    ctx = await case.ctx()
    epoch = await case.container.managers.agent_steps.begin_run(ctx, UUID(agent_session_id))
    park = Park(reason=ParkReason.PERSON, unlock=unlock)
    await case.container.managers.agent_sessions.park(
        ctx, UUID(agent_session_id), epoch, new_id(), park
    )
    assert (await case.parked_on(agent_session_id))["unlock"] == unlock
    runs = case.runs_of(agent_session_id)
    case.say(reply(said("Three dropped.")))

    unlocked = await case.client.post(
        f"/v1/agent-sessions/{agent_session_id}/controls",
        headers=created(case.owner),
        json={"command": "unlock"},
    )

    await case.runs_again(agent_session_id, unlocked, runs)


# A hand-over is its holder's.


async def test_a_hand_over_is_unlocked_by_its_holder_alone_in_person(case: Case) -> None:
    """Another member, a program on another member's key, and a program on
    the holder's own key may write, and none of them unlocks the hand-over
    or gives it back: each is refused, and the environment stays with its
    holder. Her own unlock, in person, clears it."""
    agent_session_id = await case.started(case.owner)
    path = f"/v1/agent-sessions/{agent_session_id}"
    _, as_mia = await member(case)
    others = {
        "another member": as_mia,
        "another member's key": await api_key_of(case, as_mia),
        "the holder's own key": await api_key_of(case, case.owner),
    }
    taken = await case.client.post(f"{path}/take-over", headers=case.owner)
    assert taken.status_code == 200, taken.text
    held = await case.parked_on(agent_session_id)

    for who, headers in others.items():
        unlocked = await case.client.post(
            f"{path}/controls", headers=created(headers), json={"command": "unlock"}
        )
        given = await case.client.post(
            f"{path}/give-back", headers=created(headers), json={"summary": "Done."}
        )
        assert (unlocked.status_code, given.status_code) == (403, 403), who
        assert await case.parked_on(agent_session_id) == held, who
    retaken = await case.client.post(f"{path}/take-over", headers=as_mia)
    by_key = await case.client.post(f"{path}/take-over", headers=others["the holder's own key"])
    assert (retaken.status_code, by_key.status_code) == (409, 403)
    assert await case.parked_on(agent_session_id) == held
    assert [s for s in await case.steps(agent_session_id) if s["type"] == "control"] == []

    unlocked = await case.client.post(
        f"{path}/controls", headers=created(case.owner), json={"command": "unlock"}
    )

    assert unlocked.status_code == 201, unlocked.text
    session = await case.client.get(path, headers=case.owner)
    assert (session.json()["status"], session.json()["park"]) == ("pending", None)


async def test_a_cancel_by_another_member_still_ends_a_held_hand_over(case: Case) -> None:
    agent_session_id = await case.started(case.owner)
    path = f"/v1/agent-sessions/{agent_session_id}"
    _, as_mia = await member(case)
    await case.client.post(f"{path}/take-over", headers=case.owner)

    cancelled = await case.client.post(
        f"{path}/controls", headers=created(as_mia), json={"command": "cancel"}
    )

    assert cancelled.status_code == 201, cancelled.text
    session = await case.client.get(path, headers=case.owner)
    assert (session.json()["status"], session.json()["park"]) == ("pending", None)
