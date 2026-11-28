"""S2-CRM 会籍接口桩（mock）。

本单只做学院侧的权益门数规则与流水，会籍主体属于 S2-CRM（CRM 核心对象）。
作为跨工单依赖，先用本表顶住，字段按视图需要最小化：
  * id                          会籍 id（CRM 侧会籍主键，续约后是新的一行新 id）
  * company_id                  会籍所属企业
  * membership_level            会员等级（对应 acad_entitlement_rule.membership_level）
  * term_start / term_end       本会籍期
  * renewed_from_membership_id  由哪一张旧会籍续约而来，可空

对接点：S2-CRM 合入后，把视图 acad_entitlement_balance_v 里的 crm_membership_stub
换成 CRM 的会籍表/视图（或建同名视图做列映射）即可，其余 SQL 不用改；
详见 README 的“S2-CRM 对接点”一节。
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import CheckConstraint, Date, Index, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin


class CrmMembershipStub(TimestampMixin, Base):
    """会籍接口桩：一行 = 一张会籍（续约产生新行，旧行保留）。"""

    __tablename__ = "crm_membership_stub"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'expired', 'cancelled')", name="status"
        ),
        Index("ix_crm_membership_stub_org_company", "org_id", "company_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    membership_level: Mapped[str] = mapped_column(String(64), nullable=False)
    term_start: Mapped[date | None] = mapped_column(Date)
    term_end: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", server_default=text("'active'"))
    renewed_from_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True)
    )
