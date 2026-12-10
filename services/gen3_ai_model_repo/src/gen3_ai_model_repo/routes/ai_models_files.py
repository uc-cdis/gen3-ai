"""File routes for the Gen3 AI model repo service."""
# ruff: noqa: D417

from fastapi import Depends, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from starlette import status

from gen3_ai_model_repo.auth import AuthorizedRouter, verify_authorization
from gen3_ai_model_repo.config import logging
from gen3_ai_model_repo.database.db import DataAccessLayer, get_data_access_layer
from gen3_ai_model_repo.models.schemas import (
    RevisionInfoModel,
    TreeEntryModel,
)
from gen3_ai_model_repo.response import build_file_metadata_headers, build_head_response
from gen3_ai_model_repo.routes.ai_models_shared import serialize_huggingface_siblings, validate_repository_path
from gen3_ai_model_repo.storage.helpers import get_storage_provider

ai_models_files_router = AuthorizedRouter(
    dependencies=[Depends(verify_authorization), Depends(validate_repository_path)],
    tags=["Models"],
)
REVISION_NOT_FOUND_DETAIL = "Revision not found"
FILE_NOT_FOUND_DETAIL = "File not found"


@ai_models_files_router.get(
    "/api/models/{namespace}/{repo}/tree/{rev}",
    response_model=list[TreeEntryModel],
    summary="List repository directory contents",
    description="Return a flat list of entries for the repository. The output matches the structure documented by Hugging Face.",
    responses={
        status.HTTP_200_OK: {"description": "Successfully retrieved directory listing"},
        status.HTTP_404_NOT_FOUND: {"description": "Repository or path not found"},
    },
)
@ai_models_files_router.get(
    "/api/models/{namespace}/{repo}/tree/{rev}/{path:path}",
    response_model=list[TreeEntryModel],
    summary="List repository path contents",
    description="Return a flat list of entries for the specified path in the repository.",
    responses={
        status.HTTP_200_OK: {"description": "Successfully retrieved path listing"},
        status.HTTP_404_NOT_FOUND: {"description": "Repository or path not found"},
    },
)
async def list_repo_tree(
    namespace: str,
    repo: str,
    rev: str,
    path: str = "",
    recursive: bool = Query(False),
    dal: DataAccessLayer = Depends(get_data_access_layer),
) -> list[TreeEntryModel]:
    """
        List repository directory contents at a specific revision.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name within the namespace.
        rev (str): Revision name or commit SHA to enumerate.
        path (str): Optional repository-relative directory or file path.
        recursive (bool): Whether to include descendants below the requested path.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            list[TreeEntryModel]: A list of tree entry models for the directory contents.

        Raises:
            HTTPException: If the repository is not found.
    """
    repo_exists = await dal.model_exists(namespace, repo)
    if not repo_exists:
        raise HTTPException(status_code=404, detail="Repository not found")

    revision = await dal.get_revision(namespace, repo, rev)
    if not revision:
        raise HTTPException(status_code=404, detail=REVISION_NOT_FOUND_DETAIL)

    files = await dal.list_files_in_revision(
        namespace=namespace,
        model_name=repo,
        revision_name=revision["revision"],
    )

    if path:
        prefix = path.rstrip("/") + "/"
        files = [f for f in files if f["path"] == path or f["path"].startswith(prefix)]

    if not recursive:
        prefix = path.rstrip("/") + "/" if path else ""
        immediate: dict[str, dict] = {}
        for file_record in files:
            relative = (
                file_record["path"][len(prefix) :]
                if prefix and file_record["path"].startswith(prefix)
                else file_record["path"]
            )
            if prefix and not file_record["path"].startswith(prefix):
                continue
            first = relative.split("/", 1)[0]
            if "/" in relative:
                immediate.setdefault(first, {"type": "directory", "oid": None, "size": 0, "path": prefix + first})
            else:
                immediate[first] = file_record
        files = list(immediate.values())

    return [TreeEntryModel(type=f["type"], oid=f.get("oid"), size=f["size"], path=f["path"]) for f in files]


