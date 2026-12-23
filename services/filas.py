"""
Filas de atendimento: quem recebe a conversa e em que ordem.

`queue_id` com `assigned_to` nulo quer dizer "esperando na fila": o dono do
número e as pessoas da fila veem, e quem assumir primeiro fica com ela.
"""
import logging
from typing import Optional

from sqlalchemy.orm import Session

from models.database import (
    AUDIT_RELACIONAMENTO, Conversation, Member, ServiceQueue, ServiceQueueMember,
)
from services.conversas_da_equipe import ATENDER_COLEGAS, nome_de, rotulo_da_conversa
from services.notificacoes import avisar
from services.permissoes import pode
from services.wa import states

logger = logging.getLogger(__name__)

LIMITE_DE_FILAS = 50
LIMITE_DE_PESSOAS = 100
#: Em Member.preferences: a pessoa aceitou que as conversas novas do número
#: dela entrem na fila padrão. O número pode ser o pessoal, então o padrão é não.
PREFERENCIA = "queue_inbound"


# ── Consulta ─────────────────────────────────────────────────────────────────
def esperando(conversa: Conversation) -> bool:
    return conversa.queue_id is not None and conversa.assigned_to is None


def pessoas_ativas(db: Session, fila_id: int) -> list[Member]:
    """Quem da fila pode receber conversa agora."""
    pessoas = (
        db.query(Member)
        .join(ServiceQueueMember, ServiceQueueMember.user_id == Member.user_id)
        .join(ServiceQueue, ServiceQueue.id == ServiceQueueMember.queue_id)
        .filter(ServiceQueue.id == fila_id, Member.org_id == ServiceQueue.org_id,
                Member.active.is_(True))
        .order_by(Member.user_id)
        .all()
    )
    return [m for m in pessoas if pode(m, ATENDER_COLEGAS)]


def aceita_fila(membro: Member) -> bool:
    return (membro.preferences or {}).get(PREFERENCIA) is True


# ── Distribuição ─────────────────────────────────────────────────────────────
class FilaExcluida(Exception):
    """A fila foi apagada enquanto a conversa ia para ela."""


def segurar_pessoa(db: Session, user_id: str, org_id: str, esperar: bool = True) -> bool:
    """
    Impede que a pessoa seja desativada enquanto recebe a conversa. Quem já travou
    a conversa não pode esperar: a desativação trava a pessoa primeiro.
    """
    return db.query(Member.user_id).filter(
        Member.user_id == user_id, Member.org_id == org_id, Member.active.is_(True),
    ).with_for_update(read=True, skip_locked=not esperar).first() is not None


def _proxima_pessoa(db: Session, fila: ServiceQueue, exceto: Optional[str]) -> Optional[str]:
    ids = [m.user_id for m in pessoas_ativas(db, fila.id)]
    ids = [i for i in ids if i != exceto] or ids
    if not ids:
        return None
    ultima = fila.last_user_id or ""
    for i in [i for i in ids if i > ultima] + [i for i in ids if i <= ultima]:
        if segurar_pessoa(db, i, fila.org_id, esperar=False):
            fila.last_user_id = i
            db.flush()
            return i
    return None


def colocar_na_fila(db: Session, conversa: Conversation, fila: ServiceQueue,
                    autor: Optional[str] = None) -> Optional[str]:
    """
    Põe a conversa na fila e avisa. Devolve quem ficou com ela, se já houver. Não commita.

    A linha da fila fica travada até o commit: duas mensagens ao mesmo tempo se
    enfileiram e a segunda já vê quem recebeu a primeira.
    """
    fila = (db.query(ServiceQueue).filter(ServiceQueue.id == fila.id)
            .with_for_update(key_share=True).populate_existing().one_or_none())
    if fila is None:
        raise FilaExcluida
    escolhida = _proxima_pessoa(db, fila, autor) if fila.mode == "rotation" else None
    conversa.queue_id = fila.id
    conversa.assigned_to = escolhida
    contato = rotulo_da_conversa(db, conversa)
    if escolhida:
        avisados, titulo = [escolhida], f"Conversa para você, da fila {fila.name}: {contato}"
    else:
        avisados = [m.user_id for m in pessoas_ativas(db, fila.id)]
        titulo = f"Conversa esperando na fila {fila.name}: {contato}"
    for pessoa in avisados:
        if pessoa not in (autor, conversa.user_id):
            avisar(db, fila.org_id, pessoa, "conversation_assigned", titulo, "conversas")
    destino = f", com {nome_de(db, escolhida)}" if escolhida else ""
    states.registrar(db, AUDIT_RELACIONAMENTO,
                     states.ATOR_HUMANO if autor else states.ATOR_SISTEMA, conversa=conversa,
                     detalhe=f"Equipe: conversa na fila {fila.name}{destino}.")
    return escolhida


def distribuir_novas(db: Session, dono: Optional[str], ids: list[int]) -> None:
    """
    Conversas que o cliente acabou de abrir vão para a fila padrão, se o dono do
    número aceitou. Falha aqui não pode custar a mensagem recebida.
    """
    membro = db.get(Member, dono) if dono and ids else None
    if membro is None or not membro.active or not aceita_fila(membro):
        return
    try:
        with db.begin_nested():
            fila = db.query(ServiceQueue).filter(
                ServiceQueue.org_id == membro.org_id, ServiceQueue.is_default.is_(True)).first()
            if fila is None:
                return
            novas = db.query(Conversation).filter(
                Conversation.id.in_(ids), Conversation.user_id == dono,
                Conversation.queue_id.is_(None), Conversation.assigned_to.is_(None),
            ).order_by(Conversation.id).all()
            for conversa in novas:
                colocar_na_fila(db, conversa, fila)
    except Exception:
        logger.exception("Conversa nova gravada, mas não foi para a fila.")


def assumir(db: Session, conversa: Conversation, user_id: str) -> bool:
    """
    Tira da fila para a pessoa. Só a primeira consegue: a condição é conferida
    pelo banco na própria escrita. Não commita.
    """
    mudou = db.query(Conversation).filter(
        Conversation.id == conversa.id, Conversation.queue_id.isnot(None),
        Conversation.assigned_to.is_(None),
    ).update({Conversation.assigned_to: user_id,
              Conversation.updated_at: Conversation.updated_at}, synchronize_session=False)
    db.refresh(conversa)
    if mudou:
        states.registrar(db, AUDIT_RELACIONAMENTO, states.ATOR_HUMANO, conversa=conversa,
                         detalhe=f"Equipe: {nome_de(db, user_id) or 'O dono do número'} "
                                 "assumiu a conversa da fila.")
    return conversa.assigned_to == user_id
