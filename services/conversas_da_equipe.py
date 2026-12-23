"""
Quem vê cada conversa de WhatsApp quando a equipe atende junto.

Veem uma conversa: o dono do número (`user_id`), o colega a quem ela foi
transferida (`assigned_to`) e, enquanto ela espera numa fila, as pessoas da
fila. Administrador não vê conversa alheia: o WhatsApp conectado traz a agenda
pessoal do dono. O colega só entra enquanto ele e o dono estão ativos na mesma
organização.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from models.database import (
    Conversation, Lead, Member, ServiceQueue, ServiceQueueMember, Tag, conversation_tags, utcnow,
)
from services.equipe import nome_do_membro
from services.permissoes import pode

#: Permissão do papel para receber conversa do número de um colega.
ATENDER_COLEGAS = "conversations.others"


def visiveis(db: Session, user_id: str):
    """Condição SQL das conversas que a pessoa pode ver."""
    do_meu_numero = Conversation.user_id == user_id
    membro = db.get(Member, user_id)
    if membro is None or not membro.active or not pode(membro, ATENDER_COLEGAS):
        return do_meu_numero
    colegas = db.query(Member.user_id).filter(
        Member.org_id == membro.org_id, Member.active.is_(True))
    return or_(do_meu_numero, and_(
        Conversation.user_id.in_(colegas),
        or_(Conversation.assigned_to == user_id, esperando_para(db, membro))))


def minhas_filas(db: Session, membro: Member):
    return (
        db.query(ServiceQueueMember.queue_id)
        .join(ServiceQueue, ServiceQueue.id == ServiceQueueMember.queue_id)
        .filter(ServiceQueueMember.user_id == membro.user_id,
                ServiceQueue.org_id == membro.org_id)
    )


def esperando_para(db: Session, membro: Member):
    """Condição SQL: ninguém assumiu ainda e a conversa está numa fila da pessoa."""
    return and_(Conversation.assigned_to.is_(None),
                Conversation.queue_id.in_(minhas_filas(db, membro)))


def comigo(db: Session, user_id: str):
    """Condição SQL: sou o responsável ou posso assumir da fila. Vale sobre `visiveis`."""
    membro = db.get(Member, user_id)
    if membro is None:
        return sou_responsavel(user_id)
    return or_(sou_responsavel(user_id), esperando_para(db, membro))


def responsavel_de(conversa: Conversation) -> str:
    return conversa.assigned_to or conversa.user_id


def sou_responsavel(user_id: str):
    """Condição SQL: a resposta está nas mãos desta pessoa."""
    return or_(Conversation.assigned_to == user_id,
               and_(Conversation.assigned_to.is_(None), Conversation.user_id == user_id))


def acordada(agora: Optional[datetime] = None):
    agora = agora or utcnow()
    return or_(Conversation.snoozed_until.is_(None), Conversation.snoozed_until <= agora)


def nome_de(db: Session, user_id: Optional[str]) -> Optional[str]:
    membro = db.get(Member, user_id) if user_id else None
    return nome_do_membro(membro) if membro else None


def rotulo_da_conversa(db: Session, conversa: Conversation) -> str:
    lead = db.get(Lead, conversa.lead_id) if conversa.lead_id is not None else None
    return ((lead.company_name or lead.domain) if lead else None) \
        or conversa.contact_name or conversa.phone_e164


def etiquetas_das(db: Session, conversas: list, user_id: str) -> dict:
    """{id da conversa: etiquetas}, só as da organização de quem olha."""
    membro = db.get(Member, user_id)
    ids = [c.id for c in conversas]
    if membro is None or not ids:
        return {}
    achadas: dict = {}
    linhas = (
        db.query(conversation_tags.c.conversation_id, Tag)
        .join(Tag, Tag.id == conversation_tags.c.tag_id)
        .filter(conversation_tags.c.conversation_id.in_(ids), Tag.org_id == membro.org_id)
        .order_by(Tag.key)
    )
    for conversa_id, etiqueta in linhas:
        achadas.setdefault(conversa_id, []).append(
            {"id": etiqueta.id, "name": etiqueta.name, "color": etiqueta.color})
    return achadas


def devolver_conversas(db: Session, org_id: str, user_id: str) -> int:
    """
    Devolve ao dono do número (ou à fila de onde veio) o que estava com a
    pessoa. Para quando ela é desativada. Quem chama faz o commit.
    """
    colegas = db.query(Member.user_id).filter(Member.org_id == org_id)
    return (
        db.query(Conversation)
        .filter(Conversation.assigned_to == user_id, Conversation.user_id.in_(colegas))
        .update({Conversation.assigned_to: None,
                 Conversation.updated_at: Conversation.updated_at},
                synchronize_session=False)
    )
