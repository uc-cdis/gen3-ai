"""Isolated PostgreSQL and real-service fixtures for Model Repo tests."""

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import cast

# Must be set before test modules import huggingface_hub, which otherwise may
# resolve a developer's cached token during client construction.
os.environ["HF_HUB_DISABLE_XET"] = "true"
os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "true"

import asyncpg
import pytest

STATE: dict[str, object] = {}


def _run(coro):
    return asyncio.run(coro)


def _url(database: str) -> str:
    return "postgresql://{}:{}@{}:{}/{}".format(
        os.environ.get("PGUSER", "postgres"),
        os.environ.get("PGPASSWORD", ""),
        os.environ.get("PGHOST", "localhost"),
        os.environ.get("PGPORT", "5432"),
        database,
    )


async def _create(name: str) -> None:
    conn = await asyncpg.connect(_url(os.environ.get("PGDATABASE", "postgres")))
    try:
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


async def _drop(name: str) -> None:
    conn = await asyncpg.connect(_url(os.environ.get("PGDATABASE", "postgres")))
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()",
            name,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        await conn.close()


async def _reset(url: str) -> None:
    conn = await asyncpg.connect(url)
    try:
        await conn.execute("TRUNCATE TABLE model_upload_intents, model_files, model_revisions, models CASCADE")
    finally:
        await conn.close()


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pytest_configure(config):
    """Create one migrated database and service process for each xdist worker."""
    if config.getoption("numprocesses", default=0):
        # The xdist controller must not create resources; each worker owns its own set.
        return
    root = Path(__file__).resolve().parents[1]
    work = Path(tempfile.mkdtemp(prefix="gen3-model-repo-tests-"))
    name = f"gen3_model_repo_{os.environ.get('PYTEST_XDIST_WORKER', 'master')}_{secrets.token_hex(5)}"
    _run(_create(name))
    database_url = _url(name) + "?sslmode=disable"
    metrics_path = (
        Path(os.environ["PROMETHEUS_MULTIPROC_DIR"]) if os.environ.get("MODEL_REPO_METRICS_CHILD") else work / "metrics"
    )
    env = os.environ.copy()
    env.update(
        DEBUG="false",
        DEBUG_SKIP_AUTH="true",
        DB_CONNECTION_STRING=database_url,
        GEN3_AI_MODEL_REPO_TEST_DATABASE_URL=database_url,
        GEN3_AI_MODEL_REPO_TEST_ADMIN_DATABASE_URL=_url(os.environ.get("PGDATABASE", "postgres")),
        STORAGE_PROVIDER="local",
        LOCAL_STORAGE_PATH=str(work / "storage"),
        PROMETHEUS_MULTIPROC_DIR=str(metrics_path),
        ENABLE_OPENTELEMETRY_TRACES="false",
        HF_HUB_DISABLE_XET="true",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="true",
    )
    (work / "storage").mkdir()
    metrics_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "dbmate",
            "-u",
            database_url,
            "--schema-file",
            str(work / "schema.sql"),
            "-d",
            str(root / "db/migrations"),
            "up",
        ],
        check=True,
        cwd=root,
        env=env,
    )
    if os.environ.get("MODEL_REPO_METRICS_CHILD"):
        os.environ.update(env)
        STATE.update(database=name, database_url=database_url, work=work)
        return

    port = _port()
    env["GEN3_AI_MODEL_REPO_TEST_URL"] = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "gen3_ai_model_repo.main:app_instance",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=root,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            if process.poll() is not None:
                raise RuntimeError("Model Repo service failed to start") from None
            time.sleep(0.1)
    else:
        process.terminate()
        raise RuntimeError("Model Repo service did not become reachable")
    os.environ.update(env)
    STATE.update(database=name, database_url=database_url, process=process, work=work)


def pytest_unconfigure(config):
    """Clean up only the worker resources created by this fixture."""
    del config
    process = cast(subprocess.Popen, STATE.get("process"))
    if process:
        try:
            process.terminate()
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        finally:
            process.stdout and process.stdout.close()
            process.stderr and process.stderr.close()
    if STATE.get("database"):
        _run(_drop(str(STATE["database"])))
    work = cast(Path | None, STATE.get("work"))
    if work:
        import shutil

        shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(autouse=True)
def reset_database_and_storage():
    """Reset the worker database and storage provider around each test."""
    from gen3_ai_model_repo.storage.helpers import reset_storage_provider

    _run(_reset(str(STATE["database_url"])))
    reset_storage_provider()
    yield
    reset_storage_provider()
