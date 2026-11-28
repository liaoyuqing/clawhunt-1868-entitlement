"""会籍权益门数：规则表、流水表，以及余额视图（余额不落表，实时聚合）。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin

DEFAULT_CATEGORIES: tuple[str, ...] = ("founder_core", "master_class")
RULE_STATUSES: tuple[str, ...] = ("active", "inactive")
ENTRY_REASONS: tuple[str, ...] = (
    "enroll",
    "cancel",
    "session_cancelled",
    "manual_adjust",
)
IDEMPOTENCY_KEY_MAX_LENGTH = 128
NOTE_MAX_LENGTH = 200
COURSES_PER_TERM_MAX = 50


class AcadEntitlementRule(TimestampMixin, Base):
    """会籍权益门数规则。

    同一 org 同一 membership_level 最多一条 status=active（部分唯一索引 uq_acad_rule_active），
    历史规则保留为 inactive 行，不物理删除。
    """

    __tablename__ = "acad_entitlement_rule"
    __table_args__ = (
        CheckConstraint(
            "courses_per_term >= 0 AND courses_per_term <= 50",
            name="courses_per_term_range",
        ),
        CheckConstraint("status IN ('active', 'inactive')", name="status"),
        Index(
            "uq_acad_rule_active",
            "org_id",
            "membership_level",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_acad_entitlement_rule_org_level", "org_id", "membership_level"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    membership_level: Mapped[str] = mapped_column(String(64), nullable=False)
    courses_per_term: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    applies_to_categories: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        default=lambda: list(DEFAULT_CATEGORIES),
        server_default=text("ARRAY['founder_core','master_class']::text[]"),
    )
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", server_default=text("'active'"))


class AcadEntitlementEntry(TimestampMixin, Base):
    """会籍权益门数流水：delta=-1 扣减，delta=+1 退回。idempotency_key 全局唯一。"""

    __tablename__ = "acad_entitlement_entry"
    __table_args__ = (
        CheckConstraint("delta IN (-1, 1)", name="delta"),
        CheckConstraint(
            "reason IN ('enroll', 'cancel', 'session_cancelled', 'manual_adjust')",
            name="reason",
        ),
        CheckConstraint("note IS NULL OR char_length(note) <= 200", name="note_len"),
        CheckConstraint("char_length(idempotency_key) <= 128", name="idempotency_key_len"),
        CheckConstraint(
            "idempotency_key <> ''", name="idempotency_key_nonempty"
        ),
        UniqueConstraint(
            "idempotency_key",
            name="acad_entitlement_entry_idempotency_key_key",
        ),
        Index("ix_acad_entitlement_entry_membership_id", "membership_id"),
        Index("ix_acad_entitlement_entry_org_created_at", "org_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    company_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    enrollment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    delta: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    operator_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # 课程类别：写流水之前用它做抵扣范围判断（services/acad_entitlement_service.py
    # 的 is_category_deductible）；范围外的报名不写流水，所以余额视图再按 delta
    # 求和时不需要也不应该再按类别过滤一次。落这一列是为了事后审计「这笔扣减算的是
    # 哪一类课」。
    course_category: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)


acad_entitlement_balance_v = Table(
    "acad_entitlement_balance_v",
    Base.metadata,
    Column("org_id", UUID(as_uuid=True), primary_key=True),
    Column("membership_id", UUID(as_uuid=True), primary_key=True),
    Column("company_id", UUID(as_uuid=True)),
    Column("membership_level", Text),
    Column("rule_id", UUID(as_uuid=True)),
    Column("quota", Integer),
    Column("used", Integer),
    Column("remaining", Integer),
    info={"is_view": True},
)
