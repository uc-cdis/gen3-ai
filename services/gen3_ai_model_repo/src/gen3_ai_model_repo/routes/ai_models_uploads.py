"""Upload routes for the Gen3 AI model repo service."""
# ruff: noqa: D417

import asyncio
import base64
import hashlib
import json
import tempfile
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request

from gen3_ai_model_repo import config
from gen3_ai_model_repo.auth import AuthorizedRouter, verify_authorization
from gen3_ai_model_repo.config import logging
from gen3_ai_model_repo.database.db import DataAccessLayer, get_data_access_layer
from gen3_ai_model_repo.models.schemas import (
    DirectUploadCompleteRequest,
    RevisionModel,
)
from gen3_ai_model_repo.routes.ai_models_shared import validate_repository_path
from gen3_ai_model_repo.storage.helpers import get_storage_provider
from gen3_ai_model_repo.storage.keys import build_object_key, validate_key_component

ai_models_uploads_router = AuthorizedRouter(
    dependencies=[Depends(verify_authorization), Depends(validate_repository_path)],
    tags=["Models"],
)
# The capability in the URL is the authorization for the PUT itself.  The HF
# basic uploader does not forward action headers or bearer headers on this PUT.
lfs_proxy_router = APIRouter(tags=["Models"])


@ai_models_uploads_router.post(
    "/{namespace}/{repo}.git/info/lfs/objects/batch",
    summary="Negotiate a Hugging Face LFS upload",
    description=(
        "Accept a SHA-256 LFS upload batch request and return basic-transfer "
        "upload and verification actions. Each object is bounded by the service "
        "size and in-flight reservation limits, backed by a durable upload intent, and must pass "
        "checksum and size validation before it can be committed. Only model "
        "repositories and the legacy basic LFS transfer are supported; Xet and "
        "other LFS transfers are not provided."
    ),
    response_description="LFS transfer selection and per-object upload/verify actions.",
)
async def lfs_batch(
    namespace: str, repo: str, request: Request, dal: DataAccessLayer = Depends(get_data_access_layer)
) -> dict:
    """
        Reserve LFS objects and return basic-transfer upload instructions.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name.
        request (Request): LFS batch JSON request containing object OIDs and sizes.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            dict: The negotiated transfer and object actions.

        Raises:
            HTTPException: If the request or object reservation is invalid.
    """
    _validate_request_components(namespace, repo, "main")
    payload = await request.json()
    if payload.get("operation") != "upload" or payload.get("hash_algo") != "sha256":
        raise HTTPException(status_code=422, detail="Only SHA-256 LFS uploads are supported")
    revision = (payload.get("ref") or {}).get("name") or "main"
    objects = payload.get("objects")
    if not isinstance(objects, list) or len(objects) > config.MAX_UPLOAD_FILES:
        raise HTTPException(status_code=422, detail="objects must be a bounded list")
    response_objects = []
    for item in objects:
        oid = item.get("oid") if isinstance(item, dict) else None
        size = item.get("size") if isinstance(item, dict) else None
        if not isinstance(oid, str) or len(oid) != 64 or not isinstance(size, int) or size < 0:
            raise HTTPException(status_code=422, detail="Invalid LFS object")
        if size > config.DIRECT_UPLOAD_MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail="LFS object exceeds maximum size")
        existing = await dal.get_active_intent_by_checksum(namespace, repo, revision, oid)
        if existing:
            object_key = existing["object_key"]
            intent_id = existing["id"]
        else:
            intent_id = uuid4()
            object_key = _build_object_key(namespace, repo, revision, f"lfs/{intent_id}/{oid}")
            await dal.reserve_upload(namespace, repo, revision, oid, object_key, oid, size, intent_id=intent_id)
        upload_url = str(request.base_url).rstrip("/") + f"/api/models/{namespace}/{repo}/lfs/upload/{intent_id}"
        response_objects.append(
            {
                "oid": oid,
                "size": size,
                "actions": {
                    "upload": {
                        "href": upload_url,
                        "header": {
                            "x-amz-sdk-checksum-algorithm": "SHA256",
                            "x-amz-checksum-sha256": base64.b64encode(bytes.fromhex(oid)).decode(),
                        },
                    },
                    "verify": {
                        "href": str(request.base_url).rstrip("/")
                        + f"/api/models/{namespace}/{repo}/lfs/verify/{oid}/{revision}"
                    },
                },
            }
        )
    return {"transfer": "basic", "objects": response_objects}


