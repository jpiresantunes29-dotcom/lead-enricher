"""Créditos do Lusha: consumo do mês, extrato e limite de cada pessoa."""
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import CreditEntry, Member, Profile, get_db
from routers.deals import membro_atual, nomes_da_equipe, responsavel, utc_na_saida
from routers.extension import _lusha_key_utilizavel
from services import creditos
from services.equipe import membros_da_organizacao, nome_do_membro
from services.permissoes import pode

router = APIRouter(prefix="/api/credits", tags=["credits"])

ROTULOS = {"search": "Busca de pessoas", "email": "E-mail", "phone": "Telefone"}


def _exigir_admin(membro: Member) -> None:
    if membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador muda os limites.")


# ── Resumo ───────────────────────────────────────────────────────────────────
@router.get("/summary")
@limiter.limit("60/minute")
def resumo(request: Request, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    chave = _lusha_key_utilizavel(db.get(Profile, membro.user_id))
    saida = {
        "connected": bool(chave), "balance": creditos.saldo(chave) if chave else None,
        "used_month": creditos.usado_no_mes(db, membro), "limit": membro.credit_limit,
        "can_spend": pode(membro, "credits.spend"), "can_manage": membro.role == "admin",
        "me": membro.user_id,
    }
    if membro.role == "admin":
        usado = creditos.usado_pela_equipe(db, membro.org_id)
        saida["team"] = [{
            "user_id": m.user_id, "name": nome_do_membro(m), "active": m.active,
            "used_month": usado.get(m.user_id, 0), "limit": m.credit_limit,
        } for m in membros_da_organizacao(db, membro.org_id, so_ativos=False)]
    return saida


# ── Extrato ──────────────────────────────────────────────────────────────────
def _meia_noite(dia: date) -> datetime:
    return datetime.combine(dia, time.min, tzinfo=creditos.FUSO).astimezone(UTC)


@router.get("/entries")
def extrato(
    user_id: Annotated[Optional[str], Query(max_length=36)] = None,
    start: Optional[date] = Query(None, alias="from"),
    end: Optional[date] = Query(None, alias="to"),
    page: int = Query(1, ge=1, le=100_000),
    per_page: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    if any(d and not 2000 <= d.year <= 2200 for d in (start, end)):
        raise HTTPException(status_code=422, detail="Data fora do intervalo aceito.")
    # A linha com crédito zero também entra: mostra que o pedido não foi cobrado.
    consulta = db.query(CreditEntry).filter(CreditEntry.org_id == membro.org_id)
    alvo = user_id if membro.role == "admin" else membro.user_id
    if alvo:
        consulta = consulta.filter(CreditEntry.user_id == alvo)
    if start:
        consulta = consulta.filter(CreditEntry.created_at >= _meia_noite(start))
    if end:
        consulta = consulta.filter(CreditEntry.created_at < _meia_noite(end + timedelta(days=1)))
    total, soma = consulta.with_entities(
        func.count(CreditEntry.id), func.coalesce(func.sum(CreditEntry.credits), 0)).one()
    linhas = (consulta.order_by(CreditEntry.created_at.desc(), CreditEntry.id.desc())
              .offset((page - 1) * per_page).limit(per_page).all())
    nomes = nomes_da_equipe(db, membro.org_id)
    return {
        "entries": [{
            "id": e.id, "user": responsavel(nomes, e.user_id), "operation": e.operation,
            "label": ROTULOS.get(e.operation, e.operation), "credits": e.credits,
            "status": e.status, "description": e.description, "lead_id": e.lead_id,
            "contact_id": e.contact_id, "created_at": utc_na_saida(e.created_at),
        } for e in linhas],
        "total": total, "credits": int(soma), "page": page, "per_page": per_page,
    }


# ── Limites ──────────────────────────────────────────────────────────────────
class Limite(BaseModel):
    #: Créditos por mês. Nulo é sem limite; zero não deixa gastar.
    limit: Optional[int] = Field(ge=0, le=1_000_000)


@router.patch("/limits/{user_id}")
def mudar_limite(user_id: str, body: Limite, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    _exigir_admin(membro)
    alvo = (db.query(Member).filter(Member.user_id == user_id, Member.org_id == membro.org_id)
            .with_for_update(key_share=True).first())
    if alvo is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada na equipe.")
    alvo.credit_limit = body.limit
    db.commit()
    return {"user_id": alvo.user_id, "limit": alvo.credit_limit,
            "used_month": creditos.usado_no_mes(db, alvo)}
