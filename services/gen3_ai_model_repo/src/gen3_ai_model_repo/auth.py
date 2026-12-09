"""Authorization helpers for the Gen3 AI model repo service."""

from fastapi import APIRouter, Request

from common import auth as common_auth
from common.auth import authorize_request, get_allowed_authz_from_mapping
from gen3_ai_model_repo import config

AUTHORIZATION_RESPONSES = {
    401: {"description": "User unauthenticated"},
    403: {"description": "User does not have access"},
}


class AuthorizedRouter(APIRouter):
    """Router that documents authentication failures for every route."""

    def add_api_route(self, path, endpoint, *, responses=None, **kwargs):
        """
                Add a route with standard authentication error responses.

                Args:
            path (str): URL path pattern registered for the route.
            endpoint (Callable[..., Any]): Request handler associated with the route.
            responses (dict[int, Any] | None): Additional OpenAPI response definitions.
            **kwargs (Any): Additional FastAPI route configuration options.

        Returns:
                    The registered API route.
        """
        documented_responses = {**AUTHORIZATION_RESPONSES, **(responses or {})}
        return super().add_api_route(path, endpoint, responses=documented_responses, **kwargs)


async def verify_authorization(request: Request):
    """
        FastAPI dependency for authentication and authorization.

        Validates a real bearer token (JWT), checks service-level access, and then
        checks repository-level CRUD authorization when the route targets a model.

    Args:
        request (Request): Incoming request whose authenticated identity is checked.
    """

    # Keep the service-level permission as the first gate for all requests.
    await authorize_request(
        authz_resources=[config.AUTHZ_SERVICE_RESOURCE],
        authz_service_name=config.AUTHZ_SERVICE_NAME,
        authz_access_method="access",
        request=request,
    )
    request.state.repository_scope = None

    path_params = request.path_params
    namespace = path_params.get("namespace")
    repo = path_params.get("repo")
    if namespace is None or repo is None:
        return

    method = _get_crud_action_from_request(request)
    resource = f"/ai_model_repo/{namespace}/{repo}"
    await authorize_request(
        authz_resources=[resource],
        authz_service_name=config.AUTHZ_SERVICE_NAME,
        authz_access_method=method,
        request=request,
    )


async def get_allowed_repository_paths(request: Request) -> list[str] | None:
    """
        Return repository read paths from one Arborist auth-mapping call.

        ``None`` means debug authorization is bypassed and the caller may see all
        repositories. An empty list is a real fail-closed authorization result.

        Args:
        request (Request): Incoming request containing the repository path and identity.

    Returns:
            Allowed repository resource paths, or ``None`` in debug bypass mode.
    """
    if config.DEBUG_SKIP_AUTH and not request.headers.get("authorization"):
        return None
    cached = getattr(request.state, "allowed_repository_paths", None)
    if cached is not None:
        return cached
    mapping = await common_auth.get_authz_mapping(request)
    allowed = get_allowed_authz_from_mapping(
        mapping,
        service=config.AUTHZ_SERVICE_NAME,
        method="read",
    )
    allowed = [path for path in allowed if path.startswith("/ai_model_repo/")]
    request.state.allowed_repository_paths = allowed
    return allowed


def _get_crud_action_from_request(request: Request) -> str:
    """
    Map an HTTP method to the CRUD action used by Arborist.

    Returns:
        The CRUD action corresponding to the request method.
    """
    method = request.method.upper()
    if method in {"GET", "HEAD"}:
        return "read"
    if method == "POST":
        return "create"
    if method in {"PUT", "PATCH"}:
        return "update"
    if method == "DELETE":
        return "delete"
    return "unknown"