async def _receive_lfs_object(request: Request, expected_size: int, expected_oid: str):
    """
    Buffer one bounded LFS object before committing it to object storage.

    Returns:
        tempfile.SpooledTemporaryFile: A rewound verified object stream.

    Raises:
        HTTPException: If the object exceeds its reservation or fails verification.
    """
    total = 0
    digest = hashlib.sha256()
    temporary = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    async for chunk in request.stream():
        total += len(chunk)
        if total > expected_size or total > config.DIRECT_UPLOAD_MAX_FILE_BYTES:
            temporary.close()
            raise HTTPException(status_code=413, detail="LFS object exceeds reserved size")
        digest.update(chunk)
        temporary.write(chunk)
    if total != expected_size or digest.hexdigest() != expected_oid:
        temporary.close()
        raise HTTPException(status_code=422, detail="LFS object checksum or size mismatch")
    temporary.seek(0)
    return temporary


@lfs_proxy_router.put(
    "/api/models/{namespace}/{repo}/lfs/upload/{intent_id}",
    include_in_schema=False,
)
async def lfs_upload_object(
    namespace: str,
    repo: str,
    intent_id: UUID,
    request: Request,
    dal: DataAccessLayer = Depends(get_data_access_layer),
) -> dict[str, str]:
    """
        Receive a locally routed LFS basic transfer.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name.
        intent_id (UUID): Reserved upload intent authorizing this object transfer.
        request (Request): Streaming request body containing the LFS object bytes.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            dict[str, str]: Upload status.

        Raises:
            HTTPException: If the intent is missing or the object is invalid.
    """
    intent = await dal.get_lfs_upload_intent(intent_id, namespace, repo)
    if not intent:
        raise HTTPException(status_code=404, detail="LFS upload intent not found")
    temporary = await _receive_lfs_object(request, int(intent["reserved_bytes"]), intent["checksum_sha256"])
    try:
        provider = get_storage_provider()
        try:
            await provider.upload_stream(temporary, intent["object_key"])
        except Exception:
            try:
                await provider.delete_file(intent["object_key"])
            except Exception:
                logging.exception("Failed to clean up failed LFS proxy object")
            raise
    finally:
        temporary.close()
    return {"status": "uploaded"}


@ai_models_uploads_router.post(
    "/api/models/{namespace}/{repo}/lfs/verify/{oid}/{revision}",
    include_in_schema=False,
)
async def lfs_verify_object(
    namespace: str, repo: str, oid: str, revision: str, dal: DataAccessLayer = Depends(get_data_access_layer)
) -> dict[str, str]:
    """
        Verify that a negotiated LFS object exists with the reserved size.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name.
        oid (str): SHA-256 object identifier being verified.
        revision (str): Revision associated with the upload intent.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            dict[str, str]: An empty successful verification response.

        Raises:
            HTTPException: If the intent or stored object is invalid.
    """
    intent = await dal.get_active_intent_by_checksum(namespace, repo, revision, oid)
    if not intent:
        raise HTTPException(status_code=404, detail="LFS upload intent not found")
    metadata = await get_storage_provider().get_file_metadata(intent["object_key"])
    if int(metadata.get("size", -1)) != int(intent["reserved_bytes"]):
        raise HTTPException(status_code=422, detail="Stored LFS object size mismatch")
    return {}


