"""The engine's store of a session's files: each file's bytes sealed under its
session's key and kept in its tenant's own bucket, under the session and the
attachment, as a tool output's text is kept. A session that keeps no content
at rest has its files sealed the same way and held in this runtime's memory
alone. Revoking the session's key leaves every file noise, wherever it is,
and the session's purge takes them all."""

from uuid import UUID

from acme.infra.buckets import BlobNotFound, Buckets, BucketsInterface
from acme.infra.exceptions import InfraException
from acme.om.agent_steps.types.content import Attachment
from acme.om.context import TenantContext
from acme.om.exceptions import KeyRevoked, NotFound, Unavailable
from acme.om.tools.attachments import (
    AttachmentReaderInterface,
    AttachmentStoreInterface,
    AttachmentText,
)
from acme.om.tools.seal import AttachmentSealInterface

BUCKET = Buckets.ATTACHMENTS
CONTENT_TYPE = "application/octet-stream"
"""A file's bytes are sealed before they are stored, so the store holds
bytes no reader can take for the file."""


def session_prefix(agent_session_id: UUID) -> str:
    """Where a session's files sit in the bucket, under its tenant."""
    return f"agent-sessions/{agent_session_id}/"


def attachment_key(agent_session_id: UUID, attachment_id: UUID) -> str:
    """A file's key: its session, then its attachment, so a read under
    another session finds nothing."""
    return f"{session_prefix(agent_session_id)}{attachment_id}"


class AttachmentStoreSealedImpl(AttachmentStoreInterface):
    def __init__(
        self, buckets: BucketsInterface, seal: AttachmentSealInterface, purge_batch: int
    ) -> None:
        """`purge_batch` is how many keys one read of a purge lists."""
        self._buckets = buckets
        self._seal = seal
        self._purge_batch = purge_batch
        # The sealed files of sessions that keep no content at rest, by
        # tenant, session, and attachment: held while this runtime lives,
        # and nowhere else; noise once the session's key is revoked.
        self._held: dict[tuple[UUID, UUID, UUID], bytes] = {}

    async def read_bytes(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> bytes:
        sealed = self._held.get((ctx.org_id, agent_session_id, attachment.id))
        if sealed is None:
            key = attachment_key(agent_session_id, attachment.id)
            try:
                sealed = await self._buckets.get(ctx.org_id, BUCKET, key, deadline=ctx.deadline)
            except InfraException as error:
                if error.code != BlobNotFound.code:
                    raise
                raise NotFound(f"attachment {attachment.id} not found") from error
        data = await self._seal.open(ctx, agent_session_id, attachment.id, sealed)
        if data is None:
            raise KeyRevoked(f"the content of attachment {attachment.id} is erased with its key")
        return data

    async def keep(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment, data: bytes
    ) -> None:
        sealed = await self._seal.seal(ctx, agent_session_id, attachment.id, data)
        if not sealed.at_rest:
            self._held[(ctx.org_id, agent_session_id, attachment.id)] = sealed.blob
            return
        await self._buckets.put(
            ctx.org_id,
            BUCKET,
            attachment_key(agent_session_id, attachment.id),
            sealed.blob,
            CONTENT_TYPE,
            deadline=ctx.deadline,
        )

    async def purge(self, org_id: UUID, agent_session_id: UUID) -> int:
        # What this runtime holds goes first, then the store, a page at a time.
        for held in [k for k in self._held if k[:2] == (org_id, agent_session_id)]:
            del self._held[held]
        purged = 0
        prefix = session_prefix(agent_session_id)
        while True:
            keys = await self._buckets.list(org_id, BUCKET, prefix, self._purge_batch)
            for key in keys:
                await self._buckets.delete(org_id, BUCKET, key)
            purged += len(keys)
            if len(keys) < self._purge_batch:
                return purged


class AttachmentReaderNullImpl(AttachmentReaderInterface):
    """The reader of a root that wired none. It is loud: the call is refused
    and says why, never answered as an empty file."""

    async def read_text(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> AttachmentText | None:
        raise Unavailable("no attachment reader is wired, so no attachment's text is read")


class AttachmentStoreNullImpl(AttachmentStoreInterface):
    """The store a root is given in place of the engine's, to keep no file.
    It is loud: a call shows each file as the reason it is not shown, and a
    tool's file is refused with that cause, never kept nowhere. It keeps
    none, so a purge takes none."""

    async def read_bytes(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> bytes:
        raise Unavailable("no attachment store is wired, so no attachment is read")

    async def keep(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment, data: bytes
    ) -> None:
        raise Unavailable("no attachment store is wired, so no attachment is kept")

    async def purge(self, org_id: UUID, agent_session_id: UUID) -> int:
        return 0
