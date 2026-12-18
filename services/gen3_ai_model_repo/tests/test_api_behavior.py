"""API behavior tests for model repository routes."""
# ruff: noqa: D101, D102

from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gen3_ai_model_repo.auth import verify_authorization
from gen3_ai_model_repo.database.db import get_data_access_layer
from gen3_ai_model_repo.routes.ai_models_files import ai_models_files_router
from gen3_ai_model_repo.routes.ai_models_repositories import ai_models_repositories_router
from gen3_ai_model_repo.routes.ai_models_uploads import ai_models_uploads_router


class StubDAL:
    async def list_models(self, **kwargs):
        return []

    async def model_exists(self, namespace, repo):
        return False

    async def list_files_in_revision(self, **kwargs):
        return []

    async def get_revision(self, namespace, repo, revision):
        return {"revision": revision, "sha": "commit-sha"}

    async def get_file_record(self, **kwargs):
        return None


def _build_test_client(dal=None) -> TestClient:
    async def _fake_auth_override():
        return None

    app = FastAPI()
    app.include_router(ai_models_files_router)
    app.include_router(ai_models_repositories_router)
    app.include_router(ai_models_uploads_router)
    app.dependency_overrides[verify_authorization] = _fake_auth_override
    app.dependency_overrides[get_data_access_layer] = lambda: dal or StubDAL()
    return TestClient(app)


def test_tree_empty_repository_returns_200_empty_list(monkeypatch):
    """Return an empty tree for an existing repository without files."""

    async def fake_exists(namespace, repo):
        del namespace, repo
        return True

    async def fake_list_files_in_revision(namespace, model_name, revision_name="main"):
        del namespace, model_name, revision_name
        return []

    async def fake_get_revision(namespace, model_name, revision_name):
        del namespace, model_name
        return {"revision": revision_name, "sha": "commit-sha"}

    dal = cast(Any, StubDAL())
    dal.model_exists = fake_exists
    dal.list_files_in_revision = fake_list_files_in_revision
    dal.get_revision = fake_get_revision
    client = _build_test_client(dal)
    response = client.get("/api/models/ns/repo/tree/main")

    assert response.status_code == 200
    assert response.json() == []


def test_remote_resolve_redirect_preserves_file_metadata_headers(monkeypatch):
    """GET and HEAD remote redirects carry revision and file identity metadata."""
    import gen3_ai_model_repo.routes.ai_models_files as file_routes

    content = b"remote-content"
    record = {
        "object_key": "ns/repo/main/config.json",
        "size": len(content),
        "sha": "revision-sha",
        "etag": "content-sha",
    }

    class Provider:
        async def get_file_path(self, object_key):
            assert object_key == record["object_key"]
            return None

        async def generate_signed_url(self, object_key):
            assert object_key == record["object_key"]
            return "http://storage.invalid/models/config.json?signature=redacted"

    async def get_file_record(*args, **kwargs):
        del args, kwargs
        return record

    monkeypatch.setattr(file_routes, "get_storage_provider", lambda: Provider())
    dal = cast(Any, StubDAL())
    dal.get_file_record = get_file_record
    client = _build_test_client(dal)

    for method in ("get", "head"):
        response = client.request(method, "/ns/repo/resolve/main/config.json", follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["location"].startswith("http://storage.invalid/")
        assert response.headers["x-repo-commit"] == "revision-sha"
        assert response.headers["x-linked-etag"] == "content-sha"
        assert response.headers["x-linked-size"] == str(len(content))
        assert response.headers.get("content-length") != str(len(content))


def test_tree_path_filter_matches_path_segments(monkeypatch):
    """Filter tree results by directory path segments."""

    async def fake_exists(namespace, repo):
        del namespace, repo
        return True

    async def fake_list_files_in_revision(namespace, model_name, revision_name="main"):
        del namespace, model_name, revision_name
        return [
            {"path": "config.json", "type": "file", "oid": "config", "size": 1},
            {"path": "conf/settings.json", "type": "file", "oid": "settings", "size": 2},
            {"path": "config.yaml", "type": "file", "oid": "yaml", "size": 3},
        ]

    async def fake_get_revision(namespace, model_name, revision_name):
        del namespace, model_name
        return {"revision": revision_name, "sha": "commit-sha"}

    dal = cast(Any, StubDAL())
    dal.model_exists = fake_exists
    dal.list_files_in_revision = fake_list_files_in_revision
    dal.get_revision = fake_get_revision
    client = _build_test_client(dal)
    response = client.get("/api/models/ns/repo/tree/main/conf")

    assert response.status_code == 200
    assert response.json() == [{"type": "file", "oid": "settings", "size": 2, "path": "conf/settings.json"}]


def test_tree_recursive_resolves_branch_and_commit_with_nested_files(monkeypatch):
    """HF tree enumeration accepts both main and its returned commit SHA."""

    files = [
        {"path": "config.json", "type": "file", "oid": "config", "size": 1},
        {"path": "1_Pooling/config.json", "type": "file", "oid": "pool", "size": 2},
    ]

    async def fake_exists(namespace, repo):
        del namespace, repo
        return True

    async def fake_revision(namespace, repo, revision):
        del namespace, repo
        if revision in {"main", "commit-sha"}:
            return {"revision": "main", "sha": "commit-sha"}
        return None

    async def fake_files(namespace, model_name, revision_name="main"):
        del namespace, model_name, revision_name
        return files

    dal = cast(Any, StubDAL())
    dal.model_exists = fake_exists
    dal.get_revision = fake_revision
    dal.list_files_in_revision = fake_files
    client = _build_test_client(dal)

    for revision in ("main", "commit-sha"):
        response = client.get(f"/api/models/ns/repo/tree/{revision}?recursive=true")
        assert response.status_code == 200
        assert {entry["path"] for entry in response.json()} == {"config.json", "1_Pooling/config.json"}


def test_tree_missing_repository_returns_404(monkeypatch):
    """Return not found when the requested repository does not exist."""

    async def fake_exists(namespace, repo):
        del namespace, repo
        return False

    dal = cast(Any, StubDAL())
    dal.model_exists = fake_exists
    client = _build_test_client(dal)
    response = client.get("/api/models/ns/repo/tree/main")

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "expected_action"),
    [
        ("GET", "/api/models/ns/repo", "read"),
        ("HEAD", "/ns/repo/resolve/main/config.json", "read"),
    ],
)
def test_repository_authorization_denial_happens_before_handlers(monkeypatch, method, path, expected_action):
    """Deny repository access after service access and before route/database work."""
    import gen3_ai_model_repo.auth as auth

    calls = []

    async def fake_authorize_request(*, authz_resources, authz_service_name, authz_access_method, request):
        del authz_service_name, request
        calls.append((authz_resources, authz_access_method))
        if authz_resources == ["/ai_model_repo/ns/repo"]:
            from fastapi import HTTPException

            raise HTTPException(status_code=403)

    monkeypatch.setattr(auth, "authorize_request", fake_authorize_request)
    app = FastAPI()
    app.include_router(ai_models_files_router)
    app.include_router(ai_models_repositories_router)
    app.include_router(ai_models_uploads_router)
    client = TestClient(app)
    response = client.request(method, path, json={"description": "must not run"})

    assert response.status_code == 403
    assert calls == [
        ([auth.config.AUTHZ_SERVICE_RESOURCE], "access"),
        (["/ai_model_repo/ns/repo"], expected_action),
    ]
