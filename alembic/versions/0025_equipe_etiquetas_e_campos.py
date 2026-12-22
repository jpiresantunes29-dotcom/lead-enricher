"""Equipe, etiquetas, filtros salvos, campos personalizados e cadastros

Revision ID: f1c6d8b3e527
Revises: e7b2c4a91d38
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f1c6d8b3e527"
down_revision: Union[str, Sequence[str], None] = "e7b2c4a91d38"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABELAS = ["tags", "deal_tags", "contact_tags", "saved_filters", "invites",
           "custom_fields", "catalog_items"]


def _data(nome, nula=False):
    return sa.Column(nome, sa.DateTime(timezone=True), nullable=nula)


def _org():
    return sa.Column("org_id", sa.String(36), sa.ForeignKey("orgs.id", ondelete="CASCADE"),
                     nullable=False)


def _ligacao(tabela, coluna, alvo):
    op.create_table(
        tabela,
        sa.Column(coluna, sa.Integer(), sa.ForeignKey(f"{alvo}.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("tag_id", sa.Integer(), sa.ForeignKey("tags.id", ondelete="CASCADE"),
                  primary_key=True),
    )
    op.create_index(f"ix_{tabela}_tag_id", tabela, ["tag_id"])


def upgrade() -> None:
    op.add_column("members", sa.Column("name", sa.String(200)))
    op.add_column("members", sa.Column("email", sa.String(254)))
    op.add_column("members", sa.Column("active", sa.Boolean(), nullable=False,
                                       server_default=sa.true()))
    for tabela in ("deals", "contacts"):
        op.add_column(tabela, sa.Column("custom", sa.JSON(), nullable=False,
                                        server_default="{}"))
    op.create_table(
        "tags",
        sa.Column("id", sa.Integer(), primary_key=True),
        _org(),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("color", sa.String(10), nullable=False),
        _data("created_at"),
        sa.UniqueConstraint("org_id", "key", name="uq_tag_org_key"),
        sa.CheckConstraint("color IN ('gray','green','blue','amber','red','purple')",
                           name="ck_tags_color"),
    )
    _ligacao("deal_tags", "deal_id", "deals")
    _ligacao("contact_tags", "contact_id", "contacts")
    op.create_table(
        "saved_filters",
        sa.Column("id", sa.Integer(), primary_key=True),
        _org(),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("entity", sa.String(10), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("shared", sa.Boolean(), nullable=False),
        _data("created_at"), _data("updated_at"),
        sa.CheckConstraint("entity IN ('deal','contact')", name="ck_saved_filters_entity"),
    )
    op.create_index("ix_saved_filters_org_id", "saved_filters", ["org_id"])
    op.create_table(
        "invites",
        sa.Column("id", sa.Integer(), primary_key=True),
        _org(),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("invited_by", sa.String(36), nullable=False),
        _data("expires_at"), _data("accepted_at", nula=True), _data("created_at"),
        sa.CheckConstraint("role IN ('admin','seller')", name="ck_invites_role"),
    )
    op.create_index("ix_invites_org_id", "invites", ["org_id"])
    op.create_table(
        "custom_fields",
        sa.Column("id", sa.Integer(), primary_key=True),
        _org(),
        sa.Column("entity", sa.String(10), nullable=False),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        _data("created_at"), _data("updated_at"),
        sa.UniqueConstraint("org_id", "entity", "label", name="uq_custom_field_label"),
        sa.CheckConstraint("entity IN ('deal','contact')", name="ck_custom_fields_entity"),
        sa.CheckConstraint(
            "kind IN ('text','number','money','date','time','phone','boolean','choice')",
            name="ck_custom_fields_kind"),
    )
    op.create_table(
        "catalog_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        _org(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        _data("created_at"),
        sa.UniqueConstraint("org_id", "kind", "name", name="uq_catalog_item"),
        sa.CheckConstraint("kind IN ('lost_reason','source')", name="ck_catalog_items_kind"),
    )
    if op.get_bind().dialect.name == "postgresql":
        for tabela in TABELAS:
            op.execute(f"ALTER TABLE public.{tabela} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    for tabela in ("deal_tags", "contact_tags", "tags", "saved_filters", "invites",
                   "custom_fields", "catalog_items"):
        op.drop_table(tabela)
    for tabela, colunas in (("deals", ["custom"]), ("contacts", ["custom"]),
                            ("members", ["active", "email", "name"])):
        with op.batch_alter_table(tabela) as lote:
            for coluna in colunas:
                lote.drop_column(coluna)
