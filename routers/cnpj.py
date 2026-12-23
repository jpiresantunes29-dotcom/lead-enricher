"""Cartão CNPJ e sócios da empresa."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import HIDDEN_LEAD_STATUSES, Lead, Member, get_db
from routers.deals import membro_atual, travar_organizacao
from services import cnpj as cartoes
from services.empresas import (
    EMPRESA_DE_COLEGA, da_organizacao, empresa_parecida, empresa_visivel, nova_empresa,
)
from services.permissoes import condicao_de_empresas, conferir_empresa, exigir
from services.providers.cnpj_receita import CnpjIndisponivel, CnpjNaoEncontrado

router = APIRouter(prefix="/api/cnpj", tags=["cnpj"])

LIMITE = "20/minute"


class Ligacao(BaseModel):
    cnpj: str = Field(max_length=30)


def _validar(numero: str) -> str:
    if cnpj := cartoes.validar(numero):
        return cnpj
    raise HTTPException(status_code=422, detail="CNPJ inválido. Confira os números e as letras.")


def _consultar(db: Session, cnpj: str) -> dict:
    try:
        return cartoes.consultar(db, cnpj)
    except CnpjNaoEncontrado:
        raise HTTPException(status_code=404, detail="CNPJ não encontrado na Receita Federal.")
    except CnpjIndisponivel:
        raise HTTPException(status_code=503,
                            detail="A consulta à Receita está fora do ar. Tente de novo em instantes.")


def _ficha(db: Session, membro: Member, lead_id: int) -> Lead:
    lead = empresa_visivel(db, membro.user_id, lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    return lead


@router.get("/lead/{lead_id}")
def da_ficha(lead_id: int, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    cnpj, origem = cartoes.cnpj_da_ficha(db, _ficha(db, membro, lead_id))
    return {"cnpj": cnpj, "origem": origem}


@router.put("/lead/{lead_id}")
@limiter.limit(LIMITE)
def ligar(request: Request, lead_id: int, body: Ligacao, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    lead = _ficha(db, membro, lead_id)
    conferir_empresa(db, membro.user_id, lead)
    cnpj = _validar(body.cnpj)
    cartao = _consultar(db, cnpj)
    cartoes.ligar(db, lead, cnpj)
    return cartao


def _ja_cadastrada(db: Session, membro: Member, cartao: dict):
    ids, dominios = cartoes.fichas_do_cnpj(db, cartao["cnpj"])
    if ids or dominios:
        achada = (db.query(Lead)
                  .filter(da_organizacao(membro.user_id),
                          Lead.id.in_(ids) | Lead.domain.in_(dominios),
                          Lead.status.notin_(HIDDEN_LEAD_STATUSES))
                  .order_by(Lead.id).all())
        for lead in achada:
            # Um vínculo trocado deixa a ficha apontando para outro CNPJ.
            if cartoes.cnpj_da_ficha(db, lead)[0] == cartao["cnpj"]:
                return lead.id
    for nome in (cartao["razao_social"], cartao["nome_fantasia"]):
        if nome and (parecida := empresa_parecida(db, membro.user_id, nome, None)):
            return parecida.id
    return None


@router.post("/{numero:path}/company", status_code=201)
@limiter.limit(LIMITE)
def criar_empresa(request: Request, response: Response, numero: str,
                  db: Session = Depends(get_db),
                  membro: Member = Depends(exigir("companies.create"))):
    cartao = _consultar(db, _validar(numero))
    # Depois da consulta, para não segurar a trava enquanto a Receita responde.
    travar_organizacao(db, membro)
    if existente := _ja_cadastrada(db, membro, cartao):
        if not db.query(Lead.id).filter(Lead.id == existente, condicao_de_empresas(membro)).first():
            raise HTTPException(status_code=409, detail=EMPRESA_DE_COLEGA)
        response.status_code = 200
        return {"id": existente, "created": False}

    nome = (cartao["nome_fantasia"] or cartao["razao_social"] or cartao["cnpj_formatado"])[:255]
    lead = nova_empresa(membro.user_id, nome, None)
    endereco = cartao["endereco"]
    cidade = (endereco["municipio"] or "").title()
    lead.location = ", ".join(filter(None, [cidade, endereco["uf"]]))[:255] or None
    lead.sector = ((cartao["atividade_principal"] or {}).get("descricao") or "")[:255] or None
    lead.phone = cartao["telefones"][0][:100] if cartao["telefones"] else None
    lead.corporate_email = (cartao["email"] or "")[:255] or None
    db.add(lead)
    db.flush()
    cartoes.ligar(db, lead, cartao["cnpj"])
    return {"id": lead.id, "created": True}


@router.get("/{numero:path}")
@limiter.limit(LIMITE)
def cartao_cnpj(request: Request, numero: str, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    return _consultar(db, _validar(numero))
