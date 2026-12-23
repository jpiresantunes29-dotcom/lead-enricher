"""Meu trabalho: o dia de cada pessoa em uma chamada e a ida do funil antigo para Negócios."""
from datetime import timedelta
from typing import Annotated, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import and_, case, exists, false, func, or_, select, true
from sqlalchemy.orm import (
    Query as Consulta, Session, contains_eager, defer, joinedload, selectinload,
)

from middleware.auth import get_current_user
from models.database import (
    HIDDEN_LEAD_STATUSES, Activity, Booking, BookingPage, Deal, Lead, Member, Pipeline, Stage,
    get_db, utcnow,
)
from models.schemas import ActivityOut
from routers.activities import Instante, _get_user_activity, itens_da_agenda
from routers.cadence import dia_ou_hoje, itens_da_fila, limites_do_dia
from routers.deals import (
    _encerrar, _etapa, _motivo, _registrar, membro_atual, travar_organizacao, utc_na_saida,
)
from services import cadence as cad, participantes
from services.activity_rules import LEGACY_DEAL_STAGES, apply_rules
from services.atividades import sem_negocio_encerrado
from services.cadastros import validar_opcao
from services.empresas import dono as dono_da_empresa, empresa_visivel, visiveis
from services.permissoes import conferir, pode, pode_mudar_etapa
from services.entrada import sem_nulo
from services.equipe import membros_da_organizacao
from services.notificacoes import avisar
from services.tarefas_de_etapa import ao_entrar_na_etapa, preparar_lote

router = APIRouter(prefix="/api/my-work", tags=["my-work"])

#: Teto de cada lista: o resto continua na aba Lista, que tem páginas.
LIMITE_POR_LISTA = 100
DIAS_DE_REUNIAO = 7
#: Quantas empresas viram negócio por chamada; a tela repete enquanto sobrar.
LIMITE_DA_MUDANCA = 500


# ── O dia ────────────────────────────────────────────────────────────────────
def _pendentes(db: Session, membro: Member, fim) -> Consulta:
    """O que a pessoa cuida ou participa até o fim do dia, só da equipe em que ela está."""
    return (
        sem_negocio_encerrado(db.query(Activity))
        .outerjoin(Lead, Activity.lead_id == Lead.id)
        .filter(participantes.minhas(membro), Activity.type != "note",
                Activity.completed_at.is_(None), Activity.due_at < fim,
                or_(Activity.lead_id.is_(None), visiveis(membro.user_id)),
                or_(Activity.deal_id.is_(None), Deal.org_id == membro.org_id)))


def _reunioes(db: Session, membro: Member, inicio) -> Consulta:
    return (
        db.query(Booking).outerjoin(Activity, Activity.id == Booking.activity_id)
        .filter(Booking.org_id == membro.org_id, Booking.user_id == membro.user_id,
                Booking.status == "confirmed", Booking.starts_at >= inicio,
                Booking.starts_at < inicio + timedelta(days=DIAS_DE_REUNIAO),
                Activity.completed_at.is_(None)))


def _parados(db: Session, membro: Member) -> Optional[Consulta]:
    """Mesma regra do quadro: passou dos dias que a etapa aceita."""
    agora = utcnow()
    etapas = (db.query(Stage.id, Stage.stale_days)
              .join(Pipeline, Pipeline.id == Stage.pipeline_id)
              .filter(Pipeline.org_id == membro.org_id, Stage.stale_days.isnot(None)).all())
    if not etapas:
        return None
    return db.query(Deal).filter(
        Deal.org_id == membro.org_id, Deal.owner_id == membro.user_id, Deal.status == "open",
        or_(*(and_(Deal.stage_id == i, Deal.stage_since < agora - timedelta(days=dias))
              for i, dias in etapas)))


def _tarefas_com_contato(db: Session, membro: Member, atividades: List[Activity],
                         usuario: dict) -> List[dict]:
    """Tarefa de empresa leva junto quem procurar e os links de contato."""
    com_empresa = [(a, a.lead) for a in atividades if a.lead]
    fila = {i["activity"]["id"]: i for i in itens_da_fila(db, com_empresa, usuario)}
    return [{**item, "contato": fila.get(item["id"], {}).get("contato"),
             "acao": fila.get(item["id"], {}).get("acao")}
            for item in itens_da_agenda(db, membro, atividades)]


