"""
Camada de execução comercial (proposta v3 §5):
registro de ligações com regras automáticas, follow-ups e convites .ics.
"""
import csv
import io
from datetime import datetime, UTC
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import AfterValidator
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from models.database import get_db, Lead, Activity, Deal
from models.schemas import (
    ActivityCreate, ActivityUpdate, ActivityOut, ActivityPage, ActivityResponse,
)
from services.activity_rules import (
    apply_rules, build_ics, ACTIVITY_TYPES, CALL_OUTCOMES,
)
from routers.cadence import dia_ou_hoje, limites_do_dia
from routers.deals import membro_atual, negocio_para_editar, sem_nulo, utc_na_saida
from services import cadence
from services.atividades import Prazo, sem_negocio_encerrado
from services.busca import contem
from services.empresas import empresa_visivel
from services.exporter import _sanitize
from middleware.auth import get_current_user

# Quem foi desativado da equipe recebe 403 em todas as rotas daqui.
router = APIRouter(prefix="/api", tags=["activities"], dependencies=[Depends(membro_atual)])


def _get_user_lead(db: Session, lead_id: int, user_id: str) -> Lead:
    lead = empresa_visivel(db, user_id, lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")
    return lead


def _get_user_activity(db: Session, activity_id: int, user_id: str) -> Activity:
    act = db.query(Activity).filter(Activity.id == activity_id).first()
    if act and act.deal_id:
        negocio_para_editar(db, user_id, act.deal_id)
    elif not act or act.user_id != user_id:
        raise HTTPException(status_code=404, detail="Atividade não encontrada.")
    return act


@router.post("/leads/{lead_id}/activities", response_model=ActivityResponse)
def create_activity(
    lead_id: int,
    body: ActivityCreate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user_id = current_user.get("sub")
    lead = _get_user_lead(db, lead_id, user_id)

    if body.type not in ACTIVITY_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Tipo inválido. Use: {', '.join(ACTIVITY_TYPES)}.",
        )
    if body.type == "call" and body.outcome and body.outcome not in CALL_OUTCOMES:
        raise HTTPException(
            status_code=422,
            detail=f"Resultado inválido. Use: {', '.join(CALL_OUTCOMES)}.",
        )

    activity = Activity(
        lead_id=lead.id,
        user_id=user_id,
        type=body.type,
        outcome=body.outcome if body.type == "call" else None,
        notes=body.notes,
        due_at=body.due_at,
    )
    db.add(activity)

    derived = apply_rules(lead, activity, meeting_at=body.meeting_at)
    for d in derived:
        db.add(d)

    db.commit()
    db.refresh(activity)
    for d in derived:
        db.refresh(d)

    msgs = {
        "meeting_scheduled": "Reunião registrada — lead movido para 'reunião agendada'.",
        "no_answer": "Registrado. Follow-up criado para daqui a 2 dias úteis.",
        "voicemail": "Registrado. Follow-up criado para daqui a 2 dias úteis.",
        "busy": "Registrado. Follow-up criado para amanhã (dia útil).",
        "talked": "Conversa registrada — lead marcado como contatado.",
    }
    return ActivityResponse(
        success=True,
        message=msgs.get(body.outcome or "", "Atividade registrada."),
        activity=ActivityOut.model_validate(activity),
        derived=[ActivityOut.model_validate(d) for d in derived],
        lead_stage=lead.stage,
    )


@router.get("/leads/{lead_id}/activities", response_model=List[ActivityOut])
def list_lead_activities(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Timeline do lead, mais recente primeiro."""
    _get_user_lead(db, lead_id, current_user.get("sub"))
    return (
        db.query(Activity)
        .filter(Activity.lead_id == lead_id)
        .order_by(Activity.created_at.desc())
        .all()
    )


@router.get("/activities/pending", response_model=List[ActivityOut])
def pending_activities(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Fila do dia: follow-ups e reuniões em aberto, mais urgente primeiro."""
    user_id = current_user.get("sub")
    return (
        sem_negocio_encerrado(db.query(Activity))
        .options(joinedload(Activity.deal))
        .filter(
            Activity.user_id == user_id,
            Activity.due_at.isnot(None),
            Activity.completed_at.is_(None),
        )
        .order_by(Activity.due_at.asc())
        .all()
    )


# ── Lista e calendário ───────────────────────────────────────────────────────
TIPOS_DA_AGENDA = {"task": "Tarefa", "meeting": "Reunião", "call": "Ligação", "email": "E-mail"}
LIMITE_DO_CSV = 5000


def _com_fuso(data: datetime) -> datetime:
    if data.utcoffset() is None:
        raise ValueError("informe o fuso horário")
    return data.astimezone(UTC)


Instante = Annotated[Prazo, AfterValidator(_com_fuso)]


def _filtros(
    status: Literal["open", "done", "all"] = Query("open"),
    type: Optional[Literal["task", "meeting", "call", "email"]] = Query(None),
    start: Optional[Instante] = Query(None),
    end: Optional[Instante] = Query(None),
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
) -> dict:
    return {"status": status, "tipo": type, "start": start, "end": end, "q": q.strip()}


def _consulta(db: Session, user_id: str, f: dict):
    consulta = db.query(Activity).filter(
        Activity.user_id == user_id, Activity.type != "note", Activity.due_at.isnot(None))
    if f["status"] == "open":
        consulta = sem_negocio_encerrado(consulta).filter(Activity.completed_at.is_(None))
    elif f["status"] == "done":
        consulta = consulta.filter(Activity.completed_at.isnot(None))
    else:
        consulta = consulta.filter(or_(
            Activity.completed_at.isnot(None), Activity.deal_id.is_(None),
            Activity.deal.has(Deal.status == "open")))
    if f["tipo"]:
        consulta = consulta.filter(Activity.type == f["tipo"])
    if f["start"]:
        consulta = consulta.filter(Activity.due_at >= f["start"])
    if f["end"]:
        consulta = consulta.filter(Activity.due_at < f["end"])
    if f["q"]:
        consulta = consulta.filter(or_(
            contem(Activity.notes, f["q"]),
            Activity.lead.has(or_(contem(Lead.company_name, f["q"]), contem(Lead.domain, f["q"]))),
            Activity.deal.has(contem(Deal.title, f["q"]))))
    return consulta


def _ordenar(consulta, status: str):
    """Abertas pelo prazo mais próximo; concluídas, da mais recente para trás."""
    ordem = {
        "open": (Activity.due_at.asc(),),
        "done": (Activity.completed_at.desc(),),
        "all": (Activity.completed_at.isnot(None), Activity.completed_at.desc(),
                Activity.due_at.asc()),
    }[status]
    return (consulta.options(joinedload(Activity.lead), joinedload(Activity.deal))
            .order_by(*ordem, Activity.id.asc()))


def _item(a: Activity) -> dict:
    return {
        "id": a.id, "type": a.type, "step": a.step, "outcome": a.outcome, "notes": a.notes,
        "due_at": utc_na_saida(a.due_at), "completed_at": utc_na_saida(a.completed_at),
        "lead": {"id": a.lead.id, "name": a.lead.company_name or a.lead.domain,
                 "domain": a.lead.domain} if a.lead else None,
        "deal": {"id": a.deal.id, "title": a.deal.title} if a.deal else None,
    }


@router.get("/activities", response_model=ActivityPage)
def list_activities(
    filtros: dict = Depends(_filtros),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    consulta = _consulta(db, current_user.get("sub"), filtros)
    total = consulta.count()
    linhas = (_ordenar(consulta, filtros["status"])
              .offset((page - 1) * per_page).limit(per_page).all())
    return {"activities": [_item(a) for a in linhas], "total": total,
            "page": page, "per_page": per_page}


@router.get("/activities/export.csv")
def export_activities(
    filtros: dict = Depends(_filtros),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    consulta = _consulta(db, current_user.get("sub"), filtros)
    linhas = _ordenar(consulta, filtros["status"]).limit(LIMITE_DO_CSV).all()

    def quando(data):
        return utc_na_saida(data).astimezone(cadence.TZ).strftime("%d/%m/%Y %H:%M") if data else ""

    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(["Data e hora", "Tipo", "Situação", "Concluída em", "Descrição",
                       "Empresa", "Site", "Negócio"])
    for a in linhas:
        textos = [a.notes, a.lead and (a.lead.company_name or a.lead.domain),
                  a.lead and a.lead.domain, a.deal and a.deal.title]
        escritor.writerow([
            quando(a.due_at), TIPOS_DA_AGENDA.get(a.type, a.type),
            "Concluída" if a.completed_at else "Aberta", quando(a.completed_at),
            *[_sanitize(t or "") for t in textos],
        ])
    return Response(
        content=saida.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="atividades.csv"'},
    )


@router.patch("/activities/{activity_id}", response_model=ActivityOut)
def update_activity(
    activity_id: int,
    body: ActivityUpdate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Concluir, reagendar ou anotar uma atividade."""
    act = _get_user_activity(db, activity_id, current_user.get("sub"))
    concluiu_agora = bool(body.completed) and act.completed_at is None
    if body.completed is not None:
        act.completed_at = datetime.now(UTC) if body.completed else None
    if body.due_at is not None:
        act.due_at = body.due_at
    if body.notes is not None:
        act.notes = body.notes
    if concluiu_agora and act.step:
        # Fim do ciclo de aquecimento reabre o próximo (o laço do fluxograma).
        lead = empresa_visivel(db, act.user_id, act.lead_id)
        if lead:
            cadence.ao_concluir(db, act, lead)
    db.commit()
    db.refresh(act)
    return act


@router.get("/activities/{activity_id}/ics")
def download_ics(
    activity_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Convite .ics universal (Outlook, Google e Apple Calendar)."""
    act = _get_user_activity(db, activity_id, current_user.get("sub"))
    if not act.due_at:
        raise HTTPException(status_code=422, detail="Atividade sem data agendada.")
    lead = empresa_visivel(db, current_user.get("sub"), act.lead_id)
    content = build_ics(act, lead)
    return Response(
        content=content,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="leadenricher_{act.id}.ics"'},
    )


@router.get("/followups/today")
def today_followups(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Fila do dia — follow-ups agendados para hoje (para navbar)."""
    user_id = current_user.get("sub")
    inicio, fim = limites_do_dia(dia_ou_hoje(None))
    acts = (
        sem_negocio_encerrado(db.query(Activity, Lead.domain, Lead.company_name))
        .outerjoin(Lead, Activity.lead_id == Lead.id)
        .filter(
            Activity.user_id == user_id,
            # Follow-ups derivados pelas regras nascem como type=task;
            # reuniões como type=meeting. Não existe type="followup". A
            # cadência também agenda ligações (call) e e-mails de aquecimento.
            Activity.type.in_(("task", "meeting", "call", "email")),
            Activity.due_at.isnot(None),
            Activity.completed_at.is_(None),
            Activity.due_at >= inicio,
            Activity.due_at < fim,
        )
        .order_by(Activity.due_at.asc())
        .all()
    )
    return [
        {
            "id": a[0].id,
            "lead_id": a[0].lead_id,
            "domain": a[1] or "?",
            "company_name": a[2] or "?",
            "due_at": a[0].due_at.isoformat() if a[0].due_at else None,
            "notes": a[0].notes,
        }
        for a in acts
    ]
