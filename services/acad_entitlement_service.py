"""会籍权益门数流水写入与余额读取。

写入侧两种口径，由调用方按场景选：
  * on_conflict="raise"（默认）：裸 INSERT，重复 idempotency_key 直接由唯一约束报错，
    适合“报名接口绝不允许同一请求落两笔”的场景；
  * on_conflict="ignore"：INSERT ... ON CONFLICT (idempotency_key) DO NOTHING，
    重复请求静默返回 False，适合客户端重试。

余额不落表：一律读视图 acad_entitlement_balance_v，used = -SUM(delta)。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from models.acad_entitlement import AcadEntitlementEntry, acad_entitlement_balance_v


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
) -> bool:
    """写一条流水，返回是否真的新增了一行。"""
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
    """按会籍 id 取余额行（quota / used / remaining）。无此会籍返回 None。"""
    stmt = select(acad_entitlement_balance_v).where(
        acad_entitlement_balance_v.c.membership_id == membership_id
    )
    return session.execute(stmt).mappings().one_or_none()


def list_balances(session: Session, org_id: uuid.UUID) -> list[Any]:
    """按 org 列全部会籍余额，便于对账与报表。"""
    stmt = (
        select(acad_entitlement_balance_v)
        .where(acad_entitlement_balance_v.c.org_id == org_id)
        .order_by(acad_entitlement_balance_v.c.membership_id)
    )
    return list(session.execute(stmt).mappings().all())
