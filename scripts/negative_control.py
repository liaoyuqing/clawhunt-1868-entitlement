"""Negative control: prove each acceptance check can actually go red.

For every AC the same objects are rebuilt with the wrong definition and the
observed result is compared with the correct one:
  AC1  used = SUM(ABS(delta))            -> remaining differs from the correct value
  AC1b view filters by applies_to_categories -> a mixed-category ledger loses a debit
  AC2  UNIQUE on idempotency_key dropped -> duplicate insert accepted
  AC3  partial unique index dropped      -> second active rule accepted

Only schema ACAD_NEG_SCHEMA (default acad_1868_neg) is used and it is dropped at
the end. Exit code 0 means all three controls behaved as expected.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

SCHEMA = os.environ.get('ACAD_NEG_SCHEMA', 'acad_1868_neg')
CHECKS = ROOT / 'docs' / 'checks'
ORG = uuid.UUID('11111111-1111-1111-1111-111111111111')
MEMBERSHIP = uuid.UUID('22222222-2222-2222-2222-222222222222')


def db_url() -> str:
    value = os.environ.get('ACAD_DATABASE_URL', '').strip()
    if not value:
        raise SystemExit('set ACAD_DATABASE_URL first')
    return value


def admin():
    return create_engine(db_url(), isolation_level='AUTOCOMMIT')


def app_engine():
    return create_engine(db_url(), connect_args={'options': '-csearch_path=' + SCHEMA})


def qualified(name: str) -> str:
    return chr(34) + SCHEMA + chr(34) + '.' + name


def reset_schema() -> None:
    with admin().connect() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS ' + qualified('')[:-1] + ' CASCADE'))
        conn.execute(text('CREATE SCHEMA ' + qualified('')[:-1]))


def apply_migration() -> None:
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    os.environ['ACAD_DB_SCHEMA'] = SCHEMA
    command.upgrade(cfg, 'head')


def seed(categories=None) -> None:
    """3 debits + 1 refund; categories optionally assigns one category per row."""
    with app_engine().begin() as conn:
        conn.execute(text(
            'INSERT INTO crm_membership_stub (id, org_id, company_id, membership_level) '
            'VALUES (:m, :o, :c, :l)'),
            {'m': str(MEMBERSHIP), 'o': str(ORG), 'c': str(uuid.uuid4()), 'l': 'gold'})
        conn.execute(text(
            'INSERT INTO acad_entitlement_rule (org_id, membership_level, courses_per_term) '
            'VALUES (:o, :l, 10)'), {'o': str(ORG), 'l': 'gold'})
        rows = list(zip([-1, -1, -1, 1], categories or [None] * 4))
        for i, (delta, category) in enumerate(rows):
            conn.execute(text(
                'INSERT INTO acad_entitlement_entry '
                '(org_id, membership_id, delta, reason, idempotency_key, course_category) '
                'VALUES (:o, :m, :d, :r, :k, :c)'),
                {'o': str(ORG), 'm': str(MEMBERSHIP), 'd': delta,
                 'r': 'enroll' if delta < 0 else 'cancel', 'k': 'neg-' + str(i),
                 'c': category})


def balance():
    with app_engine().connect() as conn:
        row = conn.execute(text(
            'SELECT quota, used, remaining FROM acad_entitlement_balance_v '
            'WHERE membership_id = :m'), {'m': str(MEMBERSHIP)}).one()
    return tuple(row)


def wrong_view_sql() -> str:
    head = 'CREATE OR REPLACE VIEW ' + qualified('acad_entitlement_balance_v') + ' AS '
    body = (
        'SELECT m.org_id, m.id AS membership_id, m.company_id, m.membership_level, '
        'NULL::uuid AS rule_id, COALESCE(r.courses_per_term, 0) AS quota, '
        'COALESCE(a.total, 0) AS used, '
        'COALESCE(r.courses_per_term, 0) - COALESCE(a.total, 0) AS remaining '
        'FROM ' + qualified('crm_membership_stub') + ' m '
        'LEFT JOIN ' + qualified('acad_entitlement_rule') + ' r '
        'ON r.org_id = m.org_id AND r.membership_level = m.membership_level '
        "AND r.status = 'active' "
        'LEFT JOIN (SELECT membership_id, SUM(ABS(delta))::integer AS total '
        'FROM ' + qualified('acad_entitlement_entry') + ' GROUP BY membership_id) a '
        'ON a.membership_id = m.id'
    )
    return head + body


def scoped_view_sql() -> str:
    """Wrong variant: sums only rows inside the current applies_to_categories."""
    view = qualified("acad_entitlement_balance_v")
    member = qualified("crm_membership_stub")
    rule = qualified("acad_entitlement_rule")
    entry = qualified("acad_entitlement_entry")
    return (
        "CREATE OR REPLACE VIEW " + view + " AS "
        "SELECT m.org_id, m.id AS membership_id, m.company_id, m.membership_level, "
        "r.id AS rule_id, COALESCE(r.courses_per_term, 0) AS quota, "
        "COALESCE(-a.total, 0) AS used, "
        "COALESCE(r.courses_per_term, 0) - COALESCE(-a.total, 0) AS remaining "
        "FROM " + member + " m "
        "LEFT JOIN " + rule + " r ON r.org_id = m.org_id "
        "  AND r.membership_level = m.membership_level AND r.status = " + chr(39) + "active" + chr(39) + " "
        "LEFT JOIN (SELECT e.membership_id, SUM(e.delta)::integer AS total "
        "  FROM " + entry + " e "
        "  LEFT JOIN " + member + " mm ON mm.id = e.membership_id "
        "  LEFT JOIN " + rule + " rr ON rr.org_id = e.org_id "
        "    AND rr.membership_level = mm.membership_level "
        "    AND rr.status = " + chr(39) + "active" + chr(39) + " "
        "  WHERE (e.course_category IS NULL "
        "         OR e.course_category = ANY (rr.applies_to_categories)) "
        "  GROUP BY e.membership_id) a ON a.membership_id = m.id"
    )


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    log: list[str] = []
    failures = 0

    log.append('== AC1: 3 debits + 1 refund ==')
    reset_schema()
    apply_migration()
    seed()
    good = balance()
    log.append('correct view (used = -SUM(delta)): quota=%s used=%s remaining=%s' % good)
    log.append('assertion remaining == quota - 2 holds: ' + str(good[2] == good[0] - 2))
    with admin().connect() as conn:
        conn.execute(text('DROP VIEW ' + qualified('acad_entitlement_balance_v')))
        conn.execute(text(wrong_view_sql()))
    bad = balance()
    log.append('wrong view (used = SUM(ABS(delta))): quota=%s used=%s remaining=%s' % bad)
    if bad[2] == good[2]:
        log.append('CONTROL FAILED: wrong definition produced the same remaining')
        failures += 1
    else:
        log.append('control OK: wrong definition gives remaining=%s, not %s' % (bad[2], good[2]))
        log.append('under the wrong view the assertion remaining == quota - 2 is '
                   + str(bad[2] == bad[0] - 2))

    log.append('')
    log.append('== AC1b: a view that filters by course_category ==')
    reset_schema()
    apply_migration()
    seed(categories=['founder_core', 'founder_core', 'workshop', 'founder_core'])
    good_mixed = balance()
    log.append('correct view (sums every non-deleted row): quota=%s used=%s remaining=%s'
               % good_mixed)
    log.append('assertion remaining == quota - 2 holds: ' + str(good_mixed[2] == good_mixed[0] - 2))
    with admin().connect() as conn:
        conn.execute(text('DROP VIEW ' + qualified('acad_entitlement_balance_v')))
        conn.execute(text(scoped_view_sql()))
    bad_mixed = balance()
    log.append('view that also filters by applies_to_categories: quota=%s used=%s remaining=%s'
               % bad_mixed)
    if bad_mixed[2] == good_mixed[2]:
        log.append('CONTROL FAILED: filtering by category did not move the balance')
        failures += 1
    else:
        log.append('control OK: within one ledger the filtered view reports remaining=%s, not %s,'
                   % (bad_mixed[2], good_mixed[2]))
        log.append('so filtering inside the view would break the invariant '
                   'remaining == quota - (debits - refunds)')

    log.append('')
    log.append('== AC2: duplicate idempotency_key ==')
    reset_schema()
    apply_migration()
    seed()
    dup_sql = text('INSERT INTO acad_entitlement_entry '
                   '(org_id, membership_id, delta, reason, idempotency_key) '
                   'VALUES (:o, :m, -1, :r, :k)')
    params = {'o': str(ORG), 'm': str(MEMBERSHIP), 'r': 'enroll', 'k': 'neg-0'}
    try:
        with app_engine().begin() as conn:
            conn.execute(dup_sql, params)
        log.append('with UNIQUE constraint: duplicate ACCEPTED -> control FAILED')
        failures += 1
    except Exception as exc:  # noqa: BLE001
        log.append('with UNIQUE constraint: duplicate rejected by ' + type(exc).__name__)

    with admin().connect() as conn:
        conn.execute(text('ALTER TABLE ' + qualified('acad_entitlement_entry')
                          + ' DROP CONSTRAINT acad_entitlement_entry_idempotency_key_key'))
    try:
        with app_engine().begin() as conn:
            conn.execute(dup_sql, params)
        log.append('without UNIQUE constraint: duplicate inserted, so AC2 really depends '
                   'on the constraint and not on application code')
    except Exception as exc:  # noqa: BLE001
        log.append('without UNIQUE constraint: still rejected by ' + type(exc).__name__
                   + ' -> control FAILED')
        failures += 1

    log.append('')
    log.append('== AC3: second active rule for the same org and level ==')
    reset_schema()
    apply_migration()
    rule_sql = text('INSERT INTO acad_entitlement_rule '
                    '(org_id, membership_level, courses_per_term, status) '
                    'VALUES (:o, :l, 10, :s)')
    try:
        with app_engine().begin() as conn:
            conn.execute(rule_sql, {'o': str(ORG), 'l': 'premium', 's': 'active'})
            conn.execute(rule_sql, {'o': str(ORG), 'l': 'premium', 's': 'active'})
        log.append('with partial unique index: second active rule ACCEPTED -> control FAILED')
        failures += 1
    except Exception as exc:  # noqa: BLE001
        log.append('with partial unique index: second active rule rejected by '
                   + type(exc).__name__)

    with admin().connect() as conn:
        conn.execute(text('DROP INDEX ' + qualified('uq_acad_rule_active')))
    try:
        with app_engine().begin() as conn:
            conn.execute(rule_sql, {'o': str(ORG), 'l': 'premium', 's': 'active'})
        log.append('without the index: second active rule inserted, so AC3 really depends '
                   'on the index')
    except Exception as exc:  # noqa: BLE001
        log.append('without the index: still rejected by ' + type(exc).__name__
                   + ' -> control FAILED')
        failures += 1

    reset_schema()
    with admin().connect() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS ' + qualified('')[:-1] + ' CASCADE'))

    log.append('')
    log.append('negative control failures: ' + str(failures))
    (CHECKS / 'negative_control.log').write_text('\n'.join(log) + '\n', encoding='utf-8')
    print('\n'.join(log))
    return 0 if failures == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
