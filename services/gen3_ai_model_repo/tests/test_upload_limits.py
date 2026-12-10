"""Regression tests for upload request limits before multipart parsing."""

import asyncio
import base64
import json
from typing import Any, cast

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from gen3_ai_model_repo.database.db import get_data_access_layer
from gen3_ai_model_repo.main import get_app
from gen3_ai_model_repo.routes.ai_models_uploads import (
    _cleanup_attempt_objects,
    _iter_commit_records,
    _parse_commit_operations,
    commit_huggingface_files,
)


def _client(monkeypatch, limit: int, dal=None) -> TestClient:
    """Build an app with a small wire limit and a storage sentinel."""
    import gen3_ai_model_repo.main as main

    monkeypatch.setattr(main.config, "COMMIT_MAX_WIRE_BYTES", limit)
    monkeypatch.setattr(main, "get_storage_provider", lambda: (_ for _ in ()).throw(AssertionError("storage called")))
    app = get_app()
    if dal is not None:
        app.dependency_overrides[get_data_access_layer] = lambda: dal
    return TestClient(app)


def test_commit_declared_oversize_is_rejected_without_mutation(monkeypatch):
    """A declared oversized commit is rejected before database or storage access."""

    class DAL:
        async def model_exists(self, *args):
            raise AssertionError("database called")

    client = _client(monkeypatch, 1, DAL())
    response = client.post(
        "/api/models/ns/repo/commit/main",
        content=b"{}\n",
        headers={"content-length": str(3 * 1024 * 1024)},
    )
    assert response.status_code == 413


def test_commit_streamed_oversize_is_rejected_without_mutation(monkeypatch):
    """A chunked oversized commit is rejected without database or storage access."""

    class DAL:
        async def model_exists(self, *args):
            return True

    client = _client(monkeypatch, 1, DAL())

    def chunks():
        yield b"{}\n"
        yield b"x" * (3 * 1024 * 1024)

    response = client.post("/api/models/ns/repo/commit/main", content=chunks())
    assert response.status_code == 413


@pytest.mark.asyncio
async def test_iter_commit_records_rejects_unterminated_oversized_record(monkeypatch):
    """An oversized record is rejected without waiting for a newline."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    monkeypatch.setattr(uploads.config, "COMMIT_MAX_RECORD_BYTES", 4)

    class RequestWithoutNewline:
        headers = {}

        async def stream(self):
            yield b"xxxxx"
            raise AssertionError("parser waited for another chunk")

    with pytest.raises(Exception, match="Commit record exceeds"):
        records = _iter_commit_records(cast(Any, RequestWithoutNewline()))
        await anext(records)


@pytest.mark.asyncio
async def test_iter_commit_records_enforces_operation_count(monkeypatch):
    """File operations are counted incrementally before they are yielded."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    monkeypatch.setattr(uploads.config, "MAX_UPLOAD_FILES", 1)
    request = _stream_request(
        [{"key": "deletedFile", "value": {"path": "a"}}, {"key": "deletedFile", "value": {"path": "b"}}]
    )

    records = _iter_commit_records(request)
    assert await anext(records)
    with pytest.raises(Exception, match="Too many files"):
        await anext(records)


def test_default_record_limit_covers_regular_file_base64_boundary():
    """The default record cap exceeds encoded content below the LFS threshold."""
    from gen3_ai_model_repo import config

    encoded_bytes = ((config.HF_LFS_THRESHOLD_BYTES - 1) * 4 + 2) // 3
    assert encoded_bytes < config.COMMIT_MAX_RECORD_BYTES


def _stream_request(lines: list[dict]) -> Request:
    body = b"\n".join(json.dumps(line).encode() for line in lines)
    consumed = False

    async def receive():
        nonlocal consumed
        if consumed:
            return {"type": "http.disconnect"}
        consumed = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/commit",
            "raw_path": b"/commit",
            "query_string": b"",
            "headers": [],
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("testclient", 123),
            "root_path": "",
        },
        receive,
    )


