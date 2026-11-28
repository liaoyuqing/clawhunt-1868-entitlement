"""会籍权益门数：规则表 + 流水表 + 余额视图 + CRM 会籍接口桩。

Revision ID: 0001_acad_entitlement
Revises:
Create Date: 2026-11-28

downgrade 顺序：先 DROP VIEW，再 DROP TABLE（视图依赖两表与桩表，顺序不能反）。
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_acad_entitlement"
down_revision = None
branch_labels = None
depends_on = None

VIEW_NAME = "acad_entitlement_balance_v"

# 视图口径（严格按需求原文，不做任何额外过滤）：
#   quota     = 该会籍所属会籍期生效的那一版规则的 courses_per_term
#   used      = 扣减合计 - 退回合计 = -SUM(delta)（不是 SUM(ABS(delta))）
#   remaining = quota - used
# 余额不落表，每次实时聚合；续约生成新会籍 id 后旧 id 的流水原样保留。
#
# 两条容易写错的边界：
# 1) used 只按 delta 求和。是否该扣由写流水之前的准入判断决定
#    （services/acad_entitlement_service.py 的 is_category_deductible）：抵扣范围外的
#    报名根本不写流水。若在视图里再按类别过滤一次，同一会籍插 3 扣 1 退时，只要其中
#    一条的类别不在当前规则列表里，remaining 就不再等于 quota - 2，验收会挂。
# 2) quota 取「该会籍期开始时已生效的那一版规则」，而不是永远取现在 active 的那条：
#    规则改门数或换版不能让已开始会籍期的额度跟着变。会籍没有 term_start 时退回取
#    当前 active 规则（先 active，再按 effective_from 倒序）。
BALANCE_VIEW_SQL = """
CREATE OR REPLACE VIEW {view} AS
WITH membership_base AS (
    SELECT s.org_id, s.id AS membership_id, s.company_id, s.membership_level,
           s.term_start
    FROM crm_membership_stub s
    WHERE s.deleted_at IS NULL
),
entry_totals AS (
    SELECT e.org_id, e.membership_id, SUM(e.delta)::integer AS delta_sum
    FROM acad_entitlement_entry e
    WHERE e.deleted_at IS NULL
    GROUP BY e.org_id, e.membership_id
),
orphan_base AS (
    SELECT DISTINCT e.org_id, e.membership_id, e.company_id,
           NULL::varchar(64) AS membership_level, NULL::date AS term_start
    FROM acad_entitlement_entry e
    WHERE e.deleted_at IS NULL
      AND NOT EXISTS (
          SELECT 1 FROM membership_base b
          WHERE b.org_id = e.org_id AND b.membership_id = e.membership_id
      )
)
SELECT
    b.org_id,
    b.membership_id,
    b.company_id,
    b.membership_level,
    rule_row.id AS rule_id,
    COALESCE(rule_row.courses_per_term, 0) AS quota,
    COALESCE(-et.delta_sum, 0) AS used,
    COALESCE(rule_row.courses_per_term, 0) - COALESCE(-et.delta_sum, 0) AS remaining
FROM (
    SELECT org_id, membership_id, company_id, membership_level, term_start
    FROM membership_base
    UNION ALL
    SELECT org_id, membership_id, company_id, NULL::varchar(64), NULL::date
    FROM orphan_base
) b
LEFT JOIN LATERAL (
    SELECT ar.id, ar.courses_per_term
    FROM acad_entitlement_rule ar
    WHERE ar.org_id = b.org_id
      AND ar.membership_level = b.membership_level
      AND ar.deleted_at IS NULL
    ORDER BY
        CASE WHEN b.term_start IS NOT NULL AND ar.effective_from::date <= b.term_start
             THEN 0 ELSE 1 END,
        CASE WHEN ar.status = 'active' THEN 0 ELSE 1 END,
        ar.effective_from DESC,
        ar.created_at DESC
    LIMIT 1
) rule_row ON TRUE
LEFT JOIN entry_totals et
       ON et.org_id = b.org_id
      AND et.membership_id = b.membership_id
