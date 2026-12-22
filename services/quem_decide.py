"""
Com quem falar na empresa: o CEO ou, na falta dele, quem manda mais.

O telefone da empresa costuma ser a recepção. A ficha mostra primeiro a pessoa
que decide e deixa o número geral em segundo plano.
"""
import re
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from models.database import Company, DecisionMaker, Lead
from models.schemas import DecisionMakerOut
from services._utils import normalize_domain
from services.people.identity import SENIORITY_RANK, strip_accents, title_seniority
from services.providers.cnpj_receita import decision_makers_from_qsa
from services.whatsapp_decisor import marcar_telefone_geral

_APOIO = re.compile(r"\b(assist|secretari|estagi|vice)")
_COMANDA = re.compile(r"\bceo\b|chief executive|diretora?[ -]*(presidente|geral|executiv)|\bpresidente\b")
_DONO = re.compile(r"\b(dono|dona|owner|proprietari|fundador|founder|co-?founder|socio|socia)")


def nivel(cargo: Optional[str]) -> int:
    """Menor manda mais: 0 é CEO ou presidente, 1 é dono ou sócio."""
    texto = strip_accents(cargo or "").lower()
    if not _APOIO.search(texto):
        if _COMANDA.search(texto):
            return 0
        if _DONO.search(texto):
            return 1
        return SENIORITY_RANK.get(title_seniority(cargo or ""), 9) + 1
    return SENIORITY_RANK["vp"] + 1 if re.search(r"\bvice", texto) else 10


def _cargo(d: DecisionMaker) -> Optional[str]:
    return d.title_found or d.title_searched


def escolher(decisores: Iterable[DecisionMaker]) -> Optional[DecisionMaker]:
    """A escolha da equipe vale mais que o cargo; no empate, quem já tem telefone próprio."""
    return min(decisores, default=None, key=lambda d: (
        not d.is_primary, nivel(_cargo(d)), not d.phone or bool(getattr(d, "phone_geral", None)),
        d.id or 0))


def da_ficha(db: Session, lead: Lead) -> dict:
    decisores = [d for d in lead.decision_makers if d.name]
    marcar_telefone_geral(db, lead, decisores)
    pessoa = escolher(decisores)

    # Sócio no cadastro da Receita vale mais que um contato que não manda.
    socio = None
    if pessoa is None or (not pessoa.is_primary and nivel(_cargo(pessoa)) > 1):
        dominio = normalize_domain(lead.domain or lead.raw_input_domain or "")
        empresa = db.query(Company).filter(Company.domain == dominio).first() if dominio else None
        socios = decision_makers_from_qsa(empresa.cnpj_data) if empresa and empresa.cnpj_data else []
        socio = next(({"name": s["name"], "title": s.get("title")} for s in socios if s.get("name")),
                     None)
    return {
        "pessoa": None if socio else (
            DecisionMakerOut.model_validate(pessoa).model_dump(mode="json") if pessoa else None),
        "cargo": None if socio or pessoa is None else _cargo(pessoa),
        "socio": socio,
    }
