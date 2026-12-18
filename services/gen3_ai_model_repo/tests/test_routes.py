"""Route registration tests."""
# ruff: noqa: D101, D102

from typing import Any, cast

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import gen3_ai_model_repo.routes.ai_models_repositories as repo_routes
from gen3_ai_model_repo.auth import verify_authorization
from gen3_ai_model_repo.database.db import get_data_access_layer
from gen3_ai_model_repo.main import get_app
from gen3_ai_model_repo.routes.ai_models_files import ai_models_files_router
from gen3_ai_model_repo.routes.ai_models_repositories import ai_models_repositories_router
from gen3_ai_model_repo.routes.ai_models_uploads import ai_models_uploads_router


class StubDAL:
    async def get_revision(self, *args, **kwargs):
        return None

    async def get_model_metadata(self, *args, **kwargs):
        return None

    async def list_files_in_revision(self, *args, **kwargs):
        return []

    async def model_exists(self, *args, **kwargs):
        return False

    async def create_model_with_initial_revision(self, *args, **kwargs):
        return None


def test_openapi_includes_model_routes():
    """Verify OpenAPI schema includes core model route paths."""
    app = FastAPI()
    app.include_router(ai_models_files_router)
    app.include_router(ai_models_repositories_router)
    app.include_router(ai_models_uploads_router)
    client = TestClient(app)
    openapi = client.get("/openapi.json").json()
    paths = openapi["paths"]
    assert "/api/models/{namespace}/{repo}" in paths
    assert "get" in paths["/api/models/{namespace}/{repo}"]


def test_huggingface_metadata_and_resolve_routes_are_registered():
    """Keep HF metadata and the root-level resolve URL available."""
    app = FastAPI()
    app.include_router(ai_models_files_router)
    app.include_router(ai_models_repositories_router)
    app.include_router(ai_models_uploads_router)
    paths = TestClient(app).get("/openapi.json").json()["paths"]

    assert "/{namespace}/{repo}/resolve/{rev}/{path}" in paths
    assert "/api/models/{namespace}/{repo}/revision/{revision}" in paths
    assert "get" in paths["/api/models/{namespace}/{repo}/revision/{revision}"]
    assert "/api/models/{namespace}/{repo}/revisions/{revision}" not in paths


def test_repository_metadata_matches_huggingface_shape(monkeypatch):
    """The canonical repository metadata route returns the HF-compatible body."""
    metadata = {"namespace": "ns", "repo": "repo", "description": "demo", "tags": []}
    revision = {"id": 42, "revision": "main", "sha": "commit-sha", "etag": "etag"}
    files = [{"type": "file", "oid": "sha", "size": 3, "path": "a.txt"}]
    dal = cast(Any, StubDAL())
    dal.get_model_metadata = lambda *args, **kwargs: _async_value(metadata)
    dal.model_exists = lambda *args, **kwargs: _async_value(True)
    dal.get_revision = lambda *args, **kwargs: _async_value(revision)
    dal.list_files_in_revision = lambda *args, **kwargs: _async_value(files)
    app = FastAPI()
    app.include_router(ai_models_repositories_router)
    app.dependency_overrides[verify_authorization] = lambda: None
    app.dependency_overrides[get_data_access_layer] = lambda: dal

    client = TestClient(app)
    canonical_response = client.get("/api/models/ns/repo")
    assert canonical_response.status_code == 200
    canonical = canonical_response.json()
    assert canonical["id"] == "ns/repo"
    assert canonical["metadata"]["namespace"] == "ns"
    assert canonical["metadata"]["repo"] == "repo"
    assert canonical["metadata"]["description"] == "demo"
    assert canonical["metadata"]["tags"] == []


def test_repository_metadata_exposes_huggingface_siblings(monkeypatch):
    """Repository metadata includes tracked files in HF ``siblings`` form."""
    metadata = {"namespace": "ns", "repo": "repo", "description": "", "tags": []}
    revision = {"id": 42, "revision": "main", "sha": "commit-sha", "etag": "etag"}
    files = [{"path": "nested/config.json", "type": "file", "oid": "sha256", "size": 12}]
    dal = cast(Any, StubDAL())
    dal.get_model_metadata = lambda *args, **kwargs: _async_value(metadata)
    dal.get_revision = lambda *args, **kwargs: _async_value(revision)
    dal.list_files_in_revision = lambda *args, **kwargs: _async_value(files)
    app = FastAPI()
    app.include_router(ai_models_repositories_router)
    app.dependency_overrides[verify_authorization] = lambda: None
    app.dependency_overrides[get_data_access_layer] = lambda: dal

    response = TestClient(app).get("/api/models/ns/repo")

    assert response.status_code == 200
    assert response.json()["siblings"] == [
        {
            "rfilename": "nested/config.json",
            "size": 12,
            "blob_id": "sha256",
        },
    ]


