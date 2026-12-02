"""Repository routes for the Gen3 AI model repo service."""

from copy import deepcopy

from fastapi import Depends, HTTPException, Query, Request
from starlette import status

from gen3_ai_model_repo import config
from gen3_ai_model_repo.auth import AuthorizedRouter, get_allowed_repository_paths, verify_authorization
from gen3_ai_model_repo.config import logging
from gen3_ai_model_repo.database.file_tracking import (
    get_storage_keys_for_repository,
    list_files_in_revision,
    storage_key_is_referenced,
)
from gen3_ai_model_repo.database.repo_metadata import (
    create_model_metadata,
    create_model_with_initial_revision,
    delete_model_metadata,
    get_model_metadata,
    list_models,
    update_model_metadata,
)
from gen3_ai_model_repo.database.repo_metadata import model_exists as db_model_exists
from gen3_ai_model_repo.database.revisions import get_revision as db_get_revision
from gen3_ai_model_repo.database.revisions import list_revisions
from gen3_ai_model_repo.models.schemas import (
    DeleteModelResponse,
    PaginatedRepositoryResponse,
    RepositoryInfoModel,
    RepositoryMetadataModel,
    RepositoryModel,
    RevisionListResponseModel,
    RevisionModel,
    TreeEntryModel,
)
from gen3_ai_model_repo.routes.ai_models_shared import (
    DEFAULT_SECURITY_FILE_STATUS,
    HuggingFaceCreateRepositoryRequest,
    HuggingFaceDeleteRepositoryRequest,
    RepositoryCreateRequest,
    RepositoryUpdateRequest,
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
    http_request: Request, request: HuggingFaceCreateRepositoryRequest
) -> dict[str, str]:
    """
        Create repository metadata from a Hugging Face Hub request.

        Args:
        http_request (Request): Http request used by this operation.
        request (HuggingFaceCreateRepositoryRequest): Request used by this operation.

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
    from common.auth import authorize_request

    await authorize_request(
        authz_resources=[f"/ai_model_repo/{namespace}/{repo}"],
        authz_service_name=config.AUTHZ_SERVICE_NAME,
        authz_access_method="create",
        request=http_request,
    )
    if not await db_model_exists(namespace, repo):
        await create_model_with_initial_revision(namespace, repo)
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
    request: Request, payload: HuggingFaceDeleteRepositoryRequest
) -> DeleteModelResponse:
    """
        Delete the repository named in the Hub JSON body with DELETE authorization.

        Args:
        request (Request): Request used by this operation.
        payload (HuggingFaceDeleteRepositoryRequest): Payload used by this operation.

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
    from common.auth import authorize_request

    await authorize_request(
        authz_resources=[f"/ai_model_repo/{namespace}/{repo}"],
        authz_service_name=config.AUTHZ_SERVICE_NAME,
        authz_access_method="delete",
        request=request,
    )
    return await delete_model(namespace, repo)


@ai_models_repositories_router.get(
    "/api/models",
    response_model=PaginatedRepositoryResponse,
    summary="List all model repositories",
    description="Retrieve a list of all available model repositories with basic metadata.",
    responses={
        status.HTTP_200_OK: {"description": "Successfully retrieved repository list"},
    },
)
async def list_models_route(
    request: Request,
    namespace: str | None = Query(None),
    tags: list[str] | None = Query(None),
    search: str | None = Query(None, max_length=config.MAX_SEARCH_LENGTH),
    page: int = Query(1, ge=1),
    page_size: int = Query(config.DEFAULT_PAGE_SIZE, ge=1, le=config.MAX_PAGE_SIZE),
) -> PaginatedRepositoryResponse:
    """
        Retrieve all available model repositories.

        Args:
        request (Request): Request used by this operation.
        namespace (str | None): Namespace used by this operation.
        tags (list[str] | None): Tags used by this operation.
        search (str | None): Search used by this operation.
        page (int): Page used by this operation.
        page_size (int): Page size used by this operation.

    Returns:
            PaginatedRepositoryResponse: A page of available model repositories.

        Raises:
            HTTPException: If authorization cannot be evaluated.
    """
    allowed_paths = await get_allowed_repository_paths(request)
    repos = await list_models(
        namespace=namespace,
        tags=tags,
        search=search,
        permitted_resource_paths=allowed_paths,
        limit=page_size,
        offset=(page - 1) * page_size,
    )
    models = [
        RepositoryModel(
            id=f"{repo.namespace}/{repo.repo}",
            description=repo.description or "",
            tags=repo.tags,
            created_at=repo.created_at,
        )
        for repo in repos
    ]
    return PaginatedRepositoryResponse(
        models=models,
        page=page,
        page_size=page_size,
        next_page=page + 1 if len(models) == page_size else None,
        prev_page=page - 1 if page > 1 else None,
    )


