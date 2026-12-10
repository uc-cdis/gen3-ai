"""
Database connectivity and request-scoped data access for Model Repo.

The connection pool is application-scoped, while :class:`DataAccessLayer`
instances are request-scoped.  Route handlers use meaningful DAL operations;
they do not acquire connections or manage database transactions themselves.
"""

import hashlib

# The DAL methods are intentionally thin typed adapters over existing database operations.
# ruff: noqa: D102
from uuid import UUID

import asyncpg
from fastapi import HTTPException, Request

from gen3_ai_model_repo.config import (
    DB_CONNECTION_STRING,
    PGDATABASE,
    PGHOST,
    PGPASSWORD,
    PGPOOL_MAX_SIZE,
    PGPOOL_MIN_SIZE,
    PGPORT,
    PGUSER,
    logging,
)

db_pool = None


async def connect_db():
    """
    Create asyncpg connection pool.
    """

    global db_pool

    logging.info("Connecting to PostgreSQL")

    connection_uri = str(DB_CONNECTION_STRING) if DB_CONNECTION_STRING else ""

    if connection_uri:
        db_pool = await asyncpg.create_pool(
            dsn=connection_uri,
            min_size=PGPOOL_MIN_SIZE,
            max_size=PGPOOL_MAX_SIZE,
        )
    else:
        db_pool = await asyncpg.create_pool(
            user=PGUSER,
            password=PGPASSWORD,
            database=PGDATABASE,
            host=PGHOST,
            port=PGPORT,
            min_size=PGPOOL_MIN_SIZE,
            max_size=PGPOOL_MAX_SIZE,
        )

    logging.info("PostgreSQL connection pool initialized")


async def close_db():
    """
    Close asyncpg connection pool.
    """

    global db_pool

    if db_pool:
        logging.info("Closing PostgreSQL connection pool")

        await db_pool.close()
        db_pool = None


async def get_db_pool():
    """
    Return initialized database connection pool.

    Returns:
        asyncpg.Pool: The initialized database connection pool.
    """

    global db_pool

    if db_pool is None:
        await connect_db()

    return db_pool


