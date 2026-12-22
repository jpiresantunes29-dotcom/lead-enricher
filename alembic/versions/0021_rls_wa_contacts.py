"""Habilita Row Level Security em wa_contacts

A tabela nasceu na 0019 sem RLS. Ela guarda a agenda do WhatsApp de cada conta
(nome e telefone) e ficava legível pela API REST com a chave publicável. O
motivo de RLS sem política bastar está na 0006.

Revision ID: b8d5f20c3e74
Revises: a7c4e19b2d63
"""
from typing import Sequence, Union

from alembic import op

revision: str = "b8d5f20c3e74"
down_revision: Union[str, Sequence[str], None] = "a7c4e19b2d63"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE public.wa_contacts ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE public.wa_contacts DISABLE ROW LEVEL SECURITY")
