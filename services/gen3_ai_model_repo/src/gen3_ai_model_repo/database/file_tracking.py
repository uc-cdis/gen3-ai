"""
File tracking database operations.

Handles file metadata tracking within model revisions, including
adding, retrieving, and listing files associated with revisions.
"""

from gen3_ai_model_repo.database.db import get_db_pool


async def get_storage_keys_for_repository(namespace: str, model_name: str) -> list[str]:
    """
    Return distinct storage keys referenced by every repository revision.

    Args:
        namespace (str): Namespace used by this operation.
        model_name (str): Model name used by this operation.

    Returns:
        list[str]: Distinct storage keys referenced by the repository.
    """
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT DISTINCT mf.s3_key FROM model_files mf
               JOIN model_revisions mr ON mr.id = mf.revision_id
               JOIN models m ON m.id = mr.model_id
               WHERE m.namespace=$1 AND m.model_name=$2 AND mf.s3_key IS NOT NULL""",
            namespace,
            model_name,
        )
    return [row["s3_key"] for row in rows]


async def get_storage_keys_for_revision(namespace: str, model_name: str, revision_name: str) -> list[str]:
    """
    Return storage keys referenced by one revision.

    Args:
        namespace (str): Namespace used by this operation.
        model_name (str): Model name used by this operation.
        revision_name (str): Revision name used by this operation.

    Returns:
        list[str]: Storage keys referenced by the revision.
    """
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT DISTINCT mf.s3_key FROM model_files mf
               JOIN model_revisions mr ON mr.id = mf.revision_id
               JOIN models m ON m.id = mr.model_id
               WHERE m.namespace=$1 AND m.model_name=$2 AND mr.revision_name=$3
                 AND mf.s3_key IS NOT NULL""",
            namespace,
            model_name,
            revision_name,
        )
    return [row["s3_key"] for row in rows]


async def storage_key_is_referenced(object_key: str) -> bool:
    """
    Return whether any remaining database record references an object key.

    Args:
        object_key (str): Object key used by this operation.

    Returns:
        bool: Whether the storage key is still referenced.
    """
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return bool(await conn.fetchval("SELECT 1 FROM model_files WHERE s3_key=$1 LIMIT 1", object_key))


async def track_file(
    namespace: str,
    model_name: str,
    revision_name: str,
    file_path: str,
    file_size: int,
    content_sha: str | None,
    content_etag: str | None = None,
    s3_key: str | None = None,
) -> bool:
    """
    Track a file in a revision.

    Adds or updates a file record in the database for a specific revision.
    If the file already exists in the revision, it will be updated.

    Args:
        namespace (str): The namespace/organization for the repository.
        model_name (str): The name of the model.
        revision_name (str): The name of the revision containing the file.
        file_path (str): The path to the file within the revision.
        file_size (int): The size of the file in bytes.
        content_sha (str | None): The content hash, if supplied by storage.
        content_etag (str | None): Optional ETag for the file.
        s3_key (str | None): Optional S3 key for the file.

    Returns:
        True if the file was successfully tracked, False otherwise.
    """
    pool = await get_db_pool()

    async with pool.acquire() as conn:
        # Get model ID
        model_stmt = await conn.prepare(
            """
            SELECT id FROM models
            WHERE namespace = $1 AND model_name = $2;
            """
        )
        model_row = await model_stmt.fetchrow(namespace, model_name)

        if not model_row:
            return False

        model_id = model_row["id"]

        # Get revision ID
        revision_stmt = await conn.prepare(
            """
            SELECT id FROM model_revisions
            WHERE model_id = $1 AND revision_name = $2;
            """
        )
        revision_row = await revision_stmt.fetchrow(model_id, revision_name)

        if not revision_row:
            return False

        revision_id = revision_row["id"]

        # Insert or update file record
        stmt = await conn.prepare(
            """
            INSERT INTO model_files (revision_id, file_path, file_size, content_sha, content_etag, s3_key)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (revision_id, file_path)
            DO UPDATE SET
                file_size = EXCLUDED.file_size,
                content_sha = EXCLUDED.content_sha,
                content_etag = EXCLUDED.content_etag,
                s3_key = EXCLUDED.s3_key;
            """
        )
        await stmt.fetch(revision_id, file_path, file_size, content_sha, content_etag, s3_key)

    return True