class DataAccessLayer:
    """Perform Model Repo database operations using the shared pool."""

    def __init__(self, pool: asyncpg.Pool):
        """
        Bind a request-scoped DAL to the application pool.

        Args:
            pool (asyncpg.Pool): Application-scoped PostgreSQL connection pool.
        """
        self.pool = pool

    async def model_exists(self, namespace: str, repo: str):
        """
        Return whether a repository exists.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
        Returns:
            bool: Whether the repository exists.
        """
        from gen3_ai_model_repo.database.repo_metadata import model_exists

        return await model_exists(namespace, repo)

    async def create_model_with_initial_revision(self, namespace: str, repo: str):
        """
        Create a repository and its initial revision.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
        Returns:
            RepositoryMetadataModel: The created repository metadata.
        """
        from gen3_ai_model_repo.database.repo_metadata import create_model_with_initial_revision

        return await create_model_with_initial_revision(namespace, repo)

    async def delete_model_metadata(self, namespace: str, repo: str):
        """
        Delete repository metadata.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
        Returns:
            bool: Whether repository metadata was deleted.
        """
        from gen3_ai_model_repo.database.repo_metadata import delete_model_metadata

        return await delete_model_metadata(namespace, repo)

    async def get_model_metadata(self, namespace: str, repo: str):
        """
        Load repository metadata.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
        Returns:
            RepositoryMetadataModel | None: Metadata, if the repository exists.
        """
        from gen3_ai_model_repo.database.repo_metadata import get_model_metadata

        return await get_model_metadata(namespace, repo)

    async def list_models(self, **kwargs):
        """
        List repositories using the metadata query filters.

        Args:
            **kwargs (Any): Keyword filters accepted by the metadata query.
        Returns:
            list[RepositoryMetadataModel]: Repositories matching the supplied filters.
        """
        from gen3_ai_model_repo.database.repo_metadata import list_models

        return await list_models(**kwargs)

    async def get_revision(self, namespace: str, repo: str, revision: str):
        """
        Load one repository revision.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision (str): Revision name or commit identifier.
        Returns:
            asyncpg.Record | None: The revision, if it exists.
        """
        from gen3_ai_model_repo.database.revisions import get_revision

        return await get_revision(namespace, repo, revision)

    async def delete_revision(self, namespace: str, repo: str, revision: str):
        """
        Delete one repository revision.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision (str): Revision name to delete.
        Returns:
            bool: Whether the revision was deleted.
        """
        from gen3_ai_model_repo.database.revisions import delete_revision

        return await delete_revision(namespace, repo, revision)

    async def list_files_in_revision(self, *args, **kwargs):
        """
        List files tracked by a revision.

        Args:
            *args (Any): Positional file-query arguments.
            **kwargs (Any): Keyword file-query arguments.
        Returns:
            list[dict]: File records tracked by the revision.
        """
        from gen3_ai_model_repo.database.file_tracking import list_files_in_revision

        return await list_files_in_revision(*args, **kwargs)

    async def get_file_record(self, *args, **kwargs):
        """
        Load one tracked file record.

        Args:
            *args (Any): Positional file-lookup arguments.
            **kwargs (Any): Keyword file-lookup arguments.
        Returns:
            asyncpg.Record | None: The file record, if it exists.
        """
        from gen3_ai_model_repo.database.file_tracking import get_file_record

        return await get_file_record(*args, **kwargs)

    async def delete_files_for_revision(self, namespace: str, repo: str, revision: str):
        """
        Delete file rows belonging to a revision.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision (str): Revision name whose files are deleted.
        Returns:
            int: Number of file rows deleted.
        """
        from gen3_ai_model_repo.database.file_tracking import delete_files_for_revision

        return await delete_files_for_revision(namespace, repo, revision)

    async def get_storage_keys_for_revision(self, namespace: str, repo: str, revision: str):
        """
        Return storage keys referenced by a revision.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision (str): Revision whose keys are queried.
        Returns:
            list[str]: Storage keys referenced by the revision.
        """
        from gen3_ai_model_repo.database.file_tracking import get_storage_keys_for_revision

        return await get_storage_keys_for_revision(namespace, repo, revision)

    async def get_storage_keys_for_repository(self, namespace: str, repo: str):
        """
        Return storage keys referenced by a repository.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
        Returns:
            list[str]: Storage keys referenced by the repository.
        """
        from gen3_ai_model_repo.database.file_tracking import get_storage_keys_for_repository

        return await get_storage_keys_for_repository(namespace, repo)

    async def storage_key_is_referenced(self, object_key: str):
        """
        Return whether a storage object is still referenced.

        Args:
            object_key (str): Storage key to check.
        Returns:
            bool: Whether at least one file row references the key.
        """
        from gen3_ai_model_repo.database.file_tracking import storage_key_is_referenced

        return await storage_key_is_referenced(object_key)

    async def get_active_intent_by_checksum(self, namespace: str, repo: str, revision: str, checksum: str):
        """
        Load an active upload intent by checksum.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision (str): Target revision name.
            checksum (str): SHA-256 checksum of the object.
        Returns:
            asyncpg.Record | None: The active intent, if one exists.
        """
        from gen3_ai_model_repo.database.upload_intents import get_active_intent_by_checksum

        return await get_active_intent_by_checksum(namespace, repo, revision, checksum)

    async def get_upload_intents(self, intent_ids, namespace: str, repo: str, revision: str):
        """
        Load upload intents for a commit.

        Args:
            intent_ids (Sequence[UUID]): Intent identifiers supplied by the client.
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision (str): Target revision name.
        Returns:
            list[asyncpg.Record]: Upload intents matching the identifiers.
        """
        from gen3_ai_model_repo.database.upload_intents import get_upload_intents

        return await get_upload_intents(intent_ids, namespace, repo, revision)

    async def reserve_upload(self, *args, **kwargs):
        """
        Reserve an LFS upload through the DAL.

        Args:
            *args (Any): Positional reservation arguments.
            **kwargs (Any): Keyword reservation arguments.
        Returns:
            asyncpg.Record: The reserved upload intent.
        """
        from gen3_ai_model_repo.database.upload_intents import reserve_upload

        return await reserve_upload(*args, **kwargs)

    async def check_connection(self) -> None:
        """Verify that PostgreSQL accepts a query."""
        async with self.pool.acquire() as conn:
            await conn.execute("SELECT 1")

    async def get_lfs_upload_intent(self, intent_id, namespace: str, repo: str):
        """
        Load an active LFS upload intent for the addressed repository.

        Args:
            intent_id (UUID): Intent identifier supplied by the client.
            namespace (str): Repository namespace.
            repo (str): Repository name.

        Returns:
            asyncpg.Record | None: Active intent metadata, if present.
        """
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(
                """SELECT object_key, reserved_bytes, checksum_sha256
                   FROM model_upload_intents
                   WHERE id=$1 AND namespace=$2 AND repo=$3
                     AND completed_at IS NULL AND expires_at > NOW()""",
                intent_id,
                namespace,
                repo,
            )

    async def create_multipart_revision(
        self,
        namespace: str,
        repo: str,
        revision_name: str,
        records: list[tuple],
        create_repository=None,
    ) -> None:
        """
        Persist a multipart repository and all files in one transaction.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision_name (str): New revision name.
            records (list[tuple]): File records containing path, size, hashes,
                storage key, and content type.
            create_repository (Callable | None): Internal repository initializer,
                retained as a seam for service-level tests.

        Raises:
            ValueError: If the repository already exists.
        """
        revision_hash = hashlib.sha256(f"{namespace}/{repo}:{revision_name}".encode()).hexdigest()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if create_repository is not None:
                    model_id, revision_id = await create_repository(conn, namespace, repo, revision_name)
                else:
                    exists = await (
                        await conn.prepare("SELECT 1 FROM models WHERE namespace=$1 AND model_name=$2")
                    ).fetchval(namespace, repo)
                    if exists:
                        raise ValueError(f"Repository {namespace}/{repo} already exists")
                    model = await (
                        await conn.prepare(
                            """INSERT INTO models (namespace, model_name, description, tags)
                           VALUES ($1,$2,$3,$4) RETURNING id"""
                        )
                    ).fetchrow(namespace, repo, None, [])
                    revision = await (
                        await conn.prepare(
                            """INSERT INTO model_revisions
                           (model_id, revision_name, revision_identifier, etag)
                           VALUES ($1,$2,$3,$4) RETURNING id"""
                        )
                    ).fetchrow(model["id"], revision_name, revision_hash, revision_hash[:32])
                    revision_id = revision["id"]
                for path, object_key, file_sha, etag, size, content_type in records:
                    stmt = await conn.prepare(
                        """INSERT INTO model_files
                           (revision_id, file_path, file_size, content_sha, content_etag, s3_key, file_type)
                           VALUES ($1,$2,$3,$4,$5,$6,$7)""",
                    )
                    await stmt.fetch(revision_id, path, size, file_sha, etag, object_key, content_type)

    async def complete_direct_upload(
        self,
        namespace: str,
        repo: str,
        revision_name: str,
        intent_ids: list[UUID],
        file_records: list[tuple[str, str, dict]],
        revision_identifier: str | None,
        etag: str | None,
    ) -> dict:
        """
        Atomically recheck intents and complete a direct upload revision.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision_name (str): Revision receiving the files.
            intent_ids (list[UUID]): Upload intents to lock and complete.
            file_records (list[tuple[str, str, dict]]): Validated file path,
                object key, and storage metadata tuples.
            revision_identifier (str | None): Requested or derived revision ID.
            etag (str | None): Optional revision ETag.

        Returns:
            dict: Persisted revision fields.

        Raises:
            HTTPException: If intents changed or the repository does not exist.
        """
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                locked = await conn.fetch(
                    """SELECT id, file_name, object_key, checksum_sha256, reserved_bytes
                       FROM model_upload_intents
                       WHERE id=ANY($1::uuid[]) AND completed_at IS NULL AND expires_at > NOW()
                       FOR UPDATE""",
                    intent_ids,
                )
                metadata_by_key = {item[1]: item[2] for item in file_records}
                if len(locked) != len(intent_ids) or any(
                    row["checksum_sha256"]
                    != (metadata_by_key.get(row["object_key"], {}).get("checksum_sha256") or "").lower()
                    or int(metadata_by_key.get(row["object_key"], {}).get("size") or 0) > int(row["reserved_bytes"])
                    for row in locked
                ):
                    raise HTTPException(
                        status_code=409, detail="Upload intents changed or stored objects exceed their reservations"
                    )
                model = await conn.fetchrow(
                    "SELECT id FROM models WHERE namespace=$1 AND model_name=$2 FOR UPDATE", namespace, repo
                )
                if not model:
                    raise HTTPException(status_code=404, detail="Repository not found")
                revision = await conn.fetchrow(
                    """INSERT INTO model_revisions (model_id, revision_name, revision_identifier, etag)
                       VALUES ($1,$2,$3,$4)
                       ON CONFLICT (model_id, revision_name) DO UPDATE SET
                         revision_identifier=EXCLUDED.revision_identifier, etag=EXCLUDED.etag
                       RETURNING id, revision_name, revision_identifier, etag""",
                    model["id"],
                    revision_name,
                    revision_identifier,
                    etag,
                )
                file_stmt = await conn.prepare(
                    """INSERT INTO model_files
                       (revision_id,file_path,file_size,content_sha,content_etag,s3_key)
                       VALUES ($1,$2,$3,$4,$5,$6)
                       ON CONFLICT (revision_id,file_path) DO UPDATE SET
                         file_size=EXCLUDED.file_size, content_sha=EXCLUDED.content_sha,
                         content_etag=EXCLUDED.content_etag, s3_key=EXCLUDED.s3_key"""
                )
                for file_path, object_key, metadata in file_records:
                    await file_stmt.fetch(
                        revision["id"],
                        file_path,
                        int(metadata["size"]),
                        metadata["checksum_sha256"],
                        metadata.get("etag"),
                        object_key,
                    )
                intent_stmt = await conn.prepare(
                    "UPDATE model_upload_intents SET completed_at=NOW() WHERE id=ANY($1::uuid[])"
                )
                await intent_stmt.fetch(intent_ids)
                return dict(revision)

    async def commit_huggingface_revision(
        self,
        namespace: str,
        repo: str,
        revision_name: str,
        staged: list[tuple[str, str, int, str]],
        deletes: list[tuple[str, bool]],
        lfs_intent_ids: list[UUID],
    ) -> tuple[str, list[str]]:
        """
        Atomically apply staged regular/LFS files and deletions.

        Args:
            namespace (str): Repository namespace.
            repo (str): Repository name.
            revision_name (str): Target revision.
            staged (list[tuple]): Path, object key, byte size, and content SHA tuples.
            deletes (list[tuple]): Paths and folder-deletion flags.
            lfs_intent_ids (list[UUID]): LFS intents completed by this commit.

        Returns:
            tuple[str, list[str]]: Commit OID and replaced/deleted storage keys.

        Raises:
            HTTPException: If the repository does not exist.
        """
        old_keys: list[str] = []
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                model = await conn.fetchrow(
                    "SELECT id FROM models WHERE namespace=$1 AND model_name=$2 FOR UPDATE", namespace, repo
                )
                if not model:
                    raise HTTPException(status_code=404, detail="Repository not found")
                revision = await conn.fetchrow(
                    "SELECT id FROM model_revisions WHERE model_id=$1 AND revision_name=$2 FOR UPDATE",
                    model["id"],
                    revision_name,
                )
                if not revision:
                    revision = await conn.fetchrow(
                        """INSERT INTO model_revisions (model_id, revision_name, revision_identifier, etag)
                           VALUES ($1,$2,$3,$4) RETURNING id""",
                        model["id"],
                        revision_name,
                        hashlib.sha256(b"").hexdigest(),
                        None,
                    )
                upsert = await conn.prepare(
                    """INSERT INTO model_files (revision_id,file_path,file_size,content_sha,s3_key)
                       VALUES ($1,$2,$3,$4,$5)
                       ON CONFLICT (revision_id,file_path) DO UPDATE SET
                         file_size=EXCLUDED.file_size, content_sha=EXCLUDED.content_sha,
                         s3_key=EXCLUDED.s3_key, updated_at=NOW()"""
                )
                for path, object_key, size, sha in staged:
                    old = await conn.fetchval(
                        "SELECT s3_key FROM model_files WHERE revision_id=$1 AND file_path=$2",
                        revision["id"],
                        path,
                    )
                    if old:
                        old_keys.append(old)
                    await upsert.fetch(revision["id"], path, size, sha, object_key)
                for path, is_folder in deletes:
                    pattern = path.rstrip("/") + "/%" if is_folder else None
                    rows = await conn.fetch(
                        "SELECT s3_key FROM model_files WHERE revision_id=$1 AND (file_path=$2 OR ($3::text IS NOT NULL AND file_path LIKE $3))",
                        revision["id"],
                        path,
                        pattern,
                    )
                    old_keys.extend(row["s3_key"] for row in rows)
                    delete_stmt = await conn.prepare(
                        "DELETE FROM model_files WHERE revision_id=$1 AND (file_path=$2 OR ($3::text IS NOT NULL AND file_path LIKE $3))"
                    )
                    await delete_stmt.fetch(revision["id"], path, pattern)
                # Hash the complete resulting tree, not only this request's additions.
                # Length-prefixing makes path/SHA boundaries unambiguous and sorting
                # makes identical trees produce stable identifiers.
                tree_rows = await conn.fetch(
                    "SELECT file_path, content_sha FROM model_files WHERE revision_id=$1 ORDER BY file_path",
                    revision["id"],
                )
                tree_digest = hashlib.sha256()
                for row in tree_rows:
                    path_bytes = row["file_path"].encode()
                    sha_bytes = row["content_sha"].encode()
                    tree_digest.update(len(path_bytes).to_bytes(8, "big"))
                    tree_digest.update(path_bytes)
                    tree_digest.update(len(sha_bytes).to_bytes(8, "big"))
                    tree_digest.update(sha_bytes)
                commit_oid = tree_digest.hexdigest()
                revision_stmt = await conn.prepare(
                    "UPDATE model_revisions SET revision_identifier=$1, updated_at=NOW() WHERE id=$2"
                )
                await revision_stmt.fetch(commit_oid, revision["id"])
                if lfs_intent_ids:
                    intent_stmt = await conn.prepare(
                        "UPDATE model_upload_intents SET completed_at=NOW() WHERE id=ANY($1::uuid[])"
                    )
                    await intent_stmt.fetch(lfs_intent_ids)
        return commit_oid, old_keys


