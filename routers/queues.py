"""Filas de atendimento: o administrador organiza, todos veem quem está em cada uma."""
from typing import Annotated, List, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import Conversation, Member, ServiceQueue, ServiceQueueMember, get_db
from routers.deals import membro_atual, travar_organizacao
from services import filas
from services.entrada import texto
from services.equipe import membros_da_organizacao, nome_do_membro
from services.wa import credenciais

router = APIRouter(prefix="/api/service-queues", tags=["service_queues"])

REPETIDA = "Já existe uma fila com esse nome."


# ── Entrada ──────────────────────────────────────────────────────────────────
class Fila(BaseModel):
    name: Annotated[str, Field(max_length=80), AfterValidator(texto)]
    mode: Literal["manual", "rotation"] = "manual"
    is_default: bool = False
    member_ids: List[Annotated[str, Field(min_length=1, max_length=36)]] = Field(
        default=[], max_length=filas.LIMITE_DE_PESSOAS)


class MeuNumero(BaseModel):
    enabled: bool


# ── Apoio ────────────────────────────────────────────────────────────────────
def _travar_como_admin(db: Session, membro: Member) -> None:
    travar_organizacao(db, membro)
    if membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador pode mudar as filas.")


def _fila(db: Session, membro: Member, fila_id: int) -> ServiceQueue:
    fila = (db.query(ServiceQueue)
            .filter(ServiceQueue.id == fila_id, ServiceQueue.org_id == membro.org_id)
            .with_for_update().populate_existing().first())
    if fila is None:
        raise HTTPException(status_code=404, detail="Fila não encontrada.")
    return fila


def _nome_livre(db: Session, membro: Member, nome: str, menos: int = 0) -> None:
    usados = db.query(ServiceQueue.name).filter(ServiceQueue.org_id == membro.org_id,
                                                ServiceQueue.id != menos)
    if nome.casefold() in {n.casefold() for (n,) in usados}:
        raise HTTPException(status_code=409, detail=REPETIDA)


def _aplicar(db: Session, membro: Member, fila: ServiceQueue, body: Fila) -> None:
    ativos = {m.user_id for m in membros_da_organizacao(db, membro.org_id)}
    if not set(body.member_ids) <= ativos:
        raise HTTPException(status_code=422, detail="Alguma pessoa não está ativa na equipe.")
    if body.mode == "rotation" and not body.member_ids:
        raise HTTPException(status_code=422,
                            detail="Escolha quem participa do rodízio antes de salvar.")
    if body.is_default:
        db.query(ServiceQueue).filter(
            ServiceQueue.org_id == membro.org_id, ServiceQueue.is_default.is_(True),
        ).update({ServiceQueue.is_default: False}, synchronize_session="fetch")
    fila.name, fila.mode, fila.is_default = body.name, body.mode, body.is_default
    db.add(fila)
    db.flush()
    db.query(ServiceQueueMember).filter(ServiceQueueMember.queue_id == fila.id).delete(
        synchronize_session=False)
    for user_id in dict.fromkeys(body.member_ids):
        db.add(ServiceQueueMember(queue_id=fila.id, user_id=user_id))


def _gravar(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=REPETIDA)


def _esperando(db: Session, ids: list) -> dict:
    return dict(db.query(Conversation.queue_id, func.count(Conversation.id))
                .filter(Conversation.queue_id.in_(ids), Conversation.assigned_to.is_(None))
                .group_by(Conversation.queue_id).all()) if ids else {}


def _tudo(db: Session, membro: Member) -> dict:
    linhas = db.query(ServiceQueue).filter(
        ServiceQueue.org_id == membro.org_id).order_by(ServiceQueue.name).all()
    ids = [f.id for f in linhas]
    pessoas = membros_da_organizacao(db, membro.org_id)
    nomes = {m.user_id: nome_do_membro(m) for m in pessoas}
    quem = {}
    if ids:
        for ligacao in db.query(ServiceQueueMember).filter(ServiceQueueMember.queue_id.in_(ids)):
            if ligacao.user_id in nomes:
                quem.setdefault(ligacao.queue_id, []).append(
                    {"id": ligacao.user_id, "name": nomes[ligacao.user_id]})
    esperando = _esperando(db, ids)
    return {
        "queues": [{
            "id": f.id, "name": f.name, "mode": f.mode, "is_default": f.is_default,
            "members": sorted(quem.get(f.id, []), key=lambda p: p["name"].casefold()),
            "mine": any(p["id"] == membro.user_id for p in quem.get(f.id, [])),
            "waiting": esperando.get(f.id, 0)} for f in linhas],
        "people": [{"id": i, "name": n} for i, n in nomes.items()],
        "can_manage": membro.role == "admin",
        "my_number": {"connected": credenciais.do_usuario(db, membro.user_id).configurado,
                      "enabled": filas.aceita_fila(membro)},
    }


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    return _tudo(db, membro)


@router.post("", status_code=201)
def criar(body: Fila, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    total = db.query(ServiceQueue.id).filter(ServiceQueue.org_id == membro.org_id).count()
    if total >= filas.LIMITE_DE_FILAS:
        raise HTTPException(status_code=409,
                            detail=f"O limite é de {filas.LIMITE_DE_FILAS} filas.")
    _nome_livre(db, membro, body.name)
    _aplicar(db, membro, ServiceQueue(org_id=membro.org_id), body)
    _gravar(db)
    return _tudo(db, membro)


@router.put("/my-number")
def meu_numero(body: MeuNumero, db: Session = Depends(get_db),
               membro: Member = Depends(membro_atual)):
    """Só o dono do número decide se as conversas novas dele vão para a fila da equipe."""
    membro = (db.query(Member).filter(Member.user_id == membro.user_id)
              .with_for_update(key_share=True).populate_existing().one())
    membro.preferences = {**(membro.preferences or {}), filas.PREFERENCIA: body.enabled}
    db.commit()
    return _tudo(db, membro)


@router.put("/{fila_id}")
def editar(fila_id: int, body: Fila, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    fila = _fila(db, membro, fila_id)
    _nome_livre(db, membro, body.name, menos=fila.id)
    _aplicar(db, membro, fila, body)
    _gravar(db)
    return _tudo(db, membro)


@router.delete("/{fila_id}")
def excluir(fila_id: int, confirm: bool = Query(False), db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """As conversas não somem: as que esperavam voltam ao dono do número."""
    _travar_como_admin(db, membro)
    # Conversas antes da fila, na mesma ordem de quem transfere: assim ninguém espera em círculo.
    db.query(Conversation.id).join(ServiceQueue, ServiceQueue.id == Conversation.queue_id).filter(
        ServiceQueue.id == fila_id, ServiceQueue.org_id == membro.org_id,
    ).order_by(Conversation.id).with_for_update(of=Conversation).all()
    fila = _fila(db, membro, fila_id)
    esperando = _esperando(db, [fila.id]).get(fila.id, 0)
    if esperando and not confirm:
        raise HTTPException(status_code=409, detail=(
            f"{esperando} conversa(s) esperam nesta fila. Se excluir, voltam ao dono do número."))
    db.query(Conversation).filter(Conversation.queue_id == fila.id).update(
        {Conversation.queue_id: None, Conversation.updated_at: Conversation.updated_at},
        synchronize_session=False)
    db.query(ServiceQueueMember).filter(ServiceQueueMember.queue_id == fila.id).delete(
        synchronize_session=False)
    db.query(ServiceQueue).filter(ServiceQueue.id == fila.id).delete(synchronize_session=False)
    db.commit()
    return _tudo(db, membro)