@ai_models_repositories_router.get(
    "/api/models/{namespace}/{repo}",
    response_model=RepositoryInfoModel,
    summary="Get repository information",
    description="Retrieve detailed information about a model repository including its metadata and main revision files.",
)
async def get_repository(namespace: str, repo: str) -> RepositoryInfoModel:
    """
        Retrieve repository information, main revision metadata, and tracked files.

        Args:
        namespace (str): Namespace used by this operation.
        repo (str): Repo used by this operation.

    Returns:
            RepositoryInfoModel: Comprehensive information about the repository.

        Raises:
            HTTPException: If the repository is not found.
    """

    metadata = await get_model_metadata(namespace, repo)
    if not metadata:
        raise HTTPException(status_code=404, detail=REPOSITORY_NOT_FOUND_DETAIL)
    revision_info = await db_get_revision(namespace, repo, "main")
    files_from_db = (
        await list_files_in_revision(namespace=namespace, model_name=repo, revision_name="main")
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
        security_status=deepcopy(DEFAULT_SECURITY_FILE_STATUS),
    )


@ai_models_repositories_router.post(
    "/api/models/{namespace}/{repo}",
    response_model=RepositoryMetadataModel,
    summary="Create a new model repository",
    description="Create metadata for a new model repository with optional description and tags.",
)
async def create_repository(
    namespace: str,
    repo: str,
    request: RepositoryCreateRequest,
) -> RepositoryMetadataModel:
    """
        Create repository metadata for a new repository.

        Args:
        namespace (str): Namespace used by this operation.
        repo (str): Repo used by this operation.
        request (RepositoryCreateRequest): Request used by this operation.

    Returns:
            RepositoryMetadataModel: The created repository metadata.

        Raises:
            HTTPException: If the repository already exists or creation fails.
    """

    if await db_model_exists(namespace, repo):
        raise HTTPException(status_code=409, detail=f"Repository {namespace}/{repo} already exists")

    return await create_model_metadata(
        namespace=namespace,
        model_name=repo,
        description=request.description or "",
        tags=request.tags,
    )


@ai_models_repositories_router.patch(
    "/api/models/{namespace}/{repo}",
    response_model=RepositoryMetadataModel,
    summary="Update repository metadata",
    description="Update mutable metadata fields such as description and tags for a model repository.",
)
async def update_repository(
    namespace: str,
    repo: str,
    request: RepositoryUpdateRequest,
) -> RepositoryMetadataModel:
    """
        Update mutable metadata fields for a repository.

        Args:
        namespace (str): Namespace used by this operation.
        repo (str): Repo used by this operation.
        request (RepositoryUpdateRequest): Request used by this operation.

    Returns:
            RepositoryMetadataModel: The updated repository metadata.

        Raises:
            HTTPException: If the repository is not found.
    """

    if not await db_model_exists(namespace, repo):
        raise HTTPException(status_code=404, detail=REPOSITORY_NOT_FOUND_DETAIL)

    updated = await update_model_metadata(
        namespace=namespace,
        model_name=repo,
        description=request.description,
        tags=request.tags,
    )
    if not updated:
        raise HTTPException(status_code=404, detail=REPOSITORY_NOT_FOUND_DETAIL)
    return updated