async def list_files_in_revision(
    namespace: str,
    model_name: str,
    revision_name: str = "main",
) -> list[dict]:
    """
    List all files in a specific revision.

    Retrieves metadata for all files in a given revision, ordered by file path.

    Args:
        namespace (str): The namespace/organization for the repository.
        model_name (str): The name of the model.
        revision_name (str): The name of the revision (default: "main").

    Returns:
        A list of dictionaries containing file metadata (path, size, oid, etag, type, created_at),
        or an empty list if the repository or revision doesn't exist.
    """
    pool = await get_db_pool()

    async with pool.acquire() as conn:
        model_stmt = await conn.prepare(
            """
            SELECT id FROM models
            WHERE namespace = $1 AND model_name = $2;
            """
        )
        model_row = await model_stmt.fetchrow(namespace, model_name)

        if not model_row:
            return []

        model_id = model_row["id"]

        revision_stmt = await conn.prepare(
            """
            SELECT id FROM model_revisions
            WHERE model_id = $1 AND revision_name = $2;
            """
        )
        revision_row = await revision_stmt.fetchrow(model_id, revision_name)

        if not revision_row:
            return []

        revision_id = revision_row["id"]

        stmt = await conn.prepare(
            """
            SELECT file_path, file_size, content_sha, content_etag, created_at
            FROM model_files
            WHERE revision_id = $1
            ORDER BY file_path;
            """
        )
        file_rows = await stmt.fetch(revision_id)

    return [
        {
            "path": row["file_path"],
            "size": row["file_size"],
            "oid": row["content_sha"],
            "etag": row["content_etag"],
            "type": "file",
            "created_at": row["created_at"],
        }
        for row in file_rows
    ]


async def get_file_record(
    namespace: str,
    model_name: str,
    revision_name: str,
    file_path: str,
) -> dict | None:
    """
    Return the metadata record for a single file in a revision, if present.

    Args:
        namespace (str): Namespace used by this operation.
        model_name (str): Model name used by this operation.
        revision_name (str): Revision name used by this operation.
        file_path (str): File path used by this operation.

    Returns:
        dict | None: The file record, if one exists.
    """
    pool = await get_db_pool()

    async with pool.acquire() as conn:
        stmt = await conn.prepare(
            """
            SELECT mf.file_path, mf.file_size, mf.content_sha, mf.content_etag,
                   mr.revision_identifier AS revision_sha, mr.etag AS revision_etag, mf.s3_key
            FROM model_files mf
            JOIN model_revisions mr ON mr.id = mf.revision_id
            JOIN models repo ON repo.id = mr.model_id
            WHERE repo.namespace = $1
              AND repo.model_name = $2
              AND (mr.revision_name = $3 OR mr.revision_identifier = $3)
              AND mf.file_path = $4;
            """
        )
        row = await stmt.fetchrow(namespace, model_name, revision_name, file_path)

    if row is None:
        return None

    return {
        "path": row["file_path"],
        "size": row["file_size"],
        "sha": row["revision_sha"],
        # HF uses X-Linked-Etag as the blob-cache identity. Provider ETags
        # are not guaranteed to be content identities (notably for multipart
        # S3 uploads), so use the persisted SHA-256 unconditionally.
        "etag": row["content_sha"],
        "content_sha": row["content_sha"],
        "object_key": row["s3_key"],
        "s3_key": row["s3_key"],
    }


async def delete_file(
    namespace: str,
    model_name: str,
    revision_name: str,
    file_path: str,
) -> bool:
    """
        Delete a file record from a specific revision.

        Args:
        namespace (str): Namespace used by this operation.
        model_name (str): Model name used by this operation.
        revision_name (str): Revision name used by this operation.
        file_path (str): File path used by this operation.

    Returns:
            bool: True if the file was successfully deleted, False otherwise.
    """
    pool = await get_db_pool()
    assert pool is not None, "Database pool is not initialized"
    async with pool.acquire() as conn:
        stmt = await conn.prepare(
            """
            DELETE FROM model_files
            WHERE id IN (
                SELECT mf.id
                FROM model_files mf
                JOIN model_revisions mr ON mr.id = mf.revision_id
                                JOIN models repo ON repo.id = mr.model_id
                WHERE repo.namespace = $1
                                    AND repo.model_name = $2
                  AND mr.revision_name = $3
                  AND mf.file_path = $4
            )
            RETURNING 1;
            """
        )
        deleted = await stmt.fetchval(namespace, model_name, revision_name, file_path)
    return deleted is not None


async def delete_files_for_revision(
    namespace: str,
    model_name: str,
    revision_name: str,
) -> bool:
    """
        Delete all file records for a revision.

        Args:
        namespace (str): Namespace used by this operation.
        model_name (str): Model name used by this operation.
        revision_name (str): Revision name used by this operation.

    Returns:
            bool: True if files were successfully deleted, False otherwise.
    """
    pool = await get_db_pool()
    assert pool is not None, "Database pool is not initialized"
    async with pool.acquire() as conn:
        stmt = await conn.prepare(
            """
            DELETE FROM model_files
            WHERE revision_id IN (
                SELECT mr.id
                FROM model_revisions mr
                                JOIN models repo ON repo.id = mr.model_id
                WHERE repo.namespace = $1
                                    AND repo.model_name = $2
                  AND mr.revision_name = $3
            )
            RETURNING 1;
            """
        )
        deleted_rows = await stmt.fetch(namespace, model_name, revision_name)
    return bool(deleted_rows)