@pytest.mark.asyncio
async def test_parse_closes_spooled_file_after_malformed_record(monkeypatch):
    """Malformed NDJSON after a regular file does not leak its spool."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    created = []
    original = uploads.tempfile.SpooledTemporaryFile

    def tracked(*args, **kwargs):
        value = original(*args, **kwargs)
        created.append(value)
        return value

    monkeypatch.setattr(uploads.tempfile, "SpooledTemporaryFile", tracked)
    lines = [
        {"key": "file", "value": {"path": "a.txt", "encoding": "base64", "content": base64.b64encode(b"a").decode()}},
        {"key": "file", "value": {"path": "b.txt", "encoding": "base64", "content": "%%%"}},
    ]
    with pytest.raises(Exception, match="Invalid base64"):
        await _parse_commit_operations(_stream_request(lines))
    assert created and all(file.closed for file in created)


@pytest.mark.asyncio
async def test_parse_closes_spooled_file_after_aggregate_limit(monkeypatch):
    """Aggregate decoded-byte rejection closes earlier spooled files."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    created = []
    original = uploads.tempfile.SpooledTemporaryFile

    def tracked(*args, **kwargs):
        value = original(*args, **kwargs)
        created.append(value)
        return value

    monkeypatch.setattr(uploads.tempfile, "SpooledTemporaryFile", tracked)
    monkeypatch.setattr(uploads.config, "MAX_UPLOAD_BYTES", 1)
    lines = [
        {"key": "file", "value": {"path": "a.txt", "encoding": "base64", "content": base64.b64encode(b"a").decode()}},
        {"key": "file", "value": {"path": "b.txt", "encoding": "base64", "content": base64.b64encode(b"b").decode()}},
    ]
    with pytest.raises(Exception, match="Total inline commit size"):
        await _parse_commit_operations(_stream_request(lines))
    assert created and all(file.closed for file in created)


@pytest.mark.asyncio
async def test_inline_file_below_lfs_threshold_is_accepted(monkeypatch):
    """Inline content strictly below the LFS threshold is staged successfully."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    monkeypatch.setattr(uploads.config, "HF_LFS_THRESHOLD_BYTES", 4)
    monkeypatch.setattr(uploads.config, "COMMIT_MAX_RECORD_BYTES", 1024)
    additions, lfs_additions, deletes = await _parse_commit_operations(
        _stream_request([_regular_record(content=b"abc")])
    )
    try:
        assert [(path, size) for path, _, size, _ in additions] == [("a.txt", 3)]
        assert lfs_additions == []
        assert deletes == []
    finally:
        for _, staged_file, _, _ in additions:
            staged_file.close()


@pytest.mark.asyncio
async def test_oversized_first_inline_file_is_rejected_before_spooling(monkeypatch):
    """An oversized first inline file is rejected before temporary allocation."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    created = []
    monkeypatch.setattr(uploads.config, "HF_LFS_THRESHOLD_BYTES", 4)
    monkeypatch.setattr(uploads.config, "COMMIT_MAX_RECORD_BYTES", 1024)
    monkeypatch.setattr(
        uploads.tempfile,
        "SpooledTemporaryFile",
        lambda *args, **kwargs: created.append(object()),
    )
    with pytest.raises(HTTPException) as raised:
        await _parse_commit_operations(_stream_request([_regular_record(content=b"abcd")]))
    assert raised.value.status_code == 422
    assert raised.value.detail == "Files at or above the LFS threshold must use LFS"
    assert created == []


