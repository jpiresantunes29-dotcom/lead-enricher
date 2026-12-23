"""Tela inicial (resumo do dia de vendas) e busca geral."""
from datetime import datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AfterValidator
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from models.database import (
    HIDDEN_LEAD_STATUSES, Activity, Contact, Deal, Lead, Member, Pipeline, Stage, get_db, utcnow,
)
from routers.deals import _tarefa_aberta, membro_atual, utc_na_saida
from services.atividades import sem_negocio_encerrado
from services.busca import contem
from services.cadence import TZ
from services.entrada import sem_nulo
from services.participantes import minhas
from services.permissoes import condicao, condicao_de_empresas

router = APIRouter(prefix="/api", tags=["home"])


# ── Resumo ───────────────────────────────────────────────────────────────────
def _soma(consulta) -> dict:
    qtd, valor = consulta.with_entities(func.count(Deal.id), func.sum(Deal.value_cents)).one()
    return {"count": qtd, "value_cents": int(valor or 0)}


@router.get("/home")
def resumo(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    agora = utcnow()
    hoje = datetime.combine(agora.astimezone(TZ).date(), time(), tzinfo=TZ)
    negocios = db.query(Deal).filter(
        Deal.org_id == membro.org_id, condicao(membro, "deals.view", Deal.owner_id))
    abertos = negocios.filter(Deal.status == "open")

    tarefas = sem_negocio_encerrado(db.query(Activity)).filter(
        minhas(membro), Activity.type != "note",
        Activity.completed_at.is_(None), Activity.due_at < hoje + timedelta(days=1))
    atrasadas = tarefas.filter(Activity.due_at < agora).count()
    lista = (tarefas.options(joinedload(Activity.lead), joinedload(Activity.deal))
             .order_by(Activity.due_at, Activity.id).limit(8).all())

    funil = (db.query(Pipeline).filter(Pipeline.org_id == membro.org_id)
             .order_by(Pipeline.id).first())
    por_etapa = {etapa: (qtd, int(valor or 0)) for etapa, qtd, valor in (
        abertos.with_entities(Deal.stage_id, func.count(Deal.id), func.sum(Deal.value_cents))
        .group_by(Deal.stage_id))}
    return {
        "open": _soma(abertos),
        "won_month": _soma(negocios.filter(Deal.status == "won",
                                           Deal.closed_at >= hoje.replace(day=1))),
        "no_task": abertos.filter(~_tarefa_aberta()).count(),
        "tasks": {"overdue": atrasadas, "today": tarefas.count() - atrasadas, "items": [{
            "id": a.id, "type": a.type, "notes": a.notes, "due_at": utc_na_saida(a.due_at),
            "lead": {"id": a.lead.id, "name": a.lead.company_name or a.lead.domain}
            if a.lead else None,
            "deal": {"id": a.deal.id, "title": a.deal.title} if a.deal else None,
        } for a in lista]},
        "pipeline": {"name": funil.name, "stages": [
            {"name": s.name, "count": por_etapa.get(s.id, (0, 0))[0],
             "value_cents": por_etapa.get(s.id, (0, 0))[1]} for s in funil.stages]},
    }


# ── Busca geral ──────────────────────────────────────────────────────────────
@router.get("/search")
def buscar(q: Annotated[str, Query(min_length=2, max_length=200), AfterValidator(sem_nulo)],
           db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Até cinco de cada tipo: a busca leva ao cadastro, não substitui as listas."""
    termo = q.strip()

    def algum(*campos):
        return or_(*(contem(campo, termo) for campo in campos))

    negocios = (db.query(Deal.id, Deal.title, Stage.name)
                .join(Stage, Stage.id == Deal.stage_id)
                .filter(Deal.org_id == membro.org_id, algum(Deal.title),
                        condicao(membro, "deals.view", Deal.owner_id))
                .order_by(Deal.updated_at.desc()).limit(5).all())
    pessoas = (db.query(Contact.id, Contact.name, Contact.email)
               .filter(Contact.org_id == membro.org_id, algum(Contact.name, Contact.email),
                       condicao(membro, "contacts.view", Contact.owner_id))
               .order_by(Contact.name).limit(5).all())
    empresas = (db.query(Lead.id, Lead.company_name, Lead.domain)
                .filter(condicao_de_empresas(membro),
                        Lead.status.notin_(HIDDEN_LEAD_STATUSES),
                        algum(Lead.company_name, Lead.domain))
                .order_by(Lead.created_at.desc()).limit(5).all())
    return {
        "deals": [{"id": i, "name": nome, "detail": etapa} for i, nome, etapa in negocios],
        "contacts": [{"id": i, "name": nome, "detail": email} for i, nome, email in pessoas],
        "companies": [{"id": i, "name": nome or dominio, "detail": dominio}
                      for i, nome, dominio in empresas],
    }
