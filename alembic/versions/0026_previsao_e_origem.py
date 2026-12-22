"""Previsão de fechamento e origem do negócio

Revision ID: a4d9e2b7c615
Revises: f1c6d8b3e527
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a4d9e2b7c615"
down_revision: Union[str, Sequence[str], None] = "f1c6d8b3e527"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("deals", sa.Column("expected_close", sa.Date()))
    op.add_column("deals", sa.Column("source", sa.String(60)))


def downgrade() -> None:
    with op.batch_alter_table("deals") as lote:
        lote.drop_column("source")
        lote.drop_column("expected_close")
