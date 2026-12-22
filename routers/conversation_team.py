"""Atendimento em equipe: responsável, notas, etiquetas, adiamento e prioridade."""
from datetime import UTC, timedelta
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field
from sqlalchemy.orm import Session

from models.database import (
    AI_ACTIVE, AUDIT_RELACIONAMENTO, Conversation, ConversationNote, Lead, Member,
    conversation_tags, get_db, utcnow,
)
from routers.deals import membro_atual
from services.conversas_da_equipe import etiquetas_das, nome_de, visiveis
from services.entrada import texto
from services.equipe import membros_da_organizacao, nome_do_membro
from services.etiquetas import exigir_etiquetas
from services.notificacoes import avisar
from services.wa import states

router = APIRouter(prefix="/api/conversation-team", tags=["conversation_team"])

LIMITE_DE_NOTAS = 200
LIMITE_POR_CONVERSA = 20


# ── Entrada ──────────────────────────────────────────────────────────────────
class Responsavel(BaseModel):
    #: Nulo devolve a conversa ao dono do número.
    user_id: Optional[Annotated[str, Field(min_length=1, max_length=36)]] = None


class Nota(BaseModel):
    body: Annotated[str, Field(max_length=2000), AfterValidator(texto)]


class Etiquetas(BaseModel):
    tag_ids: List[int] = Field(max_length=LIMITE_POR_CONVERSA)


class Adiar(BaseModel):
    until: Optional[AwareDatetime] = None


class Prioridade(BaseModel):
    priority: bool


# ── Acesso ───────────────────────────────────────────────────────────────────
def _conversa(db: Session, membro: Member, conversa_id: int, travar: bool = False) -> Conversation:
    consulta = db.query(Conversation).filter(
        Conversation.id == conversa_id, visiveis(db, membro.user_id))
    if travar:
        consulta = consulta.with_for_update().populate_existing()
    conversa = consulta.first()
    if conversa is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada.")
    return conversa


def _gravar(db: Session, conversa: Conversation, campos: dict) -> None:
    """Sem mudar `updated_at`: organizar a conversa não é movimento dela."""
    db.query(Conversation).filter(Conversation.id == conversa.id).update(
        {**campos, Conversation.updated_at: Conversation.updated_at},
        synchronize_session=False)
    db.commit()


def _estado(db: Session, membro: Member, conversa: Conversation) -> dict:
    dona = conversa.user_id == membro.user_id
    colegas = [
        {"id": m.user_id, "name": nome_do_membro(m)}
        for m in membros_da_organizacao(db, membro.org_id)
        if m.user_id not in (conversa.user_id, membro.user_id)
    ] if dona else []
    notas = (
        db.query(ConversationNote)
        .filter(ConversationNote.conversation_id == conversa.id)
        .order_by(ConversationNote.id.desc())
        .limit(LIMITE_DE_NOTAS)
        .all()
    )
    nomes = {i: nome_de(db, i) or "Ex-integrante" for i in {n.user_id for n in notas}}
    adiada = conversa.snoozed_until
    if adiada is not None and adiada.tzinfo is None:
        adiada = adiada.replace(tzinfo=UTC)
    return {
        "is_owner": dona,
        "owner": {"id": conversa.user_id,
                  "name": nome_de(db, conversa.user_id) or "Dono do número"},
        "assignee": ({"id": conversa.assigned_to,
                      "name": nome_de(db, conversa.assigned_to) or "Ex-integrante"}
                     if conversa.assigned_to else None),
        "members": colegas,
        "notes": [{"id": n.id, "author": nomes[n.user_id], "body": n.body,
                   "created_at": n.created_at.replace(tzinfo=n.created_at.tzinfo or UTC)}
                  for n in reversed(notas)],
        "tags": etiquetas_das(db, [conversa], membro.user_id).get(conversa.id, []),
        "snoozed_until": adiada if adiada and adiada > utcnow() else None,
        "priority": bool(conversa.priority),
    }


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("/{conversa_id}")
def ver(conversa_id: int, db: Session = Depends(get_db),
        membro: Member = Depends(membro_atual)):
    return _estado(db, membro, _conversa(db, membro, conversa_id))


