"""Quota floor under concurrency: two debits racing cannot double-spend.

The balance is read before the row is written, so a check alone is not enough:
two sessions would read the same used=0, both find room for one more, and both
write. record_entry() therefore locks the membership row (SELECT ... FOR UPDATE)
before reading the balance, which serialises the two writers.
"""

from __future__ import annotations

import queue
import threading
import time
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementRule
from models.crm_membership_stub import CrmMembershipStub
from services.acad_entitlement_service import (
    QuotaExceededError,
    get_balance,
    record_entry,
)


def _seed(engine, org_id: uuid.UUID, quota: int) -> uuid.UUID:
    membership_id = uuid.uuid4()
    with Session(engine) as s:
        s.add(
            AcadEntitlementRule(
                id=uuid.uuid4(),
                org_id=org_id,
                membership_level="gold",
                courses_per_term=quota,
                status="active",
            )
        )
        s.add(
            CrmMembershipStub(
                id=membership_id,
                org_id=org_id,
                company_id=uuid.uuid4(),
                membership_level="gold",
            )
        )
        s.commit()
    return membership_id


def test_two_concurrent_debits_cannot_overdraw_one_course(session, engine, org_id):
    """quota=1, two racing debits: exactly one row lands, the other is refused.

    The `session` fixture is requested only for its TRUNCATE, so this test starts
    from empty tables instead of inheriting rows from an earlier test.
    """
    membership_id = _seed(engine, org_id, quota=1)
    first_has_lock = threading.Event()
    results: queue.Queue = queue.Queue()

    def first_writer() -> None:
        with Session(engine) as s:
            try:
                record_entry(
                    s, org_id=org_id, membership_id=membership_id, delta=-1,
                    reason="enroll", idempotency_key="race-a",
                )
                first_has_lock.set()
                # hold the row lock long enough for the second writer to queue on it
                time.sleep(1.0)
                s.commit()
                results.put(("first", "committed"))
            except Exception as exc:  # pragma: no cover - diagnostic only
                s.rollback()
                results.put(("first", type(exc).__name__ + ": " + str(exc)))

    def second_writer() -> None:
        assert first_has_lock.wait(timeout=10), "first writer never got the lock"
        with Session(engine) as s:
            try:
                record_entry(
                    s, org_id=org_id, membership_id=membership_id, delta=-1,
                    reason="enroll", idempotency_key="race-b",
                )
                s.commit()
                results.put(("second", "committed"))
            except QuotaExceededError as exc:
                s.rollback()
                results.put(("second", "quota-exceeded: " + str(exc)))
            except Exception as exc:  # pragma: no cover - diagnostic only
                s.rollback()
                results.put(("second", type(exc).__name__ + ": " + str(exc)))

    threads = [threading.Thread(target=first_writer), threading.Thread(target=second_writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "a writer thread hung on the row lock"

    outcomes = dict(results.get_nowait() for _ in range(results.qsize()))
    print("[race] quota=1 outcomes:", outcomes)

    assert outcomes["first"] == "committed", outcomes
    assert outcomes["second"].startswith("quota-exceeded"), outcomes

    with Session(engine) as s:
        rows = s.execute(
            select(CrmMembershipStub).where(CrmMembershipStub.id == membership_id)
        ).scalars().all()
        assert len(rows) == 1
        balance = get_balance(s, membership_id)
    print(
        "[race] final balance: quota=%s used=%s remaining=%s"
        % (balance["quota"], balance["used"], balance["remaining"])
    )
    assert balance["used"] == 1, "only the winner's debit may be recorded"
    assert balance["remaining"] == 0, "remaining must not go negative under a race"


def test_sequential_debits_still_refuse_the_second(session, engine, org_id):
    """The same guard without threads: the second debit is refused outright."""
    membership_id = _seed(engine, org_id, quota=1)
    with Session(engine) as s:
        record_entry(
            s, org_id=org_id, membership_id=membership_id, delta=-1,
            reason="enroll", idempotency_key="seq-a",
        )
        s.commit()
    with Session(engine) as s:
        with pytest.raises(QuotaExceededError):
            record_entry(
                s, org_id=org_id, membership_id=membership_id, delta=-1,
                reason="enroll", idempotency_key="seq-b",
            )
        s.rollback()
        balance = get_balance(s, membership_id)
    assert balance["used"] == 1
    assert balance["remaining"] == 0