def _saida_da_reuniao(r: Booking, titulos: Dict[int, str]) -> dict:
    return {"id": r.id, "activity_id": r.activity_id, "title": titulos.get(r.page_id, ""),
            "name": r.name, "email": r.email, "phone": r.phone, "note": r.note,
            "contact_id": r.contact_id, "starts_at": utc_na_saida(r.starts_at),
            "ends_at": utc_na_saida(r.ends_at)}


@router.get("")
def meu_trabalho(dia: Optional[str] = Query(None, alias="day", max_length=10),
                 db: Session = Depends(get_db), membro: Member = Depends(membro_atual),
                 current_user: dict = Depends(get_current_user)):
    """O dia em ordem. As contagens são do total, mesmo quando a lista vem cortada."""
    alvo = dia_ou_hoje(dia)
    inicio, fim = limites_do_dia(alvo)
    # Reunião do link tem seção própria enquanto não passa do dia; depois vira atrasada.
    do_link = select(Booking.activity_id).where(
        Booking.user_id == membro.user_id, Booking.status == "confirmed",
        Booking.activity_id.isnot(None), Booking.starts_at >= inicio)
    base = _pendentes(db, membro, fim).filter(Activity.id.notin_(do_link))
    atrasada, da_cadencia = Activity.due_at < inicio, Activity.step.isnot(None)
    grupos = {
        "overdue": and_(atrasada, ~da_cadencia), "today": and_(~atrasada, ~da_cadencia),
        "contacts_overdue": and_(atrasada, da_cadencia),
        "contacts_today": and_(~atrasada, da_cadencia),
    }
    contagem = base.with_entities(
        *(func.coalesce(func.sum(case((g, 1), else_=0)), 0) for g in grupos.values())).one()
    resumo = dict(zip(grupos, map(int, contagem)))
    por_tier = {str(t) if t else "sem_tier": n for t, n in (
        base.filter(da_cadencia).with_entities(Lead.tier, func.count(Activity.id))
        .group_by(Lead.tier))}

    empresa = contains_eager(Activity.lead)
    listas = {}
    for nome, condicao in grupos.items():
        listas[nome] = []
        if not resumo[nome]:
            continue
        ordem = [Activity.due_at.asc(), Activity.id.asc()]
        if nome.startswith("contacts"):
            ordem.insert(0, Lead.tier.asc().nullslast())
        listas[nome] = (
            base.filter(condicao)
            .options(contains_eager(Activity.deal), empresa.options(
                selectinload(Lead.decision_makers), defer(Lead.dns_report), defer(Lead.cells)))
            .order_by(*ordem).limit(LIMITE_POR_LISTA).all())

    tarefas = _tarefas_com_contato(db, membro, listas["overdue"] + listas["today"], current_user)
    contatos = listas["contacts_overdue"] + listas["contacts_today"]
    fila = itens_da_fila(db, [(a, a.lead) for a in contatos if a.lead], current_user)
    leads = {a.lead_id: a.lead for a in contatos}
    for item in fila:
        item["acoes"] = cad.acoes(leads[item["lead"]["id"]])
    corte, corte_da_fila = len(listas["overdue"]), len(listas["contacts_overdue"])

    reunioes = _reunioes(db, membro, inicio)
    lista_de_reunioes = reunioes.order_by(Booking.starts_at).limit(LIMITE_POR_LISTA).all()
    titulos = dict(db.query(BookingPage.id, BookingPage.title).filter(
        BookingPage.id.in_({r.page_id for r in lista_de_reunioes}))) if lista_de_reunioes else {}

    parados, negocios = _parados(db, membro), []
    total_parados = parados.count() if parados is not None else 0
    if total_parados:
        negocios = (parados.options(joinedload(Deal.lead).load_only(Lead.company_name, Lead.domain),
                                    joinedload(Deal.stage))
                    .order_by(Deal.stage_since, Deal.id).limit(LIMITE_POR_LISTA).all())
    agora = utcnow()
    return {
        "day": alvo.isoformat(), "is_today": alvo == dia_ou_hoje(None),
        "limit": LIMITE_POR_LISTA,
        "summary": {**resumo, "meetings": reunioes.count(), "stalled": total_parados,
                    "by_tier": por_tier},
        "overdue": tarefas[:corte], "today": tarefas[corte:],
        "meetings": [_saida_da_reuniao(r, titulos) for r in lista_de_reunioes],
        "contacts": {"overdue": fila[:corte_da_fila], "today": fila[corte_da_fila:]},
        "stalled_deals": [{
            "id": n.id, "title": n.title, "value_cents": n.value_cents, "stage": n.stage.name,
            "days": (agora - utc_na_saida(n.stage_since)).days,
            "lead": {"id": n.lead.id, "name": n.lead.company_name or n.lead.domain}
            if n.lead else None,
        } for n in negocios],
        "leads_to_move": sum(_contar(db, membro, _sem_negocio(membro), _pode_levar(membro))
                             .values()),
    }