@router.put("/{conversa_id}/assignee")
def transferir(conversa_id: int, body: Responsavel, db: Session = Depends(get_db),
               membro: Member = Depends(membro_atual)):
    """
    O dono do número transfere e toma de volta. Quem recebeu só devolve: passar
    adiante abriria a conversa a alguém que o dono não escolheu.
    """
    conversa = _conversa(db, membro, conversa_id, travar=True)
    dona = conversa.user_id == membro.user_id
    destino = body.user_id if body.user_id != conversa.user_id else None
    if not dona and destino is not None:
        raise HTTPException(status_code=403, detail=(
            "Só o dono do número transfere a conversa. Você pode devolvê-la."))
    if destino == conversa.assigned_to:
        return _estado(db, membro, conversa)

    contato = conversa.contact_name or conversa.phone_e164
    if conversa.lead_id is not None:
        lead = db.get(Lead, conversa.lead_id)
        contato = (lead.company_name or lead.domain) if lead else contato

    if destino is not None:
        pessoa = db.get(Member, destino)
        if pessoa is None or pessoa.org_id != membro.org_id:
            raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
        if not pessoa.active:
            raise HTTPException(status_code=409, detail="Essa pessoa está desativada.")
        nome = nome_do_membro(pessoa)
        if conversa.ai_status == AI_ACTIVE:
            states.handoff(db, conversa, f"Transferida para {nome}.")
        detalhe = f"Equipe: conversa transferida para {nome}."
        avisar(db, membro.org_id, destino, "conversation_assigned",
               f"{nome_do_membro(membro)} passou uma conversa para você: {contato}",
               "conversas")
    else:
        detalhe = f"Equipe: conversa devolvida por {nome_do_membro(membro)}."
        if not dona:
            avisar(db, membro.org_id, conversa.user_id, "conversation_assigned",
                   f"{nome_do_membro(membro)} devolveu uma conversa: {contato}", "conversas")

    conversa.assigned_to = destino
    states.registrar(db, AUDIT_RELACIONAMENTO, states.ATOR_HUMANO, conversa=conversa,
                     detalhe=detalhe)
    db.commit()
    if not dona:
        # Quem devolveu deixa de ver: não há estado para mandar.
        return {"returned": True}
    return _estado(db, membro, conversa)


@router.post("/{conversa_id}/notes", status_code=201)
def anotar(conversa_id: int, body: Nota, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    conversa = _conversa(db, membro, conversa_id, travar=True)
    total = db.query(ConversationNote.id).filter(
        ConversationNote.conversation_id == conversa.id).count()
    if total >= LIMITE_DE_NOTAS:
        raise HTTPException(status_code=409,
                            detail=f"Esta conversa já tem {LIMITE_DE_NOTAS} notas.")
    db.add(ConversationNote(conversation_id=conversa.id, user_id=membro.user_id, body=body.body))
    db.commit()
    return _estado(db, membro, conversa)


@router.put("/{conversa_id}/tags")
def etiquetar(conversa_id: int, body: Etiquetas, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    conversa = _conversa(db, membro, conversa_id, travar=True)
    ids = exigir_etiquetas(db, membro.org_id, body.tag_ids)
    db.execute(conversation_tags.delete().where(
        conversation_tags.c.conversation_id == conversa.id))
    if ids:
        db.execute(conversation_tags.insert(),
                   [{"conversation_id": conversa.id, "tag_id": i} for i in ids])
    db.commit()
    return _estado(db, membro, conversa)


@router.put("/{conversa_id}/snooze")
def adiar(conversa_id: int, body: Adiar, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    conversa = _conversa(db, membro, conversa_id)
    ate = body.until.astimezone(UTC) if body.until else None
    if ate and not utcnow() < ate <= utcnow() + timedelta(days=366):
        raise HTTPException(status_code=422,
                            detail="Escolha uma data no futuro, em até um ano.")
    _gravar(db, conversa, {Conversation.snoozed_until: ate})
    db.refresh(conversa)
    return _estado(db, membro, conversa)


@router.put("/{conversa_id}/priority")
def priorizar(conversa_id: int, body: Prioridade, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    conversa = _conversa(db, membro, conversa_id)
    _gravar(db, conversa, {Conversation.priority: body.priority})
    db.refresh(conversa)
    return _estado(db, membro, conversa)
