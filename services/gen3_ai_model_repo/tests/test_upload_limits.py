"""Regression tests for upload request limits before multipart parsing."""

from fastapi.testclient import TestClient

from gen3_ai_model_repo.main import get_app


def _client(monkeypatch, limit: int) -> TestClient:
    """Build an app with a small wire limit and a storage sentinel."""
    import gen3_ai_model_repo.main as main

    monkeypatch.setattr(main.config, "MAX_UPLOAD_BYTES", limit)
    monkeypatch.setattr(main, "get_storage_provider", lambda: (_ for _ in ()).throw(AssertionError("storage called")))
    return TestClient(get_app())


def test_commit_declared_oversize_is_rejected_without_mutation(monkeypatch):
    """A declared oversized commit is rejected before database or storage access."""
    import gen3_ai_model_repo.routes.ai_models_uploads as upload_routes

    monkeypatch.setattr(
        upload_routes, "db_model_exists", lambda *args: (_ for _ in ()).throw(AssertionError("database called"))
    )
    client = _client(monkeypatch, 1)
    response = client.post(
        "/api/models/ns/repo/commit/main",
        content=b"{}\n",
        headers={"content-length": str(3 * 1024 * 1024)},
    )
    assert response.status_code == 413


def test_commit_streamed_oversize_is_rejected_without_mutation(monkeypatch):
    """A chunked oversized commit is rejected without database or storage access."""
    import gen3_ai_model_repo.routes.ai_models_uploads as upload_routes

    monkeypatch.setattr(
        upload_routes, "db_model_exists", lambda *args: (_ for _ in ()).throw(AssertionError("database called"))
    )
    client = _client(monkeypatch, 1)

    def chunks():
        yield b"{}\n"
        yield b"x" * (3 * 1024 * 1024)

    response = client.post("/api/models/ns/repo/commit/main", content=chunks())
    assert response.status_code == 413
