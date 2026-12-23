"""
Métricas comerciais agregadas (proposta v3 §6) — o "Power BI interno".
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from models.database import get_db, utcnow, Lead, Activity, Deal, HIDDEN_LEAD_STATUSES, Member
from services.atividades import sem_negocio_encerrado
from services.permissoes import condicao_de_empresas
from routers.deals import membro_atual

router = APIRouter(prefix="/api", tags=["dashboard"])

_CONTACT_OUTCOMES = ("talked", "meeting_scheduled")


@router.get("/dashboard/metrics")
def dashboard_metrics(
    days: int = Query(30, ge=1, le=365),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """Empresas são as da equipe; ligações, reuniões e pendências, as da própria pessoa."""
    user_id = membro.user_id
    empresas = condicao_de_empresas(membro)
    # Tudo em UTC com fuso explícito: as colunas de data são timezone-aware
    # (models.database.utcnow) e misturar naive com aware aqui trocava o
    # "atrasado" pelo "em dia" conforme o fuso do servidor.
    now = utcnow()
    cutoff = now - timedelta(days=days)

    leads_q = db.query(Lead).filter(empresas, Lead.created_at >= cutoff)
    leads_pesquisados = leads_q.count()

    calls_q = db.query(Activity).filter(
        Activity.user_id == user_id,
        Activity.type == "call",
        # Ligação só agendada ainda não aconteceu.
        or_(Activity.outcome.isnot(None), Activity.completed_at.isnot(None)),
        Activity.created_at >= cutoff,
    )
    ligacoes = calls_q.count()
    contatos = calls_q.filter(Activity.outcome.in_(_CONTACT_OUTCOMES)).count()
    reunioes = calls_q.filter(Activity.outcome == "meeting_scheduled").count()

    funil = dict(
        db.query(Lead.stage, func.count(Lead.id))
        .filter(empresas, Lead.status.notin_(HIDDEN_LEAD_STATUSES))
        .group_by(Lead.stage)
        .all()
    )

    pendentes_q = sem_negocio_encerrado(db.query(Activity)).filter(
        Activity.user_id == user_id,
        Activity.due_at.isnot(None),
        Activity.completed_at.is_(None),
    )
    followups_pendentes = pendentes_q.count()
    followups_atrasados = pendentes_q.filter(Activity.due_at < now).count()

    # A venda anda em Negócios: conta a empresa do período que já tem um.
    com_negocio = db.query(Deal.id).filter(Deal.lead_id == Lead.id).exists()
    oportunidades = leads_q.filter(com_negocio).count()

    return {
        "period_days": days,
        "leads_pesquisados": leads_pesquisados,
        "ligacoes_realizadas": ligacoes,
        "taxa_contato": round(contatos / ligacoes, 3) if ligacoes else 0.0,
        "taxa_reuniao": round(reunioes / ligacoes, 3) if ligacoes else 0.0,
        "conversao_oportunidade": round(oportunidades / leads_pesquisados, 3) if leads_pesquisados else 0.0,
        "funil_por_estagio": funil,
        "empresas_com_negocio": db.query(Lead.id).filter(
            empresas, Lead.status.notin_(HIDDEN_LEAD_STATUSES), com_negocio).count(),
        "followups_pendentes": followups_pendentes,
        "followups_atrasados": followups_atrasados,
    }
