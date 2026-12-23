"""
Camada de execução comercial (proposta v3 §5):
registro de ligações com regras automáticas, follow-ups e convites .ics.
"""
import csv
import io
from datetime import date, datetime, time, UTC
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from models.database import get_db, Lead, Activity, Deal, Member, utcnow
from models.schemas import (
    ActivityCreate, ActivityItem, ActivityUpdate, ActivityOut, ActivityPage, ActivityResponse,
)
from services.activity_rules import (
    add_business_days, apply_rules, build_ics, ACTIVITY_TYPES, CALL_OUTCOMES,
)
from routers.cadence import dia_ou_hoje, limites_do_dia
from routers.deals import (
    Usuario, membro_atual, negocio_para_editar, nomes_da_equipe, novo_responsavel, responsavel,
    sem_nulo, utc_na_saida,
)
from services import cadence, participantes
from services.atividades import Prazo, sem_negocio_encerrado
from services.busca import contem
from services.empresas import empresa_visivel
from services.exporter import _sanitize
from services.notificacoes import avisar
from services.orgs import membro_do_usuario
from services.permissoes import alcance, condicao, condicao_de_empresas, pode_mudar_etapa
from middleware.auth import get_current_user

# Quem foi desativado da equipe recebe 403 em todas as rotas daqui.
router = APIRouter(prefix="/api", tags=["activities"], dependencies=[Depends(membro_atual)])


def _get_user_lead(db: Session, lead_id: int, user_id: str) -> Lead:
    lead = db.query(Lead).filter(
        Lead.id == lead_id, condicao_de_empresas(membro_do_usuario(db, user_id))).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")
    return lead


def _get_user_activity(db: Session, activity_id: int, user_id: str) -> Activity:
    act = db.query(Activity).filter(Activity.id == activity_id).first()
    if act and act.deal_id:
        membro = membro_do_usuario(db, user_id)
        # Quem recebeu a atividade cuida dela, mesmo sem ser o responsável pelo negócio.
        if not (membro.active and act.user_id == user_id and act.type != "note"
                and act.deal.org_id == membro.org_id):
            negocio_para_editar(db, user_id, act.deal_id)
    elif not act or (act.user_id != user_id and not _de_colega(db, act, user_id)):
        raise HTTPException(status_code=404, detail="Atividade não encontrada.")
    return act


def _para_ler(db: Session, activity_id: int, user_id: str) -> Activity:
    """Quem participa enxerga, sem poder mudar."""
    membro = membro_do_usuario(db, user_id)
    return (db.query(Activity).filter(Activity.id == activity_id,
                                      participantes.minhas(membro)).first()
            or _get_user_activity(db, activity_id, user_id))


def _definir_participantes(db: Session, membro: Member, act: Activity, ids: List[str]) -> None:
    nome = act.deal.title if act.deal else (
        act.lead and (act.lead.company_name or act.lead.domain)) or "sem empresa"
    participantes.definir(db, membro, act, ids, nome,
                          f"negocio-{act.deal_id}" if act.deal_id else "followups")


def _de_colega(db: Session, act: Activity, user_id: str) -> bool:
    """Na empresa, o administrador cuida das atividades da equipe toda."""
    membro = membro_do_usuario(db, user_id)
    return bool(membro.active and membro.role == "admin" and act.lead_id
                and empresa_visivel(db, user_id, act.lead_id))


Participantes = Annotated[List[Usuario], Field(max_length=participantes.LIMITE)]


class NovaAtividade(ActivityCreate):
    participant_ids: Participantes = []


class MudancaDeAtividade(ActivityUpdate):
    #: Ausente não mexe; lista vazia tira todos.
    participant_ids: Optional[Participantes] = None


