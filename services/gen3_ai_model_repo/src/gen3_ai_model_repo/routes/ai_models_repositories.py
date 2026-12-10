"""Repository routes for the Gen3 AI model repo service."""
# ruff: noqa: D417

from fastapi import Depends, HTTPException, Query, Request

from common.auth import authorize_request
from gen3_ai_model_repo import config
from gen3_ai_model_repo.auth import AuthorizedRouter, get_allowed_repository_paths, verify_authorization
from gen3_ai_model_repo.config import logging
from gen3_ai_model_repo.database.db import DataAccessLayer, get_data_access_layer
from gen3_ai_model_repo.models.schemas import (
    DeleteModelResponse,
    RepositoryInfoModel,
    RepositoryModel,
    TreeEntryModel,
)
from gen3_ai_model_repo.routes.ai_models_shared import (
    HuggingFaceCreateRepositoryRequest,
    HuggingFaceDeleteRepositoryRequest,
    serialize_huggingface_siblings,
    validate_repository_path,
)
from gen3_ai_model_repo.storage.helpers import get_storage_provider
from gen3_ai_model_repo.storage.keys import validate_key_component

ai_models_repositories_router = AuthorizedRouter(
    dependencies=[Depends(verify_authorization), Depends(validate_repository_path)],
    tags=["Models"],
)
REPOSITORY_NOT_FOUND_DETAIL = "Repository not found"


@ai_models_repositories_router.post(
    "/api/repos/create",
    summary="Create a repository using the Hugging Face Hub protocol",
    description="Create repository metadata for Hugging Face clients.",
)
async def create_huggingface_repository(
    http_request: Request,
    request: HuggingFaceCreateRepositoryRequest,
    dal: DataAccessLayer = Depends(get_data_access_layer),
) -> dict[str, str]:
    """
        Create repository metadata from a Hugging Face Hub request.

        Args:
        http_request (Request): Incoming request used for authorization and URL construction.
        request (HuggingFaceCreateRepositoryRequest): Repository name, namespace, and type from the Hub payload.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            dict[str, str]: The repository identifier and URL expected by the Hub client.

        Raises:
            HTTPException: If the repository type or identifier is unsupported.
    """
    if request.repo_type not in (None, "model"):
        raise HTTPException(status_code=422, detail="Only model repositories are supported")
    repo_id = f"{request.organization}/{request.name}" if request.organization else request.name
    parts = repo_id.split("/")
    if len(parts) != 2:
        raise HTTPException(status_code=422, detail="name must be a namespace/repository identifier")
    namespace, repo = parts
    try:
        validate_key_component(namespace, "namespace")
        validate_key_component(repo, "repo")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # The router dependency can only authorize path parameters.  This Hub
    # endpoint names its target in JSON, so authorize the resolved resource
    # before checking or mutating repository state.
    await authorize_request(
        authz_resources=[f"/ai_model_repo/{namespace}/{repo}"],
        authz_service_name=config.AUTHZ_SERVICE_NAME,
        authz_access_method="create",
        request=http_request,
    )
    if not await dal.model_exists(namespace, repo):
        await dal.create_model_with_initial_revision(namespace, repo)
    return {"url": f"{str(http_request.base_url).rstrip('/')}/{repo_id}", "repo_id": repo_id}


@ai_models_repositories_router.delete(
    "/api/repos/delete",
    summary="Delete a repository using the Hugging Face Hub protocol",
    description=(
        "Delete a model repository named by the Hugging Face JSON body. "
        "The name must be a namespace/repository identifier; tracked files, "
        "revisions, and storage objects are removed. Model repositories are "
        "supported; other repository types and unauthorized requests are rejected."
    ),
    response_description="Confirmation containing the deleted repository identifier.",
)
async def delete_huggingface_repository(
    request: Request,
    payload: HuggingFaceDeleteRepositoryRequest,
    dal: DataAccessLayer = Depends(get_data_access_layer),
) -> DeleteModelResponse:
    """
        Delete the repository named in the Hub JSON body with DELETE authorization.

        Args:
        request (Request): Incoming request used for repository delete authorization.
        payload (HuggingFaceDeleteRepositoryRequest): Repository name, namespace, and type to delete.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            DeleteModelResponse: Deletion status and repository identifier.

        Raises:
            HTTPException: If the repository payload is invalid or unauthorized.
    """
    if payload.repo_type not in (None, "model"):
        raise HTTPException(status_code=422, detail="Only model repositories are supported")
    repo_id = f"{payload.organization}/{payload.name}" if payload.organization else payload.name
    parts = repo_id.split("/")
    if len(parts) != 2:
        raise HTTPException(status_code=422, detail="name must be a namespace/repository identifier")
    namespace, repo = parts
    try:
        validate_key_component(namespace, "namespace")
        validate_key_component(repo, "repo")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await authorize_request(
        authz_resources=[f"/ai_model_repo/{namespace}/{repo}"],
        authz_service_name=config.AUTHZ_SERVICE_NAME,
        authz_access_method="delete",
        request=request,
    )
    return await delete_model(namespace, repo, dal)