async def create_model_and_initial_revision(conn, namespace: str, repo: str, revision_name: str) -> tuple[int, int]:
    """
    Create a repository and its initial revision inside the caller's transaction.

    Args:
        conn (asyncpg.Connection): Transaction-bound connection owned by the DAL.
        namespace (str): Repository namespace.
        repo (str): Repository name.
        revision_name (str): Initial revision name.

    Returns:
        tuple[int, int]: Model and revision identifiers.

    Raises:
        ValueError: If the repository already exists.
    """
    exists = await (await conn.prepare("SELECT 1 FROM models WHERE namespace=$1 AND model_name=$2")).fetchval(
        namespace, repo
    )
    if exists:
        raise ValueError(f"Repository {namespace}/{repo} already exists")
    await (
        await conn.prepare("INSERT INTO models (namespace, model_name, description, tags) VALUES ($1,$2,$3,$4)")
    ).fetch(namespace, repo, None, [])
    model_id = await (await conn.prepare("SELECT id FROM models WHERE namespace=$1 AND model_name=$2")).fetchval(
        namespace, repo
    )
    revision_hash = hashlib.sha256(f"{namespace}/{repo}:{revision_name}".encode()).hexdigest()
    await (
        await conn.prepare(
            "INSERT INTO model_revisions (model_id, revision_name, revision_identifier, etag) VALUES ($1,$2,$3,$4)"
        )
    ).fetch(model_id, revision_name, revision_hash, revision_hash[:32])
    revision_id = await (
        await conn.prepare("SELECT id FROM model_revisions WHERE model_id=$1 AND revision_name=$2")
    ).fetchval(model_id, revision_name)
    return model_id, revision_id


async def get_lfs_upload_intent(intent_id: UUID, namespace: str, repo: str, pool_factory=get_db_pool):
    """
    Load an active LFS intent through the application DAL boundary.

    Args:
        intent_id (UUID): Intent identifier.
        namespace (str): Repository namespace.
        repo (str): Repository name.
        pool_factory (Callable): Async pool factory used by the service boundary.

    Returns:
        asyncpg.Record | None: Active intent metadata, if present.
    """
    return await DataAccessLayer(await pool_factory()).get_lfs_upload_intent(intent_id, namespace, repo)


async def get_model_repo_dal(pool_factory=get_db_pool) -> DataAccessLayer:
    """
    Return a DAL for trusted internal operations.

    Args:
        pool_factory (Callable): Async factory returning the PostgreSQL pool.
    Returns:
        DataAccessLayer: DAL backed by the application pool.
    """
    return DataAccessLayer(await pool_factory())


async def get_data_access_layer(request: Request) -> DataAccessLayer:
    """
    Provide a request-scoped DAL backed by the shared pool.

    Args:
        request (Request): Incoming request; accepted for FastAPI dependency scope.

    Returns:
        DataAccessLayer: Request-scoped database interface.
    """
    del request
    return DataAccessLayer(await get_db_pool())
