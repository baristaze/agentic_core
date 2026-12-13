"""The engine's store of a session's files, as a root wires it when it is
given none: a file is sealed under its session's key in the tenant's bucket,
reads back whole for its session and for no other, is noise once the key is
revoked, goes with its session when the sweep purges it, and is never at
rest for a session that keeps no content at rest."""

from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest

from acme.infra.buckets import Buckets
from acme.infra.impl.local import InfraLocalImpl
from acme.om.agent_root import AgentRootOptions
from acme.om.agent_sessions.impl.manager import AgentSessionsOptions
from acme.om.agent_steps.types.content import Attachment
from acme.om.base import new_id
from acme.om.context import Role, TenantContext
from acme.om.exceptions import KeyRevoked, NotFound, Unavailable
from acme.om.privacy.impl.attachments import AttachmentSealKeysImpl
from acme.om.privacy.impl.keys import AgentSessionKeysImpl
from acme.om.privacy.types.agent_session_privacy import StorageMode, StoragePolicy
from acme.om.root import Managers, build_managers
from acme.om.storage.impl.memory import StorageMemoryImpl
from acme.om.tools.impl.attachments import AttachmentStoreSealedImpl, attachment_key
from acme.om.tools.impl.seal import AttachmentSealNullImpl

from contracts.agent_session_storage import make_agent_session
from contracts.doubles import context

PNG = b"\x89PNG\r\n\x1a\n" + b"a picture of a login form" * 40


class Roots:
    def __init__(self, tmp_path: Path) -> None:
        self.storage = StorageMemoryImpl()
        self.infra = InfraLocalImpl(tmp_path)
        # Marked today, purged today: the retention is not what is tested.
        options = AgentSessionsOptions(retention=timedelta(0))
        self.managers: Managers = build_managers(
            self.storage,
            self.infra,
            agent_root_options=AgentRootOptions(agent_sessions_options=options),
        )
        self.ctx: TenantContext = context(Role.MEMBER)

    async def session(self) -> UUID:
        created = await self.managers.agent_sessions.create_agent_session(
            self.ctx, make_agent_session()
        )
        return created.id

    async def kept(self, agent_session_id: UUID, data: bytes = PNG) -> Attachment:
        file = Attachment(
            id=new_id(), name="screen.png", media_type="image/png", size=len(data), hash="k:1"
        )
        await self.managers.attachment_store.keep(self.ctx, agent_session_id, file, data)
        return file

    async def read(self, agent_session_id: UUID, file: Attachment) -> bytes:
        return await self.managers.attachment_store.read_bytes(self.ctx, agent_session_id, file)

    async def at_rest(self) -> list[str]:
        return await self.infra.get_buckets().list(self.ctx.org_id, Buckets.ATTACHMENTS, "", 100)


@pytest.fixture
def roots(tmp_path: Path) -> Roots:
    return Roots(tmp_path)


async def test_a_file_reads_back_whole_for_its_session_alone_and_sealed_at_rest(
    roots: Roots,
) -> None:
    ours, theirs = await roots.session(), await roots.session()
    file = await roots.kept(ours)
    assert isinstance(roots.managers.attachment_store, AttachmentStoreSealedImpl)
    assert await roots.read(ours, file) == PNG
    with pytest.raises(NotFound):
        await roots.read(theirs, file)
    (key,) = await roots.at_rest()
    assert key == attachment_key(ours, file.id)
    blob = await roots.infra.get_buckets().get(roots.ctx.org_id, Buckets.ATTACHMENTS, key)
    assert b"login form" not in blob and PNG not in blob, "no plain byte of it is at rest"
    # Copied under another session, it opens nothing there, under that
    # session's own key.
    await roots.kept(theirs, b"their own file")
    await roots.infra.get_buckets().put(
        roots.ctx.org_id, Buckets.ATTACHMENTS, attachment_key(theirs, file.id), blob, "x/y"
    )
    with pytest.raises(ValueError, match="does not open"):
        await roots.read(theirs, file)
    await roots.managers.privacy.revoke_key(roots.ctx, ours)
    with pytest.raises(KeyRevoked):
        await roots.read(ours, file)


async def test_a_sealed_file_opens_only_as_itself(roots: Roots) -> None:
    keys = AgentSessionKeysImpl(roots.storage.get_privacy_storage(), roots.infra.get_keys())
    seal = AttachmentSealKeysImpl(keys, roots.storage.get_privacy_storage())
    session, attachment = await roots.session(), new_id()
    sealed = await seal.seal(roots.ctx, session, attachment, PNG)
    assert sealed.at_rest and PNG not in sealed.blob
    assert await seal.open(roots.ctx, session, attachment, sealed.blob) == PNG
    with pytest.raises(ValueError, match="does not open"):
        await seal.open(roots.ctx, session, new_id(), sealed.blob)
    other = await roots.session()
    assert await seal.open(roots.ctx, other, attachment, sealed.blob) is None, "no such key"


async def test_an_erased_sessions_files_open_nothing_and_its_purge_takes_them(
    roots: Roots,
) -> None:
    gone, stays = await roots.session(), await roots.session()
    files = [await roots.kept(gone), await roots.kept(gone, PNG + b"another")]
    other = await roots.kept(stays)
    before = sorted(await roots.at_rest())
    await roots.managers.privacy.revoke_key(roots.ctx, gone)
    for file in files:
        with pytest.raises(KeyRevoked):
            await roots.read(gone, file)
    assert sorted(await roots.at_rest()) == before, "nothing is rewritten, nothing is read"
    await roots.managers.agent_sessions.delete_agent_session(roots.ctx, gone)
    assert await roots.managers.agent_sessions.purge_across_tenants() == 1
    assert await roots.at_rest() == [attachment_key(stays, other.id)], "the purge takes them"
    with pytest.raises(NotFound):
        await roots.read(gone, files[0])
    assert await roots.read(stays, other) == PNG, "another session's stays"


async def test_a_memory_only_session_holds_its_files_in_memory_alone(roots: Roots) -> None:
    session = await roots.session()
    policy = StoragePolicy(mode=StorageMode.MEMORY_ONLY, keep_shape=False)
    await roots.managers.privacy.set_policy(roots.ctx, session, policy)
    file = await roots.kept(session)
    assert await roots.at_rest() == [], "nothing of it is at rest, sealed or not"
    assert await roots.read(session, file) == PNG, "this runtime holds it whole"
    erased = await roots.kept(session)
    await roots.managers.privacy.revoke_key(roots.ctx, session)
    with pytest.raises(KeyRevoked):
        await roots.read(session, erased)
    assert await roots.managers.attachment_store.purge(roots.ctx.org_id, session) == 0
    with pytest.raises(NotFound):
        await roots.read(session, file)
    assert await roots.at_rest() == []


async def test_a_store_with_no_key_service_keeps_no_file(roots: Roots) -> None:
    store = AttachmentStoreSealedImpl(roots.infra.get_buckets(), AttachmentSealNullImpl(), 10)
    session = await roots.session()
    file = Attachment(id=new_id(), name="a.png", media_type="image/png", size=len(PNG), hash="k")
    with pytest.raises(Unavailable):
        await store.keep(roots.ctx, session, file, PNG)
    assert await roots.at_rest() == []
