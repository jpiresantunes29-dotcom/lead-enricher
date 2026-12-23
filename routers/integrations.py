"""
Fases 4–5 da proposta v3: push para CRM (webhook assinado) e insights de IA.
Tudo env-gated — sem as chaves, os endpoints respondem 503 e o produto
segue funcionando.
"""
import os
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from models.database import get_db, Lead, Activity, CRMConnection
from middleware.auth import get_current_user
from middleware.limites import limiter
from routers.deals import membro_atual
from services import ai_insights, crypto, instalacao
from services.crm import webhook as crm_webhook
from services.empresas import empresa_visivel
from services.permissoes import conferir_empresa
from services import email_verifier
from services.providers import hunter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["integrations"])


def _get_user_lead(db: Session, lead_id: int, user_id: str) -> Lead:
    lead = empresa_visivel(db, user_id, lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")
    return lead


def _webhook_do_servidor(user_id: str) -> bool:
    """O webhook do ambiente leva leads para o CRM do dono, e só os dele."""
    return crm_webhook.is_configured() and instalacao.e_o_dono(user_id)


def _user_webhook(db: Session, user_id: str) -> CRMConnection | None:
    """Conexão webhook ativa configurada pelo próprio usuário (Configurações)."""
    conn = (
        db.query(CRMConnection)
        .filter(
            CRMConnection.user_id == user_id,
            CRMConnection.provider == "webhook",
            CRMConnection.is_active.is_(True),
        )
        .first()
    )
    return conn if conn and conn.webhook_url else None


@router.get("/integrations/status")
def integrations_status(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Permite à UI mostrar/ocultar ações conforme o que está configurado."""
    user_id = current_user.get("sub")
    payload = {
        "ai": ai_insights.is_configured(),
        "crm_webhook": _webhook_do_servidor(user_id) or bool(_user_webhook(db, user_id)),
        "hunter": hunter.is_configured(),
    }
    if hunter.is_configured():
        # Visível na tela para não repetir o problema de "chave configurada,
        # ninguém sabe quanto está sendo gasto" — o teto é global (por
        # instalação), não por usuário, porque a chave também é.
        payload["hunter_uso_hoje"] = email_verifier.uso_premium_hoje(db)
    return payload


@router.post("/leads/{lead_id}/ai-summary", dependencies=[Depends(membro_atual)])
@limiter.limit("20/minute")
def ai_summary(
    request: Request,
    lead_id: int,
    force: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Resumo da empresa. Guardado no lead; force=true gera outro.

    O guardado vale mesmo com a IA desligada e sai limpo: os antigos tinham
    asteriscos e lista de abordagem, e são corrigidos na primeira leitura.
    """
    user_id = current_user.get("sub")
    lead = _get_user_lead(db, lead_id, user_id)
    if lead.ai_summary and not force:
        guardado = ai_insights.limpar_resumo(lead.ai_summary)
        if guardado:
            if guardado != lead.ai_summary:
                lead.ai_summary = guardado
                db.commit()
            return {"summary": guardado, "cached": True}
    if lead.ai_summary:
        conferir_empresa(db, user_id, lead)

    if not ai_insights.is_configured():
        raise HTTPException(status_code=503, detail="A IA não está configurada neste servidor.")
    if not ai_insights.tem_dados(lead):
        raise HTTPException(
            status_code=422,
            detail="Ainda não há dados suficientes para resumir esta empresa.",
        )

    summary = ai_insights.generate_summary(lead)
    if not summary:
        raise HTTPException(status_code=502, detail="Não foi possível gerar o resumo. Tente de novo.")

    lead.ai_summary = summary
    db.commit()
    return {"summary": summary, "cached": False}


@router.post("/leads/{lead_id}/push", dependencies=[Depends(membro_atual)])
def push_to_crm(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Envia o lead completo (decisores + atividades) ao webhook CRM configurado.

    A conexão do próprio usuário (Configurações) tem precedência; o webhook
    do ambiente só atende o dono da instalação.
    """
    user_id = current_user.get("sub")
    conn = _user_webhook(db, user_id)
    if not conn and not _webhook_do_servidor(user_id):
        raise HTTPException(
            status_code=503,
            detail="CRM não configurado. Adicione seu webhook em Configurações.",
        )

    # Segredo gravado que não abre com a SECRETS_KEY atual: recusamos em vez de
    # enviar sem assinatura. O receptor que valida o HMAC descartaria em
    # silêncio, e o que não valida passaria a aceitar payload de qualquer
    # origem — nos dois casos a proteção teria sumido sem ninguém notar.
    if conn and conn.webhook_secret == crypto.ILEGIVEL:
        raise HTTPException(
            status_code=409,
            detail="O segredo do webhook não pôde ser lido com a chave atual do "
                   "servidor. Regrave-o em Configurações para voltar a enviar.",
        )

    lead = _get_user_lead(db, lead_id, user_id)
    activities = (
        db.query(Activity)
        .filter(Activity.lead_id == lead.id)
        .order_by(Activity.created_at.asc())
        .all()
    )

    result = crm_webhook.push_lead(
        lead,
        list(lead.decision_makers),
        activities,
        url=conn.webhook_url if conn else None,
        secret=conn.webhook_secret if conn else None,
    )
    if not result["ok"]:
        raise HTTPException(status_code=502, detail=f"Falha no envio ao CRM ({result['error']}).")

    # Trilha de auditoria: registra o envio como nota na timeline
    db.add(Activity(
        lead_id=lead.id, user_id=user_id, type="note",
        notes="Lead enviado ao CRM via webhook.",
    ))
    db.commit()
    return {"success": True, "status_code": result["status_code"]}
