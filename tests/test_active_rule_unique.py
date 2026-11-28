"""AC 3: a second active rule for the same org and level fails (partial unique index)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementRule


def _rule(org_id, level: str, *, quota: int = 10, status: str = "active"):
    return AcadEntitlementRule(
        org_id=org_id,
        membership_level=level,
        courses_per_term=quota,
        status=status,
    )


def _count(session: Session) -> int:
    return session.execute(
        select(func.count()).select_from(AcadEntitlementRule)
    ).scalar_one()


def test_second_active_rule_same_org_and_level_fails(session: Session, org_id):
    session.add(_rule(org_id, "premium"))
    session.commit()

    with pytest.raises(IntegrityError) as exc:
        session.add(_rule(org_id, "premium"))
        session.commit()
    session.rollback()
    msg = str(exc.value)
    print("[second-active] " + msg.splitlines()[0])
    assert "uq_acad_rule_active" in msg
    assert _count(session) == 1


def test_second_inactive_rule_allowed(session: Session, org_id):
    session.add(_rule(org_id, "premium", status="active"))
    session.add(_rule(org_id, "premium", status="inactive"))
    session.commit()
    assert _count(session) == 2, "the partial index only constrains active rows"


def test_deactivate_then_new_active_allowed(session: Session, org_id):
    first = _rule(org_id, "premium")
    session.add(first)
    session.commit()
    first.status = "inactive"
    session.commit()
    session.add(_rule(org_id, "premium"))
    session.commit()
    active = session.execute(
        select(func.count()).select_from(AcadEntitlementRule).where(
            AcadEntitlementRule.status == "active"
        )
    ).scalar_one()
    assert (active, _count(session)) == (1, 2)


def test_different_org_same_level_both_allowed(session: Session, org_id):
    other_org = uuid.uuid4()
    session.add(_rule(org_id, "premium"))
    session.add(_rule(other_org, "premium"))
    session.commit()
    assert _count(session) == 2, "uniqueness must include the org dimension"


def test_same_org_different_levels_both_allowed(session: Session, org_id):
    session.add(_rule(org_id, "premium"))
    session.add(_rule(org_id, "gold"))
    session.commit()
    assert _count(session) == 2


def test_invalid_status_rejected_by_check(session: Session, org_id):
    session.add(_rule(org_id, "premium", status="enable"))
    with pytest.raises(DBAPIError) as exc:
        session.commit()
    session.rollback()
    print("[bad-status] " + str(exc.value).splitlines()[0])
    assert "ck_acad_entitlement_rule_status" in str(exc.value)


def test_courses_per_term_out_of_range_rejected(session: Session, org_id):
    for bad in (-1, 51):
        session.add(_rule(org_id, f"lvl{bad}", quota=bad))
        with pytest.raises(DBAPIError) as exc:
            session.commit()
        session.rollback()
        assert "ck_acad_entitlement_rule_courses_per_term_range" in str(exc.value)


def test_concurrent_active_insert_one_wins(session: Session, org_id, engine):
    """Two independent sessions insert active rows: exactly one wins."""
    from sqlalchemy.orm import Session as SASession

    s1 = SASession(engine)
    s2 = SASession(engine)
    try:
        s1.add(_rule(org_id, "diamond"))
        s1.commit()
        s2.add(_rule(org_id, "diamond"))
        with pytest.raises(IntegrityError):
            s2.commit()
        s2.rollback()
    finally:
        s1.close()
        s2.close()
    assert _count(session) == 1
