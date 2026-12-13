"""A call's files through the loop: a person's attached image and PDF reach
each call of a run as their bytes, read once a run, and both adapters send
them as their provider's image and document; the next run's call keeps the
last one's turns and files as its prefix. A tool's image is kept as an
attachment of its response, and the next call carries it in the tool's
result, beside the text. A root given no store keeps a tool's file and a
person's in the engine's own, sealed in the tenant's bucket. A tool's file
no model could read is refused with its cause, and its text still reaches
the model; with the null store wired, a file is shown as the reason and the
call goes on. A call reads only the files its own session's steps hold,
each under that session."""

import base64
import json
import time
import zlib
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from acme.infra.buckets import Buckets
from acme.integrations.model_providers.anthropic import request_body as anthropic_body
from acme.integrations.model_providers.calls import FileData, Message, ModelCall
from acme.integrations.model_providers.files import FILE_LIMITS, MIB, pdf_pages, taken
from acme.integrations.model_providers.openai import request_body as openai_body
from acme.integrations.model_providers.scripted import ScriptedFailure
from acme.integrations.model_providers.types import ErrorKind, ProviderName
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
from acme.om.agent_steps.types.header import InputHeader, LoopOutcome, ModelResponseHeader
from acme.om.agents.types.kind import AgentKind, DoneRule, TreeLimits
from acme.om.attribution.types.authority import AuthorityMode
from acme.om.attribution.types.principal import Principal, PrincipalKind
from acme.om.base import OmBase, new_id, utcnow
from acme.om.context import TenantContext
from acme.om.exceptions import NotFound
from acme.om.language_models.types.fill import Fill
from acme.om.spend_budgets.types.spend_budget import SpendBudgetScopeKind
from acme.om.tools.attachments import AttachmentStoreInterface
from acme.om.tools.impl.attachments import AttachmentStoreNullImpl
from acme.om.tools.tool import ToolInterface, ToolRuntime
from acme.om.tools.types.policy import Target
from acme.om.tools.types.tool import Effect, ToolClass, ToolFile, ToolInput, ToolSpec, WithFiles
from acme.om.windows.rules import call_shape, prompt_bytes

from contracts.factories import make_pdf
from contracts.loops import ALLOWED, ASSISTANT, Loop, call, loop_over, reply, said
from contracts.spend_budget_storage import make_spend_budget

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 56
PDF = make_pdf(2)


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

    async def purge(self, org_id: UUID, agent_session_id: UUID) -> int:
        gone = [k for k in self.held if k[:2] == (org_id, agent_session_id)]
        for key in gone:
            del self.held[key]
        return len(gone)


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