async def complete_upload(
    namespace: str,
    repo: str,
    request: DirectUploadCompleteRequest,
    dal: DataAccessLayer,
) -> RevisionModel:
    """
        Finalize an upload by creating/updating revision and file tracking records.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name.
        request (DirectUploadCompleteRequest): Intent IDs and revision metadata to complete atomically.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            RevisionModel: The created or updated revision model.

        Raises:
            HTTPException: If no uploaded files are found or creation fails.
    """

    _validate_request_components(namespace, repo, request.revision_name)
    provider = get_storage_provider()
    if not request.upload_ids or len(request.upload_ids) > config.DIRECT_UPLOAD_MAX_INTENTS:
        raise HTTPException(status_code=422, detail="upload_ids must contain between 1 and the configured maximum")
    if len(set(request.upload_ids)) != len(request.upload_ids):
        raise HTTPException(status_code=409, detail="upload_ids must be unique")
    try:
        intent_ids = [UUID(value) for value in request.upload_ids]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid upload intent") from exc
    intents = await dal.get_upload_intents(intent_ids, namespace, repo, request.revision_name)
    if len(intents) != len(intent_ids):
        raise HTTPException(status_code=404, detail="One or more upload intents are missing, expired, or completed")
    if len({row["file_name"] for row in intents}) != len(intents):
        raise HTTPException(status_code=409, detail="Upload intents contain duplicate file paths")

    file_records = []
    for row in intents:
        metadata = await provider.get_file_metadata(row["object_key"])
        size = int(metadata.get("size") or 0)
        if size > config.DIRECT_UPLOAD_MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail=f"Uploaded object is too large: {row['file_name']}")
        actual_checksum = (metadata.get("checksum_sha256") or "").lower()
        if actual_checksum != row["checksum_sha256"]:
            raise HTTPException(status_code=400, detail=f"Checksum mismatch for {row['file_name']}")
        file_records.append((row["file_name"], row["object_key"], metadata))

    derived_revision_identifier = request.revision_identifier
    if not derived_revision_identifier:
        checksums = [(file_path, metadata.get("checksum_sha256")) for file_path, _, metadata in file_records]
        if all(checksum for _, checksum in checksums):
            digest = hashlib.sha256()
            for file_path, checksum in sorted(checksums):
                digest.update(f"{file_path}:{checksum}".encode())
            derived_revision_identifier = digest.hexdigest()

    revision = await dal.complete_direct_upload(
        namespace,
        repo,
        request.revision_name,
        intent_ids,
        file_records,
        derived_revision_identifier,
        request.etag or (derived_revision_identifier[:32] if derived_revision_identifier else None),
    )
    return RevisionModel(
        id=str(revision["id"]),
        revision=revision["revision_name"],
        sha=revision["revision_identifier"] or "",
    )


@ai_models_uploads_router.post(
    "/api/models/{namespace}/{repo}/preupload/{revision}",
    summary="Prepare a Hugging Face commit upload",
    description=(
        "Inspect a bounded list of files from a Hugging Face commit request and "
        "select regular or legacy LFS upload mode by file size. The response "
        "contains one upload decision per path; storage limits and total request "
        "limits are enforced. This endpoint does not make files visible; use the "
        "corresponding upload and commit operations. Xet is not supported."
    ),
    response_description="Per-file upload modes and ignore decisions.",
)
async def preupload_huggingface_files(
    namespace: str, repo: str, revision: str, request: Request, dal: DataAccessLayer = Depends(get_data_access_layer)
) -> dict:
    """
        Select regular or LFS upload mode for Hugging Face commit operations.

        Files at or above ``HF_LFS_THRESHOLD_BYTES`` use the durable LFS upload
        flow; smaller files use bounded inline regular uploads. This endpoint
        does not make files visible until the corresponding commit operation.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name.
        revision (str): Target revision name.
        request (Request): JSON commit description containing file paths and sizes.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            dict: Upload modes for each requested file.

        Raises:
            HTTPException: If the revision or request payload is invalid.
    """
    _validate_request_components(namespace, repo, revision)
    payload = await request.json()
    files = payload.get("files")
    if not isinstance(files, list):
        raise HTTPException(status_code=422, detail="files must be a list")
    if len(files) > config.MAX_UPLOAD_FILES:
        raise HTTPException(status_code=413, detail="Too many files in upload")
    total_size = 0
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise HTTPException(status_code=422, detail="Each file must include a path")
        size = item.get("size", 0)
        if not isinstance(size, int) or size < 0:
            raise HTTPException(status_code=422, detail="Each file must include a non-negative size")
        if size > config.DIRECT_UPLOAD_MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail=f"Uploaded object is too large: {item['path']}")
        total_size += size
    if total_size > config.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Total upload size exceeds the maximum allowed size")
    return {
        "files": [
            {
                "path": item["path"],
                "uploadMode": "lfs" if item.get("size", 0) >= config.HF_LFS_THRESHOLD_BYTES else "regular",
                "shouldIgnore": False,
                "oid": None,
            }
            for item in files
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        ]
    }


