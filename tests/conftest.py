"""Test fixtures: connect to the test database, create a dedicated schema, run
Alembic migrations, truncate between tests, and drop the schema at the end.

Environment variables (never committed):
  ACAD_TEST_DATABASE_URL  postgresql+psycopg://user:<password>@host:5432/dbname
  ACAD_TEST_SCHEMA        optional, default acad_test_<random suffix>;
                          the schema is dropped with CASCADE at teardown.

Safety: objects are only ever created inside the fixture-owned schema and that
same schema is dropped at teardown; nothing else in the database is touched.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
TEST_URL_ENV = "ACAD_TEST_DATABASE_URL"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The module function and the session-scoped fixture below share a name on
# purpose (the fixture hands the validated name to tests), so import the
# validator under a distinct alias.
from models.ident import schema_name as validate_schema_name  # noqa: E402


def _test_url() -> str:
    url = os.environ.get(TEST_URL_ENV, "").strip()
    if not url:
        pytest.skip(
            f"{TEST_URL_ENV} is not set; database tests skipped. Example: "
            "ACAD_TEST_DATABASE_URL=postgresql+psycopg://user:<password>@host:5432/dbname"
        )
    return url


def _alembic_config(url: str, schema: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    os.environ["ACAD_DATABASE_URL"] = url
    os.environ["ACAD_DB_SCHEMA"] = schema
    return cfg


def _create_schema(url: str, schema: str) -> None:
    schema = validate_schema_name(schema, variable="ACAD_TEST_SCHEMA")
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_namespace WHERE nspname = :n"), {"n": schema}
        ).scalar()
        assert not exists, (
            f"schema {schema} already exists; refusing to overwrite it. "
            "Set ACAD_TEST_SCHEMA to an unused name."
        )
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    admin.dispose()


def _drop_schema(url: str, schema: str) -> None:
    schema = validate_schema_name(schema, variable="ACAD_TEST_SCHEMA") or ""
    if not schema.startswith("acad_"):
        raise RuntimeError(f"refusing to drop unexpected schema name: {schema}")
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    admin.dispose()


@pytest.fixture(scope="session")
def schema_name() -> str:
    explicit = validate_schema_name(
        os.environ.get("ACAD_TEST_SCHEMA"), variable="ACAD_TEST_SCHEMA"
    )
    return explicit or ("acad_test_" + uuid.uuid4().hex[:12])


@pytest.fixture(scope="session")
def migrated(schema_name: str):
    """Create schema -> alembic upgrade head -> yield engine -> drop schema."""
    url = _test_url()
    _create_schema(url, schema_name)
    engine: Engine | None = None
    try:
        command.upgrade(_alembic_config(url, schema_name), "head")
        engine = create_engine(
            url,
            connect_args={"options": f"-csearch_path={schema_name}"},
        )
        yield {"engine": engine, "schema": schema_name, "url": url}
    finally:
        if engine is not None:
            engine.dispose()
        _drop_schema(url, schema_name)


@pytest.fixture()
def engine(migrated) -> Engine:
    return migrated["engine"]


@pytest.fixture()
def session(engine: Engine):
    """Fresh tables per test, then a Session bound to that engine."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE acad_entitlement_entry, acad_entitlement_rule, "
                "crm_membership_stub CASCADE"
            )
        )
    with Session(engine) as sess:
        yield sess
        sess.rollback()


@pytest.fixture()
def org_id() -> uuid.UUID:
    return uuid.UUID("11111111-1111-1111-1111-111111111111")