@ai_models_files_router.get(
    "/api/models/{namespace}/{repo}/revision/{revision}",
    description="Retrieve metadata for a repository revision.",
)
async def get_model_revision(
    namespace: str, repo: str, revision: str, dal: DataAccessLayer = Depends(get_data_access_layer)
) -> RevisionInfoModel:
    """
    Retrieve Hugging Face-compatible metadata for a named revision.

    Args:
        namespace (str): Repository namespace.
        repo (str): Repository name within the namespace.
        revision (str): Revision name or commit identifier to describe.
        dal (DataAccessLayer): Request-scoped database interface.

    Returns:
        RevisionInfoModel: Metadata, file entries, and siblings for the revision.

    Raises:
        HTTPException: If the revision or repository is not found.
    """
    data = await dal.get_revision(namespace, repo, revision)
    if not data:
        raise HTTPException(status_code=404, detail=REVISION_NOT_FOUND_DETAIL)
    files = await dal.list_files_in_revision(namespace, repo, revision)
    siblings = serialize_huggingface_siblings(files)
    metadata = await dal.get_model_metadata(namespace, repo)
    if not metadata:
        raise HTTPException(status_code=404, detail="Repository not found")
    return RevisionInfoModel(
        id=f"{namespace}/{repo}",
        sha=data["sha"] or "",
        etag=data.get("etag") or data["sha"] or "",
        size=sum(item["size"] for item in files),
        files=[
            TreeEntryModel(type=item["type"], oid=item["oid"], size=item["size"], path=item["path"]) for item in files
        ],
        siblings=siblings,
        metadata=metadata,
    )


@ai_models_files_router.head(
    "/{namespace}/{repo}/resolve/{rev}/{path:path}",
    summary="Get file metadata without downloading",
    description="Retrieve file metadata (size, hash, signed URL) without downloading the full file content.",
    responses={
        status.HTTP_302_FOUND: {"description": "Redirect to signed URL with metadata headers"},
        status.HTTP_404_NOT_FOUND: {"description": "File not found"},
    },
)
async def head_file(
    namespace: str, repo: str, rev: str, path: str, dal: DataAccessLayer = Depends(get_data_access_layer)
):
    """
        Get file metadata without downloading the file content.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name within the namespace.
        rev (str): Revision name or commit SHA containing the file.
        path (str): Repository-relative file path.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            RedirectResponse: A redirect response with file metadata headers.

        Raises:
            HTTPException: If the file is not found.
    """

    file_record = await dal.get_file_record(
        namespace=namespace,
        model_name=repo,
        revision_name=rev,
        file_path=path,
    )

    if not file_record:
        raise HTTPException(
            status_code=404,
            detail=FILE_NOT_FOUND_DETAIL,
        )

    size = file_record["size"]
    commit_hash = file_record["sha"]
    etag = file_record["etag"]

    provider = get_storage_provider()
    local_path = await provider.get_file_path(file_record["object_key"])
    if local_path is not None:
        if not local_path.is_file():
            raise HTTPException(status_code=404, detail=FILE_NOT_FOUND_DETAIL)
        return _local_file_response(local_path, file_record)
    signed_url = await provider.generate_signed_url(file_record["object_key"])

    return build_head_response(commit_hash, etag, size, signed_url)


@ai_models_files_router.get(
    "/{namespace}/{repo}/resolve/{rev}/{path:path}",
    summary="Download model file with redirect",
    description="Retrieve a model file from a specific revision. Returns a redirect to a signed URL for file download.",
    responses={
        status.HTTP_302_FOUND: {"description": "Redirect to signed URL for file download"},
        status.HTTP_404_NOT_FOUND: {"description": "File not found"},
    },
)
async def get_file(
    namespace: str, repo: str, rev: str, path: str, dal: DataAccessLayer = Depends(get_data_access_layer)
):
    """
        Download a model file from a specific revision.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name within the namespace.
        rev (str): Revision name or commit SHA containing the file.
        path (str): Repository-relative file path.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            RedirectResponse: A redirect response with signed URL to download the file.

        Raises:
            HTTPException: If the file is not found.
    """
    logging.info(f"Received request for file: {namespace}/{repo}/{rev}/{path}")
    file_record = await dal.get_file_record(
        namespace=namespace,
        model_name=repo,
        revision_name=rev,
        file_path=path,
    )
    if not file_record:
        raise HTTPException(status_code=404, detail=FILE_NOT_FOUND_DETAIL)

    provider = get_storage_provider()
    local_path = await provider.get_file_path(file_record["object_key"])
    if local_path is not None:
        if not local_path.is_file():
            raise HTTPException(status_code=404, detail=FILE_NOT_FOUND_DETAIL)
        return _local_file_response(local_path, file_record)
    signed_url = await provider.generate_signed_url(file_record["object_key"])
    logging.info(f"Redirecting to signed URL for {file_record['object_key']}")
    return RedirectResponse(
        url=signed_url,
        status_code=status.HTTP_302_FOUND,
        headers=build_file_metadata_headers(file_record["sha"], file_record["etag"] or "", file_record["size"]),
    )


def _local_file_response(local_path, file_record):
    """
    Build the local response used by both GET and HEAD resolve routes.

    Returns:
        FileResponse: A response that lets Starlette derive file metadata and
        suppress the body automatically for HEAD requests.
    """
    return FileResponse(
        local_path,
        media_type="application/octet-stream",
        headers=build_file_metadata_headers(file_record["sha"], file_record["etag"] or "", file_record["size"]),
    )
