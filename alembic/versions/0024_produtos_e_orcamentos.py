"""Produtos e orçamentos dos negócios

Revision ID: e7b2c4a91d38
Revises: d4a1b7e90c26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e7b2c4a91d38"
down_revision: Union[str, Sequence[str], None] = "d4a1b7e90c26"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABELAS = ["products", "quotes", "quote_items"]


def _datas():
    return [sa.Column(nome, sa.DateTime(timezone=True), nullable=False)
            for nome in ("created_at", "updated_at")]


def _org():
    return sa.Column("org_id", sa.String(36), sa.ForeignKey("orgs.id", ondelete="CASCADE"),
                     nullable=False)


def upgrade() -> None:
    op.add_column("orgs", sa.Column("last_quote_number", sa.Integer(), nullable=False,
                                    server_default="0"))
    op.create_table(
        "products",
        sa.Column("id", sa.Integer(), primary_key=True),
        _org(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("code", sa.String(60)),
        sa.Column("description", sa.Text()),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("unit", sa.String(20), nullable=False),
        sa.Column("price_cents", sa.BigInteger(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        *_datas(),
        sa.UniqueConstraint("org_id", "code", name="uq_product_org_code"),
        sa.CheckConstraint("kind IN ('product','service')", name="ck_products_kind"),
        sa.CheckConstraint("price_cents >= 0", name="ck_products_price"),
    )
    op.create_table(
        "quotes",
        sa.Column("id", sa.Integer(), primary_key=True),
        _org(),
        sa.Column("deal_id", sa.Integer(), sa.ForeignKey("deals.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("valid_until", sa.Date()),
        sa.Column("notes", sa.Text()),
        sa.Column("total_cents", sa.BigInteger(), nullable=False),
        *_datas(),
        sa.UniqueConstraint("org_id", "number", name="uq_quote_org_number"),
        sa.CheckConstraint("status IN ('draft','sent','approved','rejected')",
                           name="ck_quotes_status"),
        sa.CheckConstraint("total_cents >= 0", name="ck_quotes_total"),
    )
    op.create_index("ix_quotes_deal_id", "quotes", ["deal_id"])
    op.create_index("ix_quotes_org_status", "quotes", ["org_id", "status"])
    op.create_table(
        "quote_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("quote_id", sa.Integer(), sa.ForeignKey("quotes.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("product_id", sa.Integer(),
                  sa.ForeignKey("products.id", ondelete="SET NULL")),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("unit", sa.String(20), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit_cents", sa.BigInteger(), nullable=False),
        sa.Column("discount_pct", sa.Numeric(5, 2), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_quote_items_quantity"),
        sa.CheckConstraint("unit_cents >= 0", name="ck_quote_items_unit"),
        sa.CheckConstraint("discount_pct BETWEEN 0 AND 100", name="ck_quote_items_discount"),
    )
    for coluna in ("quote_id", "product_id"):
        op.create_index(f"ix_quote_items_{coluna}", "quote_items", [coluna])

    if op.get_bind().dialect.name == "postgresql":
        for tabela in TABELAS:
            op.execute(f"ALTER TABLE public.{tabela} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    for tabela in reversed(TABELAS):
        op.drop_table(tabela)
    with op.batch_alter_table("orgs") as lote:
        lote.drop_column("last_quote_number")
