"""Funil de negócios: funis e etapas, quadro, negócio, notas e tarefas."""
from datetime import UTC, datetime, timedelta
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field
from sqlalchemy import and_, exists, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from middleware.auth import get_current_user
from models.database import (
    Activity, Deal, DealEvent, Lead, Member, Pipeline, Stage, get_db, utcnow,
)
from models.schemas import ActivityOut
from services.orgs import etapas_padrao, membro_do_usuario

router = APIRouter(prefix="/api", tags=["deals"])

VALOR_MAXIMO = 10 ** 13
#: Teto do quadro: acima disso a tela pede filtro em vez de travar o navegador.
LIMITE_DO_QUADRO = 500


# ── Entrada ──────────────────────────────────────────────────────────────────
def _texto(valor: str) -> str:
    valor = " ".join(valor.split())
    if not valor:
        raise ValueError("não pode ficar em branco")
    return valor


Titulo = Annotated[str, Field(max_length=200), AfterValidator(_texto)]
Nome = Annotated[str, Field(max_length=120), AfterValidator(_texto)]
Centavos = Annotated[int, Field(ge=0, le=VALOR_MAXIMO)]


class StageIn(BaseModel):
    id: Optional[int] = None
    name: Nome
    win_probability: int = Field(0, ge=0, le=100)
    stale_days: Optional[int] = Field(None, ge=1, le=3650)


class PipelineCreate(BaseModel):
    name: Nome


class PipelineUpdate(BaseModel):
    name: Nome
    stages: List[StageIn] = Field(min_length=1, max_length=20)


class DealCreate(BaseModel):
    title: Titulo
    value_cents: Centavos = 0
    stage_id: Optional[int] = None
    lead_id: Optional[int] = None
    allow_duplicate: bool = False


class DealUpdate(BaseModel):
    title: Optional[Titulo] = None
    value_cents: Optional[Centavos] = None


class DealMove(BaseModel):
    from_stage_id: int
    to_stage_id: int


class DealClose(BaseModel):
    status: Literal["won", "lost", "open"]
    reason: Optional[str] = Field(None, max_length=300)


class DealBulk(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=LIMITE_DO_QUADRO)
    action: Literal["move", "won", "lost", "open", "delete"]
    to_stage_id: Optional[int] = None
    reason: Optional[str] = Field(None, max_length=300)


class DealActivity(BaseModel):
    type: Literal["note", "task", "call", "email", "meeting"]
    notes: str = Field("", max_length=5000)
    due_at: Optional[AwareDatetime] = None