@ai_models_uploads_router.post(
    "/api/models/{namespace}/{repo}/commit/{revision}",
    summary="Apply a Hugging Face commit",
    description=(
        "Apply newline-delimited JSON file, LFS-file, and deletion operations "
        "atomically to a model revision. Regular uploads use bounded service "
        "storage; files at or above the LFS threshold must reference validated "
        "durable upload intents; "
        "existing repository contents remain unchanged if validation or commit "
        "fails. Repository authorization, quotas, checksums, and size limits "
        "apply. Xet commit operations are not supported."
    ),
    response_description="The committed revision identifier and commit URL.",
)
async def commit_huggingface_files(
    namespace: str, repo: str, revision: str, request: Request, dal: DataAccessLayer = Depends(get_data_access_layer)
) -> dict[str, str | None]:
    """
        Apply regular and LFS Hugging Face commit operations atomically.

        Inline files below ``HF_LFS_THRESHOLD_BYTES`` are decoded and staged;
        larger files must use a validated LFS intent. The resulting revision
        contains the complete resulting file tree, including retained files.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name.
        revision (str): Target revision receiving the commit operations.
        request (Request): Streaming NDJSON commit body.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            dict[str, str | None]: Commit metadata expected by the Hub client.

        Raises:
            HTTPException: If the commit is invalid or uses an unsupported operation.
            CancelledError: If the caller is cancelled during completion.
    """
    _validate_request_components(namespace, repo, revision)
    if not await dal.model_exists(namespace, repo):
        raise HTTPException(status_code=404, detail="Repository not found")

    additions, lfs_additions, deletes = await _parse_commit_operations(request)

    provider = get_storage_provider()
    staged: list[tuple[str, str, bytes, str]] = []
    owned_staged_objects: list[str] = []
    staged_sizes: dict[str, int] = {}
    lfs_intent_ids: list[UUID] = []
    old_keys: list[str] = []
    commit_completed = False
    try:
        # Validate every reusable LFS object before creating any attempt-owned object.
        for path, oid, size in lfs_additions:
            intent = await dal.get_active_intent_by_checksum(namespace, repo, revision, oid)
            if not intent:
                raise HTTPException(status_code=422, detail=f"No active LFS upload for {path}")
            metadata = await provider.get_file_metadata(intent["object_key"])
            if int(metadata.get("size", -1)) != size or size != int(intent["reserved_bytes"]):
                raise HTTPException(status_code=422, detail=f"LFS object size mismatch: {path}")
            if metadata.get("checksum_sha256") and metadata["checksum_sha256"] != oid:
                raise HTTPException(status_code=422, detail=f"LFS object checksum mismatch: {path}")
            staged.append((path, intent["object_key"], b"", oid))
            staged_sizes[path] = size
            lfs_intent_ids.append(intent["id"])
        for path, staged_file, size, sha in additions:
            object_key = _build_object_key(namespace, repo, revision, f"{uuid4()}/{path}")
            owned_staged_objects.append(object_key)
            await provider.upload_stream(staged_file, object_key)
            staged.append((path, object_key, b"", sha))
            staged_sizes[path] = size
        commit_task = asyncio.create_task(
            dal.commit_huggingface_revision(
                namespace,
                repo,
                revision,
                [(path, object_key, staged_sizes[path], sha) for path, object_key, _, sha in staged],
                deletes,
                lfs_intent_ids,
            )
        )
        try:
            commit_oid, old_keys = await asyncio.shield(commit_task)
            commit_completed = True
        except asyncio.CancelledError:
            # The database operation may have committed before cancellation was
            # delivered. Resolve the task before deciding whether objects are safe
            # to delete; never clean objects whose commit outcome is unknown.
            try:
                commit_oid, old_keys = await asyncio.shield(commit_task)
            except BaseException as completion_error:
                commit_task.cancel()
                raise asyncio.CancelledError from completion_error
            else:
                commit_completed = True
                for _, staged_file, _, _ in additions:
                    staged_file.close()
                raise
    except BaseException:
        if commit_completed:
            for _, staged_file, _, _ in additions:
                staged_file.close()
            raise
        await _cleanup_attempt_objects(provider, owned_staged_objects, namespace=namespace, repo=repo)
        for _, staged_file, _, _ in additions:
            try:
                staged_file.close()
            except Exception:
                logging.exception("Failed to close staged commit file", extra={"namespace": namespace, "repo": repo})
        raise

    for object_key in old_keys:
        if not await dal.storage_key_is_referenced(object_key):
            await provider.delete_file(object_key)
    for _, staged_file, _, _ in additions:
        try:
            staged_file.close()
        except Exception:
            logging.exception("Failed to close staged commit file", extra={"namespace": namespace, "repo": repo})
    commit_url = str(request.base_url).rstrip("/") + f"/{namespace}/{repo}/commit/{commit_oid}"
    return {"commitUrl": commit_url, "commitOid": commit_oid, "pullRequestUrl": None}