"""


def upgrade() -> None:
    # ---- CRM 会籍接口桩（S2-CRM 未合入前的 mock，对接点见 README）----
    op.create_table(
        "crm_membership_stub",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("membership_level", sa.String(64), nullable=False),
        sa.Column("term_start", sa.Date(), nullable=True),
        sa.Column("term_end", sa.Date(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default=sa.text("'active'")),
        sa.Column("renewed_from_membership_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active', 'expired', 'cancelled')",
                           name="ck_crm_membership_stub_status"),
    )
    op.create_index(
        "ix_crm_membership_stub_org_company",
        "crm_membership_stub",
        ["org_id", "company_id"],
    )

    # ---- 规则表 ----
    op.create_table(
        "acad_entitlement_rule",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("membership_level", sa.String(64), nullable=False),
        sa.Column("courses_per_term", sa.SmallInteger(), nullable=False),
        sa.Column("applies_to_categories", postgresql.ARRAY(sa.Text()), nullable=False,
                  server_default=sa.text("ARRAY['founder_core','master_class']::text[]")),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default=sa.text("'active'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("courses_per_term >= 0 AND courses_per_term <= 50",
                           name="ck_acad_entitlement_rule_courses_per_term_range"),
        sa.CheckConstraint("status IN ('active', 'inactive')",
                           name="ck_acad_entitlement_rule_status"),
    )
    op.create_index(
        "uq_acad_rule_active",
        "acad_entitlement_rule",
        ["org_id", "membership_level"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_acad_entitlement_rule_org_level",
        "acad_entitlement_rule",
        ["org_id", "membership_level"],
    )

    # ---- 流水表 ----
    op.create_table(
        "acad_entitlement_entry",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("membership_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("enrollment_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("delta", sa.SmallInteger(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("operator_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("delta IN (-1, 1)",
                           name="ck_acad_entitlement_entry_delta"),
        sa.CheckConstraint(
            "reason IN ('enroll', 'cancel', 'session_cancelled', 'manual_adjust')",
            name="ck_acad_entitlement_entry_reason",
        ),
        sa.CheckConstraint("note IS NULL OR char_length(note) <= 200",
                           name="ck_acad_entitlement_entry_note_len"),
        sa.CheckConstraint("char_length(idempotency_key) <= 128",
                           name="ck_acad_entitlement_entry_idempotency_key_len"),
        sa.CheckConstraint("idempotency_key <> ''",
                           name="ck_acad_entitlement_entry_idempotency_key_nonempty"),
        sa.UniqueConstraint("idempotency_key",
                            name="acad_entitlement_entry_idempotency_key_key"),
    )
    op.create_index(
        "ix_acad_entitlement_entry_membership_id",
        "acad_entitlement_entry",
        ["membership_id"],
    )
    op.create_index(
        "ix_acad_entitlement_entry_org_created_at",
        "acad_entitlement_entry",
        ["org_id", "created_at"],
    )

    # ---- 余额视图 ----
    op.execute(BALANCE_VIEW_SQL.format(view=VIEW_NAME))


def downgrade() -> None:
    op.execute(f"DROP VIEW IF EXISTS {VIEW_NAME}")
    op.drop_index("ix_acad_entitlement_entry_org_created_at",
                  table_name="acad_entitlement_entry")
    op.drop_index("ix_acad_entitlement_entry_membership_id",
                  table_name="acad_entitlement_entry")
    op.drop_table("acad_entitlement_entry")
    op.drop_index("ix_acad_entitlement_rule_org_level",
                  table_name="acad_entitlement_rule")
    op.drop_index("uq_acad_rule_active", table_name="acad_entitlement_rule")
    op.drop_table("acad_entitlement_rule")
    op.drop_index("ix_crm_membership_stub_org_company",
                  table_name="crm_membership_stub")
    op.drop_table("crm_membership_stub")
