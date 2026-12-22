"""Organizações e funil de negócios

Revision ID: c9e6a31d4f85
Revises: b8d5f20c3e74
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c9e6a31d4f85"
down_revision: Union[str, Sequence[str], None] = "b8d5f20c3e74"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABELAS = ["orgs", "members", "pipelines", "stages", "deals", "deal_events"]


def _datas():
    return [sa.Column(nome, sa.DateTime(timezone=True), nullable=False)
            for nome in ("created_at", "updated_at")]


def upgrade() -> None:
    op.create_table(
        "orgs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        *_datas(),
    )
    op.create_table(
        "members",
        sa.Column("user_id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("orgs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        *_datas(),
        sa.CheckConstraint("role IN ('admin','seller')", name="ck_members_role"),
    )
    op.create_index("ix_members_org_id", "members", ["org_id"])
    op.create_table(
        "pipelines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("orgs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        *_datas(),
        sa.UniqueConstraint("org_id", "name", name="uq_pipeline_org_name"),
    )
    op.create_table(
        "stages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("pipeline_id", sa.Integer(),
                  sa.ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("win_probability", sa.Integer(), nullable=False),
        sa.Column("stale_days", sa.Integer()),
        *_datas(),
        sa.CheckConstraint("win_probability BETWEEN 0 AND 100", name="ck_stages_probability"),
        sa.CheckConstraint("stale_days > 0", name="ck_stages_stale_days"),
        sa.UniqueConstraint("pipeline_id", "position", name="uq_stage_position"),
    )
    op.create_table(
        "deals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("orgs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("stage_id", sa.Integer(), sa.ForeignKey("stages.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("lead_id", sa.Integer(), sa.ForeignKey("leads.id", ondelete="SET NULL")),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("value_cents", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("lost_reason", sa.String(300)),
        sa.Column("stage_since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        *_datas(),
        sa.CheckConstraint("status IN ('open','won','lost')", name="ck_deals_status"),
        sa.CheckConstraint("value_cents >= 0", name="ck_deals_value"),
        sa.CheckConstraint("status <> 'lost' OR lost_reason IS NOT NULL",
                           name="ck_deals_lost_reason"),
    )
    op.create_index("ix_deals_org_status", "deals", ["org_id", "status"])
    for coluna in ("stage_id", "lead_id", "owner_id"):
        op.create_index(f"ix_deals_{coluna}", "deals", [coluna])
    op.create_table(
        "deal_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("deal_id", sa.Integer(), sa.ForeignKey("deals.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_deal_events_deal_id", "deal_events", ["deal_id"])

    with op.batch_alter_table("activities") as lote:
        lote.alter_column("lead_id", existing_type=sa.Integer(), nullable=True)
        lote.add_column(sa.Column("deal_id", sa.Integer()))
        lote.create_foreign_key("activities_deal_id_fkey", "deals", ["deal_id"], ["id"],
                                ondelete="CASCADE")
        lote.create_index("ix_activities_deal_id", ["deal_id"])

    if op.get_bind().dialect.name == "postgresql":
        for tabela in TABELAS:
            op.execute(f"ALTER TABLE public.{tabela} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DELETE FROM activities WHERE lead_id IS NULL")
    with op.batch_alter_table("activities") as lote:
        lote.drop_index("ix_activities_deal_id")
        lote.drop_constraint("activities_deal_id_fkey", type_="foreignkey")
        lote.drop_column("deal_id")
        lote.alter_column("lead_id", existing_type=sa.Integer(), nullable=False)
    for tabela in reversed(TABELAS):
        op.drop_table(tabela)