@pytest.mark.asyncio
async def test_threshold_failure_closes_prior_inline_spool(monkeypatch):
    """A later threshold failure closes a previously staged inline file."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    created = []
    original = uploads.tempfile.SpooledTemporaryFile
    monkeypatch.setattr(uploads.config, "HF_LFS_THRESHOLD_BYTES", 4)
    monkeypatch.setattr(uploads.config, "COMMIT_MAX_RECORD_BYTES", 1024)
    monkeypatch.setattr(
        uploads.tempfile,
        "SpooledTemporaryFile",
        lambda *args, **kwargs: created.append(original(*args, **kwargs)) or created[-1],
    )
    with pytest.raises(HTTPException) as raised:
        await _parse_commit_operations(
            _stream_request([_regular_record(content=b"abc"), _regular_record(path="large", content=b"abcd")])
        )
    assert raised.value.status_code == 422
    assert raised.value.detail == "Files at or above the LFS threshold must use LFS"
    assert created and all(file.closed for file in created)


@pytest.mark.asyncio
async def test_parse_cancellation_closes_spooled_file(monkeypatch):
    """Cancellation during parsing closes files already owned by the attempt."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    created = []
    original = uploads.tempfile.SpooledTemporaryFile

    def tracked(*args, **kwargs):
        value = original(*args, **kwargs)
        created.append(value)
        return value

    monkeypatch.setattr(uploads.tempfile, "SpooledTemporaryFile", tracked)

    class CancelRequest:
        headers = {}

        async def stream(self):
            yield (
                json.dumps(
                    {
                        "key": "file",
                        "value": {"path": "a", "encoding": "base64", "content": base64.b64encode(b"a").decode()},
                    }
                ).encode()
                + b"\n"
            )
            raise asyncio.CancelledError

    import asyncio

    with pytest.raises(asyncio.CancelledError):
        await _parse_commit_operations(cast(Any, CancelRequest()))
    assert created and all(file.closed for file in created)


@pytest.mark.asyncio
async def test_cleanup_failure_does_not_replace_original_exception(caplog):
    """Attempt cleanup logs failures without changing the original error."""

    class Provider:
        async def delete_file(self, object_key):
            raise RuntimeError(f"cleanup failed for {object_key}")

    await _cleanup_attempt_objects(Provider(), ["attempt-key"], namespace="ns", repo="repo")
    assert "cleanup failed" in caplog.text


class _CommitProvider:
    def __init__(self):
        self.objects = {"existing": b"keep"}
        self.uploaded = []
        self.fail_upload = False

    async def upload_stream(self, stream, object_key):
        self.objects[object_key] = stream.read()
        self.uploaded.append(object_key)
        if self.fail_upload:
            raise RuntimeError("storage write failed")

    async def delete_file(self, object_key):
        self.objects.pop(object_key, None)

    async def get_file_metadata(self, object_key):
        return {"size": len(self.objects[object_key]), "checksum_sha256": ""}


class _CommitDAL:
    def __init__(self, outcome=None):
        self.outcome = outcome
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.rows = []

    async def model_exists(self, *args):
        return True

    async def get_active_intent_by_checksum(self, *args):
        return None

    async def commit_huggingface_revision(self, *args):
        self.started.set()
        await self.release.wait()
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        self.rows.append(args[3])
        return "commit-sha", []

    async def storage_key_is_referenced(self, *args):
        return False


def _commit_request(records):
    return _stream_request(records)


def _regular_record(path="a.txt", content=b"payload"):
    return {"key": "file", "value": {"path": path, "encoding": "base64", "content": base64.b64encode(content).decode()}}


@pytest.mark.asyncio
async def test_threshold_rejection_does_not_write_or_complete(monkeypatch):
    """Commit threshold rejection preserves storage and skips completion."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    provider = _CommitProvider()
    dal = _CommitDAL()
    monkeypatch.setattr(uploads.config, "HF_LFS_THRESHOLD_BYTES", 4)
    monkeypatch.setattr(uploads.config, "COMMIT_MAX_RECORD_BYTES", 1024)
    monkeypatch.setattr(uploads, "get_storage_provider", lambda: provider)
    with pytest.raises(HTTPException) as raised:
        await commit_huggingface_files(
            "ns", "repo", "main", _commit_request([_regular_record(content=b"abcd")]), cast(Any, dal)
        )
    assert raised.value.status_code == 422
    assert provider.objects == {"existing": b"keep"}
    assert not provider.uploaded
    assert not dal.rows


@pytest.mark.asyncio
async def test_aggregate_rejection_does_not_write_or_complete(monkeypatch):
    """Aggregate inline-size rejection preserves storage and skips completion."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    provider = _CommitProvider()
    dal = _CommitDAL()
    monkeypatch.setattr(uploads.config, "MAX_UPLOAD_BYTES", 3)
    monkeypatch.setattr(uploads.config, "COMMIT_MAX_RECORD_BYTES", 1024)
    monkeypatch.setattr(uploads, "get_storage_provider", lambda: provider)
    with pytest.raises(HTTPException) as raised:
        await commit_huggingface_files(
            "ns",
            "repo",
            "main",
            _commit_request([_regular_record(content=b"ab"), _regular_record(path="b", content=b"cd")]),
            cast(Any, dal),
        )
    assert raised.value.status_code == 413
    assert provider.objects == {"existing": b"keep"}
    assert not provider.uploaded
    assert not dal.rows