async def _iter_commit_records(request: Request) -> AsyncIterator[dict]:
    """
    Yield bounded NDJSON commit records without retaining the request body.

    Yields:
        dict: One decoded commit record at a time.

    Raises:
        HTTPException: If the wire body, record, or operation count exceeds its limit,
            or if a record is malformed.
    """
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid Content-Length") from exc
        if declared_length > config.COMMIT_MAX_WIRE_BYTES:
            raise HTTPException(status_code=413, detail="Commit request body exceeds the maximum allowed size")
    pending = bytearray()
    received = 0
    operation_count = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > config.COMMIT_MAX_WIRE_BYTES:
            raise HTTPException(status_code=413, detail="Commit request body exceeds the maximum allowed size")
        pending.extend(chunk)
        if len(pending) > config.COMMIT_MAX_RECORD_BYTES and b"\n" not in pending:
            raise HTTPException(status_code=413, detail="Commit record exceeds the maximum allowed size")
        while b"\n" in pending:
            line, _, remainder = pending.partition(b"\n")
            pending = bytearray(remainder)
            if len(line) > config.COMMIT_MAX_RECORD_BYTES:
                raise HTTPException(status_code=413, detail="Commit record exceeds the maximum allowed size")
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=422, detail="Commit body must be valid NDJSON") from exc
            if not isinstance(record, dict):
                raise HTTPException(status_code=422, detail="Each commit record must be an object")
            if record.get("key") in {"file", "lfsFile", "deletedFile", "deletedFolder"}:
                operation_count += 1
                if operation_count > config.MAX_UPLOAD_FILES:
                    raise HTTPException(status_code=413, detail="Too many files in commit")
            yield record
    if pending:
        if len(pending) > config.COMMIT_MAX_RECORD_BYTES:
            raise HTTPException(status_code=413, detail="Commit record exceeds the maximum allowed size")
        try:
            record = json.loads(pending)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=422, detail="Commit body must be valid NDJSON") from exc
        if not isinstance(record, dict):
            raise HTTPException(status_code=422, detail="Each commit record must be an object")
        if record.get("key") in {"file", "lfsFile", "deletedFile", "deletedFolder"}:
            operation_count += 1
            if operation_count > config.MAX_UPLOAD_FILES:
                raise HTTPException(status_code=413, detail="Too many files in commit")
        yield record


