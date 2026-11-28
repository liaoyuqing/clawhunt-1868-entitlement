"""Renewal: a new membership starts from a clean balance while the old entries stay.

The rule is explicit: never UPDATE membership_id to move history onto the new
membership; the view simply aggregates per membership_id.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementEntry, AcadEntitlementRule
from models.crm_membership_stub import CrmMembershipStub
from services.acad_entitlement_service import get_balance, record_entry


def _rule(session: Session, org_id, level: str, quota: int) -> None:
    session.add(
        AcadEntitlementRule(
            org_id=org_id, membership_level=level, courses_per_term=quota
        )
    )
    session.flush()


def _membership(session: Session, org_id, level: str, renewed_from=None) -> uuid.UUID:
    m = CrmMembershipStub(
        id=uuid.uuid4(),
        org_id=org_id,
        company_id=uuid.uuid4(),
        membership_level=level,
        renewed_from_membership_id=renewed_from,
    )
    session.add(m)
    session.flush()
    return m.id


def _entries_of(session: Session, membership_id: uuid.UUID) -> int:
    return session.execute(
        select(func.count())
        .select_from(AcadEntitlementEntry)
        .where(AcadEntitlementEntry.membership_id == membership_id)
    ).scalar_one()


def test_renewal_new_membership_resets_usage_and_keeps_old_entries(session: Session, org_id):
    _rule(session, org_id, "gold", 10)
    old_id = _membership(session, org_id, "gold")
    session.commit()

    for i in range(5):
        record_entry(
            session, org_id=org_id, membership_id=old_id, delta=-1,
            reason="enroll", idempotency_key=f"old-{i}",
        )
    session.commit()
    before = get_balance(session, old_id)
    print(f"[old-before] used={before['used']} remaining={before['remaining']}")
    assert (before["used"], before["remaining"]) == (5, 5)

    new_id = _membership(session, org_id, "gold", renewed_from=old_id)
    session.commit()

    old_after = get_balance(session, old_id)
    new_row = get_balance(session, new_id)
    print(
        f"[old-after] used={old_after['used']} remaining={old_after['remaining']} | "
        f"[new] quota={new_row['quota']} used={new_row['used']} remaining={new_row['remaining']}"
    )
    assert (old_after["used"], old_after["remaining"]) == (5, 5), "old membership must not change"
    assert (new_row["quota"], new_row["used"], new_row["remaining"]) == (10, 0, 10)
    assert _entries_of(session, old_id) == 5, "old entries must be kept as-is"

    for i in range(2):
        record_entry(
            session, org_id=org_id, membership_id=new_id, delta=-1,
            reason="enroll", idempotency_key=f"new-{i}",
        )
    session.commit()
    print(
        f"[new-after-2-debits] used={get_balance(session, new_id)['used']} "
        f"remaining={get_balance(session, new_id)['remaining']} | "
        f"[old] remaining={get_balance(session, old_id)['remaining']}"
    )
    assert get_balance(session, new_id)["remaining"] == 8
    assert get_balance(session, old_id)["remaining"] == 5, "new debits must not touch the old one"


def test_renewal_with_level_change_uses_new_level_rule(session: Session, org_id):
    _rule(session, org_id, "gold", 10)
    _rule(session, org_id, "platinum", 20)
    old_id = _membership(session, org_id, "gold")
    session.commit()
    record_entry(
        session, org_id=org_id, membership_id=old_id, delta=-1,
        reason="enroll", idempotency_key="up-0",
    )
    session.commit()

    new_id = _membership(session, org_id, "platinum", renewed_from=old_id)
    session.commit()
    row = get_balance(session, new_id)
    print(
        f"[upgraded] level={row['membership_level']} quota={row['quota']} "
        f"remaining={row['remaining']}"
    )
    assert (row["quota"], row["used"], row["remaining"]) == (20, 0, 20)


def test_rule_quota_change_reflects_live_but_entries_unchanged(session: Session, org_id):
    _rule(session, org_id, "gold", 10)
    mid = _membership(session, org_id, "gold")
    session.commit()
    record_entry(
        session, org_id=org_id, membership_id=mid, delta=-1,
        reason="enroll", idempotency_key="live-0",
    )
    session.commit()
    assert get_balance(session, mid)["remaining"] == 9

    rule = session.execute(select(AcadEntitlementRule)).scalars().one()
    rule.courses_per_term = 12
    session.commit()
    row = get_balance(session, mid)
    print(
        f"[rule-changed] quota={row['quota']} used={row['used']} "
        f"remaining={row['remaining']}"
    )
    assert (row["quota"], row["used"], row["remaining"]) == (12, 1, 11)
    assert session.execute(
        select(func.count()).select_from(AcadEntitlementEntry)
    ).scalar_one() == 1


def test_rule_inactive_falls_back_to_previous_active(session: Session, org_id):
    _rule(session, org_id, "gold", 10)
    mid = _membership(session, org_id, "gold")
    session.commit()
    assert get_balance(session, mid)["quota"] == 10

    old = session.execute(select(AcadEntitlementRule)).scalars().one()
    old.status = "inactive"
    session.flush()
    _rule(session, org_id, "gold", 16)
    session.commit()
    row = get_balance(session, mid)
    print(f"[rule-switched] quota={row['quota']} remaining={row['remaining']}")
    assert row["quota"] == 16, "the view always uses the current active rule"


def test_membership_deleted_but_entries_kept(session: Session, org_id):
    _rule(session, org_id, "gold", 10)
    mid = _membership(session, org_id, "gold")
    session.commit()
    record_entry(
        session, org_id=org_id, membership_id=mid, delta=-1,
        reason="enroll", idempotency_key="orphan-0",
    )
    session.commit()

    membership = session.get(CrmMembershipStub, mid)
    membership.deleted_at = func.now()
    session.commit()
    rows = session.execute(
        select(AcadEntitlementEntry).where(AcadEntitlementEntry.membership_id == mid)
    ).scalars().all()
    assert len(rows) == 1, "entries survive a soft-deleted membership"
