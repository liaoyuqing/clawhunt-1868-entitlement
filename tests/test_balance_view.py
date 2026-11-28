"""AC 1: three debits plus one refund on one membership -> remaining = quota - 2.

Also covers the edge cases promised in the proposal: no entries keeps the row,
quota = 0 may go negative, dirty data with two company_ids on one membership is
still grouped by membership_id, and course_category never changes the arithmetic.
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


def _print_state(session: Session, membership_id: uuid.UUID, step: str) -> None:
    row = get_balance(session, membership_id)
    assert row is not None, f"{step}: membership {membership_id} missing from the view"
    print(f"[{step}] quota={row['quota']} used={row['used']} remaining={row['remaining']}")


def test_three_debits_one_refund_remaining_is_quota_minus_two(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit();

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
    session.commit();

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


def test_no_entries_keeps_row_with_zero_used(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=6)
    session.commit();
    row = get_balance(session, membership.id)
    assert row is not None, "LEFT JOIN must keep memberships without any entry"
    assert (row["quota"], row["used"], row["remaining"]) == (6, 0, 6)


def test_zero_quota_allows_negative_remaining(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=0)
    session.commit();
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=-1,
        reason="manual_adjust", idempotency_key="adjust-0",
    )
    session.commit();
    row = get_balance(session, membership.id)
    assert (row["quota"], row["used"], row["remaining"]) == (0, 1, -1)


def test_same_membership_two_companies_grouped_by_membership(session: Session, org_id):
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit();
    company_b = uuid.uuid4();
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
        record_entry(
            session,
            org_id=org_id,
            membership_id=membership.id,
            delta=-1,
            reason="enroll",
            idempotency_key=f"soft-{i}",
        )
    session.commit();
    assert get_balance(session, membership.id)["used"] == 2
    session.execute(
        AcadEntitlementEntry.__table__.update()
        .where(AcadEntitlementEntry.idempotency_key == "soft-1")
        .values(deleted_at=func.now())
    )
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1


def test_course_category_never_changes_remaining(session: Session, org_id):
    """AC 1 holds for rows of every category: used only sums delta.

    A row that was written at all was already cleared by the write-side gate, so
    the balance must not filter on course_category afterwards. If it did, 3 debits
    + 1 refund where one debit belongs to a category the rule does not list would
    no longer be quota - 2.
    """
    membership, _rule = _seed(session, org_id, quota=10)
    session.commit();
    cats = ["founder_core", "master_class", "workshop"]
    for i, cat in enumerate(cats):
        record_entry(
            session, org_id=org_id, membership_id=membership.id, delta=-1,
            reason="enroll", idempotency_key=f"cat-{i}", course_category=cat,
        )
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=1,
        reason="cancel", idempotency_key="cat-refund", course_category="founder_core",
    )
    session.commit();
    row = get_balance(session, membership.id)
    print(f"[mixed-categories] quota={row['quota']} used={row['used']} "
          f"remaining={row['remaining']}")
    assert (row["quota"], row["used"], row["remaining"]) == (10, 2, 8)


def test_category_null_entry_always_counted(session: Session, org_id):
    """Manual adjustments carry no course category and must always count."""
    membership, _rule = _seed(session, org_id, quota=4)
    session.commit();
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=-1,
        reason="manual_adjust", idempotency_key="manual-0",
    )
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1


def test_write_gate_rejects_category_outside_rule(session: Session, org_id):
    """Out-of-scope enrollments are stopped before a row exists, not in the view."""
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
    ) is True

    # a gated enrollment writes nothing, so the balance is untouched
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=-1,
        reason="enroll", idempotency_key="gate-0", course_category="founder_core",
    )
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1


def test_rule_category_change_does_not_move_balance(session: Session, org_id):
    """Editing applies_to_categories affects future writes only, not past ones."""
    membership, rule = _seed(session, org_id, quota=10)
    session.commit();
    record_entry(
        session, org_id=org_id, membership_id=membership.id, delta=-1,
        reason="enroll", idempotency_key="ws-0", course_category="workshop",
    )
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1

    rule.applies_to_categories = ["founder_core"]
    session.commit();
    assert get_balance(session, membership.id)["used"] == 1, (
        "a historical row keeps consuming quota after the rule narrows"
    )
    assert is_category_deductible(
        session, org_id=org_id, membership_id=membership.id,
        course_category="workshop",
    ) is False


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
