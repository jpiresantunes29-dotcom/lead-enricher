"""Empresa cadastrada à mão, sem passar pela análise do site."""
from typing import Optional

from sqlalchemy.engine import Row
from sqlalchemy.orm import Session

from models.database import HIDDEN_LEAD_STATUSES, Lead
from services._utils import normalize_domain
from services.contatos import nome_comparavel
from services.importer import looks_like_domain


def validar_site(valor: str) -> str:
    dominio = normalize_domain(valor)
    if not looks_like_domain(dominio) or len(dominio) > 253:
        raise ValueError("site inválido. Use o formato empresa.com.br")
    return dominio


def empresa_parecida(db: Session, user_id: str, nome: str, dominio: Optional[str]) -> Optional[Row]:
    """Mesmo site ou mesmo nome, sem ligar para acento e maiúscula."""
    linhas = (db.query(Lead.id, Lead.company_name, Lead.domain)
              .filter(Lead.user_id == user_id, Lead.status.notin_(HIDDEN_LEAD_STATUSES))
              .order_by(Lead.id.desc()).yield_per(1000))
    alvo = nome_comparavel(nome)
    return next((e for e in linhas if (dominio and e.domain == dominio)
                 or nome_comparavel(e.company_name) == alvo), None)


def nova_empresa(user_id: str, nome: str, dominio: Optional[str]) -> Lead:
    # "imported" é a ficha que ainda não foi analisada; dá para analisar depois.
    return Lead(user_id=user_id, company_name=nome, raw_input_domain=dominio or nome,
                domain=dominio, website=f"https://{dominio}" if dominio else None,
                status="imported", stage="novo")
