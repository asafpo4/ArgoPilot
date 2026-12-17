import os
import shutil
import sqlite3
import subprocess
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

import pg_support
from config import parse_database_url
from pg_support import postgres_connection, sqlite_connection
from seeding import seed_postgres
from db import DB_PATH, Connection, create_engine_for, get_db
from main import app

SEED_SCRIPT = DB_PATH.parent / "seed_registry.sh"


def pytest_configure(config: pytest.Config) -> None:
    # Before any fixture runs: the autouse fixture below overwrites DATABASE_URL.
    pg_support.DEVELOPER_DATABASE_URL = pg_support.capture_developer_database_url()


@pytest.fixture(autouse=True)
def isolate_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    # A real environment variable beats .env, so startup never reads the developer's .env.
    # The path does not exist, so a test that forgets the get_db override cannot touch registry.db.
    missing = DB_PATH.parent / "does-not-exist" / "registry.db"
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(missing))


@pytest.fixture(scope="session")
def seed_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A fresh SQLite file from seed_registry.sh, once per session (and per xdist worker).

    Tests copy this file, never the developer's registry.db, which may hold rows from manual use.
    """
    path = tmp_path_factory.mktemp("seed") / "registry.db"
    subprocess.run(["bash", str(SEED_SCRIPT), str(path)], check=True, capture_output=True)
    return path


def use_database(path: Path) -> None:
    def override_get_db() -> Iterator[Connection]:
        conn = sqlite_connection(path)
        try:
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(scope="session")
def pg_base_url() -> str:
    url = pg_support.TestEnv().TEST_DATABASE_URL
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    pg_support.check_comparable_test_url(url)
    pg_support.check_not_developer_database(url, pg_support.DEVELOPER_DATABASE_URL)
    return url


@pytest.fixture
def empty_pg_schema(pg_base_url: str) -> Iterator[str]:
    """A new, empty schema named test_<hex>; dropped by exact name afterwards."""
    name = pg_support.SCHEMA_PREFIX + uuid.uuid4().hex
    with psycopg.connect(pg_base_url, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{name}"')
        try:
            yield name
        finally:
            admin.execute(f'DROP SCHEMA "{name}" CASCADE')


@pytest.fixture
def pg_schema(pg_base_url: str, empty_pg_schema: str) -> str:
    """A schema with the tables and the 15 seed rows, made by the same function as the command."""
    engine = create_engine_for(
        parse_database_url(pg_support.with_options(pg_base_url, f"-csearch_path={empty_pg_schema}"))
    )
    try:
        seed_postgres(engine)
    finally:
        engine.dispose()
    return empty_pg_schema


@pytest.fixture
def pg_app_url(pg_base_url: str, pg_schema: str) -> str:
    return pg_support.with_options(pg_base_url, f"-csearch_path={pg_schema}")


@dataclass
class TestDatabase:
    __test__ = False

    backend: str
    connect: Callable[[], Connection]


@pytest.fixture(params=["sqlite", "postgres"])
def database(request: pytest.FixtureRequest, tmp_path: Path, seed_db: Path) -> TestDatabase:
    if request.param == "sqlite":
        test_db = tmp_path / "registry.db"
        shutil.copy(seed_db, test_db)
        return TestDatabase("sqlite", lambda: sqlite_connection(test_db))
    url = request.getfixturevalue("pg_app_url")
    return TestDatabase("postgres", lambda: postgres_connection(url))


@pytest.fixture
def client(
    request: pytest.FixtureRequest,
    database: TestDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    if database.backend == "sqlite":
        use_database(tmp_path / "registry.db")
    else:
        monkeypatch.setenv("DATABASE_URL", request.getfixturevalue("pg_app_url"))
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture(params=["sqlite", "postgres"])
def unavailable_client(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    if request.param == "sqlite":
        # This file is never created, so connecting with mode=rw fails.
        use_database(tmp_path / "missing.db")
    else:
        base = request.getfixturevalue("pg_base_url")
        monkeypatch.setenv("DATABASE_URL", pg_support.with_url_parts(base, port=1))
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def broken_client() -> Iterator[TestClient]:
    def override_get_db() -> Iterator[Connection]:
        raise RuntimeError("secret internal message")
        yield

    app.dependency_overrides[get_db] = override_get_db
    # A catch-all handler makes TestClient re-raise the error by default, so turn that off.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def break_crops_table(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.param == "sqlite":
        test_db = tmp_path / "registry.db"
        shutil.copy(request.getfixturevalue("seed_db"), test_db)
        drop = sqlite3.connect(test_db)
        drop.execute("DROP TABLE crops")
        drop.commit()
        drop.close()
        use_database(test_db)
    else:
        url = request.getfixturevalue("pg_app_url")
        schema = request.getfixturevalue("pg_schema")
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(f'DROP TABLE "{schema}".crops CASCADE')
        monkeypatch.setenv("DATABASE_URL", url)


@pytest.fixture(params=["sqlite", "postgres"])
def broken_schema_client(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    break_crops_table(request, tmp_path, monkeypatch)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture(params=["sqlite", "postgres"])
def raising_broken_schema_client(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """Like broken_schema_client, but the test client re-raises the error the app did not handle."""
    break_crops_table(request, tmp_path, monkeypatch)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def locked_client(tmp_path: Path, seed_db: Path) -> Iterator[TestClient]:
    test_db = tmp_path / "registry.db"
    shutil.copy(seed_db, test_db)
    lock = sqlite3.connect(test_db)
    lock.execute("BEGIN IMMEDIATE")  # Holds the write lock until the test ends.

    def override_get_db() -> Iterator[Connection]:
        conn = sqlite_connection(test_db)
        # Wait 0.1 s for the lock instead of the default 5 s, so the test stays fast.
        conn.execute("PRAGMA busy_timeout = 100")
        try:
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    lock.rollback()
    lock.close()