@router.post("/leads/{lead_id}/activities", response_model=ActivityResponse)
def create_activity(
    lead_id: int,
    body: NovaAtividade,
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

    membro = membro_do_usuario(db, user_id)
    etapa_antes = lead.stage
    derived = apply_rules(lead if pode_mudar_etapa(db, membro, lead) else None, activity,
                          meeting_at=body.meeting_at)
    for d in derived:
        db.add(d)
    if body.participant_ids:
        db.flush()
        _definir_participantes(db, membro, activity, body.participant_ids)

    db.commit()
    db.refresh(activity)
    for d in derived:
        db.refresh(d)

    msgs = {
        "meeting_scheduled": "Reunião registrada" + (
            "." if lead.stage == etapa_antes else " — lead movido para 'reunião agendada'."),
        "no_answer": "Registrado. Follow-up criado para daqui a 2 dias úteis.",
        "voicemail": "Registrado. Follow-up criado para daqui a 2 dias úteis.",
        "busy": "Registrado. Follow-up criado para amanhã (dia útil).",
        "talked": "Conversa registrada" + (
            "." if lead.stage == etapa_antes else " — lead marcado como contatado."),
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
#: Ninguém atendeu, estava ocupado ou caiu na caixa postal.
TENTATIVAS = ("no_answer", "busy", "voicemail")
RESULTADOS = {"no_answer": "Sem resposta", "busy": "Ocupado", "voicemail": "Caixa postal",
              "talked": "Conversou", "meeting_scheduled": "Reunião marcada"}


class ItemDaLista(ActivityItem):
    owner: dict
    participants: List[dict]
    can_edit: bool


class PaginaDeAtividades(ActivityPage):
    activities: List[ItemDaLista]


def _filtros(
    status: Literal["open", "done", "attempt", "all"] = Query("open"),
    type: Optional[Literal["task", "meeting", "call", "email"]] = Query(None),
    start: Optional[Instante] = Query(None),
    end: Optional[Instante] = Query(None),
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    owner: Annotated[str, Query(max_length=36), AfterValidator(sem_nulo)] = "me",
) -> dict:
    return {"status": status, "tipo": type, "start": start, "end": end, "q": q.strip(),
            "dono": owner or "me"}


def _da_equipe(membro: Member):
    """De colega só aparece o que está em negócio ou empresa que a pessoa pode ver."""
    return or_(
        Activity.deal.has(and_(Deal.org_id == membro.org_id,
                               condicao(membro, "deals.view", Deal.owner_id))),
        Activity.lead.has(condicao_de_empresas(membro)))


def _consulta(db: Session, membro: Member, f: dict):
    consulta = db.query(Activity).filter(
        Activity.type != "note", Activity.due_at.isnot(None))
    if f["dono"] in ("me", membro.user_id):
        consulta = consulta.filter(participantes.minhas(membro))
    elif f["dono"] == "all":
        consulta = consulta.filter(or_(participantes.minhas(membro), _da_equipe(membro)))
    else:
        consulta = consulta.filter(participantes.de_quem(f["dono"]), _da_equipe(membro))
    if f["status"] == "open":
        consulta = sem_negocio_encerrado(consulta).filter(Activity.completed_at.is_(None))
    elif f["status"] == "done":
        consulta = consulta.filter(Activity.completed_at.isnot(None))
    elif f["status"] == "attempt":
        consulta = consulta.filter(Activity.completed_at.isnot(None),
                                   Activity.outcome.in_(TENTATIVAS))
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
        "attempt": (Activity.completed_at.desc(),),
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


def _pode_mexer(membro: Member, donos, a: Activity) -> bool:
    """A regra de `_get_user_activity` para uma lista: `donos` vem de `alcance`."""
    if a.user_id == membro.user_id:
        return True
    if a.deal_id:
        return donos is None or a.deal.owner_id in donos
    return membro.role == "admin"


def itens_da_agenda(db: Session, membro: Member, atividades: List[Activity]) -> List[dict]:
    """A atividade com quem cuida dela, quem participa e se a pessoa pode mudá-la."""
    nomes, donos = nomes_da_equipe(db, membro.org_id), alcance(db, membro, "deals", "edit")
    juntos = participantes.por_atividade(db, atividades, nomes)
    return [{**_item(a), "owner": responsavel(nomes, a.user_id), "participants": juntos[a.id],
             "can_edit": _pode_mexer(membro, donos, a)} for a in atividades]


@router.get("/activities", response_model=PaginaDeAtividades)
def list_activities(
    filtros: dict = Depends(_filtros),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    consulta = _consulta(db, membro, filtros)
    total = consulta.count()
    linhas = (_ordenar(consulta, filtros["status"])
              .offset((page - 1) * per_page).limit(per_page).all())
    return {"activities": itens_da_agenda(db, membro, linhas), "total": total,
            "page": page, "per_page": per_page}


@router.get("/activities/export.csv")
def export_activities(
    filtros: dict = Depends(_filtros),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    consulta = _consulta(db, membro, filtros)
    nomes = nomes_da_equipe(db, membro.org_id)
    linhas = _ordenar(consulta, filtros["status"]).limit(LIMITE_DO_CSV).all()
    juntos = participantes.por_atividade(db, linhas, nomes)

    def quando(data):
        return utc_na_saida(data).astimezone(cadence.TZ).strftime("%d/%m/%Y %H:%M") if data else ""

    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(["Data e hora", "Tipo", "Situação", "Concluída em", "Descrição",
                       "Empresa", "Site", "Negócio", "Responsável", "Resultado", "Participantes"])
    for a in linhas:
        textos = [a.notes, a.lead and (a.lead.company_name or a.lead.domain),
                  a.lead and a.lead.domain, a.deal and a.deal.title,
                  responsavel(nomes, a.user_id)["name"], RESULTADOS.get(a.outcome, a.outcome),
                  ", ".join(p["name"] for p in juntos[a.id])]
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
    body: MudancaDeAtividade,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Concluir, reagendar ou anotar uma atividade."""
    user_id = current_user.get("sub")
    act = _get_user_activity(db, activity_id, user_id)
    if body.participant_ids is not None:
        _definir_participantes(db, membro_do_usuario(db, user_id), act, body.participant_ids)
    if body.completed:
        _concluir(db, act)
    elif body.completed is False:
        _reabrir(act)
    if body.due_at is not None:
        act.due_at = body.due_at
    if body.notes is not None:
        act.notes = body.notes
    db.commit()
    db.refresh(act)
    return act


def _concluir(db: Session, act: Activity) -> None:
    ja_estava = act.completed_at is not None
    act.completed_at = datetime.now(UTC)
    if act.step and not ja_estava:
        # Fim do ciclo de aquecimento reabre o próximo (o laço do fluxograma).
        lead = empresa_visivel(db, act.user_id, act.lead_id)
        if lead:
            cadence.ao_concluir(db, act, lead)


def _reabrir(act: Activity) -> None:
    act.completed_at = None
    if act.outcome in TENTATIVAS:
        act.outcome = None


# ── Tentativa sem resposta ───────────────────────────────────────────────────
class Tentativa(BaseModel):
    #: Quando tentar de novo. Sem ela, daqui a dois dias úteis, na mesma hora.
    due_at: Optional[Instante] = None
    notes: Annotated[str, Field(max_length=2000), AfterValidator(sem_nulo)] = ""


@router.post("/activities/{activity_id}/attempt")
def registrar_tentativa(activity_id: int, body: Tentativa, db: Session = Depends(get_db),
                        membro: Member = Depends(membro_atual)):
    """Fecha como "sem resposta" e já deixa a próxima tentativa marcada."""
    act = _get_user_activity(db, activity_id, membro.user_id)
    db.refresh(act, with_for_update=True)
    if act.type == "note" or act.step:
        raise HTTPException(status_code=422, detail="Esta atividade não aceita tentativa por aqui.")
    if act.completed_at is not None:
        raise HTTPException(status_code=409, detail="Esta atividade já foi concluída.")
    lead = empresa_visivel(db, membro.user_id, act.lead_id) if act.lead_id else None
    if act.lead_id and lead is None:
        raise HTTPException(status_code=404, detail="Atividade não encontrada.")

    act.completed_at, act.outcome = utcnow(), "no_answer"
    texto = body.notes.strip()
    if texto:
        act.notes = f"{act.notes}\n{texto}" if act.notes else texto
    ligacao = act
    if act.type == "task":
        # Mesma regra do resultado: a tarefa de contato conta como ligação nos relatórios.
        ligacao = Activity(lead_id=act.lead_id, deal_id=act.deal_id, deal=act.deal,
                           user_id=act.user_id, type="call", outcome="no_answer",
                           notes=texto or None, completed_at=act.completed_at)
        db.add(ligacao)
    novas = apply_rules(lead if pode_mudar_etapa(db, membro, lead) else None, ligacao) or [Activity(
        lead_id=act.lead_id, deal_id=act.deal_id, user_id=act.user_id, type=act.type,
        notes=act.notes, due_at=add_business_days(act.completed_at, 2))]
    if body.due_at:
        novas[0].due_at = body.due_at
    db.add_all(novas)
    participantes.levar_adiante(db, act, novas)
    db.commit()
    return {"message": "Sem resposta. A próxima tentativa já está marcada.",
            "next": ActivityOut.model_validate(novas[0])}


# ── Várias de uma vez ────────────────────────────────────────────────────────
class LoteDeAtividades(BaseModel):
    ids: List[Annotated[int, Field(ge=1, le=2 ** 31 - 1)]] = Field(min_length=1, max_length=200)
    action: Literal["complete", "reopen", "reschedule", "set_owner"]
    date: Annotated[Optional[str], Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None
    #: Horário de Brasília. Sem ele, cada atividade mantém o próprio.
    time: Annotated[Optional[str], Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] = None
    owner_id: Optional[Usuario] = None


def _dia_do_lote(valor: Optional[str]) -> date:
    try:
        dia = date.fromisoformat(valor or "")
    except ValueError:
        raise HTTPException(status_code=422, detail="Escolha a nova data.")
    if not 2000 <= dia.year <= 2100:
        raise HTTPException(status_code=422, detail="Data fora do intervalo aceito.")
    return dia


@router.post("/activities/bulk")
def em_lote(body: LoteDeAtividades, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Aplica às que aceitam a ação e diz quantas ficaram de fora."""
    dia = _dia_do_lote(body.date) if body.action == "reschedule" else None
    hora = time.fromisoformat(body.time) if body.time else None
    novo = novo_responsavel(db, membro, body.owner_id) if body.action == "set_owner" else None
    pedidas = set(body.ids)
    achadas = (db.query(Activity).options(selectinload(Activity.deal))
               .filter(Activity.id.in_(pedidas), Activity.type != "note",
                       Activity.due_at.isnot(None),
                       or_(Activity.user_id == membro.user_id, _da_equipe(membro)))
               .order_by(Activity.id).with_for_update().all())
    empresas = {i for i, in db.query(Lead.id).filter(
        Lead.id.in_({a.lead_id for a in achadas if a.lead_id}), condicao_de_empresas(membro))}
    donos = alcance(db, membro, "deals", "edit")

    def aceita(a: Activity) -> bool:
        if (a.deal_id and a.deal.org_id != membro.org_id) or not _pode_mexer(membro, donos, a):
            return False
        if body.action == "set_owner":
            # Sem negócio nem empresa (reunião do link) é da agenda da própria pessoa.
            return (a.completed_at is None and a.user_id != novo.user_id
                    and bool(a.deal_id or a.lead_id in empresas))
        return (a.completed_at is not None) == (body.action == "reopen")

    feitas = [a for a in achadas if aceita(a)]
    for a in feitas:
        if body.action == "complete":
            _concluir(db, a)
        elif body.action == "reopen":
            _reabrir(a)
        elif dia:
            antes = utc_na_saida(a.due_at).astimezone(cadence.TZ)
            a.due_at = datetime.combine(dia, hora or antes.time(), cadence.TZ).astimezone(UTC)
        else:
            a.user_id = novo.user_id
    if novo and feitas and novo.user_id != membro.user_id:
        avisar(db, membro.org_id, novo.user_id, "task_assigned",
               "Você recebeu uma atividade" if len(feitas) == 1
               else f"Você recebeu {len(feitas)} atividades", "followups")
    ids = [a.id for a in feitas]
    db.commit()
    return {"done": len(ids), "skipped": len(pedidas) - len(ids), "ids": ids}


@router.get("/activities/{activity_id}/ics")
def download_ics(
    activity_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Convite .ics universal (Outlook, Google e Apple Calendar)."""
    act = _para_ler(db, activity_id, current_user.get("sub"))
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
