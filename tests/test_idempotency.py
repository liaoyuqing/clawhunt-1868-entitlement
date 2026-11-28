"""AC 2: a duplicate idempotency_key insert fails."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementEntry, AcadEntitlementRule
from models.crm_membership_stub import CrmMembershipStub
from services.acad_entitlement_service import record_entry


def _membership(session: Session, org_id, quota: int = 50) -> uuid.UUID:
    """A membership with a generous quota, so the quota floor never interferes."""
    m = CrmMembershipStub(
        id=uuid.uuid4(), org_id=org_id, company_id=uuid.uuid4(), membership_level="gold"
    )
    rule = AcadEntitlementRule(
        org_id=org_id, membership_level="gold", courses_per_term=quota
    )
    session.add_all([m, rule])
    session.flush()
    return m.id


def _entry(session: Session, org_id, membership_id, key: str):
    return record_entry(
        session,
        org_id=org_id,
        membership_id=membership_id,
        delta=-1,
        reason="enroll",
        idempotency_key=key,
    )


def _count(session: Session) -> int:
    return session.execute(
        select(func.count()).select_from(AcadEntitlementEntry)
    ).scalar_one()


def test_duplicate_key_raises_and_keeps_single_row(session: Session, org_id):
    mid = _membership(session, org_id)
    session.commit()
    _entry(session, org_id, mid, "enroll-dup")
    session.commit()

    with pytest.raises(IntegrityError) as exc:
        _entry(session, org_id, mid, "enroll-dup")
        session.commit()
    session.rollback()
    msg = str(exc.value)
    print("[duplicate-key] " + msg.splitlines()[0])
    assert "acad_entitlement_entry_idempotency_key_key" in msg
    assert _count(session) == 1


def test_different_keys_same_membership_both_inserted(session: Session, org_id):
    mid = _membership(session, org_id)
    session.commit()
    _entry(session, org_id, mid, "k-1")
    _entry(session, org_id, mid, "k-2")
    session.commit()
    assert _count(session) == 2


def test_on_conflict_ignore_returns_false(session: Session, org_id):
    mid = _membership(session, org_id)
    session.commit()
    first = record_entry(
        session, org_id=org_id, membership_id=mid, delta=-1,
        reason="enroll", idempotency_key="retry-key", on_conflict="ignore",
    )
    second = record_entry(
        session, org_id=org_id, membership_id=mid, delta=-1,
        reason="enroll", idempotency_key="retry-key", on_conflict="ignore",
    )
    session.commit()
    assert (first, second) == (True, False)
    assert _count(session) == 1


def test_key_length_128_ok_129_rejected(session: Session, org_id):
    mid = _membership(session, org_id)
    session.commit()
    _entry(session, org_id, mid, "k" * 128)
    session.commit()
    with pytest.raises(DBAPIError) as exc:
        _entry(session, org_id, mid, "k" * 129)
        session.commit()
    session.rollback()
    print("[key-129] " + str(exc.value).splitlines()[0])
    assert "ck_acad_entitlement_entry_idempotency_key_len" in str(exc.value)


def test_empty_key_rejected(session: Session, org_id):
    mid = _membership(session, org_id)
    session.commit()
    with pytest.raises(DBAPIError) as exc:
        _entry(session, org_id, mid, "")
        session.commit()
    session.rollback()
    print("[empty-key] " + str(exc.value).splitlines()[0])
    assert "ck_acad_entitlement_entry_idempotency_key_nonempty" in str(exc.value)


def test_key_with_spaces_and_cjk_allowed(session: Session, org_id):
    mid = _membership(session, org_id)
    session.commit()
    _entry(session, org_id, mid, "enroll 2026 autumn term 1")
    session.commit()
    assert _count(session) == 1


def test_duplicate_inside_same_transaction_rolls_back_all(session: Session, org_id):
    mid = _membership(session, org_id)
    session.commit()
    _entry(session, org_id, mid, "tx-key")
    with pytest.raises(IntegrityError):
        _entry(session, org_id, mid, "tx-key")
    session.rollback()
    assert _count(session) == 0, "both inserts must roll back inside one transaction"