async def test_a_root_given_no_store_keeps_a_tools_image_sealed_and_the_next_call_carries_it(
    tmp_path: Path,
) -> None:
    tool = Screenshot((ToolFile(name="screen.png", media_type="image/png", data=PNG),))
    loop = loop_over(tmp_path, kinds=(VIEWER,), extra=(tool,))
    agent_session_id = await loop.start("viewer")
    await loop.say(agent_session_id, "What is on the screen?")
    loop.anthropic.add(reply(call("screenshot")), reply(said("A login form.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    (answer,) = [
        s for s in await loop.history(agent_session_id) if s.type is AgentStepType.TOOL_RESPONSE
    ]
    (image,) = answer.children.attachments
    buckets = loop.infra.get_buckets()
    (key,) = await buckets.list(loop.owner.org_id, Buckets.ATTACHMENTS, "", 10)
    assert str(agent_session_id) in key and str(image.id) in key
    blob = await buckets.get(loop.owner.org_id, Buckets.ATTACHMENTS, key)
    assert PNG not in blob, "kept sealed, never in the clear"
    _, after = loop.anthropic.calls
    assert files_of(after) == {image.id: PNG}


async def test_a_persons_file_kept_through_the_roots_store_reaches_the_next_call(
    tmp_path: Path,
) -> None:
    loop = loop_over(tmp_path)
    agent_session_id = await loop.start()
    plot = placeholder("latency.png", "image/png", PNG)
    # The adopter keeps the file through the root's store, then makes the
    # step that names it.
    await loop.managers.attachment_store.keep(loop.owner, agent_session_id, plot, PNG)
    await attach(loop, agent_session_id, plot)
    loop.anthropic.add(reply(said("The drop is at 4.2 s.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    (first,) = loop.anthropic.calls
    assert files_of(first) == {plot.id: PNG} and shown(first) == []


async def test_with_the_null_store_a_file_is_shown_as_the_reason_and_the_call_goes_on(
    tmp_path: Path,
) -> None:
    tool = Screenshot((ToolFile(name="screen.png", media_type="image/png", data=PNG),))
    loop = loop_over(tmp_path, kinds=(VIEWER,), extra=(tool,), store=AttachmentStoreNullImpl())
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


# The hold, the bytes a file holds, and a provider's refusal.


def a_call(*files: tuple[Attachment, bytes]) -> ModelCall:
    """A call that carries `files`, each where a person's message names it."""
    blocks: list[Block] = [TextBlock(text="See these.")]
    for file, _ in files:
        image = file.media_type.startswith("image/")
        blocks.append(
            ImageBlock(attachment_id=file.id) if image else DocumentBlock(attachment_id=file.id)
        )
    return ModelCall(
        model="claude-sonnet-5-5",
        messages=(Message(role="user", blocks=tuple(blocks)),),
        max_output_tokens=32_000,
        files=tuple(
            FileData(attachment_id=file.id, name=file.name, media_type=file.media_type, data=data)
            for file, data in files
        ),
    )


WINDOW = 1_000_000


def prompt_held(call: ModelCall, provider: ProviderName) -> int:
    fill = Fill(
        provider=provider,
        model=call.model,
        max_output_tokens=call.max_output_tokens,
        context_window=WINDOW,
    )
    return call_shape(call, fill).prompt.tokens


def test_a_call_holds_each_file_at_the_most_its_provider_bills_never_its_bytes() -> None:
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * (3_000_000 - 4)
    photo = placeholder("photo.jpg", "image/jpeg", jpeg)
    book = make_pdf(100)
    manual = placeholder("manual.pdf", "application/pdf", book)
    notes = b"line\n" * 2_000
    text = placeholder("notes.txt", "text/plain", notes)
    bare = a_call()
    text_bytes = len(prompt_bytes(a_call((photo, jpeg), (text, notes)), ()))

    for provider in ProviderName:
        limits = FILE_LIMITS[provider]
        with_photo = a_call((photo, jpeg))
        held = prompt_held(with_photo, provider) - len(prompt_bytes(with_photo, ()))
        assert held == limits.image_tokens, "one image, whatever its size"
        assert limits.tokens("text/plain", notes) == len(notes)
        assert prompt_held(a_call((photo, jpeg), (text, notes)), provider) == (
            text_bytes + limits.image_tokens + len(notes)
        )
        # No provider names a ceiling for a page's text: a PDF's call is
        # held at the whole window, whatever its pages or the files beside it.
        assert limits.tokens("application/pdf", book) is None
        assert prompt_held(a_call((manual, book)), provider) == WINDOW
        everything = a_call((photo, jpeg), (manual, book), (text, notes))
        assert prompt_held(everything, provider) == WINDOW
        assert prompt_held(bare, provider) == len(prompt_bytes(bare, ()))
    # The high-resolution tier's most; past 30,000 patches OpenAI refuses.
    assert FILE_LIMITS[ProviderName.ANTHROPIC].image_tokens >= 4_784
    assert FILE_LIMITS[ProviderName.OPENAI].image_tokens >= 30_000 * 1.2


async def test_a_five_dollar_session_budget_lets_a_call_carrying_a_3_mb_photo_through(
    tmp_path: Path,
) -> None:
    store = Store()
    loop = loop_over(tmp_path, store=store)
    agent_session_id = await loop.start()
    await loop.managers.spend_budgets.create_spend_budget(
        loop.owner,
        make_spend_budget(
            SpendBudgetScopeKind.AGENT_SESSION, str(agent_session_id), cost_micros=5_000_000
        ),
    )
    data = PNG[:8] + b"\x00" * (3_000_000 - 8)
    photo = placeholder("photo.png", "image/png", data)
    held(store, loop, agent_session_id, photo, data)
    await attach(loop, agent_session_id, photo)
    loop.anthropic.add(reply(said("A photo of a bridge.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED, "never parked by a hold past its cost"
    (sent,) = loop.anthropic.calls
    assert files_of(sent) == {photo.id: data}


async def test_a_pdf_past_its_providers_pages_or_whose_pages_cannot_be_counted_is_not_sent(
    tmp_path: Path,
) -> None:
    store = Store()
    loop = loop_over(tmp_path, store=store)
    agent_session_id = await loop.start()
    long, short = make_pdf(101), make_pdf(100)
    pageless = b"%PDF-1.7\n" + b"%" * 55
    files = [
        placeholder("long.pdf", "application/pdf", long),
        placeholder("pageless.pdf", "application/pdf", pageless),
        placeholder("short.pdf", "application/pdf", short),
    ]
    for file, data in zip(files, (long, pageless, short), strict=True):
        held(store, loop, agent_session_id, file, data)
    await attach(loop, agent_session_id, *files)
    loop.anthropic.add(reply(said("One report.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    (sent,) = loop.anthropic.calls
    assert files_of(sent) == {files[2].id: short}
    assert shown(sent) == [
        f"[File {files[0].id} is not shown: it has 101 pages, "
        "past the 100 the model reads in one document.]",
        f"[File {files[1].id} is not shown: its pages cannot be counted.]",
    ]
    # A tool's PDF past every provider's pages is never kept.
    assert taken("application/pdf", long) == (
        "it has 101 pages, past the 100 a model reads in one document"
    )
    assert taken("application/pdf", short) is None


def test_pages_packed_in_an_object_stream_are_counted() -> None:
    packed = b" ".join(b"<< /Type /Page /Parent 2 0 R >>" for _ in range(7))
    squeezed = zlib.compress(packed)
    data = (
        b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Count 7 >>\nendobj\n"
        b"3 0 obj\n<< /Type /ObjStm /N 7 /First 0 /Filter /FlateDecode /Length "
        + str(len(squeezed)).encode()
        + b" >>\nstream\n"
        + squeezed
        + b"\nendstream\nendobj\n"
    )
    assert pdf_pages(data) == 7
    assert pdf_pages(data.replace(squeezed, b"\x00" * len(squeezed))) is None, "sealed"
    assert pdf_pages(data.replace(b"/FlateDecode", b"/LZWDecode")) is None


def test_a_pdf_crafted_with_many_object_stream_markers_is_counted_within_a_second() -> None:
    largest = max(limits.max_file_bytes for limits in FILE_LIMITS.values())
    head, tail = (
        b"%PDF-1.7\n<< /Type /Page >>\n",
        b"stream\n" + zlib.compress(b"") + b"\nendstream\n",
    )
    each_its_own = b"1 0 obj << /Type /ObjStm /Filter /FlateDecode >> "
    one_object = b"/Type /ObjStm "
    crafted = [
        head + each_its_own * ((largest - len(head) - len(tail)) // len(each_its_own)) + tail,
        head
        + b"1 0 obj << /Filter /FlateDecode "
        + one_object * ((largest - len(head) - len(tail) - 40) // len(one_object))
        + b">> "
        + tail,
    ]
    for data in crafted:
        assert len(data) > largest - 100
        started = time.perf_counter()
        assert pdf_pages(data) == 1
        assert time.perf_counter() - started < 1.0, "every marker reads its stream again"


async def test_a_pdf_whose_pages_the_count_misses_is_held_at_the_window_and_marked_when_refused(
    tmp_path: Path,
) -> None:
    spelled = make_pdf(150).replace(b"/Type /Page /Parent", b"/Type /P#61ge /Parent", 149)
    assert pdf_pages(spelled) == 1, "a name spelled in escapes is not counted"
    book = placeholder("book.pdf", "application/pdf", spelled)
    for provider in ProviderName:
        assert prompt_held(a_call((book, spelled)), provider) == WINDOW, "never its pages"

    store = Store()
    loop = loop_over(tmp_path, store=store)
    agent_session_id = await loop.start()
    held(store, loop, agent_session_id, book, spelled)
    await attach(loop, agent_session_id, book)
    loop.anthropic.add(
        ScriptedFailure(
            kind=ErrorKind.INVALID_REQUEST, status=400, message="A PDF holds 100 pages at most."
        ),
        reply(said("The book is too long to read.")),
    )

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    first, again = loop.anthropic.calls
    assert files_of(first) == {book.id: spelled}
    assert again.files == () and shown(again) == [
        f"[File {book.id} is not shown: the model's provider refused the request that carried it.]"
    ]


async def test_a_persons_file_whose_bytes_are_not_its_named_type_is_shown_as_the_reason(
    tmp_path: Path,
) -> None:
    store = Store()
    loop = loop_over(tmp_path, store=store)
    agent_session_id = await loop.start()
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 60
    photo = placeholder("photo.png", "image/png", jpeg)
    held(store, loop, agent_session_id, photo, jpeg)
    await attach(loop, agent_session_id, photo)
    loop.anthropic.add(reply(said("I cannot see it.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    (sent,) = loop.anthropic.calls
    assert sent.files == () and shown(sent) == [
        f"[File {photo.id} is not shown: its bytes are not of the media type it names.]"
    ]
    body, _ = anthropic_body(sent)
    assert not [c for m in body["messages"] for c in m["content"] if c.get("type") == "image"]


async def test_a_call_refused_over_its_files_marks_each_and_is_made_once_more_without_them(
    tmp_path: Path,
) -> None:
    store = Store()
    loop = loop_over(tmp_path, store=store)
    agent_session_id = await loop.start()
    report = placeholder("annual-report.pdf", "application/pdf", PDF)
    plot = placeholder("latency.png", "image/png", PNG)
    held(store, loop, agent_session_id, report, PDF)
    held(store, loop, agent_session_id, plot, PNG)
    await attach(loop, agent_session_id, report, plot)
    refused = ScriptedFailure(
        kind=ErrorKind.INVALID_REQUEST, status=400, message="The PDF is password protected."
    )
    loop.anthropic.add(refused, reply(said("I could not open the files.")))

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED, "the run goes on"
    first, again = loop.anthropic.calls
    assert files_of(first) == {report.id: PDF, plot.id: PNG}
    reason = "the model's provider refused the request that carried it"
    assert again.files == () and shown(again) == [
        f"[File {report.id} is not shown: {reason}.]",
        f"[File {plot.id} is not shown: {reason}.]",
    ]
    (closed,) = [
        s
        for s in await loop.history(agent_session_id)
        if isinstance(s.header, ModelResponseHeader) and s.header.abandoned
    ]
    assert isinstance(closed.header, ModelResponseHeader)
    assert closed.header.refused_files == (report.id, plot.id)
    assert closed.header.refusal is ErrorKind.INVALID_REQUEST

    # A later run never sends them.
    await loop.say(agent_session_id, "Try again.")
    loop.anthropic.add(reply(said("Still not.")))
    await loop.loops.run(loop.owner, agent_session_id)
    later = loop.anthropic.calls[-1]
    assert later.files == () and len(shown(later)) == 2

    # A refusal of a call that carries no file ends the run, as it did.
    await loop.say(agent_session_id, "Once more.")
    loop.anthropic.add(refused)
    ended = await loop.loops.run(loop.owner, agent_session_id)
    assert ended.outcome is LoopOutcome.ERRORED


async def test_a_call_its_files_carry_past_the_window_marks_them_and_is_made_once_more(
    tmp_path: Path,
) -> None:
    store = Store()
    loop = loop_over(tmp_path, store=store)
    agent_session_id = await loop.start()
    report = placeholder("annual-report.pdf", "application/pdf", PDF)
    held(store, loop, agent_session_id, report, PDF)
    await attach(loop, agent_session_id, report)
    loop.anthropic.add(
        ScriptedFailure(kind=ErrorKind.CONTEXT_OVERFLOW, status=400, message="prompt is too long"),
        reply(said("It is too long to read.")),
    )

    run = await loop.loops.run(loop.owner, agent_session_id)

    assert run.outcome is LoopOutcome.SUCCEEDED
    _, again = loop.anthropic.calls
    assert again.files == () and shown(again) == [
        f"[File {report.id} is not shown: the request that carried it was past the model's window.]"
    ]


def test_every_provider_the_engine_names_has_a_row_of_file_limits() -> None:
    assert set(FILE_LIMITS) == set(ProviderName)
    for provider in ProviderName:
        fill = Fill(provider=provider, model="m", max_output_tokens=1_000, context_window=100_000)
        assert call_shape(a_call(), fill).prompt.tokens > 0, "every render holds its call"