def test_serialized_regular_siblings_parse_with_huggingface_model_info(monkeypatch):
    """Regular siblings parse with HF ModelInfo with or without file metadata."""
    import huggingface_hub

    metadata = {"namespace": "ns", "repo": "repo", "description": "", "tags": []}
    revision = {"id": 42, "revision": "main", "sha": "commit-sha", "etag": "etag"}
    files = [{"path": "config.json", "type": "file", "oid": "sha256", "size": 12}]
    dal = cast(Any, StubDAL())
    dal.get_model_metadata = lambda *args, **kwargs: _async_value(metadata)
    dal.get_revision = lambda *args, **kwargs: _async_value(revision)
    dal.list_files_in_revision = lambda *args, **kwargs: _async_value(files)
    app = FastAPI()
    app.include_router(ai_models_files_router)
    app.include_router(ai_models_repositories_router)
    app.dependency_overrides[verify_authorization] = lambda: None
    app.dependency_overrides[get_data_access_layer] = lambda: dal
    client = TestClient(app)

    response_bodies = [
        client.get("/api/models/ns/repo").json(),
        client.get("/api/models/ns/repo?files_metadata=true").json(),
        client.get("/api/models/ns/repo/revision/main").json(),
        client.get("/api/models/ns/repo/revision/main?files_metadata=true").json(),
    ]
    for body in response_bodies:
        parsed = huggingface_hub.ModelInfo(**body)
        assert parsed.siblings and parsed.siblings[0].lfs is None
        parsed_with_metadata = huggingface_hub.ModelInfo(**body)
        assert parsed_with_metadata.siblings and parsed_with_metadata.siblings[0].lfs is None


def test_huggingface_create_repository_contract(monkeypatch):
    """Create-repository requests create metadata and return the Hub identifier."""
    revisions = []

    async def create_model_with_revision(*args, **kwargs):
        revisions.append((args, kwargs))

    dal = cast(Any, StubDAL())
    dal.model_exists = lambda *args, **kwargs: _async_value(False)
    dal.create_model_with_initial_revision = create_model_with_revision
    app = FastAPI()
    app.include_router(ai_models_repositories_router)
    app.dependency_overrides[verify_authorization] = lambda: None
    app.dependency_overrides[get_data_access_layer] = lambda: dal

    response = TestClient(app).post("/api/repos/create", json={"name": "ns/repo", "repo_type": "model"})

    assert response.status_code == 200
    assert response.json() == {"url": "http://testserver/ns/repo", "repo_id": "ns/repo"}
    assert revisions[0][0] == ("ns", "repo")


def test_huggingface_create_repository_denied_target_does_not_mutate(monkeypatch):
    """Service access without target create access returns 403 before mutation."""
    import gen3_ai_model_repo.auth as service_auth

    calls = []

    async def authorize(authz_resources, authz_service_name, authz_access_method="access", request=None, **kwargs):
        del authz_service_name, request, kwargs
        calls.append((authz_resources, authz_access_method))
        if authz_resources == ["/ai_model_repo/ns/denied"]:
            raise HTTPException(status_code=403, detail="denied")

    monkeypatch.setattr(service_auth, "authorize_request", authorize)
    monkeypatch.setattr(repo_routes, "authorize_request", authorize)
    response = TestClient(get_app()).post("/api/repos/create", json={"name": "ns/denied", "repo_type": "model"})
    assert response.status_code == 403
    assert calls == [(["/services/gen3-ai-model-repo"], "access"), (["/ai_model_repo/ns/denied"], "create")]


def test_huggingface_preupload_selects_regular_mode():
    """The commit protocol receives an explicit regular-file upload mode."""
    app = FastAPI()
    app.include_router(ai_models_uploads_router)
    app.dependency_overrides[verify_authorization] = lambda: None

    response = TestClient(app).post(
        "/api/models/ns/repo/preupload/main",
        json={"files": [{"path": "nested/config.json", "sample": "YQ==", "size": 1}]},
    )

    assert response.status_code == 200
    assert response.json() == {
        "files": [{"path": "nested/config.json", "uploadMode": "regular", "shouldIgnore": False, "oid": None}]
    }


def _async_value(value):
    async def resolve():
        return value

    return resolve()
