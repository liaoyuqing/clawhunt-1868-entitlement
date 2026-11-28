"""Alembic 运行环境：连接串只从环境变量取，schema 由 ACAD_DB_SCHEMA 指定。"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.base import Base  # noqa: E402
from models.ident import schema_name  # noqa: E402
import models  # noqa: E402,F401  （import 触发模型注册）

config = context.config
target_metadata = Base.metadata


def _database_url() -> str:
    url = os.environ.get("ACAD_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "缺少连接串：请设置环境变量 ACAD_DATABASE_URL "
            "(或 DATABASE_URL)，形如 postgresql+psycopg://user:<password>@host:5432/dbname"
        )
    return url


def _schema() -> str | None:
    """ACAD_DB_SCHEMA, validated before it reaches DDL or search_path."""
    return schema_name(os.environ.get("ACAD_DB_SCHEMA"), variable="ACAD_DB_SCHEMA")


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema=_schema(),
        include_schemas=bool(_schema()),
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    schema = _schema()
    connect_args = {}
    if schema:
        connect_args["options"] = f"-csearch_path={schema}"
    connectable = create_engine(
        _database_url(), poolclass=pool.NullPool, connect_args=connect_args
    )
    with connectable.connect() as connection:
        if schema:
            from sqlalchemy import text

            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table_schema=schema,
            include_schemas=bool(schema),
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if config.config_file_name is not None:
    fileConfig(config.config_file_name)

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
