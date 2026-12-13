"""The engine's store of a session's files on the stack: the root wires it
over Postgres and the stack's own `attachments` bucket in MinIO. A file
reads back whole for its session and for no other, the bucket holds it
sealed, a revoked key leaves it noise, a session that keeps no content at
rest puts nothing in the bucket, and a purge takes the session's files
alone."""

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import aioboto3
import pytest

from acme.infra.buckets import Buckets, BucketsInterface
from acme.infra.buckets.s3 import BucketsS3Impl
from acme.infra.impl.local import InfraLocalImpl
from acme.infra.impl.settings import InfraSettings
from acme.om.agent_root import AgentRootOptions
from acme.om.agent_steps.types.content import Attachment
from acme.om.base import new_id
from acme.om.context import AppContext, AppType, RequestContext, TenantContext
from acme.om.exceptions import KeyRevoked, NotFound
from acme.om.privacy.types.agent_session_privacy import StorageMode, StoragePolicy
from acme.om.root import Managers, build_managers
from acme.om.storage.impl.postgres import StoragePostgresImpl
from acme.om.storage.settings import MigrationSettings
from acme.om.tools.impl.attachments import attachment_key, session_prefix

from contracts.agent_session_storage import make_agent_session
from contracts.tools import stand_ins

pytestmark = pytest.mark.integration

APP = AppContext(type=AppType.PORTAL, version="portal@test")
PNG = b"\x89PNG\r\n\x1a\n" + b"a picture of a login form" * 40


class InfraOnMinio(InfraLocalImpl):
    """The local root, with the stack's own buckets."""

    def __init__(self, root: Path, buckets: BucketsInterface) -> None:
        super().__init__(root)
        self.buckets = buckets

    def get_buckets(self) -> BucketsInterface:
        return self.buckets


@pytest.fixture
async def minio() -> AsyncIterator[BucketsS3Impl]:
    """The S3 impl over the stack's MinIO, under the stack's own prefix, so
    a missing `attachments` bucket fails here as it would in the stack."""
    settings = InfraSettings()
    session = aioboto3.Session(
        aws_access_key_id=settings.s3_access_key or "acme",
        aws_secret_access_key=settings.s3_secret_key or "acme-minio-local",
        region_name=settings.aws_region,
    )
    impl = BucketsS3Impl(
        session,
        endpoint_url=settings.s3_endpoint_url or "http://127.0.0.1:59000",
        region=settings.aws_region,
        bucket_prefix=settings.s3_bucket_prefix,
        timeout=timedelta(seconds=30),
    )
    await impl.start()
    try:
        yield impl
    finally:
        await impl.close()


@pytest.fixture
async def storage(
    migration_settings: MigrationSettings, migrated: object
) -> AsyncIterator[StoragePostgresImpl]:
    root = StoragePostgresImpl(
        migration_settings.role_urls(),
        migration_settings.role_pools(),
        system_urls=migration_settings.system_role_urls(),
    )
    yield root
    await root.close()


@pytest.fixture
def managers(storage: StoragePostgresImpl, minio: BucketsS3Impl, tmp_path: Path) -> Managers:
    options = AgentRootOptions(tool_catalog=stand_ins("read_log", "run_tests"))
    return build_managers(storage, InfraOnMinio(tmp_path, minio), agent_root_options=options)


async def an_org(managers: Managers) -> TenantContext:
    slug = f"ajax-{new_id().hex[-8:]}"
    owner, _ = await managers.tenancy.bootstrap(
        RequestContext(request_id=new_id(), app=APP), "Ajax", slug, f"ann-{slug}@x.test", "Ann"
    )
    return owner


async def a_session(managers: Managers, ctx: TenantContext) -> UUID:
    return (await managers.agent_sessions.create_agent_session(ctx, make_agent_session())).id


def a_file(data: bytes = PNG) -> Attachment:
    return Attachment(
        id=new_id(), name="screen.png", media_type="image/png", size=len(data), hash="k:1"
    )


async def test_a_file_on_the_stack_is_sealed_read_for_its_session_alone_and_purged(
    managers: Managers, minio: BucketsS3Impl
) -> None:
    owner = await an_org(managers)
    ours, theirs, quiet = [await a_session(managers, owner) for _ in range(3)]
    store = managers.attachment_store
    file, kept = a_file(), a_file(PNG + b"another")
    await store.keep(owner, ours, file, PNG)
    await store.keep(owner, ours, kept, PNG + b"another")
    mine = a_file()
    await store.keep(owner, theirs, mine, PNG)

    assert await store.read_bytes(owner, ours, file) == PNG
    with pytest.raises(NotFound):
        await store.read_bytes(owner, theirs, file)
    blob = await minio.get(owner.org_id, Buckets.ATTACHMENTS, attachment_key(ours, file.id))
    assert b"login form" not in blob and PNG not in blob, "the bucket holds it sealed"

    policy = StoragePolicy(mode=StorageMode.MEMORY_ONLY, keep_shape=False)
    await managers.privacy.set_policy(owner, quiet, policy)
    await store.keep(owner, quiet, a_file(), PNG)
    assert await minio.list(owner.org_id, Buckets.ATTACHMENTS, session_prefix(quiet), 10) == []

    await managers.privacy.revoke_key(owner, ours)
    with pytest.raises(KeyRevoked):
        await store.read_bytes(owner, ours, file)
    assert await store.purge(owner.org_id, ours) == 2
    assert await minio.list(owner.org_id, Buckets.ATTACHMENTS, session_prefix(ours), 10) == []
    assert await store.read_bytes(owner, theirs, mine) == PNG, "another session's stays"
    assert await store.purge(owner.org_id, theirs) == 1