@pytest.mark.asyncio
async def test_invalid_lfs_reference_after_regular_file_cleans_spool(monkeypatch):
    """A mixed regular/invalid-LFS commit makes no storage or DB mutation."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    provider = _CommitProvider()
    dal = _CommitDAL()
    created = []
    original = uploads.tempfile.SpooledTemporaryFile
    monkeypatch.setattr(
        uploads.tempfile, "SpooledTemporaryFile", lambda *a, **k: created.append(original(*a, **k)) or created[-1]
    )
    monkeypatch.setattr(uploads, "get_storage_provider", lambda: provider)
    records = [_regular_record(), {"key": "lfsFile", "value": {"path": "large.bin", "oid": "a" * 64, "size": 10}}]
    with pytest.raises(Exception, match="No active LFS"):
        await commit_huggingface_files("ns", "repo", "main", _commit_request(records), cast(Any, dal))
    assert all(file.closed for file in created)
    assert provider.objects == {"existing": b"keep"}
    assert not dal.rows


@pytest.mark.asyncio
async def test_partial_storage_failure_cleans_attempt_objects_and_preserves_existing(monkeypatch):
    """A later storage failure removes registered attempt keys only."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    provider = _CommitProvider()
    provider.fail_upload = True
    dal = _CommitDAL()
    monkeypatch.setattr(uploads, "get_storage_provider", lambda: provider)
    with pytest.raises(RuntimeError, match="storage write failed"):
        await commit_huggingface_files("ns", "repo", "main", _commit_request([_regular_record()]), cast(Any, dal))
    assert provider.objects == {"existing": b"keep"}
    assert not dal.rows


@pytest.mark.asyncio
async def test_database_failure_after_staging_cleans_attempt_object(monkeypatch):
    """Database completion failure removes staged objects and rows remain absent."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    provider = _CommitProvider()
    dal = _CommitDAL(RuntimeError("database completion failed"))
    dal.release.set()
    monkeypatch.setattr(uploads, "get_storage_provider", lambda: provider)
    with pytest.raises(RuntimeError, match="database completion failed"):
        await commit_huggingface_files("ns", "repo", "main", _commit_request([_regular_record()]), cast(Any, dal))
    assert provider.objects == {"existing": b"keep"}
    assert not dal.rows


@pytest.mark.asyncio
async def test_cancellation_during_completion_preserves_eventual_commit(monkeypatch):
    """Cancellation waits for a successful shielded completion and preserves objects."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    provider = _CommitProvider()
    dal = _CommitDAL()
    monkeypatch.setattr(uploads, "get_storage_provider", lambda: provider)
    task = asyncio.create_task(
        commit_huggingface_files("ns", "repo", "main", _commit_request([_regular_record()]), cast(Any, dal))
    )
    await dal.started.wait()
    task.cancel()
    dal.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.done()
    assert dal.rows and provider.objects != {"existing": b"keep"}


@pytest.mark.asyncio
async def test_cancellation_during_completion_rolls_back_cleanup(monkeypatch):
    """Cancellation with a failed completion cleans staged objects."""
    import gen3_ai_model_repo.routes.ai_models_uploads as uploads

    provider = _CommitProvider()
    dal = _CommitDAL(RuntimeError("rollback"))
    monkeypatch.setattr(uploads, "get_storage_provider", lambda: provider)
    task = asyncio.create_task(
        commit_huggingface_files("ns", "repo", "main", _commit_request([_regular_record()]), cast(Any, dal))
    )
    await dal.started.wait()
    task.cancel()
    dal.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert provider.objects == {"existing": b"keep"}
    assert not dal.rows
