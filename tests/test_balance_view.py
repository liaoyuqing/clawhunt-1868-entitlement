"""AC 1: three debits plus one refund on one membership -> remaining = quota - 2.

Also covers the edge cases promised in the proposal: no entries keeps the row,
quota = 0 may go negative, and dirty data with two company_ids on one membership
is still grouped by membership_id.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementEntry, AcadEntitlementRule
from models.crm_membership_stub import CrmMembershipStub
from services.acad_entitlement_service import get_balance, record_entry


def _seed(session: Session, org_id: uuid.UUID, *, quota: int = 10, level: str = "gold"):
    membership = CrmMembershipStub(
        id=uuid.uuid4(),
        org_id=org_id,
        company_id=uuid.uuid4(),
        membership_level=level,
    )
    rule = AcadEntitlementRule(
        org_id=org_id,
        membership_level=level,
        courses_per_term=quota,
    )
    session.add_all([membership, rule])
    session.flush()
    return membership, rule


def _print_state(session: Session, membership_id: uuid.UUID, step: str) -> None:
    row = get_balance(session, membership_id)
    assert row is not None, f"{step}: membership {membership_id} missing from the view"
    print(f"[{step}] quota={row['quota']} used={row['used']} remaining={row['remaining']}")


def test_three_debits_one_refund_remaining_is_quota_minus_two(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit()

    for i in range(3):
        record_entry(
            session,
            org_id=org_id,
            membership_id=membership.id,
            delta=-1,
            reason="enroll",
            idempotency_key=f"enroll-{i}",
        )
    record_entry(
        session,
        org_id=org_id,
        membership_id=membership.id,
        delta=1,
        reason="cancel",
        idempotency_key="refund-0",
    )
    session.commit()

    _print_state(session, membership.id, "3 debits + 1 refund")
    row = get_balance(session, membership.id)
    assert row["quota"] == 10
    assert row["used"] == 2, (
        "used must be debits minus refunds (= -SUM(delta)), not SUM(ABS(delta))"
    )
    assert row["remaining"] == 8, "remaining must equal quota - 2"
    assert row["remaining"] == row["quota"] - row["used"]

    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=-1,
        reason="enroll", idempotency_key="enroll-3",
    )
    session.commit()
    _print_state(session, membership.id, "one more debit")
    assert get_balance(session, membership.id)["remaining"] == 7

    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=1,
        reason="session_cancelled", idempotency_key="refund-1",
    )
    session.commit()
    _print_state(session, membership.id, "one more refund")
    assert get_balance(session, membership.id)["remaining"] == 8


def test_no_entries_keeps_row_with_zero_used(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=6)
    session.commit()
    row = get_balance(session, membership.id)
    assert row is not None, "LEFT JOIN must keep memberships without any entry"
    assert (row["quota"], row["used"], row["remaining"]) == (6, 0, 6)


def test_zero_quota_allows_negative_remaining(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=0)
    session.commit()
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=-1,
        reason="manual_adjust", idempotency_key="adjust-0",
    )
    session.commit()
    row = get_balance(session, membership.id)
    assert (row["quota"], row["used"], row["remaining"]) == (0, 1, -1)


def test_same_membership_two_companies_grouped_by_membership(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit()
    company_b = uuid.uuid4()
    for i in range(2):
        record_entry(
            session,
            org_id=org_id,
            membership_id=membership.id,
            delta=-1,
            reason="enroll",
            idempotency_key=f"multi-{i}",
            company_id=company_b,
        )
    session.commit()
    assert session.execute(
        select(func.count()).select_from(AcadEntitlementEntry)
    ).scalar_one() == 2
    row = get_balance(session, membership.id)
    assert (row["quota"], row["used"], row["remaining"]) == (10, 2, 8)


def test_soft_deleted_entry_not_counted(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=5)
    session.commit()
    for i in range(2):
        record_entry(
            session,
            org_id=org_id,
            membership_id=membership.id,
            delta=-1,
            reason="enroll",
            idempotency_key=f"soft-{i}",
        )
    session.commit()
    assert get_balance(session, membership.id)["used"] == 2
    session.execute(
        AcadEntitlementEntry.__table__.update()
        .where(AcadEntitlementEntry.idempotency_key == "soft-1")
        .values(deleted_at=func.now())
    )
    session.commit()
    assert get_balance(session, membership.id)["used"] == 1
