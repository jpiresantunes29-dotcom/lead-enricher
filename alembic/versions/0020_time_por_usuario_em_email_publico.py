"""Base de clientes em provedor de e-mail aberto passa a ser por usuario

`team_of` deixou de tratar gmail.com e semelhantes como um time. Sem mover as
linhas, quem cadastrou a carteira com um desses e-mails deixaria de ve-la.
Linhas sem `created_by` ficam como estao: nao ha a quem atribuir.

Revision ID: a7c4e19b2d63
Revises: f3a91c7d2e58
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7c4e19b2d63"
down_revision: Union[str, Sequence[str], None] = "f3a91c7d2e58"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_DOMAINS = (
    "gmail.com", "googlemail.com", "outlook.com", "outlook.com.br", "hotmail.com",
    "hotmail.com.br", "live.com", "msn.com", "yahoo.com", "yahoo.com.br",
    "ymail.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com",
    "gmx.com", "zoho.com", "uol.com.br", "bol.com.br", "terra.com.br",
    "ig.com.br", "globo.com", "globomail.com", "r7.com",
)


def upgrade() -> None:
    stmt = sa.text(
        "UPDATE customer_domains SET team = 'user:' || created_by "
        "WHERE team IN :domains AND created_by IS NOT NULL"
    ).bindparams(sa.bindparam("domains", value=list(_DOMAINS), expanding=True))
    op.execute(stmt)


def downgrade() -> None:
    # Sem volta: juntar as carteiras de novo recriaria o vazamento entre contas.
    pass
