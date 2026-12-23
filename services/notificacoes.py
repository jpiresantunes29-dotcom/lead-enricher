"""Avisos para as pessoas da equipe."""
import logging
import re
from collections import defaultdict
from datetime import timedelta
from typing import Optional

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from models.database import (
    Activity, Deal, Member, Notification, activity_participants, utcnow,
)
from services import push

logger = logging.getLogger(__name__)

# ══════ CATÁLOGO ══════
#: kind -> (nome nas preferências, título curto no computador, sem dado de cliente)
TIPOS = {
    "deal_assigned": ("Negócio passado para você", "Você recebeu um negócio"),
    "quote_viewed": ("Orçamento aberto pelo cliente", "Um orçamento foi aberto"),
    "quote_approved": ("Orçamento aprovado", "Um orçamento foi aprovado"),
    "quote_rejected": ("Orçamento recusado", "Um orçamento foi recusado"),
    "booking_new": ("Novo agendamento", "Você tem um novo agendamento"),
    "booking_cancelled": ("Agendamento cancelado", "Um agendamento foi cancelado"),
    "lead_new": ("Novo lead pelo formulário", "Chegou um novo lead"),
    "conversation_assigned": ("Conversa passada para você", "Você recebeu uma conversa"),
    "email_reply": ("Resposta de e-mail", "Você recebeu um e-mail"),
    "task_assigned": ("Atividade passada para você", "Você recebeu uma atividade"),
    "company_assigned": ("Empresa passada para você", "Você recebeu uma empresa"),
    "task_due": ("Tarefa vencendo", "Você tem uma tarefa vencendo"),
}
TITULO_GENERICO = "Você tem um novo aviso"
CANAIS = ("system", "computer")

_ROTA = re.compile(r"[A-Za-z0-9_-]{1,100}")


def rota(link: Optional[str]) -> str:
    """A rota do aviso, sem "#". O que vem depois de "~" só serve para não repetir."""
    base = (link or "").split("~", 1)[0]
    return base if _ROTA.fullmatch(base) else ""


def preferencias(membro: Member) -> dict:
    """{kind: {"system": bool, "computer": bool}}; o que não foi escolhido vale ligado."""
    salvas = (membro.preferences or {}).get("notifications") or {}
    return {kind: {canal: (salvas.get(kind) or {}).get(canal, True) is not False
                   for canal in CANAIS} for kind in TIPOS}


# ══════ REGISTRO ══════
def avisar(db: Session, org_id: str, user_id: str, kind: str, title: str,
           link: Optional[str] = None) -> None:
    """Registra o aviso na transação de quem chama, que faz o commit."""
    aviso = Notification(org_id=org_id, user_id=user_id, kind=kind[:30], title=title[:200],
                         link=link[:200] if link else None)
    db.add(aviso)
    db.info.setdefault("avisos_novos", []).append((aviso, org_id, user_id, kind[:30], link))


# ══════ ENVIO DEPOIS DO COMMIT ══════
@event.listens_for(Session, "after_transaction_end")
def _enviar_ao_terminar(sessao: Session, transacao) -> None:
    if transacao.parent is not None:
        return
    novos = sessao.info.pop("avisos_novos", None)
    if not novos:
        return
    try:
        # Só o que foi gravado: rollback (inclusive de savepoint) tira o objeto da sessão.
        gravados = []
        for aviso, org_id, user_id, kind, link in novos:
            estado = inspect(aviso)
            if estado.persistent:
                gravados.append((estado.identity[0], org_id, user_id, kind, link))
        if gravados:
            _enviar(sessao.get_bind(), gravados)
    except Exception:
        logger.warning("Aviso gravado, mas não enviado ao computador.", exc_info=True)


def _enviar(bind, gravados: list) -> None:
    if not push.configurado():
        return
    # Sessão própria: a de quem chamou acabou de fechar a transação.
    with Session(bind=bind) as db:
        membros = {m.user_id: m for m in db.query(Member).filter(
            Member.user_id.in_({g[2] for g in gravados}), Member.active.is_(True))}
        mensagens = []
        for aviso_id, org_id, user_id, kind, link in gravados:
            membro = membros.get(user_id)
            if membro is None or membro.org_id != org_id:
                continue
            if not preferencias(membro).get(kind, {}).get("computer", True):
                continue
            titulo = TIPOS.get(kind, (None, TITULO_GENERICO))[1]
            mensagens.append((user_id, {
                "title": titulo, "body": "Abra o sistema para ver os detalhes.",
                "link": rota(link), "tag": f"aviso-{aviso_id}"}))
        if mensagens:
            push.enviar(db, mensagens)


# ══════ TAREFAS VENCENDO ══════
def avisar_tarefas_vencendo(db: Session, limite: int = 200) -> int:
    """
    Avisa uma vez cada tarefa que vence nas próximas 24 h (ou venceu nas últimas 24).
    Chamado pelo trabalho diário; faz o commit e devolve quantos avisos criou.
    """
    agora = utcnow()
    linhas = (
        db.query(Activity, Member, Deal.title)
        .join(Member, Member.user_id == Activity.user_id)
        .outerjoin(Deal, Deal.id == Activity.deal_id)
        .filter(Member.active.is_(True), Activity.type != "note",
                Activity.completed_at.is_(None),
                Activity.due_at >= agora - timedelta(hours=24),
                Activity.due_at <= agora + timedelta(hours=24),
                # Quem mudou de equipe não leva o título do negócio da anterior.
                (Activity.deal_id.is_(None)) | (Deal.org_id == Member.org_id))
        .order_by(Activity.due_at, Activity.id)
        .with_for_update(of=Activity, skip_locked=True)
        .limit(2000)
        .all()
    )
    if not linhas:
        return 0
    ativos = {m.user_id: m.org_id for m in db.query(Member).filter(Member.active.is_(True))}
    juntos = defaultdict(set)
    for tarefa_id, pessoa in db.execute(select(activity_participants).where(
            activity_participants.c.activity_id.in_([t.id for t, _, _ in linhas]))):
        juntos[tarefa_id].add(pessoa)
    ja_avisadas = {(pessoa, link) for pessoa, link in db.query(
            Notification.user_id, Notification.link).filter(
        Notification.kind == "task_due",
        Notification.created_at >= agora - timedelta(days=4))}
    criados = 0
    for tarefa, membro, negocio in linhas:
        destino = f"negocio-{tarefa.deal_id}" if tarefa.deal_id else "followups"
        # O prazo entra na chave: tarefa remarcada avisa de novo.
        chave = f"{destino}~{tarefa.id}-{tarefa.due_at:%Y%m%d%H%M}"
        colegas = {p for p in juntos[tarefa.id] if ativos.get(p) == membro.org_id}
        for pessoa in sorted({membro.user_id, *colegas}):
            if (pessoa, chave) in ja_avisadas:
                continue
            avisar(db, membro.org_id, pessoa, "task_due",
                   f"Tarefa vencendo: {negocio}" if negocio else "Você tem uma tarefa vencendo",
                   chave)
            criados += 1
        if criados >= limite:
            break
    db.commit()
    return criados