@router.get("/count")
def contagem(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """O número do menu: atrasadas mais as de hoje, no dia de Brasília."""
    inicio, fim = limites_do_dia(dia_ou_hoje(None))
    total, atrasadas = _pendentes(db, membro, fim).with_entities(
        func.count(Activity.id),
        func.coalesce(func.sum(case((Activity.due_at < inicio, 1), else_=0)), 0)).one()
    return {"count": total, "overdue": int(atrasadas), "today": total - int(atrasadas)}


# ── Resultado sem sair da tela ───────────────────────────────────────────────
MENSAGENS = {
    "no_answer": "Registrado. Nova tentativa marcada para daqui a 2 dias úteis.",
    "voicemail": "Registrado. Nova tentativa marcada para daqui a 2 dias úteis.",
    "busy": "Registrado. Nova tentativa marcada para o próximo dia útil.",
    "talked": "Conversa registrada.", "meeting_scheduled": "Reunião marcada.",
}


class Resultado(BaseModel):
    outcome: Optional[Literal["no_answer", "busy", "voicemail", "talked",
                              "meeting_scheduled"]] = None
    notes: Annotated[str, Field(max_length=2000), AfterValidator(sem_nulo)] = ""
    meeting_at: Optional[Instante] = None


@router.post("/activities/{activity_id}/result")
def registrar_resultado(activity_id: int, body: Resultado, db: Session = Depends(get_db),
                        membro: Member = Depends(membro_atual)):
    """Conclui a atividade com o que aconteceu; o próximo passo nasce pelas regras de sempre."""
    act = _get_user_activity(db, activity_id, membro.user_id)
    db.refresh(act, with_for_update=True)
    texto = body.notes.strip()
    if act.type == "note" or act.step:
        raise HTTPException(status_code=422, detail="Esta atividade não aceita resultado por aqui.")
    if act.completed_at is not None:
        raise HTTPException(status_code=409, detail="Esta atividade já foi concluída.")
    if not body.outcome and not texto:
        raise HTTPException(status_code=422, detail="Diga o que aconteceu.")
    if body.outcome == "meeting_scheduled" and body.meeting_at is None:
        raise HTTPException(status_code=422, detail="Escolha a data e a hora da reunião.")
    lead = empresa_visivel(db, membro.user_id, act.lead_id) if act.lead_id else None
    if act.lead_id and lead is None:
        raise HTTPException(status_code=404, detail="Atividade não encontrada.")

    act.completed_at = utcnow()
    if texto:
        act.notes = f"{act.notes}\n{texto}" if act.notes else texto
    criadas = []
    if body.outcome:
        ligacao = act
        if act.type != "call":
            # A tarefa "refazer contato" vira ligação feita: é ela que conta nos relatórios.
            ligacao = Activity(lead_id=act.lead_id, deal_id=act.deal_id, deal=act.deal,
                               user_id=act.user_id, type="call", notes=texto or None,
                               completed_at=act.completed_at)
            db.add(ligacao)
        ligacao.outcome = body.outcome
        criadas = apply_rules(lead if pode_mudar_etapa(db, membro, lead) else None, ligacao,
                              meeting_at=body.meeting_at)
        db.add_all(criadas)
        participantes.levar_adiante(db, act, criadas)
    db.commit()
    return {"message": MENSAGENS.get(body.outcome, "Atividade concluída."),
            "created": [ActivityOut.model_validate(a) for a in criadas]}


# ── Do funil antigo para Negócios ────────────────────────────────────────────
class LevarParaNegocios(BaseModel):
    preview: bool = True
    stage_id: Optional[int] = None
    include: List[Literal["oportunidade", "ganho", "perdido"]] = Field(
        default=list(LEGACY_DEAL_STAGES), min_length=1, max_length=3)
    lost_reason: Annotated[Optional[str], Field(max_length=300), AfterValidator(
        lambda v: sem_nulo(v) if v else v)] = None


def _com_negocio(membro: Member):
    return exists().where(Deal.lead_id == Lead.id, Deal.org_id == membro.org_id)


def _sem_negocio(membro: Member):
    return ~_com_negocio(membro)


def _pode_levar(membro: Member):
    """O negócio nasce com o responsável da empresa; o dos outros, só o administrador cria."""
    if not pode(membro, "deals.create"):
        return false()
    return true() if membro.role == "admin" else dono_da_empresa() == membro.user_id


def _antigas(db: Session, membro: Member, estagios=LEGACY_DEAL_STAGES) -> Consulta:
    return db.query(Lead).filter(visiveis(membro.user_id), Lead.stage.in_(estagios),
                                 Lead.status.notin_(HIDDEN_LEAD_STATUSES))


def _contar(db: Session, membro: Member, *condicoes) -> Dict[str, int]:
    achadas = dict(_antigas(db, membro).filter(*condicoes)
                   .with_entities(Lead.stage, func.count(Lead.id)).group_by(Lead.stage).all())
    return {s: achadas.get(s, 0) for s in LEGACY_DEAL_STAGES}


@router.post("/leads-to-deals")
def levar_para_negocios(body: LevarParaNegocios, db: Session = Depends(get_db),
                        membro: Member = Depends(membro_atual)):
    """
    Cria um negócio para cada empresa que ficou no fim do funil antigo. A
    empresa não muda. Sem `preview: false` só conta.
    """
    if body.preview:
        contagens = _contar(db, membro, _sem_negocio(membro), _pode_levar(membro))
        fora = _contar(db, membro, _sem_negocio(membro))
        return {"preview": True, "counts": contagens, "total": sum(contagens.values()),
                "with_deal": sum(_contar(db, membro, _com_negocio(membro)).values()),
                "others": sum(fora.values()) - sum(contagens.values())}

    conferir(membro, "deals.create")
    # A trava enfileira dois cliques: o segundo já enxerga os negócios do primeiro.
    travar_organizacao(db, membro)
    if body.stage_id is None:
        raise HTTPException(status_code=422, detail="Escolha o funil e a etapa.")
    etapa = _etapa(db, membro, body.stage_id)
    pendentes = _antigas(db, membro, body.include).filter(_sem_negocio(membro),
                                                          _pode_levar(membro))
    total = pendentes.count()
    empresas = (pendentes.with_entities(Lead.id, dono_da_empresa().label("dono"), Lead.stage, Lead.company_name,
                                        Lead.domain, Lead.raw_input_domain, Lead.created_at)
                .order_by(Lead.id).limit(LIMITE_DA_MUDANCA).all())
    motivo = None
    if any(e.stage == "perdido" for e in empresas):
        motivo = validar_opcao(db, membro.org_id, "lost_reason", _motivo(body.lost_reason))

    ativos = {m.user_id for m in membros_da_organizacao(db, membro.org_id)}
    ultimas = dict(db.query(Activity.lead_id, func.max(Activity.created_at))
                   .filter(Activity.lead_id.in_([e.id for e in empresas]))
                   .group_by(Activity.lead_id).all()) if empresas else {}
    negocios = [Deal(org_id=membro.org_id, stage=etapa, lead_id=e.id, status="open",
                     owner_id=e.dono if e.dono in ativos else membro.user_id,
                     title=(e.company_name or e.domain or e.raw_input_domain)[:200])
                for e in empresas]
    db.add_all(negocios)
    db.flush()
    abertos = [n for n, e in zip(negocios, empresas) if e.stage == "oportunidade"]
    preparar_lote(db, abertos, etapa)
    for negocio, empresa in zip(negocios, empresas):
        _registrar(db, negocio, membro, "created", stage=etapa.name)
        if empresa.stage == "oportunidade":
            ao_entrar_na_etapa(db, negocio)
            continue
        ganho = empresa.stage == "ganho"
        _encerrar(db, membro, negocio, "won" if ganho else "lost", None if ganho else motivo)
        # O funil antigo não guardou o dia do desfecho. Usar hoje jogaria vendas
        # velhas no resultado deste mês: vale a última atividade da empresa.
        criada = utc_na_saida(empresa.created_at) or utcnow()
        negocio.created_at = criada
        negocio.closed_at = max(criada, utc_na_saida(ultimas.get(empresa.id)) or criada)

    por_dono: Dict[str, int] = {}
    for negocio in negocios:
        por_dono[negocio.owner_id] = por_dono.get(negocio.owner_id, 0) + 1
    for dono, qtd in por_dono.items():
        if dono != membro.user_id:
            avisar(db, membro.org_id, dono, "deal_assigned",
                   f"Você recebeu {qtd} {'negócio' if qtd == 1 else 'negócios'}", "negocios")
    db.commit()
    return {"preview": False, "done": len(negocios), "remaining": total - len(negocios)}
