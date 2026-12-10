"""Black-box local-storage route regression tests."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gen3_ai_model_repo.auth import verify_authorization
from gen3_ai_model_repo.database.db import get_data_access_layer
from gen3_ai_model_repo.routes.ai_models_files import ai_models_files_router
from gen3_ai_model_repo.storage.local import LocalStorageProvider


def test_missing_local_storage_object_is_not_reported_as_available(monkeypatch, tmp_path: Path):
    """A stale DB row returns 404 for both GET and HEAD."""
    import gen3_ai_model_repo.routes.ai_models_files as file_routes

    provider = LocalStorageProvider(str(tmp_path))
    record = {"object_key": "ns/repo/main/missing.bin", "size": 1, "sha": "sha", "etag": "etag"}

    async def file_record(*args, **kwargs):
        del args, kwargs
        return record

    async def auth_override():
        return None

    monkeypatch.setattr(file_routes, "get_storage_provider", lambda: provider)
    app = FastAPI()
    app.include_router(ai_models_files_router)
    app.dependency_overrides[verify_authorization] = auth_override

    class DAL:
        get_file_record = staticmethod(file_record)

    app.dependency_overrides[get_data_access_layer] = lambda: DAL()
    with TestClient(app) as client:
        assert client.get("/ns/repo/resolve/main/missing.bin").status_code == 404
        assert client.head("/ns/repo/resolve/main/missing.bin").status_code == 404
