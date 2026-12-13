from uuid import UUID

from acme.om.agent_steps.types.content import Attachment
from acme.om.context import TenantContext
from acme.om.exceptions import Unavailable
from acme.om.tools.attachments import (
    AttachmentReaderInterface,
    AttachmentStoreInterface,
    AttachmentText,
)


class AttachmentReaderNullImpl(AttachmentReaderInterface):
    """The reader of a root that wired no attachment store. It is loud: the
    call is refused and says why, never answered as an empty file."""

    async def read_text(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> AttachmentText | None:
        raise Unavailable("no attachment store is wired, so no attachment is read")


class AttachmentStoreNullImpl(AttachmentStoreInterface):
    """The store of a root that wired none. It is loud: a call shows each
    file as the reason it is not shown, and a tool's file is refused with
    that cause, never kept nowhere."""

    async def read_bytes(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> bytes:
        raise Unavailable("no attachment store is wired, so no attachment is read")

    async def keep(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment, data: bytes
    ) -> None:
        raise Unavailable("no attachment store is wired, so no attachment is kept")