@ai_models_repositories_router.get(
    "/api/models",
    response_model=list[RepositoryModel],
    summary="List model repositories",
    description="List model repositories using the Hugging Face Hub API contract.",
)
async def list_models_route(
    request: Request,
    search: str | None = Query(None, max_length=config.MAX_SEARCH_LENGTH),
    limit: int | None = Query(None, ge=1, le=config.MAX_PAGE_SIZE),
    dal: DataAccessLayer = Depends(get_data_access_layer),
) -> list[RepositoryModel]:
    """
    List repositories for the Hugging Face ``HfApi.list_models`` workflow.

    Args:
        request (Request): Request used to derive permitted repository paths.
        search (str | None): Optional substring filter for repository identifiers.
        limit (int | None): Maximum number of repositories to return.
        dal (DataAccessLayer): Request-scoped database interface.

    Returns:
        list[RepositoryModel]: Repository records in the Hub list response format.
    """
    repos = await dal.list_models(
        search=search,
        permitted_resource_paths=await get_allowed_repository_paths(request),
        limit=limit or config.DEFAULT_PAGE_SIZE,
        offset=0,
    )
    return [
        RepositoryModel(
            id=f"{repo.namespace}/{repo.repo}",
            description=repo.description or "",
            tags=repo.tags,
            created_at=repo.created_at,
        )
        for repo in repos
    ]


@ai_models_repositories_router.get(
    "/api/models/{namespace}/{repo}",
    response_model=RepositoryInfoModel,
    summary="Get repository information",
    description="Retrieve detailed information about a model repository including its metadata and main revision files.",
)
async def get_repository(
    namespace: str, repo: str, dal: DataAccessLayer = Depends(get_data_access_layer)
) -> RepositoryInfoModel:
    """
    Retrieve repository information, main revision metadata, and tracked files.

    Args:
        namespace (str): Repository namespace.
        repo (str): Repository name within the namespace.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
        RepositoryInfoModel: Comprehensive information about the repository.

    Raises:
        HTTPException: If the repository is not found.
    """

    metadata = await dal.get_model_metadata(namespace, repo)
    if not metadata:
        raise HTTPException(status_code=404, detail=REPOSITORY_NOT_FOUND_DETAIL)
    revision_info = await dal.get_revision(namespace, repo, "main")
    files_from_db = (
        await dal.list_files_in_revision(namespace=namespace, model_name=repo, revision_name="main")
        if revision_info
        else []
    )
    siblings = serialize_huggingface_siblings(files_from_db)
    return RepositoryInfoModel(
        id=f"{namespace}/{repo}",
        sha=(revision_info["sha"] or "") if revision_info else "",
        etag=(revision_info["etag"] or revision_info["sha"] or "") if revision_info else "",
        size=sum(f["size"] for f in files_from_db),
        files=[TreeEntryModel(type=f["type"], oid=f["oid"], size=f["size"], path=f["path"]) for f in files_from_db],
        siblings=siblings,
        metadata=metadata,
    )


async def delete_model(namespace: str, repo: str, dal: DataAccessLayer) -> DeleteModelResponse:
    """
        Delete a model repository.

        Args:
        namespace (str): Repository namespace.
        repo (str): Repository name whose metadata and storage are deleted.
        dal (DataAccessLayer): Request-scoped database interface used by the handler.

    Returns:
            DeleteModelResponse: Response indicating successful deletion.

        Raises:
            HTTPException: If the repository is not found or deletion fails.
    """
    repo_exists_check = await dal.model_exists(namespace, repo)
    if not repo_exists_check:
        raise HTTPException(status_code=404, detail=REPOSITORY_NOT_FOUND_DETAIL)

    storage_keys = await dal.get_storage_keys_for_repository(namespace, repo)

    deleted_from_db = await dal.delete_model_metadata(namespace, repo)
    if not deleted_from_db:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete repository {namespace}/{repo} from database",
        )

    provider = get_storage_provider()
    for object_key in storage_keys:
        if await dal.storage_key_is_referenced(object_key):
            continue
        try:
            await provider.delete_file(object_key)
        except Exception:
            logging.exception(
                "Repository metadata deleted but storage cleanup failed",
                extra={"namespace": namespace, "repo": repo, "object_key": object_key},
            )
    prefix = f"{namespace}/{repo}/"
    try:
        await provider.delete_prefix(prefix)
    except Exception:
        logging.exception(
            "Repository untracked storage cleanup failed",
            extra={"namespace": namespace, "repo": repo, "prefix": prefix},
        )

    return DeleteModelResponse(status="deleted", repo=f"{namespace}/{repo}")