def _build_object_key(namespace: str, repo: str, revision_name: str, filename: str) -> str:
    """
    Build a storage key and translate invalid client input to HTTP 422.

    Returns:
        The validated storage object key.

    Raises:
        HTTPException: If any key component or the filename is invalid.
    """
    try:
        return build_object_key(namespace, repo, revision_name, filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validate_request_components(namespace: str, repo: str, revision_name: str) -> None:
    """
    Validate storage-key components shared by upload operations.

    Raises:
        HTTPException: If any component is invalid.
    """
    try:
        validate_key_component(namespace, "namespace")
        validate_key_component(repo, "repo")
        validate_key_component(revision_name, "revision")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def _parse_commit_operations(request: Request):
    """
    Parse commit operations while owning all inline temporary files.

    Returns:
        tuple: Bounded regular-file metadata, LFS metadata, and deletions.

    Raises:
        HTTPException: If the commit stream or an operation is invalid.
    """
    additions = []
    lfs_additions = []
    deletes = []
    inline_bytes = 0
    try:
        async for record in _iter_commit_records(request):
            if record.get("key") not in {"file", "lfsFile", "deletedFile", "deletedFolder"}:
                continue
            value = record.get("value") or {}
            path = value.get("path")
            if not isinstance(path, str):
                raise HTTPException(status_code=422, detail="Commit operation path is required")
            if record["key"] == "file":
                if value.get("encoding") != "base64":
                    raise HTTPException(status_code=422, detail="Regular commit files must use base64 encoding")
                encoded = value.get("content")
                if not isinstance(encoded, str):
                    raise HTTPException(status_code=422, detail="Invalid base64 commit content")
                try:
                    content = base64.b64decode(encoded, validate=True)
                except (KeyError, ValueError, TypeError) as exc:
                    raise HTTPException(status_code=422, detail="Invalid base64 commit content") from exc
                if len(content) >= config.HF_LFS_THRESHOLD_BYTES:
                    raise HTTPException(status_code=422, detail="Files at or above the LFS threshold must use LFS")
                if len(content) > config.DIRECT_UPLOAD_MAX_FILE_BYTES:
                    raise HTTPException(status_code=413, detail=f"Uploaded object is too large: {path}")
                inline_bytes += len(content)
                if inline_bytes > config.MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413, detail="Total inline commit size exceeds the maximum allowed size"
                    )
                staged_file = tempfile.SpooledTemporaryFile(max_size=config.COMMIT_MAX_RECORD_BYTES, mode="w+b")
                try:
                    staged_file.write(content)
                    staged_file.seek(0)
                    additions.append((path, staged_file, len(content), hashlib.sha256(content).hexdigest()))
                except BaseException:
                    staged_file.close()
                    raise
            elif record["key"] == "lfsFile":
                oid = value.get("oid")
                size = value.get("size")
                if not isinstance(oid, str) or len(oid) != 64 or not isinstance(size, int) or size < 0:
                    raise HTTPException(status_code=422, detail="Invalid LFS commit object")
                lfs_additions.append((path, oid, size))
            else:
                deletes.append((path, record["key"] == "deletedFolder"))
    except BaseException:
        for _, staged_file, _, _ in additions:
            staged_file.close()
        raise
    return additions, lfs_additions, deletes


async def _cleanup_attempt_objects(provider, object_keys: list[str], *, namespace: str, repo: str) -> None:
    """Best-effort cleanup that never replaces the operation's original failure."""
    for object_key in object_keys:
        try:
            await provider.delete_file(object_key)
        except Exception:
            logging.exception(
                "Failed to clean up attempt-owned commit object",
                extra={"namespace": namespace, "repo": repo, "object_key": object_key},
            )
