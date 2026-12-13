"""A call's files through the loop: a person's attached image and PDF reach
each call of a run as their bytes, read once a run, and both adapters send
them as their provider's image and document; the next run's call keeps the
last one's turns and files as its prefix. A tool's image is kept as an
attachment of its response, and the next call carries it in the tool's
result, beside the text. A tool's file no model could read is refused with
its cause, and its text still reaches the model; with no store wired, a
file is shown as the reason and the call goes on. A call reads only the
files its own session's steps hold, each under that session."""

import base64
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from acme.integrations.model_providers.anthropic import request_body as anthropic_body
from acme.integrations.model_providers.calls import ModelCall
from acme.integrations.model_providers.files import MIB
from acme.integrations.model_providers.openai import request_body as openai_body
from acme.om.agent_steps.types.agent_step import Actor, AgentStep, AgentStepType, Origin
from acme.om.agent_steps.types.content import (
    Attachment,
    Block,
    Children,
    Content,
    DocumentBlock,
    ImageBlock,
    TextBlock,
    ToolResultBlock,
)
from acme.om.agent_steps.types.header import InputHeader, LoopOutcome
from acme.om.agents.types.kind import AgentKind, DoneRule, TreeLimits
from acme.om.attribution.types.authority import AuthorityMode
from acme.om.attribution.types.principal import Principal, PrincipalKind
from acme.om.base import OmBase, new_id, utcnow
from acme.om.context import TenantContext
from acme.om.exceptions import NotFound
from acme.om.tools.attachments import AttachmentStoreInterface
from acme.om.tools.tool import ToolInterface, ToolRuntime
from acme.om.tools.types.policy import Target
from acme.om.tools.types.tool import Effect, ToolClass, ToolFile, ToolInput, ToolSpec, WithFiles

from contracts.loops import ALLOWED, ASSISTANT, Loop, call, loop_over, reply, said

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 56
PDF = b"%PDF-1.7\n" + b"%" * 55


