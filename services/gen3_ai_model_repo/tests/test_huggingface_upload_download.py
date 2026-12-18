"""
Opt-in black-box tests for the Hugging Face client contract.

These tests require a separately running service and a real ``huggingface_hub``
installation.  They deliberately do not replace client calls with handcrafted
HTTP requests.
"""

import hashlib
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import huggingface_hub
import pytest


def _client_settings() -> tuple[str, str | None, str]:
    """Return the endpoint, optional token, and namespace for the test run."""
    endpoint = os.environ["GEN3_AI_MODEL_REPO_TEST_URL"]
    token = None
    if os.environ.get("DEBUG_SKIP_AUTH", "false").lower() != "true":
        raise RuntimeError("HF tests require DEBUG_SKIP_AUTH=true when no token is configured")
    namespace = os.environ.get("GEN3_AI_MODEL_REPO_TEST_NAMESPACE", "hf-client-test")
    return endpoint.rstrip("/"), token, namespace


def _write_fixture_tree(root: Path, replacement: bytes) -> dict[str, bytes]:
    """Create the model-shaped fixture and return its expected file bytes."""
    expected = {
        "config.json": replacement,
        "model.safetensors": b"test-safetensors-payload",
        "large-model.bin": b"LFS-A" * (11 * 1024 * 1024),
        "tokenizer.json": b'{"version": "1.0"}\n',
        "tokenizer_config.json": b'{"do_lower_case": true}\n',
        "1_Pooling/config.json": b'{"word_embedding_dimension": 8}\n',
    }
    for name, content in expected.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return expected


def _assert_snapshot(snapshot_dir: str, expected: dict[str, bytes]) -> None:
    """Assert that a snapshot has exactly the expected non-empty files."""
    root = Path(snapshot_dir)
    entries = []
    broken_links = []
    for path in root.rglob("*"):
        if path.is_symlink():
            entries.append(f"symlink {path.relative_to(root)} -> {path.resolve(strict=False)}")
            if not path.exists():
                broken_links.append(str(path.relative_to(root)))
        elif path.is_file():
            entries.append(f"file {path.relative_to(root)}")
    actual = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    if not actual:
        raise AssertionError(
            f"snapshot_download returned {snapshot_dir!r} with no files; "
            f"entries={entries!r}, broken_links={broken_links!r}"
        )
    assert set(actual) == set(expected)
    assert actual == expected
    assert all(content for content in actual.values())


@pytest.mark.integration
def test_huggingface_upload_download_round_trip(tmp_path: Path) -> None:
    """Exercise HfApi repository writes, metadata, replacement, deletion, and snapshots."""
    endpoint, token, namespace = _client_settings()
    api = huggingface_hub.HfApi(endpoint=endpoint, token=False)
    repo_id = f"{namespace}/repo-{uuid4().hex}"
    source = tmp_path / "source"
    expected = _write_fixture_tree(source, b'{"hidden_size": 8}\n')
    created = False

    try:
        repo_url = api.create_repo(repo_id=repo_id, repo_type="model", exist_ok=False, token=False)
        created = True
        assert repo_id in str(repo_url)
        api.upload_file(
            path_or_fileobj=str(source / "config.json"),
            path_in_repo="config.json",
            repo_id=repo_id,
            revision="main",
            token=False,
        )
        api.upload_folder(repo_id=repo_id, folder_path=str(source), revision="main", token=False)

        info = api.model_info(repo_id, revision="main", files_metadata=True, token=False)
        siblings = {sibling.rfilename: sibling for sibling in (info.siblings or [])}
        assert set(siblings) == set(expected)
        assert all((sibling.size or 0) > 0 for sibling in siblings.values())
        import httpx

        headers = {"Authorization": f"Bearer {token}"} if token else {}
        with httpx.Client(base_url=endpoint, headers=headers, follow_redirects=False) as client:
            revision_response = client.get(f"/api/models/{namespace}/{repo_id.split('/', 1)[1]}/revision/main")
            assert revision_response.status_code == 200, revision_response.text
            assert revision_response.json()["sha"] == info.sha
            for filename, content in expected.items():
                expected_etag = hashlib.sha256(content).hexdigest()
                resolve_path = f"/{namespace}/{repo_id.split('/', 1)[1]}/resolve/main/{filename}"
                for method in ("head", "get"):
                    response = client.request(method, resolve_path)
                    assert response.status_code in {200, 302}, response.text
                    assert response.headers["x-repo-commit"] == info.sha
                    assert response.headers["x-linked-etag"].strip('"') == expected_etag
                    assert response.headers["x-linked-size"] == str(len(content))
                    if response.status_code == 200:
                        assert response.headers.get("content-length") == str(len(content))
                    if method == "get" and response.status_code == 200:
                        assert response.content == content

        first_cache = tmp_path / "cache-first"
        first_snapshot = huggingface_hub.snapshot_download(
            repo_id=repo_id,
            revision="main",
            cache_dir=str(first_cache),
            endpoint=endpoint,
            token=False,
            force_download=True,
        )
        _assert_snapshot(first_snapshot, expected)
        with ThreadPoolExecutor(max_workers=2) as executor:
            concurrent_snapshots = list(
                executor.map(
                    lambda index: huggingface_hub.snapshot_download(
                        repo_id=repo_id,
                        revision="main",
                        cache_dir=str(tmp_path / f"cache-concurrent-{index}"),
                        endpoint=endpoint,
                        token=False,
                        force_download=True,
                    ),
                    range(2),
                )
            )
        for concurrent_snapshot in concurrent_snapshots:
            _assert_snapshot(concurrent_snapshot, expected)

        replacement = b'{"hidden_size": 16}\n'
        replacement_path = tmp_path / "replacement.json"
        replacement_path.write_bytes(replacement)
        api.upload_file(
            path_or_fileobj=str(replacement_path),
            path_in_repo="config.json",
            repo_id=repo_id,
            revision="main",
            token=False,
        )
        api.delete_file(
            path_in_repo="tokenizer_config.json",
            repo_id=repo_id,
            revision="main",
            commit_message="remove tokenizer config",
            token=False,
        )
        expected["config.json"] = replacement
        del expected["tokenizer_config.json"]

        second_cache = tmp_path / "cache-second"
        second_snapshot = huggingface_hub.snapshot_download(
            repo_id=repo_id,
            revision="main",
            cache_dir=str(second_cache),
            endpoint=endpoint,
            token=False,
            force_download=True,
        )
        _assert_snapshot(second_snapshot, expected)
    finally:
        if created:
            original_error = sys.exc_info()[0]
            try:
                api.delete_repo(repo_id=repo_id, repo_type="model", token=False)
            except BaseException as cleanup_error:
                if original_error is not None:
                    print(f"repository cleanup failed for {repo_id}: {cleanup_error}", file=sys.stderr)
                else:
                    raise AssertionError(f"repository cleanup failed for {repo_id}") from cleanup_error


