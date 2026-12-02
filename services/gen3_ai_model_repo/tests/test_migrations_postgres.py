"""Fresh-database lifecycle tests for the consolidated Model Repo migration."""

import difflib
import os
import re
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest

SERVICE_OBJECTS = ("models", "model_revisions", "model_files", "model_upload_intents")
MIGRATIONS = Path(__file__).parents[1] / "db" / "migrations"
TRACKED_SCHEMA = Path(__file__).parents[1] / "db" / "schema.sql"


def _normalize_dump(contents: str) -> str:
    """Normalize pg_dump's per-run restriction token before comparison."""
    contents = re.sub(r"^\\(restrict|unrestrict) .*$", r"\1 normalized", contents, flags=re.MULTILINE)
    return re.sub(r"^ALTER TABLE ONLY .* SET \(pg_attver=\d+\);\n", "", contents, flags=re.MULTILINE)


async def _create_database(admin: asyncpg.Connection, name: str) -> None:
    """Create a uniquely named disposable database."""
    await admin.execute(f'CREATE DATABASE "{name}"')


async def _drop_database(admin: asyncpg.Connection, name: str) -> None:
    """Drop only the database created by this test."""
    await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _dbmate(database_url: str, schema_file: str, action: str) -> None:
    """Run dbmate against one disposable database."""
    subprocess.run(
        [
            "dbmate",
            "-u",
            f"{database_url}?sslmode=disable",
            "--schema-file",
            schema_file,
            "-d",
            str(MIGRATIONS),
            "--wait",
            action,
        ],
        check=True,
    )


def _dump(database_url: str) -> str:
    """Dump a disposable database's schema without ownership noise."""
    result = subprocess.run(
        [
            "pg_dump",
            "--schema-only",
            "--no-owner",
            "--no-privileges",
            "--no-comments",
            "--exclude-table=schema_migrations",
            database_url,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return _normalize_dump(result.stdout)


@pytest.mark.asyncio
async def test_consolidated_migration_up_down_reapply_and_schema_load():
    """Verify migration lifecycle and tracked schema on isolated databases."""
    admin_url = os.environ["GEN3_AI_MODEL_REPO_TEST_ADMIN_DATABASE_URL"]
    admin = await asyncpg.connect(admin_url)
    migration_db = f"migration_{uuid4().hex[:16]}"
    schema_db = f"schema_{uuid4().hex[:16]}"
    migration_url = admin_url.rsplit("/", 1)[0] + f"/{migration_db}"
    schema_url = admin_url.rsplit("/", 1)[0] + f"/{schema_db}"
    try:
        await _create_database(admin, migration_db)
        await _create_database(admin, schema_db)
        with tempfile.TemporaryDirectory(prefix="model-repo-migration-") as work_dir:
            generated_schema = str(Path(work_dir) / "generated.sql")
            _dbmate(migration_url, generated_schema, "up")
            async with asyncpg.create_pool(migration_url) as pool:
                async with pool.acquire() as connection:
                    found = {
                        row["table_name"]
                        for row in await connection.fetch(
                            """SELECT table_name FROM information_schema.tables
                               WHERE table_schema='public' AND table_name = ANY($1::text[])""",
                            list(SERVICE_OBJECTS),
                        )
                    }
                    assert found == set(SERVICE_OBJECTS)
                    assert await connection.fetchval("SELECT 1 FROM pg_indexes WHERE indexname='idx_model_files_path'")
                    assert (
                        await connection.fetchval(
                            "SELECT is_nullable FROM information_schema.columns WHERE table_name='model_files' AND column_name='content_sha'"
                        )
                        == "YES"
                    )
                    assert (
                        await connection.fetchval(
                            "SELECT is_nullable FROM information_schema.columns WHERE table_name='model_files' AND column_name='s3_key'"
                        )
                        == "NO"
                    )
            up_schema = _dump(migration_url)
            _dbmate(migration_url, generated_schema, "down")
            connection = await asyncpg.connect(migration_url)
            try:
                remaining = await connection.fetchval(
                    "SELECT count(*) FROM pg_class WHERE relkind IN ('r','p') AND relname = ANY($1::text[])",
                    list(SERVICE_OBJECTS),
                )
                assert remaining == 0
                assert (
                    await connection.fetchval("SELECT count(*) FROM pg_proc WHERE proname='update_models_updated_at'")
                    == 0
                )
            finally:
                await connection.close()
            _dbmate(migration_url, generated_schema, "up")
            reapplied_schema = _dump(migration_url)
            assert reapplied_schema == up_schema, "reapply diff:\n" + "".join(
                difflib.unified_diff(up_schema.splitlines(True), reapplied_schema.splitlines(True))
            )

            _dbmate(schema_url, str(TRACKED_SCHEMA), "load")
            loaded_schema = _dump(schema_url)
            assert loaded_schema == up_schema, "tracked schema diff:\n" + "".join(
                difflib.unified_diff(up_schema.splitlines(True), loaded_schema.splitlines(True))
            )
    finally:
        await _drop_database(admin, migration_db)
        await _drop_database(admin, schema_db)
        await admin.close()
