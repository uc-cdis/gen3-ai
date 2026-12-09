"""Authorization-mode regression tests using the real route dependency."""

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import gen3_ai_model_repo.routes.ai_models_repositories as repository_routes
from gen3_ai_model_repo.database.db import get_data_access_layer
from gen3_ai_model_repo.routes.ai_models_repositories import ai_models_repositories_router


def _app(dal=None) -> FastAPI:
    """Build an app without overriding the authorization dependency."""
    app = FastAPI()
    app.include_router(ai_models_repositories_router)
    if dal is not None:
        app.dependency_overrides[get_data_access_layer] = lambda: dal
    return app


def test_debug_skip_auth_allows_model_listing_without_token(monkeypatch):
    """Missing-token debug bypass reaches the model listing route."""
    import gen3_ai_model_repo.config as service_config
    from common import config as common_config

    async def empty_models(**kwargs):
        del kwargs
        return []

    monkeypatch.setattr(service_config, "DEBUG_SKIP_AUTH", True)
    monkeypatch.setattr(common_config, "DEBUG_SKIP_AUTH", True)

    class DAL:
        list_models = staticmethod(empty_models)

    response = TestClient(_app(DAL())).get("/api/models")
    assert response.status_code == 200
    assert response.json() == []


def test_model_listing_filters_authorization_before_limit(monkeypatch):
    """An unauthorized earlier row cannot consume the requested result limit."""
    import gen3_ai_model_repo.config as service_config
    from common import config as common_config

    monkeypatch.setattr(service_config, "DEBUG_SKIP_AUTH", True)
    monkeypatch.setattr(common_config, "DEBUG_SKIP_AUTH", True)

    class DAL:
        async def list_models(self, **kwargs):
            assert kwargs["permitted_resource_paths"] == ["/ai_model_repo/ns/allowed"]
            assert kwargs["limit"] == 1
            return [
                type(
                    "Repo",
                    (),
                    {"namespace": "ns", "repo": "allowed", "description": "", "tags": [], "created_at": None},
                )()
            ]

    async def allowed_paths(request):
        del request
        return ["/ai_model_repo/ns/allowed"]

    monkeypatch.setattr(repository_routes, "get_allowed_repository_paths", allowed_paths)
    response = TestClient(_app(DAL())).get("/api/models?search=matching&limit=1")
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == ["ns/allowed"]


def test_debug_skip_auth_does_not_accept_invalid_token(monkeypatch):
    """A supplied invalid token is still rejected in debug mode."""
    import gen3_ai_model_repo.config as service_config
    from common import auth as common_auth
    from common import config as common_config

    monkeypatch.setattr(service_config, "DEBUG_SKIP_AUTH", True)
    monkeypatch.setattr(common_config, "DEBUG_SKIP_AUTH", True)

    async def arborist_must_not_be_contacted(*args, **kwargs):
        raise AssertionError("Arborist must not receive a malformed token")

    monkeypatch.setattr(common_auth.arborist, "auth_mapping", arborist_must_not_be_contacted)
    response = TestClient(_app()).get("/api/models/ns/repo", headers={"Authorization": "Bearer not-a-jwt"})
    assert response.status_code in {401, 403}


def test_repository_denial_remains_when_debug_bypass_is_disabled(monkeypatch):
    """The real dependency still performs repository authorization normally."""
    import gen3_ai_model_repo.auth as auth
    import gen3_ai_model_repo.config as service_config
    from common import config as common_config

    calls = []

    async def authorize_request(*, authz_resources, authz_service_name, authz_access_method, request):
        del authz_service_name, request
        calls.append((authz_resources, authz_access_method))
        if authz_resources == ["/ai_model_repo/ns/repo"]:
            raise HTTPException(status_code=403, detail="repository denied")

    monkeypatch.setattr(service_config, "DEBUG_SKIP_AUTH", False)
    monkeypatch.setattr(common_config, "DEBUG_SKIP_AUTH", False)
    monkeypatch.setattr(auth, "authorize_request", authorize_request)
    response = TestClient(_app()).get("/api/models/ns/repo")
    assert response.status_code == 403
    assert calls[-1] == (["/ai_model_repo/ns/repo"], "read")


def test_anonymous_bypass_logs_explicit_warning(monkeypatch):
    """Unconditional anonymous bypass is visibly distinct from debug bypass."""
    import asyncio

    from common import auth as common_auth
    from common import config as common_config

    warnings = []
    monkeypatch.setattr(common_config, "ALLOW_ANONYMOUS_ACCESS", True)
    monkeypatch.setattr(common_config, "DEBUG_SKIP_AUTH", False)
    monkeypatch.setattr(common_auth.logging, "warning", warnings.append)
    asyncio.run(
        common_auth.authorize_request(
            authz_resources=["/services/example"],
            authz_service_name="example",
        )
    )
    assert any("ALLOW_ANONYMOUS_ACCESS" in message and "NON-PRODUCTION" in message for message in warnings)
