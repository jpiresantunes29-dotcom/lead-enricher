"""Atendimento em equipe: responsável, notas, etiquetas, adiamento e prioridade."""
from datetime import UTC, timedelta
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from models.database import (
    AI_ACTIVE, AUDIT_RELACIONAMENTO, Conversation, ConversationNote, Member, ServiceQueue,
    conversation_tags, get_db, utcnow,
)
from routers.deals import membro_atual
from services import filas
from services.conversas_da_equipe import (
    ATENDER_COLEGAS, etiquetas_das, minhas_filas, nome_de, rotulo_da_conversa, visiveis,
)
from services.entrada import texto
from services.equipe import membros_da_organizacao, nome_do_membro
from services.etiquetas import exigir_etiquetas
from services.notificacoes import avisar
from services.permissoes import pode
from services.wa import states

router = APIRouter(prefix="/api/conversation-team", tags=["conversation_team"])

LIMITE_DE_NOTAS = 200
LIMITE_POR_CONVERSA = 20


# ── Entrada ──────────────────────────────────────────────────────────────────
TextoDaNota = Annotated[str, Field(max_length=2000), AfterValidator(texto)]


class Destino(BaseModel):
    """Uma pessoa ou uma fila. Sem nenhuma das duas, volta ao dono do número."""
    user_id: Optional[Annotated[str, Field(min_length=1, max_length=36)]] = None
    queue_id: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    #: Recado para quem recebe; vira nota interna.
    note: Optional[TextoDaNota] = None

    @model_validator(mode="after")
    def _um_so(self):
        if self.user_id and self.queue_id:
            raise ValueError("escolha uma pessoa ou uma fila")
        return self


class Nota(BaseModel):
    body: TextoDaNota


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
    esperando = filas.esperando(conversa)
    com_colega = conversa.assigned_to and conversa.assigned_to != conversa.user_id
    if dona:
        colegas = [m for m in membros_da_organizacao(db, membro.org_id)
                   if pode(m, ATENDER_COLEGAS)]
        destinos = db.query(ServiceQueue).filter(
            ServiceQueue.org_id == membro.org_id).order_by(ServiceQueue.name).all()
    else:
        colegas = (filas.pessoas_ativas(db, conversa.queue_id)
                   if conversa.queue_id is not None and not esperando else [])
        destinos = [db.get(ServiceQueue, conversa.queue_id)] if colegas else []
    colegas = [{"id": m.user_id, "name": nome_do_membro(m)} for m in colegas
               if m.user_id not in (conversa.user_id, membro.user_id)]
    fila = db.get(ServiceQueue, conversa.queue_id) if conversa.queue_id is not None else None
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
                     if com_colega else None),
        "members": colegas,
        "queue": {"id": fila.id, "name": fila.name} if fila else None,
        "queues": [{"id": f.id, "name": f.name, "mode": f.mode} for f in destinos if f],
        "waiting": esperando,
        "can_take": esperando and (dona or (conversa.queue_id,) in minhas_filas(db, membro).all()),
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


def _nova_nota(db: Session, conversa: Conversation, membro: Member, corpo: str) -> None:
    total = db.query(ConversationNote.id).filter(
        ConversationNote.conversation_id == conversa.id).count()
    if total >= LIMITE_DE_NOTAS:
        raise HTTPException(status_code=409,
                            detail=f"Esta conversa já tem {LIMITE_DE_NOTAS} notas.")
    db.add(ConversationNote(conversation_id=conversa.id, user_id=membro.user_id, body=corpo))


