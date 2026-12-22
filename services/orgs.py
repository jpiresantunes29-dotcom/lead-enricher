"""
A organização de cada usuário.

Quem ainda não tem uma ganha a sua no primeiro acesso ao funil, já com o funil
padrão: a tela nunca abre pedindo configuração antes do primeiro negócio.
"""
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import Member, Org, Pipeline, Stage

FUNIL_PADRAO = "Vendas"
ETAPAS_PADRAO = ("Qualificação", "Reunião", "Proposta", "Negociação")


def membro_do_usuario(db: Session, user_id: str) -> Member:
    membro = db.get(Member, user_id)
    if membro is not None:
        return membro

    org = Org(id=str(uuid.uuid4()), name="Minha empresa")
    db.add(org)
    db.flush()
    db.add(Member(user_id=user_id, org_id=org.id, role="admin"))
    db.add(Pipeline(org_id=org.id, name=FUNIL_PADRAO, stages=[
        Stage(name=nome, position=i) for i, nome in enumerate(ETAPAS_PADRAO)
    ]))
    try:
        db.commit()
    except IntegrityError:
        # Outra requisição do mesmo usuário criou a organização antes.
        db.rollback()
    return db.get(Member, user_id)
