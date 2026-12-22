"""Contatos (pessoas) e a pessoa do negócio

Revision ID: d4a1b7e90c26
Revises: c9e6a31d4f85
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4a1b7e90c26"
down_revision: Union[str, Sequence[str], None] = "c9e6a31d4f85"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABELAS = ["contacts"]


def upgrade() -> None:
    op.create_table(
        "contacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("orgs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("lead_id", sa.Integer(), sa.ForeignKey("leads.id", ondelete="SET NULL")),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(254)),
        sa.Column("phone_e164", sa.String(20)),
        sa.Column("cpf", sa.String(11)),
        sa.Column("job_title", sa.String(120)),
        sa.Column("source", sa.String(60), nullable=False),
        sa.Column("legal_basis", sa.String(20), nullable=False),
        sa.Column("opted_out_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("legal_basis IN ('consent','legitimate_interest')",
                           name="ck_contacts_legal_basis"),
    )
    for coluna in ("lead_id", "owner_id"):
        op.create_index(f"ix_contacts_{coluna}", "contacts", [coluna])
    for nome, coluna in (("email", "email"), ("phone", "phone_e164"), ("cpf", "cpf")):
        op.create_index(f"ix_contacts_org_{nome}", "contacts", ["org_id", coluna])

    with op.batch_alter_table("deals") as lote:
        lote.add_column(sa.Column("contact_id", sa.Integer()))
        lote.create_foreign_key("deals_contact_id_fkey", "contacts", ["contact_id"], ["id"],
                                ondelete="SET NULL")
        lote.create_index("ix_deals_contact_id", ["contact_id"])

    if op.get_bind().dialect.name == "postgresql":
        for tabela in TABELAS:
            op.execute(f"ALTER TABLE public.{tabela} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    with op.batch_alter_table("deals") as lote:
        lote.drop_index("ix_deals_contact_id")
        lote.drop_constraint("deals_contact_id_fkey", type_="foreignkey")
        lote.drop_column("contact_id")
    for tabela in reversed(TABELAS):
        op.drop_table(tabela)