# ── Acesso ───────────────────────────────────────────────────────────────────
def membro_atual(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> Member:
    return membro_do_usuario(db, current_user.get("sub"))


def _so_admin(membro: Member) -> None:
    if membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador pode mudar o funil.")


def _pode_editar(membro: Member, negocio: Deal) -> bool:
    return membro.role == "admin" or negocio.owner_id == membro.user_id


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
    if editar and not _pode_editar(membro, negocio):
        raise HTTPException(status_code=403, detail="Só o responsável pode alterar este negócio.")
    return negocio


def _funil(db: Session, membro: Member, pipeline_id: int, editar: bool = False) -> Pipeline:
    consulta = db.query(Pipeline).filter(
        Pipeline.id == pipeline_id, Pipeline.org_id == membro.org_id)
    if editar:
        _so_admin(membro)
        consulta = consulta.with_for_update()
    funil = consulta.first()
    if funil is None:
        raise HTTPException(status_code=404, detail="Funil não encontrado.")
    return funil


def _etapa(db: Session, membro: Member, stage_id: Optional[int]) -> Stage:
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


# ── Mudanças ─────────────────────────────────────────────────────────────────
def _registrar(db: Session, negocio: Deal, membro: Member, kind: str, **detalhe) -> None:
    db.add(DealEvent(deal_id=negocio.id, user_id=membro.user_id, kind=kind, detail=detalhe))


def _mover(db: Session, membro: Member, negocio: Deal, destino: Stage) -> None:
    if destino.id == negocio.stage_id:
        return
    _registrar(db, negocio, membro, "moved", **{"from": negocio.stage.name, "to": destino.name})
    negocio.stage = destino
    negocio.stage_since = utcnow()


def _motivo(texto: Optional[str]) -> str:
    motivo = " ".join((texto or "").split())
    if not motivo:
        raise HTTPException(status_code=422, detail="Diga por que o negócio foi perdido.")
    return motivo


def _encerrar(db: Session, membro: Member, negocio: Deal, status: str,
              motivo: Optional[str]) -> None:
    negocio.status = status
    negocio.lost_reason = motivo
    if status == "open":
        negocio.closed_at = None
        negocio.stage_since = utcnow()
        _registrar(db, negocio, membro, "reopened")
    else:
        negocio.closed_at = utcnow()
        _registrar(db, negocio, membro, status, **({"reason": motivo} if motivo else {}))


def _apagar(db: Session, negocio: Deal) -> None:
    for tabela in (DealEvent, Activity):
        db.query(tabela).filter(tabela.deal_id == negocio.id).delete()
    db.delete(negocio)


def _gravar_funil(db: Session, recusa: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=recusa)


# ── Saída ────────────────────────────────────────────────────────────────────
def _utc(data: Optional[datetime]) -> Optional[datetime]:
    """O SQLite devolve sem fuso; sem o "+00:00" o navegador leria hora local."""
    return data.replace(tzinfo=UTC) if data and data.tzinfo is None else data


def _saida(n: Deal, proxima: Optional[datetime] = None) -> dict:
    return {
        "id": n.id, "title": n.title, "value_cents": n.value_cents, "currency": n.currency,
        "status": n.status, "stage_id": n.stage_id, "lost_reason": n.lost_reason,
        "created_at": _utc(n.created_at), "closed_at": _utc(n.closed_at),
        "stage_since": _utc(n.stage_since), "next_due_at": _utc(proxima),
        "lead": {"id": n.lead.id, "name": n.lead.company_name or n.lead.domain,
                 "domain": n.lead.domain} if n.lead else None,
    }


def _saida_do_funil(p: Pipeline) -> dict:
    return {"id": p.id, "name": p.name, "stages": [
        {"id": s.id, "name": s.name, "win_probability": s.win_probability,
         "stale_days": s.stale_days} for s in p.stages]}


# ── Funis e etapas ───────────────────────────────────────────────────────────
@router.get("/pipelines")
def listar_funis(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    funis = db.query(Pipeline).filter(Pipeline.org_id == membro.org_id).order_by(Pipeline.id)
    return [_saida_do_funil(p) for p in funis]


@router.post("/pipelines", status_code=201)
def criar_funil(body: PipelineCreate, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    funil = Pipeline(org_id=membro.org_id, name=body.name, stages=etapas_padrao())
    db.add(funil)
    _gravar_funil(db, "Já existe um funil com esse nome.")
    return _saida_do_funil(funil)


@router.put("/pipelines/{pipeline_id}")
def salvar_funil(pipeline_id: int, body: PipelineUpdate, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    """Recebe o funil inteiro: a ordem da lista é a ordem das etapas."""
    funil = _funil(db, membro, pipeline_id, editar=True)
    atuais = {s.id: s for s in funil.stages}
    enviados = [s.id for s in body.stages if s.id is not None]
    if len(set(enviados)) != len(enviados) or not set(enviados) <= set(atuais):
        raise HTTPException(status_code=409,
                            detail="As etapas mudaram enquanto você editava. Abra de novo.")
    nomes = [s.name.casefold() for s in body.stages]
    if len(set(nomes)) != len(nomes):
        raise HTTPException(status_code=422, detail="Há duas etapas com o mesmo nome.")

    saem = [s for i, s in atuais.items() if i not in enviados]
    for etapa in saem:
        if db.query(Deal.id).filter(Deal.stage_id == etapa.id).first():
            raise HTTPException(status_code=409, detail=(
                f"A etapa {etapa.name} ainda tem negócios (contando ganhos e perdidos). "
                "Mova-os antes de remover."))
    funil.name = body.name
    for etapa in saem:
        funil.stages.remove(etapa)
    # Posição é única: vai para uma faixa livre antes de assumir a definitiva.
    for etapa in funil.stages:
        etapa.position = -1 - etapa.position
    ocupado = "Já existe um funil com esse nome, ou a etapa removida recebeu um negócio agora."
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=ocupado)
    for posicao, dados in enumerate(body.stages):
        etapa = atuais.get(dados.id)
        if etapa is None:
            etapa = Stage(pipeline_id=funil.id)
            db.add(etapa)
        etapa.position = posicao
        etapa.name = dados.name
        etapa.win_probability = dados.win_probability
        etapa.stale_days = dados.stale_days
    _gravar_funil(db, ocupado)
    db.refresh(funil)
    return _saida_do_funil(funil)


@router.delete("/pipelines/{pipeline_id}", status_code=204)
def excluir_funil(pipeline_id: int, db: Session = Depends(get_db),
                  membro: Member = Depends(membro_atual)):
    funil = _funil(db, membro, pipeline_id, editar=True)
    if db.query(Pipeline).filter(Pipeline.org_id == membro.org_id).count() == 1:
        raise HTTPException(status_code=409, detail="Este é o seu único funil.")
    recusa = "Este funil ainda tem negócios. Mova-os ou exclua-os antes."
    if (db.query(Deal.id).join(Stage, Stage.id == Deal.stage_id)
            .filter(Stage.pipeline_id == funil.id).first()):
        raise HTTPException(status_code=409, detail=recusa)
    db.delete(funil)
    _gravar_funil(db, recusa)


# ── Quadro e lista ───────────────────────────────────────────────────────────
def _tarefa_aberta(*condicoes):
    return exists().where(
        Activity.deal_id == Deal.id, Activity.type != "note",
        Activity.completed_at.is_(None), Activity.due_at.isnot(None), *condicoes)


def _filtro_de_atencao(atencao: str, funil: Pipeline):
    agora = utcnow()
    if atencao == "overdue":
        return _tarefa_aberta(Activity.due_at < agora)
    if atencao == "no_task":
        return ~_tarefa_aberta()
    return or_(False, *(
        and_(Deal.stage_id == s.id, Deal.stage_since < agora - timedelta(days=s.stale_days))
        for s in funil.stages if s.stale_days))


@router.get("/deals")
def quadro(
    status: Literal["open", "won", "lost"] = Query("open"),
    pipeline_id: Optional[int] = Query(None),
    q: str = Query("", max_length=200),
    min_cents: Optional[int] = Query(None, ge=0, le=VALOR_MAXIMO),
    max_cents: Optional[int] = Query(None, ge=0, le=VALOR_MAXIMO),
    attention: Optional[Literal["overdue", "no_task", "stale"]] = Query(None),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """O funil com os negócios de uma situação e o total de cada situação."""
    funis = (db.query(Pipeline).filter(Pipeline.org_id == membro.org_id)
             .order_by(Pipeline.id).all())
    funil = next((p for p in funis if pipeline_id in (None, p.id)), None)
    if funil is None:
        raise HTTPException(status_code=404, detail="Funil não encontrado.")

    base = (db.query(Deal).join(Stage, Stage.id == Deal.stage_id)
            .outerjoin(Lead, Lead.id == Deal.lead_id)
            .filter(Deal.org_id == membro.org_id, Stage.pipeline_id == funil.id))
    if q.strip():
        termo = q.strip()
        base = base.filter(or_(*(campo.icontains(termo, autoescape=True)
                                 for campo in (Deal.title, Lead.company_name, Lead.domain))))
    if min_cents is not None:
        base = base.filter(Deal.value_cents >= min_cents)
    if max_cents is not None:
        base = base.filter(Deal.value_cents <= max_cents)
    if attention:
        base = base.filter(_filtro_de_atencao(attention, funil))

    totais = {s: {"count": 0, "value_cents": 0} for s in ("open", "won", "lost")}
    for situacao, qtd, valor in (
        base.with_entities(Deal.status, func.count(Deal.id), func.sum(Deal.value_cents))
        .group_by(Deal.status)
    ):
        totais[situacao] = {"count": qtd, "value_cents": int(valor or 0)}
    previsto = (base.filter(Deal.status == "open")
                .with_entities(func.sum(Deal.value_cents * Stage.win_probability)).scalar())

    negocios = (base.filter(Deal.status == status).options(joinedload(Deal.lead))
                .order_by(Deal.updated_at.desc(), Deal.id.desc())
                .limit(LIMITE_DO_QUADRO).all())
    proximas = dict(
        db.query(Activity.deal_id, func.min(Activity.due_at))
        .filter(Activity.deal_id.in_([n.id for n in negocios]), Activity.type != "note",
                Activity.completed_at.is_(None), Activity.due_at.isnot(None))
        .group_by(Activity.deal_id).all())
    return {"pipeline": _saida_do_funil(funil),
            "pipelines": [_saida_do_funil(p) for p in funis],
            "totals": totais, "forecast_cents": int(previsto or 0) // 100,
            "can_configure": membro.role == "admin",
            "deals": [_saida(n, proximas.get(n.id)) for n in negocios]}


@router.post("/deals/bulk")
def em_lote(body: DealBulk, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Aplica a ação aos que a aceitam e diz quantos ficaram de fora."""
    destino = _etapa(db, membro, body.to_stage_id) if body.action == "move" else None
    motivo = _motivo(body.reason) if body.action == "lost" else None
    negocios = (db.query(Deal).filter(Deal.id.in_(body.ids), Deal.org_id == membro.org_id)
                .order_by(Deal.id).with_for_update().all())
    feitos = 0
    for negocio in negocios:
        aberto = negocio.status == "open"
        if not _pode_editar(membro, negocio):
            continue
        if body.action == "delete":
            _apagar(db, negocio)
        elif aberto == (body.action == "open"):
            continue
        elif body.action == "move":
            _mover(db, membro, negocio, destino)
        else:
            _encerrar(db, membro, negocio, body.action, motivo)
        feitos += 1
    db.commit()
    return {"done": feitos, "skipped": len(set(body.ids)) - feitos}


# ── Um negócio ───────────────────────────────────────────────────────────────
def _parecido(db: Session, membro: Member, body: DealCreate) -> Optional[Deal]:
    """Outro negócio aberto da mesma empresa ou, sem empresa, de mesmo nome."""
    abertos = db.query(Deal).filter(Deal.org_id == membro.org_id, Deal.status == "open")
    if body.lead_id is not None:
        return abertos.filter(Deal.lead_id == body.lead_id).order_by(Deal.id.desc()).first()
    nome = body.title.casefold()
    return next((n for n in abertos.filter(Deal.lead_id.is_(None))
                 if n.title.casefold() == nome), None)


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
    if not body.allow_duplicate and (igual := _parecido(db, membro, body)):
        raise HTTPException(status_code=409, detail={
            "message": "Já existe um negócio aberto parecido.",
            "duplicate": {"id": igual.id, "title": igual.title}})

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
    atividades = (db.query(Activity).options(joinedload(Activity.deal))
                  .filter(Activity.deal_id == negocio.id)
                  .order_by(Activity.id.desc()).limit(500).all())
    return {
        **_saida(negocio),
        "can_edit": _pode_editar(membro, negocio),
        "pipeline": _saida_do_funil(db.get(Pipeline, negocio.stage.pipeline_id)),
        "events": [{"kind": e.kind, "detail": e.detail, "created_at": _utc(e.created_at)}
                   for e in eventos],
        "activities": [ActivityOut.model_validate(a) for a in atividades],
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
    _mover(db, membro, negocio, destino)
    db.commit()
    return _saida(negocio)


@router.post("/deals/{deal_id}/close")
def encerrar(deal_id: int, body: DealClose, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    """Ganhar e perder valem para negócio aberto; reabrir, para encerrado."""
    negocio = _negocio(db, membro, deal_id, editar=True)
    if body.status == "open":
        if negocio.status == "open":
            raise HTTPException(status_code=409, detail="Este negócio já está aberto.")
    else:
        _exigir_aberto(negocio)
    _encerrar(db, membro, negocio, body.status,
              _motivo(body.reason) if body.status == "lost" else None)
    db.commit()
    return _saida(negocio)


@router.delete("/deals/{deal_id}", status_code=204)
def excluir(deal_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    _apagar(db, _negocio(db, membro, deal_id, editar=True))
    db.commit()


# ── Notas e tarefas ──────────────────────────────────────────────────────────
@router.post("/deals/{deal_id}/activities", status_code=201, response_model=ActivityOut)
def anotar(deal_id: int, body: DealActivity, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    """Concluir e reagendar usam PATCH /api/activities/{id}, como na empresa."""
    negocio = _negocio(db, membro, deal_id, editar=True)
    texto = body.notes.strip()
    if body.type == "note":
        if not texto:
            raise HTTPException(status_code=422, detail="Escreva a nota antes de salvar.")
    elif body.due_at is None:
        raise HTTPException(status_code=422, detail="Escolha a data e a hora.")
    atividade = Activity(
        deal_id=negocio.id, user_id=membro.user_id, type=body.type, notes=texto or None,
        due_at=body.due_at.astimezone(UTC) if body.due_at and body.type != "note" else None)
    db.add(atividade)
    db.commit()
    return atividade


@router.delete("/deals/{deal_id}/activities/{activity_id}", status_code=204)
def excluir_atividade(deal_id: int, activity_id: int, db: Session = Depends(get_db),
                      membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id, editar=True)
    apagadas = db.query(Activity).filter(
        Activity.id == activity_id, Activity.deal_id == negocio.id).delete()
    if not apagadas:
        raise HTTPException(status_code=404, detail="Atividade não encontrada.")
    db.commit()
