"""
Linha do tempo do negócio: notas, atividades, mudanças, orçamentos, e-mails,
WhatsApp e arquivos em uma ordem só.

E-mail sai sem o texto: quem quer ler abre a tela de e-mail, que tem a própria
regra de acesso. Conversa de WhatsApp só aparece para quem já pode vê-la.
"""
from datetime import UTC, datetime
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.database import (
    Activity, Conversation, Deal, DealEvent, DealFile, EmailMessage, Member, Quote,
)
from services.conversas_da_equipe import visiveis as conversas_visiveis
from services.permissoes import nomes_escondidos

TIPOS = ("note", "activity", "change", "quote", "email", "whatsapp", "file")
SEM_RESPONSAVEL = "Fora da equipe"
LIMITE_DE_CONVERSAS = 50


def _utc(data: Optional[datetime]) -> Optional[datetime]:
    return data.replace(tzinfo=UTC) if data and data.tzinfo is None else data


def evento_para_tela(e: DealEvent, nomes: dict) -> dict:
    detalhe = dict(e.detail or {})
    if "owner_id" in detalhe:
        detalhe["owner"] = [nomes.get(i, SEM_RESPONSAVEL) for i in detalhe.pop("owner_id")]
    return {"kind": e.kind, "detail": detalhe, "created_at": _utc(e.created_at)}


# ── Cada fonte ───────────────────────────────────────────────────────────────
def _atividades(db: Session, negocio: Deal, nomes: dict, tipo: str, ate: int) -> List[dict]:
    quando = func.coalesce(Activity.completed_at, Activity.created_at)
    consulta = db.query(Activity).filter(Activity.deal_id == negocio.id)
    if tipo == "note":
        consulta = consulta.filter(Activity.type == "note")
    else:
        consulta = consulta.filter(Activity.type != "note", Activity.completed_at.isnot(None))
    return [{"type": tipo, "ref": a.id, "at": _utc(a.completed_at or a.created_at),
             "author": nomes.get(a.user_id), "kind": a.type, "outcome": a.outcome,
             "text": a.notes}
            for a in consulta.order_by(quando.desc(), Activity.id.desc()).limit(ate)]


def _eventos(db: Session, negocio: Deal, nomes: dict, tipo: str, ate: int) -> List[dict]:
    consulta = db.query(DealEvent).filter(DealEvent.deal_id == negocio.id)
    consulta = (consulta.filter(DealEvent.kind.notin_(("quote", "file"))) if tipo == "change"
                else consulta.filter(DealEvent.kind == tipo))
    linhas = consulta.order_by(DealEvent.created_at.desc(), DealEvent.id.desc()).limit(ate).all()
    vivos = set()
    if tipo == "file" and linhas:
        vivos = {tuple(a) for a in db.query(DealFile.id, DealFile.name)
                 .filter(DealFile.deal_id == negocio.id)}
    saida = []
    for e in linhas:
        tela = evento_para_tela(e, nomes)
        item = {"type": tipo, "ref": e.id, "at": tela["created_at"], "kind": e.kind,
                "detail": tela["detail"],
                # No orçamento quem age é o cliente; o evento guarda só o dono do negócio.
                "author": None if tipo == "quote" else nomes.get(e.user_id)}
        if tipo == "file":
            arquivo = tela["detail"].pop("file_id", None)
            item["file_id"] = arquivo if (arquivo, tela["detail"].get("name")) in vivos else None
        saida.append(item)
    return saida


def _orcamentos(db: Session, negocio: Deal, ate: int) -> List[dict]:
    return [{"type": "quote", "ref": -o.id, "at": _utc(o.created_at), "author": None,
             "kind": "quote_created", "quote_id": o.id, "number": o.number, "status": o.status,
             "total_cents": o.total_cents}
            for o in db.query(Quote)
            .filter(Quote.deal_id == negocio.id, Quote.org_id == negocio.org_id)
            .order_by(Quote.created_at.desc(), Quote.id.desc()).limit(ate)]


def _emails(db: Session, membro: Member, negocio: Deal, nomes: dict, ate: int) -> List[dict]:
    campos = (EmailMessage.id, EmailMessage.sent_at, EmailMessage.user_id, EmailMessage.direction,
              EmailMessage.subject, EmailMessage.from_address, EmailMessage.to_address,
              EmailMessage.status, EmailMessage.contact_id)
    mensagens = (db.query(*campos)
                 .filter(EmailMessage.deal_id == negocio.id, EmailMessage.org_id == negocio.org_id)
                 .order_by(EmailMessage.sent_at.desc(), EmailMessage.id.desc()).limit(ate).all())
    fora = nomes_escondidos(db, membro, mensagens)
    return [{"type": "email", "ref": m.id, "at": _utc(m.sent_at), "author": nomes.get(m.user_id),
             "direction": m.direction, "subject": m.subject, "status": m.status,
             "from": m.from_address if m.direction == "out" else fora.get(m.contact_id, m.from_address),
             "to": m.to_address if m.direction == "in" else fora.get(m.contact_id, m.to_address)}
            for m in mensagens]


def _conversas(db: Session, membro: Member, negocio: Deal, nomes: dict) -> List[dict]:
    if negocio.lead_id is None:
        return []
    achadas = (db.query(Conversation)
               .filter(Conversation.lead_id == negocio.lead_id,
                       conversas_visiveis(db, membro.user_id))
               .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
               .limit(LIMITE_DE_CONVERSAS))
    saida = []
    for c in achadas:
        ultimas = [_utc(d) for d in (c.last_inbound_at, c.last_outbound_at) if d]
        saida.append({
            "type": "whatsapp", "ref": c.id, "at": max(ultimas) if ultimas else _utc(c.created_at),
            "author": nomes.get(c.assigned_to or c.user_id), "name": c.contact_name,
            "phone": c.phone_e164, "text": (c.last_message_body or "")[:300] or None})
    return saida


# ── Tudo junto ───────────────────────────────────────────────────────────────
def linha_do_tempo(db: Session, membro: Member, negocio: Deal, nomes: dict,
                   tipo: Optional[str], pular: int, limite: int) -> dict:
    """
    Cada fonte entrega até o fim da página pedida mais um: é o bastante para
    juntar, ordenar e saber se ainda há mais.
    """
    ate = pular + limite + 1
    itens: List[dict] = []
    for fonte in (tipo,) if tipo else TIPOS:
        if fonte in ("note", "activity"):
            itens += _atividades(db, negocio, nomes, fonte, ate)
        elif fonte == "email":
            itens += _emails(db, membro, negocio, nomes, ate)
        elif fonte == "whatsapp":
            itens += _conversas(db, membro, negocio, nomes)
        else:
            itens += _eventos(db, negocio, nomes, fonte, ate)
            if fonte == "quote":
                itens += _orcamentos(db, negocio, ate)
    itens.sort(key=lambda i: (i["at"], i["type"], i["ref"]), reverse=True)
    return {"items": itens[pular:pular + limite], "has_more": len(itens) > pular + limite}
