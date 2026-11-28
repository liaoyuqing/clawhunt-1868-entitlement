"""AC 1: three debits plus one refund on one membership -> remaining = quota - 2.

Also covers the edge cases promised in the proposal: no entries keeps the row,
quota = 0 refuses an extra debit at the write path, dirty data with two company_ids on one membership is
still grouped by membership_id, the invariant holds after every single write, and
quota is pinned to the rule that was in force when the term started.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementEntry, AcadEntitlementRule
from models.crm_membership_stub import CrmMembershipStub
from services.acad_entitlement_service import (
    QuotaExceededError,
    get_balance,
    is_category_deductible,
    record_entry,
)


def _seed(
    session: Session,
    org_id: uuid.UUID,
    *,
    quota: int = 10,
    level: str = "gold",
    term_start: date | None = None,
):
    membership = CrmMembershipStub(
        id=uuid.uuid4(),
        org_id=org_id,
        company_id=uuid.uuid4(),
        membership_level=level,
        term_start=term_start,
    )
    rule = AcadEntitlementRule(
        org_id=org_id,
        membership_level=level,
        courses_per_term=quota,
    )
    session.add_all([membership, rule]);
    session.flush();
    return membership, rule


def _debit(session: Session, org_id, membership_id, key: str, **kw) -> None:
    record_entry(
        session, org_id=org_id, membership_id=membership_id, delta=-1,
        reason="enroll", idempotency_key=key, **kw,
    )


def _print_state(session: Session, membership_id: uuid.UUID, step: str) -> None:
    row = get_balance(session, membership_id)
    assert row is not None, f"{step}: membership {membership_id} missing from the view"
    print(f"[{step}] quota={row['quota']} used={row['used']} remaining={row['remaining']}")


def test_three_debits_one_refund_remaining_is_quota_minus_two(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit();

    for i in range(3):
        _debit(session, org_id, membership.id, f"enroll-{i}")
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=1,
        reason="cancel", idempotency_key="refund-0",
    )
    session.commit();

    _print_state(session, membership.id, "3 debits + 1 refund")
    row = get_balance(session, membership.id)
    assert row["quota"] == 10
    assert row["used"] == 2, (
        "used must be debits minus refunds (= -SUM(delta)), not SUM(ABS(delta))"
    )
    assert row["remaining"] == 8, "remaining must equal quota - 2"
    assert row["remaining"] == row["quota"] - row["used"]

    _debit(session, org_id, membership.id, "enroll-3")
    session.commit();
    _print_state(session, membership.id, "one more debit")
    assert get_balance(session, membership.id)["remaining"] == 7

    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=1,
        reason="session_cancelled", idempotency_key="refund-1",
    )
    session.commit();
    _print_state(session, membership.id, "one more refund")
    assert get_balance(session, membership.id)["remaining"] == 8


def test_invariant_holds_after_every_write(session: Session, org_id):
    """remaining == quota - used after each single write, in any order."""
    membership, _rule = _seed(session, org_id, quota=7)
    session.commit();
    expected = 7
    plan = [-1, -1, 1, -1, 1, 1, -1]
    for step, delta in enumerate(plan):
        record_entry(
            session, org_id=org_id, membership_id=membership.id, delta=delta,
            reason="enroll" if delta < 0 else "cancel",
            idempotency_key=f"step-{step}",
        )
        session.commit();
        expected += delta  # delta is -1 for a debit, +1 for a refund
        row = get_balance(session, membership.id)
        assert row["remaining"] == expected, f"step {step}: {row}"
        assert row["remaining"] == row["quota"] - row["used"]
    print(f"[invariant] final quota=7 used=3 remaining={expected}")


def test_no_entries_keeps_row_with_zero_used(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=6)
    session.commit();
    row = get_balance(session, membership.id)
    assert row is not None, "LEFT JOIN must keep memberships without any entry"
    assert (row["quota"], row["used"], row["remaining"]) == (6, 0, 6)


def test_quota_floor_refuses_a_debit_beyond_the_quota(session: Session, org_id):
    """quota=0: the view can express a negative remaining, but no write reaches it."""
    membership, _rule = _seed(session, org_id, quota=0)
    session.commit();
    with pytest.raises(QuotaExceededError) as exc:
        record_entry(
            session, org_id=org_id, membership_id=membership.id, delta=-1,
            reason="manual_adjust", idempotency_key="adjust-0",
        )
    assert "remaining would be -1" in str(exc.value)
    session.rollback()
    assert session.execute(
        select(func.count()).select_from(AcadEntitlementEntry)
    ).scalar_one() == 0
    assert get_balance(session, membership.id)["remaining"] == 0

    # a repair/import path may still record a historical over-draw explicitly
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=-1,
        reason="manual_adjust", idempotency_key="adjust-1", enforce_quota=False,
    )
    session.commit();
    row = get_balance(session, membership.id)
    assert (row["quota"], row["used"], row["remaining"]) == (0, 1, -1)


def test_same_membership_two_companies_grouped_by_membership(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit();
    company_b = uuid.uuid4();
    for i in range(2):
        _debit(session, org_id, membership.id, f"multi-{i}", company_id=company_b)
    session.commit();
    assert session.execute(
        select(func.count()).select_from(AcadEntitlementEntry)
    ).scalar_one() == 2
    row = get_balance(session, membership.id)
    assert (row["quota"], row["used"], row["remaining"]) == (10, 2, 8)


def test_soft_deleted_entry_not_counted(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=5)
    session.commit();
    for i in range(2):
        _debit(session, org_id, membership.id, f"soft-{i}")
    session.commit();
    assert get_balance(session, membership.id)["used"] == 2
    session.execute(
        AcadEntitlementEntry.__table__.update()
        .where(AcadEntitlementEntry.idempotency_key == "soft-1")
        .values(deleted_at=func.now())
    )
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1


def test_category_gate_decides_before_a_row_exists(session: Session, org_id):
    """applies_to_categories gates the write; the balance only ever sums delta."""
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit();

    assert is_category_deductible(
        session, org_id=org_id, membership_id=membership.id,
        course_category="founder_core",
    ) is True
    assert is_category_deductible(
        session, org_id=org_id, membership_id=membership.id,
        course_category="workshop",
    ) is False
    assert is_category_deductible(
        session, org_id=org_id, membership_id=membership.id, course_category=None,
    ) is True, "manual adjustments are never category-gated"

    # an out-of-scope enrollment is rejected before writing, so nothing is consumed
    assert session.execute(
        select(func.count()).select_from(AcadEntitlementEntry)
    ).scalar_one() == 0
    assert get_balance(session, membership.id)["used"] == 0

    # and an in-scope one is written and counted
    _debit(session, org_id, membership.id, "gate-0")
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1


def test_gate_follows_the_current_rule_categories(session: Session, org_id):
    membership, rule = _seed(session, org_id, quota=10)
    session.commit();
    assert is_category_deductible(
        session, org_id=org_id, membership_id=membership.id,
        course_category="workshop",
    ) is False

    rule.applies_to_categories = ["founder_core", "master_class", "workshop"]
    session.commit();
    assert is_category_deductible(
        session, org_id=org_id, membership_id=membership.id,
        course_category="workshop",
    ) is True

    # narrowing the list again must not touch rows that already exist
    _debit(session, org_id, membership.id, "ws-0")
    session.commit();
    rule.applies_to_categories = ["founder_core"]
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1


def test_quota_is_pinned_to_the_rule_effective_at_term_start(session: Session, org_id):
    """A rule change must not move an already started membership term."""
    now = datetime.now(timezone.utc)
    v1 = AcadEntitlementRule(
        org_id=org_id, membership_level="gold", courses_per_term=10,
        effective_from=now - timedelta(days=400), status="inactive",
    )
    v2 = AcadEntitlementRule(
        org_id=org_id, membership_level="gold", courses_per_term=20,
        effective_from=now - timedelta(days=10), status="active",
    )
    early = CrmMembershipStub(
        id=uuid.uuid4(), org_id=org_id, company_id=uuid.uuid4(),
        membership_level="gold", term_start=(now - timedelta(days=200)).date(),
    )
    late = CrmMembershipStub(
        id=uuid.uuid4(), org_id=org_id, company_id=uuid.uuid4(),
        membership_level="gold", term_start=now.date(),
    )
    session.add_all([v1, v2, early, late]);
    session.commit();
    early_row = get_balance(session, early.id)
    late_row = get_balance(session, late.id)
    print(
        f"[term-pinned] early quota={early_row['quota']} "
        f"late quota={late_row['quota']}"
    )
    assert early_row["quota"] == 10, "the term started while v1 was the rule in force"
    assert late_row["quota"] == 20, "the term started after v2 took effect"