class Store(AttachmentStoreInterface):
    """The tenant's store, twinned: each file's bytes under the tenant and
    the session that holds it, so a read under another session finds
    nothing; and every read and keep it was asked for, by session."""

    def __init__(self) -> None:
        self.held: dict[tuple[UUID, UUID, UUID], bytes] = {}
        self.read: list[tuple[UUID, UUID]] = []
        self.kept: list[tuple[UUID, UUID]] = []

    async def read_bytes(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> bytes:
        self.read.append((agent_session_id, attachment.id))
        data = self.held.get((ctx.org_id, agent_session_id, attachment.id))
        if data is None:
            raise NotFound(f"attachment {attachment.id} not found")
        return data

    async def keep(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment, data: bytes
    ) -> None:
        self.kept.append((agent_session_id, attachment.id))
        self.held[(ctx.org_id, agent_session_id, attachment.id)] = data


class Look(ToolInput):
    pass


class Seen(WithFiles):
    text: str


class Screenshot(ToolInterface):
    """A tool that answers with text and the files it was given."""

    def __init__(self, files: tuple[ToolFile, ...]) -> None:
        self.files = files
        self._spec = ToolSpec(
            name="screenshot",
            description="Takes a screenshot.",
            input_model=Look,
            output_model=Seen,
            timeout=timedelta(minutes=1),
            authorization_class=ToolClass.READ,
            effect=Effect.READ_ONLY,
            interruptible=True,
            workspace=False,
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
        return Seen(text="a login form", files=self.files)


VIEWER = AgentKind(
    name="viewer",
    version=1,
    tools=("screenshot",),
    done_rule=DoneRule.ANSWER,
    authority=AuthorityMode.DELEGATED,
    tree=TreeLimits(height=1, count=0),
    prompts=("You look at the screen and say what it shows.",),
    policy=ALLOWED,
)


def placeholder(name: str, media_type: str, data: bytes) -> Attachment:
    return Attachment(id=new_id(), name=name, media_type=media_type, size=len(data), hash="k:1")


async def attach(loop: Loop, agent_session_id: UUID, *files: Attachment) -> AgentStep:
    """A person's message that carries `files`, each as an image or a
    document by its media type."""
    blocks: list[Block] = [TextBlock(text="See these.")]
    for file in files:
        image = file.media_type.startswith("image/")
        blocks.append(
            ImageBlock(attachment_id=file.id) if image else DocumentBlock(attachment_id=file.id)
        )
    agent_step_id = new_id()
    message = AgentStep(
        id=agent_step_id,
        created_at=utcnow(),
        agent_session_id=agent_session_id,
        loop_id=agent_step_id,
        type=AgentStepType.MESSAGE,
        actor=Actor.PERSON,
        origin=Origin.PORTAL,
        header=InputHeader(principal=Principal(kind=PrincipalKind.PERSON, id=loop.owner.user_id)),
        content=Content(blocks=tuple(blocks)),
        children=Children(attachments=files),
    )
    (stored,) = await loop.managers.agent_steps.append_inputs(
        loop.owner, agent_session_id, [message]
    )
    return stored


def held(store: Store, loop: Loop, agent_session_id: UUID, file: Attachment, data: bytes) -> None:
    store.held[(loop.owner.org_id, agent_session_id, file.id)] = data


def files_of(call: ModelCall) -> dict[UUID, bytes]:
    return {file.attachment_id: file.data for file in call.files}


def shown(call: ModelCall) -> list[str]:
    return [
        block.text
        for message in call.messages
        for block in message.blocks
        if isinstance(block, TextBlock) and block.text.startswith("[File ")
    ]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


async def test_a_persons_image_and_pdf_reach_every_call_as_their_bytes_in_both_providers(
    tmp_path: Path,
) -> None:
    store = Store()
    loop = loop_over(tmp_path, store=store)
    agent_session_id = await loop.start()
    plot = placeholder("latency.png", "image/png", PNG)
    report = placeholder("drop-report.pdf", "application/pdf", PDF)
    held(store, loop, agent_session_id, plot, PNG)
    held(store, loop, agent_session_id, report, PDF)
    await attach(loop, agent_session_id, plot, report)
    loop.anthropic.add(reply(call("lookup", q="the drop")), reply(said("The drop is at 4.2 s.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    first, second = loop.anthropic.calls
    assert files_of(first) == files_of(second) == {plot.id: PNG, report.id: PDF}
    assert store.read == [(agent_session_id, plot.id), (agent_session_id, report.id)], (
        "each file is read once a run"
    )
    body, dropped = anthropic_body(first)
    # Without the cache marker, which sits on a stable turn's last block.
    content = [
        {k: v for k, v in c.items() if k != "cache_control"} for c in body["messages"][0]["content"]
    ]
    assert {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": b64(PNG)},
    } in content
    assert {
        "type": "document",
        "source": {"type": "base64", "media_type": "application/pdf", "data": b64(PDF)},
    } in content
    assert not [d for d in dropped if "image" in d.what or "document" in d.what]
    body, _ = openai_body(first.model_copy(update={"model": "gpt-5.5"}))
    (asked,) = [item for item in body["input"] if item.get("role") == "user"][:1]
    assert {"type": "input_image", "image_url": f"data:image/png;base64,{b64(PNG)}"} in asked[
        "content"
    ]
    assert {
        "type": "input_file",
        "filename": "drop-report.pdf",
        "file_data": f"data:application/pdf;base64,{b64(PDF)}",
    } in asked["content"]

    # The next run renders the same window again: its call keeps the last
    # one's turns and files as its prefix, so the provider's cache holds.
    await loop.say(agent_session_id, "And the p99?")
    loop.anthropic.add(reply(said("Also 4.2 s.")))
    await loop.loops.run(loop.owner, agent_session_id)
    third = loop.anthropic.calls[-1]
    turns = [(m.role, m.blocks) for m in second.messages]
    assert [(m.role, m.blocks) for m in third.messages][: len(turns) - 1] == turns[:-1]
    assert third.system == second.system and third.tools == second.tools
    assert files_of(third) == files_of(second)


async def test_a_tools_image_is_kept_with_its_response_and_the_next_call_carries_it(
    tmp_path: Path,
) -> None:
    store = Store()
    tool = Screenshot((ToolFile(name="screen.png", media_type="image/png", data=PNG),))
    loop = loop_over(tmp_path, kinds=(VIEWER,), extra=(tool,), store=store)
    agent_session_id = await loop.start("viewer")
    await loop.say(agent_session_id, "What is on the screen?")
    loop.anthropic.add(reply(call("screenshot")), reply(said("A login form.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    (answer,) = [
        s for s in await loop.history(agent_session_id) if s.type is AgentStepType.TOOL_RESPONSE
    ]
    (image,) = answer.children.attachments
    assert (image.name, image.media_type, image.size) == ("screen.png", "image/png", len(PNG))
    assert image.hash.startswith("hmac-sha256:"), "keyed by the session"
    assert store.kept == [(agent_session_id, image.id)]
    assert store.held[(loop.owner.org_id, agent_session_id, image.id)] == PNG
    text, part = answer.as_tool_response().parts
    assert isinstance(text, TextBlock) and json.loads(text.text) == {"text": "a login form"}
    assert part == ImageBlock(attachment_id=image.id)
    _, after = loop.anthropic.calls
    (result,) = [b for m in after.messages for b in m.blocks if isinstance(b, ToolResultBlock)]
    assert result.parts == (text, ImageBlock(attachment_id=image.id)), "beside the text"
    assert files_of(after) == {image.id: PNG}
    body, _ = anthropic_body(after)
    (sent,) = [c for m in body["messages"] for c in m["content"] if c.get("type") == "tool_result"]
    assert sent["content"][1] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": b64(PNG)},
    }


async def test_a_tools_file_no_model_reads_is_refused_with_its_cause_and_its_text_still_reaches(
    tmp_path: Path,
) -> None:
    store = Store()
    files = (
        ToolFile(name="screen.png", media_type="image/png", data=PNG),
        ToolFile(name="screen.bmp", media_type="image/bmp", data=b"BM" + b"\x00" * 30),
        ToolFile(name="fake.png", media_type="image/png", data=b"not an image"),
        ToolFile(name="huge.png", media_type="image/png", data=PNG + b"\x00" * (24 * MIB)),
        ToolFile(name="more.png", media_type="image/png", data=PNG),
    )
    loop = loop_over(tmp_path, kinds=(VIEWER,), extra=(Screenshot(files),), store=store)
    agent_session_id = await loop.start("viewer")
    await loop.say(agent_session_id, "What is on the screen?")
    loop.anthropic.add(reply(call("screenshot")), reply(said("A login form.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    (answer,) = [
        s for s in await loop.history(agent_session_id) if s.type is AgentStepType.TOOL_RESPONSE
    ]
    (kept,) = answer.children.attachments
    assert kept.name == "screen.png" and store.kept == [(agent_session_id, kept.id)]
    text, _ = answer.as_tool_response().parts
    assert isinstance(text, TextBlock)
    *causes, output = text.text.split("\n")
    assert causes == [
        "[File screen.bmp is not kept: no model reads a file of type image/bmp.]",
        "[File fake.png is not kept: its bytes are not a file of type image/png.]",
        f"[File huge.png is not kept: it is {len(PNG) + 24 * MIB} bytes, "
        f"past the {16 * MIB} a model reads in one image.]",
        "[1 more file is not kept: an output keeps 4 at most.]",
    ]
    assert json.loads(output) == {"text": "a login form"}, "the text still reaches the model"
    _, after = loop.anthropic.calls
    assert files_of(after) == {kept.id: PNG}


async def test_with_no_store_a_file_is_shown_as_the_reason_and_the_call_goes_on(
    tmp_path: Path,
) -> None:
    tool = Screenshot((ToolFile(name="screen.png", media_type="image/png", data=PNG),))
    loop = loop_over(tmp_path, kinds=(VIEWER,), extra=(tool,))
    agent_session_id = await loop.start("viewer")
    plot = placeholder("latency.png", "image/png", PNG)
    await attach(loop, agent_session_id, plot)
    loop.anthropic.add(reply(call("screenshot")), reply(said("I cannot see them.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    first, after = loop.anthropic.calls
    assert first.files == () and shown(first) == [
        f"[File {plot.id} is not shown: its bytes could not be read.]"
    ]
    anthropic_body(first)  # the provider is sent the reason, never a file with no bytes
    (answer,) = [
        s for s in await loop.history(agent_session_id) if s.type is AgentStepType.TOOL_RESPONSE
    ]
    assert answer.children.attachments == ()
    text = answer.as_tool_response().parts[0]
    assert isinstance(text, TextBlock) and text.text.startswith(
        "[File screen.png is not kept: no attachment store is wired, so no attachment is kept.]"
    )
    assert after.files == ()


async def test_a_call_carries_only_its_own_sessions_files_each_read_under_that_session(
    tmp_path: Path,
) -> None:
    store = Store()
    loop = loop_over(tmp_path, kinds=(ASSISTANT,), store=store)
    ours, theirs = await loop.start(), await loop.start()
    own = placeholder("ours.png", "image/png", PNG)
    other = placeholder("theirs.pdf", "application/pdf", PDF)
    held(store, loop, ours, own, PNG)
    held(store, loop, theirs, other, PDF)
    await attach(loop, theirs, other)
    # A placeholder of the other session's file, copied into this one's step.
    await attach(loop, ours, own, other)
    loop.anthropic.add(reply(said("One plot.")))

    await loop.loops.run(loop.owner, ours)

    (sent,) = loop.anthropic.calls
    assert files_of(sent) == {own.id: PNG}, "never the other session's bytes"
    assert shown(sent) == [f"[File {other.id} is not shown: its bytes could not be read.]"]
    assert store.read == [(ours, own.id), (ours, other.id)], "every read under its own session"
