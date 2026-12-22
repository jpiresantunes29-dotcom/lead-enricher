"""
A organização de cada usuário.

Quem ainda não tem uma ganha a sua no primeiro acesso ao funil, já com o funil
padrão: a tela nunca abre pedindo configuração antes do primeiro negócio. As
empresas que a pessoa já tinha entram na organização na mesma transação.
"""
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import Member, Org, Pipeline, Stage
from services.empresas import adotar_empresas

FUNIL_PADRAO = "Vendas"
#: Nome, chance de fechar (%) e dias até o negócio contar como parado.
ETAPAS_PADRAO = (
    ("Qualificação", 10, 7),
    ("Reunião", 30, 10),
    ("Proposta", 60, 10),
    ("Negociação", 80, 15),
)


def etapas_padrao() -> list[Stage]:
    return [Stage(name=nome, win_probability=chance, stale_days=dias, position=i)
            for i, (nome, chance, dias) in enumerate(ETAPAS_PADRAO)]


def membro_do_usuario(db: Session, user_id: str) -> Member:
    membro = db.get(Member, user_id)
    if membro is not None:
        return membro

    org = Org(id=str(uuid.uuid4()), name="Minha empresa")
    db.add(org)
    db.flush()
    db.add(Member(user_id=user_id, org_id=org.id, role="admin"))
    db.add(Pipeline(org_id=org.id, name=FUNIL_PADRAO, stages=etapas_padrao()))
    try:
        db.flush()
        adotar_empresas(db, user_id, org.id)
        db.commit()
    except IntegrityError:
        # Outra requisição do mesmo usuário criou a organização antes.
        db.rollback()
    return db.get(Member, user_id)
