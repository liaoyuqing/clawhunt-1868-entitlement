"""Generate migration evidence: upgrade / downgrade / upgrade plus schema introspection.

Usage:
  ACAD_DATABASE_URL=postgresql+psycopg://user:<password>@host:5432/db python scripts/run_checks.py

Only the schema named by ACAD_CHECK_SCHEMA (default acad_1868_check) is touched; it is
dropped before and after the run.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from models.ident import schema_name  # noqa: E402

SCHEMA = schema_name(
    os.environ.get('ACAD_CHECK_SCHEMA'), default='acad_1868_check', variable='ACAD_CHECK_SCHEMA'
)
CHECKS = ROOT / 'docs' / 'checks'


def db_url() -> str:
    value = os.environ.get('ACAD_DATABASE_URL', '').strip()
    if not value:
        raise SystemExit('set ACAD_DATABASE_URL first')
    return value


def connect():
    return create_engine(db_url(), isolation_level='AUTOCOMMIT')


def drop_schema() -> None:
    with connect().connect() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS \"' + SCHEMA + '\" CASCADE'))


def alembic_cfg() -> Config:
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    os.environ['ACAD_DB_SCHEMA'] = SCHEMA
    return cfg


def introspect() -> dict:
    out: dict = {}
    with connect().connect() as conn:
        out['tables'] = [r[0] for r in conn.execute(text(
            'select table_name from information_schema.tables '
            "where table_schema = :s and table_type = 'BASE TABLE' order by 1"), {'s': SCHEMA})]
        out['views'] = [r[0] for r in conn.execute(text(
            'select table_name from information_schema.views where table_schema = :s order by 1'),
            {'s': SCHEMA})]
        out['indexes'] = [
            {'name': r[0], 'definition': r[1]}
            for r in conn.execute(text(
                'select indexname, indexdef from pg_indexes where schemaname = :s order by 1'),
                {'s': SCHEMA})
        ]
        out['view_columns'] = [
            {'name': r[0], 'type': r[1]}
            for r in conn.execute(text(
                'select column_name, data_type from information_schema.columns '
                'where table_schema = :s and table_name = :t order by ordinal_position'),
                {'s': SCHEMA, 't': 'acad_entitlement_balance_v'})
        ]
        out['view_definition'] = conn.execute(text(
            'select pg_get_viewdef(to_regclass(:v), true)'),
            {'v': '"' + SCHEMA + '".acad_entitlement_balance_v'}).scalar()
    return out


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    log: list[str] = []
    drop_schema()

    log.append('== alembic upgrade head (pass 1) ==')
    command.upgrade(alembic_cfg(), 'head')
    first = introspect()
    log.append('tables: ' + ', '.join(first['tables']))
    log.append('views: ' + ', '.join(first['views']))
    log.append('view columns: ' + ', '.join(
        c['name'] + ':' + c['type'] for c in first['view_columns']))
    for idx in first['indexes']:
        log.append('index ' + idx['name'] + ': ' + idx['definition'])

    log.append('')
    log.append('== alembic downgrade base (rollback proof) ==')
    command.downgrade(alembic_cfg(), 'base')
    after_down = introspect()
    log.append('tables left: ' + str(len(after_down['tables'])) + ' -> ' + str(after_down['tables']))
    log.append('views left: ' + str(len(after_down['views'])) + ' -> ' + str(after_down['views']))
    domain_left = [t for t in after_down['tables'] if t != 'alembic_version']
    clean = not domain_left and not after_down['views']
    log.append('domain tables left after downgrade: ' + str(domain_left))
    log.append('rollback_clean=' + str(clean) + " (alembic_version is Alembic's own bookkeeping table)")

    log.append('')
    log.append('== alembic upgrade head (pass 2, re-apply) ==')
    command.upgrade(alembic_cfg(), 'head')
    second = introspect()
    log.append('tables after re-apply: ' + str(len(second['tables'])) + ' -> ' + str(second['tables']))
    log.append('views after re-apply: ' + str(second['views']))

    log.append('')
    log.append('== acad_entitlement_balance_v definition ==')
    log.append((first['view_definition'] or '').strip())

    drop_schema()

    (CHECKS / 'migration.log').write_text('\n'.join(log) + '\n', encoding='utf-8')
    (CHECKS / 'schema.json').write_text(json.dumps(
        {'schema': SCHEMA, 'pass1': first, 'after_downgrade': after_down},
        ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print('\n'.join(log))
    return 0 if clean else 1


if __name__ == '__main__':
    sys.exit(main())
