"""The seal an attachment's bytes take on their way to the object store,
under their session's key, as a tool output's text is sealed on its way
there.

The bytes are sealed under the current version of the session's key, in
the tool outputs' form (`blobs`), bound to the tenant, the session, the
attachment, and the version, so a blob copied to another attachment or
another session opens nothing. Once the version is destroyed, the blob is
noise, and the step's placeholder stays. A session that keeps no content at
rest has its file sealed the same way, and held in the runtime's memory
instead of the store, so revoking its key erases it there too."""

from uuid import UUID

from acme.om.context import TenantContext
from acme.om.privacy.impl.blobs import VERSION_BYTES, blob_version, open_blob, seal_blob
from acme.om.privacy.keys import AgentSessionKeysInterface
from acme.om.privacy.storage import PrivacyStorageInterface
from acme.om.privacy.types.agent_session_privacy import StorageMode
from acme.om.tools.seal import AttachmentSealInterface, SealedAttachment


def bound_to(org_id: UUID, agent_session_id: UUID, attachment_id: UUID, version: int) -> bytes:
    """What a sealed attachment is bound to: the tenant, the session, the
    attachment, and the version of the key."""
    return (
        b"attachment content"
        + org_id.bytes
        + agent_session_id.bytes
        + attachment_id.bytes
        + version.to_bytes(VERSION_BYTES, "big")
    )


class AttachmentSealKeysImpl(AttachmentSealInterface):
    def __init__(self, keys: AgentSessionKeysInterface, policies: PrivacyStorageInterface) -> None:
        self._keys = keys
        self._policies = policies

    async def seal(
        self, ctx: TenantContext, agent_session_id: UUID, attachment_id: UUID, data: bytes
    ) -> SealedAttachment:
        record = await self._policies.read_privacy(ctx.org_id, agent_session_id)
        at_rest = record is None or record.policy.mode is not StorageMode.MEMORY_ONLY
        current = await self._keys.current(ctx.org_id, agent_session_id)
        blob = seal_blob(
            current,
            data,
            lambda version: bound_to(ctx.org_id, agent_session_id, attachment_id, version),
        )
        return SealedAttachment(blob=blob, at_rest=at_rest)

    async def open(
        self, ctx: TenantContext, agent_session_id: UUID, attachment_id: UUID, sealed: bytes
    ) -> bytes | None:
        what = f"attachment {attachment_id}"
        version = blob_version(sealed, what)
        keys = await self._keys.opened(ctx.org_id, agent_session_id, {version})
        key = keys.get(version)
        if key is None:
            return None
        return open_blob(
            key,
            sealed,
            lambda version: bound_to(ctx.org_id, agent_session_id, attachment_id, version),
            what,
        )
