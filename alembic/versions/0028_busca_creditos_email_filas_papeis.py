"""Listas da busca, créditos, caixa de e-mail, consentimento por canal, modelos do WhatsApp, filas,
papéis, grupos e arquivos do negócio

Revision ID: e3b8d15f7a29
Revises: c7f2a9d4e618
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e3b8d15f7a29"
down_revision: Union[str, Sequence[str], None] = "c7f2a9d4e618"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: Na ordem de criação; o downgrade segue a ordem contrária.
TABELAS = ["company_lists", "company_list_items", "credit_entries", "email_accounts",
           "email_messages", "contact_consents", "wa_templates", "service_queues",
           "service_queue_members", "roles", "teams", "team_members", "deal_files", "lead_tags",
           "activity_participants"]

TIPOS = "'text','number','money','date','time','phone','boolean','choice'"


def _checagem(tabela, nome, regra):
    with op.batch_alter_table(tabela) as lote:
        lote.drop_constraint(nome, type_="check")
        lote.create_check_constraint(nome, regra)


def upgrade() -> None:
    op.create_table('company_lists',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_company_lists_org_id', 'company_lists', ['org_id'], unique=False)
    op.create_table('company_list_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('list_id', sa.Integer(), nullable=False),
        sa.Column('cnpj', sa.String(length=14), nullable=False),
        sa.Column('uf', sa.String(length=2), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['list_id'], ['company_lists.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('list_id', 'cnpj', name='uq_company_list_cnpj')
    )
    op.create_table('credit_entries',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('provider', sa.String(length=20), nullable=False),
        sa.Column('operation', sa.String(length=20), nullable=False),
        sa.Column('credits', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('lead_id', sa.Integer(), nullable=True),
        sa.Column('contact_id', sa.Integer(), nullable=True),
        sa.Column('description', sa.String(length=200), nullable=True),
        sa.Column('key', sa.String(length=120), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('pending','done','failed')", name='ck_credit_entries_status'),
        sa.ForeignKeyConstraint(['contact_id'], ['contacts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['lead_id'], ['leads.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('org_id', 'key', name='uq_credit_entry_key')
    )
    op.create_index('ix_credit_entries_org_id', 'credit_entries', ['org_id'], unique=False)
    op.create_index('ix_credit_entries_user_created', 'credit_entries', ['user_id', 'created_at'], unique=False)
    op.create_table('email_accounts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('address', sa.String(length=254), nullable=False),
        sa.Column('sender_name', sa.String(length=120), nullable=True),
        sa.Column('smtp_host', sa.String(length=255), nullable=False),
        sa.Column('smtp_port', sa.Integer(), nullable=False),
        sa.Column('imap_host', sa.String(length=255), nullable=True),
        sa.Column('imap_port', sa.Integer(), nullable=True),
        sa.Column('username', sa.String(length=254), nullable=False),
        sa.Column('secret', sa.String(), nullable=False),
        sa.Column('signature', sa.Text(), nullable=True),
        sa.Column('active', sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column('last_error', sa.String(length=300), nullable=True),
        sa.Column('last_sync_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_uid', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'address', name='uq_email_account_address')
    )
    op.create_index('ix_email_accounts_org_id', 'email_accounts', ['org_id'], unique=False)
    op.create_index('ix_email_accounts_user_id', 'email_accounts', ['user_id'], unique=False)
    op.create_table('email_messages',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('account_id', sa.Integer(), nullable=True),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('lead_id', sa.Integer(), nullable=True),
        sa.Column('contact_id', sa.Integer(), nullable=True),
        sa.Column('deal_id', sa.Integer(), nullable=True),
        sa.Column('direction', sa.String(length=3), nullable=False),
        sa.Column('message_id', sa.String(length=255), nullable=False),
        sa.Column('thread_key', sa.String(length=255), nullable=True),
        sa.Column('from_address', sa.String(length=254), nullable=False),
        sa.Column('to_address', sa.String(length=254), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=True),
        sa.Column('body', sa.Text(), nullable=True),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('error', sa.String(length=300), nullable=True),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("direction IN ('in','out')", name='ck_email_messages_direction'),
        sa.CheckConstraint("status IN ('sending','sent','failed','received')", name='ck_email_messages_status'),
        sa.ForeignKeyConstraint(['account_id'], ['email_accounts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['contact_id'], ['contacts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['deal_id'], ['deals.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['lead_id'], ['leads.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('account_id', 'message_id', name='uq_email_message')
    )
    op.create_index('ix_email_messages_contact_id', 'email_messages', ['contact_id'], unique=False)
    op.create_index('ix_email_messages_deal_id', 'email_messages', ['deal_id'], unique=False)
    op.create_index('ix_email_messages_lead_id', 'email_messages', ['lead_id'], unique=False)
    op.create_index('ix_email_messages_org_id', 'email_messages', ['org_id'], unique=False)
    op.create_index('ix_email_messages_thread_key', 'email_messages', ['thread_key'], unique=False)
    op.create_index('ix_email_messages_user_id', 'email_messages', ['user_id'], unique=False)
    op.create_table('contact_consents',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('contact_id', sa.Integer(), nullable=False),
        sa.Column('channel', sa.String(length=10), nullable=False),
        sa.Column('status', sa.String(length=3), nullable=False),
        sa.Column('source', sa.String(length=40), nullable=False),
        sa.Column('note', sa.String(length=300), nullable=True),
        sa.Column('user_id', sa.String(length=36), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("channel IN ('email','whatsapp','phone','sms')", name='ck_contact_consents_channel'),
        sa.CheckConstraint("status IN ('in','out')", name='ck_contact_consents_status'),
        sa.ForeignKeyConstraint(['contact_id'], ['contacts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('contact_id', 'channel', name='uq_contact_consent_channel')
    )
    op.create_index('ix_contact_consents_org_id', 'contact_consents', ['org_id'], unique=False)
    op.create_table('wa_templates',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('language', sa.String(length=10), nullable=False),
        sa.Column('category', sa.String(length=20), nullable=False),
        sa.Column('components', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('meta_id', sa.String(length=60), nullable=True),
        sa.Column('rejected_reason', sa.String(length=300), nullable=True),
        sa.Column('synced_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('org_id', 'user_id', 'name', 'language', name='uq_wa_template_name')
    )
    op.create_index('ix_wa_templates_org_id', 'wa_templates', ['org_id'], unique=False)
    op.create_table('service_queues',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('mode', sa.String(length=12), nullable=False),
        sa.Column('is_default', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('last_user_id', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('manual','rotation')", name='ck_service_queues_mode'),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('org_id', 'name', name='uq_service_queue_name')
    )
    op.create_index('ix_service_queues_org_id', 'service_queues', ['org_id'], unique=False)
    op.create_table('service_queue_members',
        sa.Column('queue_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(['queue_id'], ['service_queues.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('queue_id', 'user_id')
    )
    op.create_table('roles',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('permissions', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('org_id', 'name', name='uq_role_name')
    )
    op.create_index('ix_roles_org_id', 'roles', ['org_id'], unique=False)
    op.create_table('teams',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('org_id', 'name', name='uq_team_name')
    )
    op.create_index('ix_teams_org_id', 'teams', ['org_id'], unique=False)
    op.create_table('team_members',
        sa.Column('team_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('leader', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('team_id', 'user_id')
    )
    op.create_table('deal_files',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('deal_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('mime', sa.String(length=120), nullable=False),
        sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['deal_id'], ['deals.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['org_id'], ['orgs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_deal_files_deal_id', 'deal_files', ['deal_id'], unique=False)
    op.create_index('ix_deal_files_org_id', 'deal_files', ['org_id'], unique=False)
    op.create_table('lead_tags',
        sa.Column('lead_id', sa.Integer(), nullable=False),
        sa.Column('tag_id', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['lead_id'], ['leads.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['tag_id'], ['tags.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('lead_id', 'tag_id')
    )
    op.create_index('ix_lead_tags_tag_id', 'lead_tags', ['tag_id'], unique=False)

    op.create_table(
        "activity_participants",
        sa.Column("activity_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["activity_id"], ["activities.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("activity_id", "user_id"),
    )
    op.create_index("ix_activity_participants_user_id", "activity_participants", ["user_id"])

    op.add_column("orgs", sa.Column("settings", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("leads", sa.Column("owner_id", sa.String(36)))
    op.add_column("leads", sa.Column("custom", sa.JSON(), nullable=False, server_default="{}"))
    op.create_index("ix_leads_owner_id", "leads", ["owner_id"])
    with op.batch_alter_table("members") as lote:
        lote.add_column(sa.Column("role_id", sa.Integer()))
        lote.add_column(sa.Column("credit_limit", sa.Integer()))
        lote.create_foreign_key("fk_members_role_id", "roles", ["role_id"], ["id"],
                                ondelete="SET NULL")
        lote.create_index("ix_members_role_id", ["role_id"])
    with op.batch_alter_table("invites") as lote:
        lote.add_column(sa.Column("role_id", sa.Integer()))
        lote.add_column(sa.Column("team_id", sa.Integer()))
        lote.create_foreign_key("fk_invites_role_id", "roles", ["role_id"], ["id"],
                                ondelete="CASCADE")
        lote.create_foreign_key("fk_invites_team_id", "teams", ["team_id"], ["id"],
                                ondelete="SET NULL")
        lote.create_index("ix_invites_role_id", ["role_id"])
        lote.create_index("ix_invites_team_id", ["team_id"])
    with op.batch_alter_table("conversations") as lote:
        lote.add_column(sa.Column("queue_id", sa.Integer()))
        lote.create_foreign_key("fk_conversations_queue_id", "service_queues", ["queue_id"],
                                ["id"], ondelete="SET NULL")
        lote.create_index("ix_conversations_queue_id", ["queue_id"])
    op.add_column("import_batches", sa.Column("org_id", sa.String(36)))
    op.add_column("import_batches", sa.Column("entity", sa.String(10), nullable=False,
                                              server_default="company"))
    op.add_column("import_batches", sa.Column("created_refs", sa.JSON()))
    op.add_column("import_batches", sa.Column("reverted_at", sa.DateTime(timezone=True)))
    op.create_index("ix_import_batches_org_id", "import_batches", ["org_id"])

    _checagem("saved_filters", "ck_saved_filters_entity",
              "entity IN ('deal','contact','company','search')")
    _checagem("custom_fields", "ck_custom_fields_entity",
              "entity IN ('deal','contact','company')")
    _checagem("custom_fields", "ck_custom_fields_kind",
              f"kind IN ({TIPOS},'multi','email','link','longtext')")

    if op.get_bind().dialect.name == "postgresql":
        for tabela in TABELAS:
            op.execute(f"ALTER TABLE public.{tabela} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DELETE FROM saved_filters WHERE entity IN ('company','search')")
    op.execute("DELETE FROM custom_fields WHERE entity = 'company' "
               "OR kind IN ('multi','email','link','longtext')")
    _checagem("custom_fields", "ck_custom_fields_kind", f"kind IN ({TIPOS})")
    _checagem("custom_fields", "ck_custom_fields_entity", "entity IN ('deal','contact')")
    _checagem("saved_filters", "ck_saved_filters_entity", "entity IN ('deal','contact')")

    op.drop_index("ix_import_batches_org_id", "import_batches")
    with op.batch_alter_table("import_batches") as lote:
        for coluna in ("reverted_at", "created_refs", "entity", "org_id"):
            lote.drop_column(coluna)
    with op.batch_alter_table("conversations") as lote:
        lote.drop_index("ix_conversations_queue_id")
        lote.drop_constraint("fk_conversations_queue_id", type_="foreignkey")
        lote.drop_column("queue_id")
    with op.batch_alter_table("invites") as lote:
        for coluna in ("team_id", "role_id"):
            lote.drop_index(f"ix_invites_{coluna}")
            lote.drop_constraint(f"fk_invites_{coluna}", type_="foreignkey")
            lote.drop_column(coluna)
    with op.batch_alter_table("members") as lote:
        lote.drop_index("ix_members_role_id")
        lote.drop_constraint("fk_members_role_id", type_="foreignkey")
        lote.drop_column("credit_limit")
        lote.drop_column("role_id")
    op.drop_index("ix_leads_owner_id", "leads")
    with op.batch_alter_table("leads") as lote:
        lote.drop_column("custom")
        lote.drop_column("owner_id")
    with op.batch_alter_table("orgs") as lote:
        lote.drop_column("settings")
    for tabela in reversed(TABELAS):
        op.drop_table(tabela)