@ai_models_repositories_router.delete(
    "/api/models/{namespace}/{repo}",
    response_model=DeleteModelResponse,
    summary="Delete a model repository",
    description="Delete a model repository including its metadata from the database and files from disk.",
    responses={
        status.HTTP_200_OK: {"description": "Model successfully deleted"},
        status.HTTP_401_UNAUTHORIZED: {"description": "User unauthenticated"},
        status.HTTP_403_FORBIDDEN: {"description": "User does not have access"},
        status.HTTP_404_NOT_FOUND: {"description": "Repository not found"},
    },
)
async def delete_model(namespace: str, repo: str) -> DeleteModelResponse:
    """
        Delete a model repository.

        Args:
        namespace (str): Namespace used by this operation.
        repo (str): Repo used by this operation.

    Returns:
            DeleteModelResponse: Response indicating successful deletion.

        Raises:
            HTTPException: If the repository is not found or deletion fails.
    """
    repo_exists_check = await db_model_exists(namespace, repo)
    if not repo_exists_check:
        raise HTTPException(status_code=404, detail=REPOSITORY_NOT_FOUND_DETAIL)

    storage_keys = await get_storage_keys_for_repository(namespace, repo)

    deleted_from_db = await delete_model_metadata(namespace, repo)
    if not deleted_from_db:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete repository {namespace}/{repo} from database",
        )

    provider = get_storage_provider()
    for object_key in storage_keys:
        if await storage_key_is_referenced(object_key):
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


@ai_models_repositories_router.get(
    "/api/models/{namespace}/{repo}/revisions",
    response_model=RevisionListResponseModel,
    summary="List model revisions",
    description="Retrieve all revisions of a model repository from the database.",
    responses={
        status.HTTP_200_OK: {"description": "Successfully retrieved revision list"},
        status.HTTP_401_UNAUTHORIZED: {"description": "User unauthenticated"},
        status.HTTP_403_FORBIDDEN: {"description": "User does not have access"},
        status.HTTP_404_NOT_FOUND: {"description": "Repository not found"},
    },
)
async def list_model_revisions(namespace: str, repo: str) -> RevisionListResponseModel:
    """
        List all revisions of a model repository.

        Args:
        namespace (str): Namespace used by this operation.
        repo (str): Repo used by this operation.

    Returns:
            RevisionListResponseModel: A list of all revisions for the repository.

        Raises:
            HTTPException: If the repository is not found.
    """

    repo_exists_check = await db_model_exists(namespace, repo)
    if not repo_exists_check:
        raise HTTPException(status_code=404, detail=REPOSITORY_NOT_FOUND_DETAIL)

    revisions_data = await list_revisions(namespace, repo)

    revisions = [
        RevisionModel(
            id=str(rev["id"]),
            revision=rev["revision"],
            sha=rev["sha"],
        )
        for rev in revisions_data
    ]

    return RevisionListResponseModel(
        repo=f"{namespace}/{repo}",
        revisions=revisions,
    )


@ai_models_repositories_router.get(
    "/api/models/{namespace}/{repo}/info",
    response_model=RepositoryInfoModel,
    summary="Get model repository information",
    description="Retrieve comprehensive information about a model repository including metadata, files, and revision info.",
    responses={
        status.HTTP_200_OK: {"description": "Successfully retrieved model information"},
        status.HTTP_404_NOT_FOUND: {"description": "Repository or metadata not found"},
    },
)
async def get_model_info(namespace: str, repo: str) -> RepositoryInfoModel:
    """
        Get comprehensive information about a model repository.

        Args:
        namespace (str): Namespace used by this operation.
        repo (str): Repo used by this operation.

    Returns:
            RepositoryInfoModel: Detailed information about the repository.

        Raises:
            HTTPException: If the repository or metadata is not found.
    """
    # Keep the legacy `/info` alias behavior identical to the canonical
    # repository metadata endpoint used by Hugging Face clients.
    return await get_repository(namespace, repo)
