"""Funil de negócios: criar, mover de etapa, ganhar, perder e reabrir."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from middleware.auth import get_current_user
from models.database import Deal, DealEvent, Lead, Member, Pipeline, Stage, get_db, utcnow
from services.orgs import membro_do_usuario

router = APIRouter(prefix="/api", tags=["deals"])

VALOR_MAXIMO = 10 ** 13
#: Teto do quadro: acima disso a tela pede filtro em vez de travar o navegador.
LIMITE_DO_QUADRO = 500


# ── Entrada ──────────────────────────────────────────────────────────────────
def _texto(valor: Optional[str]) -> Optional[str]:
    if valor is None:
        return None
    valor = " ".join(valor.split())
    if not valor:
        raise ValueError("não pode ficar em branco")
    return valor


class DealCreate(BaseModel):
    title: str = Field(max_length=200)
    value_cents: int = Field(0, ge=0, le=VALOR_MAXIMO)
    stage_id: Optional[int] = None
    lead_id: Optional[int] = None

    _titulo = field_validator("title")(_texto)


class DealUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    value_cents: Optional[int] = Field(None, ge=0, le=VALOR_MAXIMO)

    _titulo = field_validator("title")(_texto)


class DealMove(BaseModel):
    from_stage_id: int
    to_stage_id: int


class DealClose(BaseModel):
    status: Literal["won", "lost", "open"]
    reason: Optional[str] = Field(None, max_length=300)


# ── Acesso ───────────────────────────────────────────────────────────────────
def membro_atual(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> Member:
    return membro_do_usuario(db, current_user.get("sub"))


def _negocio(db: Session, membro: Member, deal_id: int, editar: bool = False) -> Deal:
    """
    O negócio, se for da organização. Para editar, a linha vem travada: duas
    mudanças simultâneas se enfileiram e a segunda enxerga a primeira.
    """
    consulta = db.query(Deal).filter(Deal.id == deal_id, Deal.org_id == membro.org_id)
    if editar:
        consulta = consulta.with_for_update()
    negocio = consulta.first()
    if negocio is None:
        raise HTTPException(status_code=404, detail="Negócio não encontrado.")
    if editar and membro.role != "admin" and negocio.owner_id != membro.user_id:
        raise HTTPException(status_code=403, detail="Só o responsável pode alterar este negócio.")
    return negocio


def _etapa(db: Session, membro: Member, stage_id: int) -> Stage:
    etapa = (
        db.query(Stage).join(Pipeline, Pipeline.id == Stage.pipeline_id)
        .filter(Stage.id == stage_id, Pipeline.org_id == membro.org_id).first()
    )
    if etapa is None:
        raise HTTPException(status_code=422, detail="Etapa inválida.")
    return etapa


def _exigir_aberto(negocio: Deal) -> None:
    if negocio.status != "open":
        raise HTTPException(status_code=409, detail="Negócio encerrado. Reabra para alterar.")


def _registrar(db: Session, negocio: Deal, membro: Member, kind: str, **detalhe) -> None:
    db.add(DealEvent(deal_id=negocio.id, user_id=membro.user_id, kind=kind, detail=detalhe))


# ── Saída ────────────────────────────────────────────────────────────────────
def _saida(n: Deal) -> dict:
    return {
        "id": n.id, "title": n.title, "value_cents": n.value_cents, "currency": n.currency,
        "status": n.status, "stage_id": n.stage_id, "lost_reason": n.lost_reason,
        "created_at": n.created_at, "closed_at": n.closed_at,
        "lead": {"id": n.lead.id, "name": n.lead.company_name or n.lead.domain,
                 "domain": n.lead.domain} if n.lead else None,
    }


def _saida_do_funil(p: Pipeline) -> dict:
    return {"id": p.id, "name": p.name,
            "stages": [{"id": s.id, "name": s.name} for s in p.stages]}


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("/deals")
def quadro(
    status: Literal["open", "won", "lost"] = Query("open"),
    pipeline_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """O funil com os negócios de uma situação e o total de cada situação."""
    funis = db.query(Pipeline).filter(Pipeline.org_id == membro.org_id).order_by(Pipeline.id)
    funil = (funis.filter(Pipeline.id == pipeline_id) if pipeline_id else funis).first()
    if funil is None:
        raise HTTPException(status_code=404, detail="Funil não encontrado.")

    base = (db.query(Deal).join(Stage, Stage.id == Deal.stage_id)
            .filter(Deal.org_id == membro.org_id, Stage.pipeline_id == funil.id))
    totais = {s: {"count": 0, "value_cents": 0} for s in ("open", "won", "lost")}
    for situacao, qtd, valor in (
        base.with_entities(Deal.status, func.count(Deal.id), func.sum(Deal.value_cents))
        .group_by(Deal.status)
    ):
        totais[situacao] = {"count": qtd, "value_cents": int(valor or 0)}

    negocios = (base.filter(Deal.status == status).options(joinedload(Deal.lead))
                .order_by(Deal.updated_at.desc(), Deal.id.desc())
                .limit(LIMITE_DO_QUADRO).all())
    return {"pipeline": _saida_do_funil(funil), "totals": totais,
            "deals": [_saida(n) for n in negocios]}


@router.post("/deals", status_code=201)
def criar(body: DealCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    if body.stage_id is not None:
        etapa = _etapa(db, membro, body.stage_id)
    else:
        etapa = (db.query(Stage).join(Pipeline, Pipeline.id == Stage.pipeline_id)
                 .filter(Pipeline.org_id == membro.org_id)
                 .order_by(Pipeline.id, Stage.position).first())
    if body.lead_id is not None and not db.query(Lead.id).filter(
        Lead.id == body.lead_id, Lead.user_id == membro.user_id
    ).first():
        raise HTTPException(status_code=422, detail="Empresa não encontrada.")

    negocio = Deal(org_id=membro.org_id, owner_id=membro.user_id, stage_id=etapa.id,
                   lead_id=body.lead_id, title=body.title, value_cents=body.value_cents)
    db.add(negocio)
    db.flush()
    _registrar(db, negocio, membro, "created", stage=etapa.name)
    db.commit()
    return _saida(negocio)


@router.get("/deals/{deal_id}")
def detalhe(deal_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id)
    eventos = (db.query(DealEvent).filter(DealEvent.deal_id == negocio.id)
               .order_by(DealEvent.id.desc()).limit(200).all())
    return {
        **_saida(negocio),
        "pipeline": _saida_do_funil(db.get(Pipeline, negocio.stage.pipeline_id)),
        "events": [{"kind": e.kind, "detail": e.detail, "created_at": e.created_at}
                   for e in eventos],
    }


@router.patch("/deals/{deal_id}")
def editar(deal_id: int, body: DealUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id, editar=True)
    _exigir_aberto(negocio)
    mudou = {}
    for campo in ("title", "value_cents"):
        novo = getattr(body, campo)
        if novo is not None and novo != getattr(negocio, campo):
            mudou[campo] = [getattr(negocio, campo), novo]
            setattr(negocio, campo, novo)
    if mudou:
        _registrar(db, negocio, membro, "edited", **mudou)
    db.commit()
    return _saida(negocio)


@router.patch("/deals/{deal_id}/stage")
def mover(deal_id: int, body: DealMove, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    """A etapa de origem vem junto para não desfazer a mudança de outra pessoa."""
    negocio = _negocio(db, membro, deal_id, editar=True)
    _exigir_aberto(negocio)
    destino = _etapa(db, membro, body.to_stage_id)
    if negocio.stage_id != body.from_stage_id:
        raise HTTPException(status_code=409,
                            detail="Este negócio já mudou de etapa. Atualizamos o quadro.")
    if destino.id != negocio.stage_id:
        _registrar(db, negocio, membro, "moved", **{"from": negocio.stage.name, "to": destino.name})
        negocio.stage_id = destino.id
    db.commit()
    return _saida(negocio)


@router.post("/deals/{deal_id}/close")
def encerrar(deal_id: int, body: DealClose, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    """Ganhar e perder valem para negócio aberto; reabrir, para encerrado."""
    negocio = _negocio(db, membro, deal_id, editar=True)
    motivo = " ".join((body.reason or "").split()) or None
    if body.status == "open":
        if negocio.status == "open":
            raise HTTPException(status_code=409, detail="Este negócio já está aberto.")
        evento = "reopened"
        negocio.closed_at = negocio.lost_reason = None
    else:
        _exigir_aberto(negocio)
        if body.status == "lost" and not motivo:
            raise HTTPException(status_code=422, detail="Diga por que o negócio foi perdido.")
        evento = body.status
        negocio.closed_at = utcnow()
        negocio.lost_reason = motivo if body.status == "lost" else None
    negocio.status = body.status
    _registrar(db, negocio, membro, evento, **({"reason": motivo} if evento == "lost" else {}))
    db.commit()
    return _saida(negocio)


@router.delete("/deals/{deal_id}", status_code=204)
def excluir(deal_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id, editar=True)
    db.query(DealEvent).filter(DealEvent.deal_id == negocio.id).delete()
    db.delete(negocio)
    db.commit()