@pytest.mark.integration
def test_hf_same_cache_replacement_and_deletion_refreshes_snapshot(tmp_path: Path) -> None:
    """A same-cache snapshot follows replacement/deletion without stale files."""
    endpoint, token, namespace = _client_settings()
    api = huggingface_hub.HfApi(endpoint=endpoint, token=False)
    repo_id = f"{namespace}/same-cache-{uuid4().hex}"
    source = tmp_path / "same-cache-source"
    source.mkdir()
    (source / "keep.txt").write_bytes(b"keep")
    (source / "replace.txt").write_bytes(b"before")
    (source / "remove.txt").write_bytes(b"remove")
    cache = tmp_path / "same-cache"
    created = False
    try:
        api.create_repo(repo_id=repo_id, repo_type="model", exist_ok=False, token=False)
        created = True
        api.upload_folder(repo_id=repo_id, folder_path=str(source), revision="main", token=False)
        first_info = api.model_info(repo_id, revision="main", token=False)
        first_snapshot = huggingface_hub.snapshot_download(
            repo_id=repo_id, revision="main", cache_dir=str(cache), endpoint=endpoint, token=False
        )
        first_expected = {"keep.txt": b"keep", "replace.txt": b"before", "remove.txt": b"remove"}
        _assert_snapshot(first_snapshot, first_expected)
        original_snapshot = {path: (Path(first_snapshot) / path).read_bytes() for path in first_expected}

        replacement = tmp_path / "replacement.txt"
        replacement.write_bytes(b"after")
        api.upload_file(
            path_or_fileobj=str(replacement), path_in_repo="replace.txt", repo_id=repo_id, revision="main", token=False
        )
        api.delete_file(path_in_repo="remove.txt", repo_id=repo_id, revision="main", token=False)
        second_info = api.model_info(repo_id, revision="main", token=False)
        second_snapshot = huggingface_hub.snapshot_download(
            repo_id=repo_id, revision="main", cache_dir=str(cache), endpoint=endpoint, token=False
        )
        _assert_snapshot(second_snapshot, {"keep.txt": b"keep", "replace.txt": b"after"})
        assert second_info.sha != first_info.sha
        assert {path: (Path(first_snapshot) / path).read_bytes() for path in first_expected} == original_snapshot
    finally:
        if created:
            api.delete_repo(repo_id=repo_id, repo_type="model", token=False)


