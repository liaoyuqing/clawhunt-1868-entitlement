"""Ledger writes and balance reads for membership entitlement quotas.

Write side, two independent guards:
  * quota floor -- a debit that would push remaining below zero is refused
    (QuotaExceededError) before any row exists, so the ledger cannot be
    over-drawn through this service;
  * category gate -- is_category_deductible() decides whether an enrollment in
    that course category is covered by the membership at all.

Two write modes, chosen by the caller:
  * on_conflict="raise" (default): plain INSERT; a repeated idempotency_key is
    rejected by the unique constraint. Use it when one enrollment request must
    never produce two ledger rows.
  * on_conflict="ignore": INSERT ... ON CONFLICT (idempotency_key) DO NOTHING and
    return False for a duplicate. Use it for client retries.

Balance is never persisted: it always comes from the view
acad_entitlement_balance_v, where used = -SUM(delta) over every non-deleted row.
The view reports raw arithmetic on purpose (it is a ledger projection); keeping
remaining >= 0 is the write path's job, done here. The view also does NOT filter
by course category: whether an enrollment
may consume the quota is decided here, before a row is written
(is_category_deductible). Filtering again inside the view would make the balance
depend on later edits to the rule and would break the invariant
remaining = quota - (debits - refunds).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementEntry, acad_entitlement_balance_v


class QuotaExceededError(ValueError):
    """A debit would take the membership below zero remaining courses."""

    def __init__(self, membership_id: uuid.UUID, quota: int, used: int, delta: int):
        self.membership_id = membership_id
        self.quota = quota
        self.used = used
        self.delta = delta
        super().__init__(
            f"membership {membership_id}: quota={quota} used={used} "
            f"cannot absorb delta={delta} (remaining would be {quota - used + delta})"
        )


def is_category_deductible(
    session: Session,
    *,
    org_id: uuid.UUID,
    membership_id: uuid.UUID,
    course_category: str | None,
) -> bool:
    """Whether an enrollment in this course category may consume the quota.

    Mirrors the view filter exactly: a null category (manual adjustments and
    other non-category entries) is always allowed; otherwise the category must
    be listed in the membership's current active rule for its level. No active
    rule, or a rule without the category, means the enrollment is not covered
    by the entitlement and must be billed another way.
    """
    if course_category is None:
        return True
    stmt = text(
        "SELECT 1 "
        "FROM crm_membership_stub m "
        "JOIN acad_entitlement_rule r "
        "  ON r.org_id = m.org_id AND r.membership_level = m.membership_level "
        "WHERE m.org_id = :org AND m.id = :membership "
        "  AND m.deleted_at IS NULL "
        "  AND r.status = 'active' AND r.deleted_at IS NULL "
        "  AND :category = ANY (r.applies_to_categories) "
        "LIMIT 1"
    )
    found = session.execute(
        stmt,
        {"org": org_id, "membership": membership_id, "category": course_category},
    ).first()
    return found is not None


def lock_membership(
    session: Session, *, org_id: uuid.UUID, membership_id: uuid.UUID
) -> None:
    """Take a row lock on the membership before a quota-bearing write.

    Two concurrent enrollments would otherwise read the same balance, both see
    room, and both write a debit, so the quota could be over-drawn even though
    each check passed on its own. SELECT ... FOR UPDATE on the CRM membership
    row serialises them: the second writer waits (or, under a short statement
    timeout, fails) instead of double-spending. A missing row locks nothing,
    which is safe here because a membership that does not exist cannot have a
    quota to exceed.
    """
    session.execute(
        text(
            "SELECT 1 FROM crm_membership_stub "
            "WHERE org_id = :org AND id = :membership AND deleted_at IS NULL "
            "FOR UPDATE"
        ),
        {"org": org_id, "membership": membership_id},
    )


def record_entry(
    session: Session,
    *,
    org_id: uuid.UUID,
    membership_id: uuid.UUID,
    delta: int,
    reason: str,
    idempotency_key: str,
    site_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    enrollment_id: uuid.UUID | None = None,
    operator_id: uuid.UUID | None = None,
    note: str | None = None,
    on_conflict: str = "raise",
    enforce_quota: bool = True,
) -> bool:
    """Write one ledger row; return whether a row was actually added.

    A debit (negative delta) that would push remaining below zero raises
    QuotaExceededError and writes nothing. Pass enforce_quota=False only for
    data repair / import tooling that has to record a historical over-draw.
    """
    if enforce_quota and delta < 0:
        lock_membership(session, org_id=org_id, membership_id=membership_id)
        current = get_balance(session, membership_id)
        quota = int(current["quota"]) if current is not None else 0
        used = int(current["used"]) if current is not None else 0
        if quota - used + delta < 0:
            raise QuotaExceededError(membership_id, quota, used, delta)

    values: dict[str, Any] = {
        "org_id": org_id,
        "membership_id": membership_id,
        "delta": delta,
        "reason": reason,
        "idempotency_key": idempotency_key,
        "site_id": site_id,
        "company_id": company_id,
        "enrollment_id": enrollment_id,
        "operator_id": operator_id,
        "note": note,
    }
    if on_conflict == "raise":
        session.add(AcadEntitlementEntry(**values))
        session.flush()
        return True
    if on_conflict != "ignore":
        raise ValueError("on_conflict must be raise or ignore")
    stmt = (
        pg_insert(AcadEntitlementEntry)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(AcadEntitlementEntry.id)
    )
    return session.execute(stmt).first() is not None


def get_balance(session: Session, membership_id: uuid.UUID) -> Any:
    """Balance row (quota / used / remaining) for one membership, or None."""
    stmt = select(acad_entitlement_balance_v).where(
        acad_entitlement_balance_v.c.membership_id == membership_id
    )
    return session.execute(stmt).mappings().one_or_none()


def list_balances(session: Session, org_id: uuid.UUID) -> list[Any]:
    """Every membership balance in one org, ordered by membership id."""
    stmt = (
        select(acad_entitlement_balance_v)
        .where(acad_entitlement_balance_v.c.org_id == org_id)
        .order_by(acad_entitlement_balance_v.c.membership_id)
    )
    return list(session.execute(stmt).mappings().all())
