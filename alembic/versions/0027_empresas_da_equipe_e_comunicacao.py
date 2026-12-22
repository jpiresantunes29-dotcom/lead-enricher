"""Empresas da equipe, modelos, links de orçamento, preços, agendamento, avisos, tarefas de etapa,
captação e atendimento compartilhado

Revision ID: c7f2a9d4e618
Revises: a4d9e2b7c615
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c7f2a9d4e618"
down_revision: Union[str, Sequence[str], None] = "a4d9e2b7c615"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: Na ordem de criação; o downgrade segue a ordem contrária.
TABELAS = ["message_templates", "price_tables", "price_table_items", "booking_pages", "bookings",
           "notifications", "push_subscriptions", "stage_tasks", "lead_forms", "form_submissions",
           "conversation_notes", "conversation_tags"]


def _data(nome, nula=False):
    return sa.Column(nome, sa.DateTime(timezone=True), nullable=nula)


def _id():
    return sa.Column("id", sa.Integer(), primary_key=True)


def _ref(nome, alvo, ao_apagar="CASCADE", nula=False, tipo=None, **extra):
    return sa.Column(nome, tipo or sa.Integer(), sa.ForeignKey(f"{alvo}.id", ondelete=ao_apagar),
                     nullable=nula, **extra)


def _org():
    return _ref("org_id", "orgs", tipo=sa.String(36))


def upgrade() -> None:
    with op.batch_alter_table("leads") as lote:
        lote.add_column(sa.Column("org_id", sa.String(36)))
        lote.create_foreign_key("fk_leads_org_id", "orgs", ["org_id"], ["id"], ondelete="SET NULL")
        lote.create_index("ix_leads_org_id", ["org_id"])
        lote.add_column(sa.Column("crm_match", sa.JSON()))
        lote.add_column(_data("crm_checked_at", nula=True))
    op.execute("UPDATE leads SET org_id = (SELECT m.org_id FROM members m "
               "WHERE m.user_id = leads.user_id) WHERE user_id IS NOT NULL")

    op.add_column("members", sa.Column("preferences", sa.JSON(), nullable=False,
                                       server_default="{}"))
    op.add_column("products", sa.Column("category", sa.String(60)))

    op.add_column("quotes", sa.Column("public_token", sa.String(64)))
    op.create_index("ix_decision_makers_lead_id", "decision_makers", ["lead_id"])
    op.add_column("reveals", sa.Column("contacts", sa.JSON()))
    for tabela in ("decision_makers", "contacts"):
        op.add_column(tabela, sa.Column("whatsapp", sa.Boolean()))
    op.create_index("ix_quotes_public_token", "quotes", ["public_token"], unique=True)
    for coluna in ("sent_at", "viewed_at", "answered_at"):
        op.add_column("quotes", _data(coluna, nula=True))
    op.add_column("quotes", sa.Column("answered_by", sa.String(200)))
    op.add_column("quotes", sa.Column("answer_note", sa.String(500)))

    op.add_column("conversations", sa.Column("assigned_to", sa.String(36)))
    op.create_index("ix_conversations_assigned_to", "conversations", ["assigned_to"])
    op.add_column("conversations", _data("snoozed_until", nula=True))
    op.add_column("conversations", sa.Column("priority", sa.Boolean(), nullable=False,
                                             server_default=sa.false()))

    op.create_table(
        "message_templates", _id(), _org(),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("subject", sa.String(200)),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=False),
        _data("created_at"), _data("updated_at"),
        sa.UniqueConstraint("org_id", "channel", "name", name="uq_message_template"),
        sa.CheckConstraint("channel IN ('email','whatsapp')", name="ck_message_templates_channel"),
    )
    op.create_table(
        "price_tables", _id(), _org(),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        _data("created_at"), _data("updated_at"),
        sa.UniqueConstraint("org_id", "name", name="uq_price_table_name"),
    )
    op.create_table(
        "price_table_items",
        _ref("table_id", "price_tables", primary_key=True),
        _ref("product_id", "products", primary_key=True),
        sa.Column("price_cents", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("price_cents >= 0", name="ck_price_table_items_price"),
    )
    op.create_index("ix_price_table_items_product_id", "price_table_items", ["product_id"])
    op.create_table(
        "booking_pages", _id(), _org(),
        sa.Column("user_id", sa.String(36), nullable=False, index=True),
        sa.Column("slug", sa.String(60), nullable=False, unique=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500)),
        sa.Column("duration_min", sa.Integer(), nullable=False),
        sa.Column("buffer_min", sa.Integer(), nullable=False),
        sa.Column("notice_hours", sa.Integer(), nullable=False),
        sa.Column("max_days", sa.Integer(), nullable=False),
        sa.Column("availability", sa.JSON(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        _data("created_at"), _data("updated_at"),
        sa.CheckConstraint("duration_min > 0 AND buffer_min >= 0 AND notice_hours >= 0 "
                           "AND max_days > 0", name="ck_booking_pages_numbers"),
    )
    op.create_index("ix_booking_pages_org_id", "booking_pages", ["org_id"])
    op.create_table(
        "bookings", _id(), _org(),
        _ref("page_id", "booking_pages"),
        sa.Column("user_id", sa.String(36), nullable=False),
        _ref("contact_id", "contacts", "SET NULL", nula=True, index=True),
        _ref("activity_id", "activities", "SET NULL", nula=True, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("phone", sa.String(30)),
        sa.Column("note", sa.String(500)),
        _data("starts_at"), _data("ends_at"),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("cancel_token", sa.String(64), nullable=False, unique=True),
        _data("created_at"),
        sa.CheckConstraint("status IN ('confirmed','cancelled')", name="ck_bookings_status"),
        sa.CheckConstraint("ends_at > starts_at", name="ck_bookings_period"),
    )
    op.create_index("ix_bookings_page_id", "bookings", ["page_id"])
    op.create_index("ix_bookings_org_id", "bookings", ["org_id"])
    op.create_index("uq_bookings_slot", "bookings", ["user_id", "starts_at"], unique=True,
                    postgresql_where=sa.text("status = 'confirmed'"),
                    sqlite_where=sa.text("status = 'confirmed'"))
    op.create_table(
        "notifications", _id(), _org(),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("link", sa.String(200)),
        _data("read_at", nula=True), _data("created_at"),
    )
    op.create_index("ix_notifications_user_read", "notifications", ["user_id", "read_at"])
    op.create_index("ix_notifications_org_id", "notifications", ["org_id"])
    op.create_table(
        "push_subscriptions", _id(),
        sa.Column("user_id", sa.String(36), nullable=False, index=True),
        sa.Column("endpoint", sa.String(1000), nullable=False, unique=True),
        sa.Column("p256dh", sa.String(200), nullable=False),
        sa.Column("auth", sa.String(100), nullable=False),
        _data("created_at"),
    )
    op.create_table(
        "stage_tasks", _id(),
        _ref("stage_id", "stages", index=True),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("notes", sa.String(500), nullable=False),
        sa.Column("due_days", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        _data("created_at"),
        sa.CheckConstraint("type IN ('call','email','meeting','task')", name="ck_stage_tasks_type"),
        sa.CheckConstraint("due_days BETWEEN 0 AND 365", name="ck_stage_tasks_due"),
    )
    op.create_table(
        "lead_forms", _id(), _org(),
        sa.Column("slug", sa.String(60), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.String(1000)),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("button_text", sa.String(60), nullable=False),
        sa.Column("success_text", sa.String(500), nullable=False),
        sa.Column("owner_id", sa.String(36)),
        _ref("stage_id", "stages", "SET NULL", nula=True, index=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        _data("created_at"), _data("updated_at"),
    )
    op.create_index("ix_lead_forms_org_id", "lead_forms", ["org_id"])
    op.create_table(
        "form_submissions", _id(), _org(),
        _ref("form_id", "lead_forms", index=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("utm", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        _ref("contact_id", "contacts", "SET NULL", nula=True, index=True),
        _ref("deal_id", "deals", "SET NULL", nula=True, index=True),
        _data("created_at"),
        sa.CheckConstraint("status IN ('new','accepted','discarded')",
                           name="ck_form_submissions_status"),
    )
    op.create_index("ix_form_submissions_org_status", "form_submissions", ["org_id", "status"])
    op.create_table(
        "conversation_notes", _id(),
        _ref("conversation_id", "conversations", index=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        _data("created_at"),
    )
    op.create_table(
        "conversation_tags",
        _ref("conversation_id", "conversations", primary_key=True),
        _ref("tag_id", "tags", primary_key=True, index=True),
    )
    if op.get_bind().dialect.name == "postgresql":
        for tabela in TABELAS:
            op.execute(f"ALTER TABLE public.{tabela} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    with op.batch_alter_table("reveals") as lote:
        lote.drop_column("contacts")
    for tabela in ("contacts", "decision_makers"):
        with op.batch_alter_table(tabela) as lote:
            lote.drop_column("whatsapp")
    op.drop_index("ix_decision_makers_lead_id", table_name="decision_makers")
    for tabela in reversed(TABELAS):
        op.drop_table(tabela)
    op.drop_index("ix_conversations_assigned_to", "conversations")
    op.drop_index("ix_quotes_public_token", "quotes")
    for tabela, colunas in (
        ("conversations", ["priority", "snoozed_until", "assigned_to"]),
        ("quotes", ["answer_note", "answered_by", "answered_at", "viewed_at", "sent_at",
                    "public_token"]),
        ("products", ["category"]), ("members", ["preferences"]),
    ):
        with op.batch_alter_table(tabela) as lote:
            for coluna in colunas:
                lote.drop_column(coluna)
    with op.batch_alter_table("leads") as lote:
        lote.drop_index("ix_leads_org_id")
        lote.drop_constraint("fk_leads_org_id", type_="foreignkey")
        for coluna in ("org_id", "crm_match", "crm_checked_at"):
            lote.drop_column(coluna)
