"""A session's attachments, as the engine reaches them: their text, page by
page, which the engine's read tool reads, and their bytes, which a model's
call carries and a tool's file is kept as. An attachment's bytes live in
the tenant's own blob storage, sealed under its session's key like the step
that names it, and turning a file into text (a document's pages, a sheet's
rows) is the adopter's. A root wires its reader and its store here; the
nulls refuse."""

from abc import ABC, abstractmethod
from uuid import UUID

from pydantic import Field

from acme.om.agent_steps.types.content import Attachment
from acme.om.base import OmBase
from acme.om.context import TenantContext


class AttachmentText(OmBase):
    """An attachment's text, page by page. A file with no pages of its own,
    such as plain text, is one page."""

    pages: tuple[str, ...] = Field(min_length=1)


class AttachmentReaderInterface(ABC):
    @abstractmethod
    async def read_text(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> AttachmentText | None:
        """The text of `attachment`, one the session's history holds, opened
        with the session's key and read from the tenant's own store, under
        the session. None when the file holds no text this reader reads,
        such as an image. `KeyRevoked` when the session's key is revoked:
        its content is erased."""
        ...


class AttachmentStoreInterface(ABC):
    @abstractmethod
    async def read_bytes(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment
    ) -> bytes:
        """The bytes of `attachment`, one the session's history holds, read
        from the tenant's own store and opened with the session's key, under
        the session: a file another session holds opens nothing. `NotFound`
        when the session holds no such file; `KeyRevoked` when the session's
        key is revoked: its content is erased."""
        ...

    @abstractmethod
    async def keep(
        self, ctx: TenantContext, agent_session_id: UUID, attachment: Attachment, data: bytes
    ) -> None:
        """`data` kept as the bytes of `attachment`, under the session, sealed
        with the session's key as its steps are: a session that keeps no
        content at rest holds them in memory alone. Keeping the same
        attachment again keeps the same bytes once. `KeyRevoked` when the
        session's key is revoked."""
        ...