def _exigir_destino(db: Session, membro: Member, conversa: Conversation, body: Destino):
    """
    (pessoa, fila) para onde vai. O dono do número escolhe qualquer uma da
    organização. Quem recebeu devolve, e só passa adiante dentro da fila de onde
    a conversa veio: fora dela, abriria a conversa a quem o dono não escolheu.
    """
    dona = conversa.user_id == membro.user_id
    destino = body.user_id if body.user_id != conversa.user_id else None
    if not dona and filas.esperando(conversa):
        raise HTTPException(status_code=409, detail="Assuma a conversa antes de transferir.")
    if body.queue_id is not None:
        fila = db.query(ServiceQueue).filter(ServiceQueue.id == body.queue_id,
                                             ServiceQueue.org_id == membro.org_id).first()
        if fila is None:
            raise HTTPException(status_code=404, detail="Fila não encontrada.")
        if not dona and fila.id != conversa.queue_id:
            raise HTTPException(status_code=403, detail=(
                "Você só pode mandar a conversa para a fila de onde ela veio."))
        return None, fila
    if destino is None:
        return None, None
    if not dona and (conversa.queue_id is None or destino not in {
            m.user_id for m in filas.pessoas_ativas(db, conversa.queue_id)}):
        raise HTTPException(status_code=403, detail=(
            "Só o dono do número transfere a conversa. Você pode devolvê-la."))
    pessoa = db.get(Member, destino, populate_existing=True)
    if pessoa is None or pessoa.org_id != membro.org_id:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    if not pessoa.active:
        raise HTTPException(status_code=409, detail="Essa pessoa está desativada.")
    if not pode(pessoa, ATENDER_COLEGAS):
        raise HTTPException(status_code=409, detail=(
            "O papel dessa pessoa não permite atender conversas de colegas."))
    return pessoa, None


@router.put("/{conversa_id}/assignee")
def transferir(conversa_id: int, body: Destino, db: Session = Depends(get_db),
               membro: Member = Depends(membro_atual)):
    if body.user_id is not None:
        filas.segurar_pessoa(db, body.user_id, membro.org_id)
    conversa = _conversa(db, membro, conversa_id, travar=True)
    dona = conversa.user_id == membro.user_id
    pessoa, fila = _exigir_destino(db, membro, conversa, body)
    destino = pessoa.user_id if pessoa else None
    if body.note:
        _nova_nota(db, conversa, membro, body.note)

    if fila is not None:
        igual = conversa.queue_id == fila.id and conversa.assigned_to is None
    else:
        igual = destino == conversa.assigned_to and (destino or conversa.queue_id is None)
    if igual:
        db.commit()
        return _estado(db, membro, conversa)

    contato = rotulo_da_conversa(db, conversa)
    if (pessoa or fila) and conversa.ai_status == AI_ACTIVE:
        states.handoff(db, conversa,
                       f"Transferida para {nome_do_membro(pessoa) if pessoa else fila.name}.")
    if fila is not None:
        try:
            filas.colocar_na_fila(db, conversa, fila, autor=membro.user_id)
        except filas.FilaExcluida:
            db.rollback()
            raise HTTPException(status_code=409, detail="Esta fila acabou de ser excluída.")
    else:
        if pessoa is not None:
            detalhe = f"Equipe: conversa transferida para {nome_do_membro(pessoa)}."
            avisar(db, membro.org_id, destino, "conversation_assigned",
                   f"{nome_do_membro(membro)} passou uma conversa para você: {contato}",
                   "conversas")
        else:
            detalhe = f"Equipe: conversa devolvida por {nome_do_membro(membro)}."
            if not dona:
                avisar(db, membro.org_id, conversa.user_id, "conversation_assigned",
                       f"{nome_do_membro(membro)} devolveu uma conversa: {contato}", "conversas")
        conversa.assigned_to = destino
        if dona or pessoa is None:
            conversa.queue_id = None
        states.registrar(db, AUDIT_RELACIONAMENTO, states.ATOR_HUMANO, conversa=conversa,
                         detalhe=detalhe)
    db.commit()
    if not db.query(Conversation.id).filter(Conversation.id == conversa_id,
                                            visiveis(db, membro.user_id)).first():
        # Quem passou adiante deixa de ver: não há estado para mandar.
        return {"returned": True}
    return _estado(db, membro, conversa)


@router.post("/{conversa_id}/take")
def assumir(conversa_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Tira da fila. Duas pessoas ao mesmo tempo: só a primeira fica com a conversa."""
    conversa = _conversa(db, membro, conversa_id)
    if conversa.queue_id is None:
        raise HTTPException(status_code=409, detail="Esta conversa não está em uma fila.")
    if not filas.assumir(db, conversa, membro.user_id):
        db.commit()
        raise HTTPException(status_code=409, detail="Outra pessoa já assumiu esta conversa.")
    if conversa.ai_status == AI_ACTIVE:
        states.handoff(db, conversa, f"Assumida por {nome_do_membro(membro)}.")
    db.commit()
    return _estado(db, membro, conversa)


@router.post("/{conversa_id}/notes", status_code=201)
def anotar(conversa_id: int, body: Nota, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    conversa = _conversa(db, membro, conversa_id, travar=True)
    _nova_nota(db, conversa, membro, body.body)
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