@pytest.mark.integration
def test_huggingface_non_default_revision_metadata_and_snapshot(tmp_path: Path) -> None:
    """Verify real HfApi revision requests use the named revision route."""
    endpoint, token, namespace = _client_settings()
    api = huggingface_hub.HfApi(endpoint=endpoint, token=False)
    repo_id = f"{namespace}/revision-{uuid4().hex}"
    revision = "release"
    content = b"non-default-revision-bytes\n"
    source = tmp_path / "revision.txt"
    source.write_bytes(content)
    session = cast(Any, huggingface_hub.utils.get_session())
    seen_paths: list[str] = []

    def capture(request):
        seen_paths.append(request.url.path)

    session.event_hooks.setdefault("request", []).append(capture)
    created = False
    try:
        api.create_repo(repo_id=repo_id, repo_type="model", token=False)
        created = True
        api.upload_file(
            path_or_fileobj=str(source),
            path_in_repo="revision.txt",
            repo_id=repo_id,
            revision=revision,
            token=False,
        )
        info = api.model_info(repo_id, revision=revision, token=False)
        assert info.sha
        snapshot = huggingface_hub.snapshot_download(
            repo_id=repo_id,
            revision=revision,
            cache_dir=str(tmp_path / "revision-cache"),
            endpoint=endpoint,
            token=False,
        )
        _assert_snapshot(snapshot, {"revision.txt": content})
        assert f"/api/models/{repo_id}/revision/{revision}" in seen_paths
        assert any(path.endswith(f"/{repo_id}/resolve/{info.sha}/revision.txt") for path in seen_paths)
    finally:
        session.event_hooks["request"].remove(capture)
        if created:
            api.delete_repo(repo_id=repo_id, repo_type="model", token=False)


@pytest.mark.integration
def test_hf_list_models_search_limit_and_model_info_parsing(tmp_path: Path) -> None:
    """Exercise the real list-models contract with search and a result limit."""
    del tmp_path
    endpoint, token, namespace = _client_settings()
    api = huggingface_hub.HfApi(endpoint=endpoint, token=False)
    prefix = f"list-{uuid4().hex}"
    repo_ids = [f"{namespace}/{prefix}-{index}" for index in range(2)]
    created: list[str] = []
    try:
        for repo_id in repo_ids:
            api.create_repo(repo_id=repo_id, repo_type="model", token=False)
            created.append(repo_id)
        models = list(api.list_models(search=prefix, limit=1, token=False))
        assert len(models) == 1
        assert isinstance(models[0], huggingface_hub.hf_api.ModelInfo)
        assert models[0].id in repo_ids
        assert models[0].id.startswith(f"{namespace}/{prefix}-")
    finally:
        for repo_id in created:
            api.delete_repo(repo_id=repo_id, repo_type="model", token=False)


@pytest.mark.integration
def test_hf_cli_upload_and_download_round_trip(tmp_path: Path) -> None:
    """Exercise the installed ``hf`` executable and reject empty downloads."""
    endpoint, token, namespace = _client_settings()
    hf = shutil.which("hf")
    if not hf:
        raise RuntimeError("the hf executable is required by the default Model Repo test workflow")
    api = huggingface_hub.HfApi(endpoint=endpoint, token=False)
    repo_id = f"{namespace}/cli-{uuid4().hex}"
    source = tmp_path / "cli-source"
    expected = _write_fixture_tree(source, b'{"cli": true}\n')
    created = False
    child_env = os.environ.copy()
    child_env["HF_ENDPOINT"] = endpoint
    if token:
        child_env.pop("HF_TOKEN", None)
        child_env.pop("HUGGINGFACE_HUB_TOKEN", None)

    try:
        api.create_repo(repo_id=repo_id, repo_type="model", exist_ok=False, token=False)
        created = True
        upload = subprocess.run(
            [hf, "upload", repo_id, str(source), "--repo-type", "model", "--revision", "main"],
            env=child_env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert upload.returncode == 0, f"hf upload failed:\n{upload.stdout}\n{upload.stderr}"

        destination = tmp_path / "cli-download"
        download = subprocess.run(
            [hf, "download", repo_id, "--repo-type", "model", "--revision", "main", "--local-dir", str(destination)],
            env=child_env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert download.returncode == 0, f"hf download failed:\n{download.stdout}\n{download.stderr}"
        downloaded = {
            path.relative_to(destination).as_posix(): path.read_bytes()
            for path in destination.rglob("*")
            if path.is_file() and ".cache/huggingface" not in path.relative_to(destination).as_posix()
        }
        assert downloaded, "hf download exited successfully but produced zero files"
        assert downloaded == expected
    finally:
        if created:
            original_error = sys.exc_info()[0]
            try:
                api.delete_repo(repo_id=repo_id, repo_type="model", token=False)
            except BaseException as cleanup_error:
                if original_error is not None:
                    print(f"repository cleanup failed for {repo_id}: {cleanup_error}", file=sys.stderr)
                else:
                    raise AssertionError(f"repository cleanup failed for {repo_id}") from cleanup_error
