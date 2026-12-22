"""
O número do decisor serve para WhatsApp?

Ninguém de fora responde isso de graça, então o sistema aprende com a equipe:
`DecisionMaker.whatsapp` guarda o que a pessoa viu ao clicar (nulo = não se
sabe). A resposta é do número, não da pessoa: trocar o telefone a apaga.
"""
from collections import Counter
from typing import Iterable, Optional

from sqlalchemy import event
from sqlalchemy.orm import Session

from models.database import Company, Contact, DecisionMaker, Lead
from services._utils import normalize_domain
from services.phone_normalizer import normalize_input


def _numero(bruto: Optional[str]) -> Optional[str]:
    dados = normalize_input(bruto) if isinstance(bruto, str) else None
    return dados["e164"] if dados else None


@event.listens_for(DecisionMaker.phone, "set", active_history=True)
@event.listens_for(Contact.phone_e164, "set", active_history=True)
def _telefone_novo(pessoa, novo, antigo, _iniciador):
    """Vale para edição, revelação e coleta. Regravar o mesmo número não apaga nada."""
    if isinstance(antigo, str) and antigo and (_numero(novo) or novo) != (_numero(antigo) or antigo):
        pessoa.whatsapp = None


def serve_para_whatsapp(decisor: Optional[DecisionMaker]) -> bool:
    """Celular da própria pessoa que ninguém marcou como sem WhatsApp."""
    if decisor is None or not decisor.phone or decisor.whatsapp is False \
            or getattr(decisor, "phone_geral", None):
        return False
    dados = normalize_input(decisor.phone)
    return bool(dados and dados["is_mobile"])


def _dominio(lead: Lead) -> str:
    return normalize_domain(lead.domain or lead.raw_input_domain or "") or ""


def marcar_telefone_geral(db: Session, lead: Lead, decisores: Iterable[DecisionMaker]) -> None:
    marcar_em_lote(db, [(lead, decisores)])


def marcar_em_lote(db: Session, pares: Iterable[tuple[Lead, Iterable[DecisionMaker]]]) -> None:
    """
    Preenche `phone_geral` para a tela: o número é da empresa, não da pessoa.
    Conta o telefone da ficha, os que a coleta e a Receita acharam para a
    empresa e o que se repete em dois decisores ou mais.
    """
    pares = list(pares)
    dominios = {_dominio(lead) for lead, _ in pares} - {""}
    empresas = {e.domain: e for e in db.query(Company).filter(Company.domain.in_(dominios))} \
        if dominios else {}
    for lead, decisores in pares:
        gerais = {_numero(lead.phone)}
        empresa = empresas.get(_dominio(lead))
        if empresa:
            gerais.add(_numero(empresa.phone))
            gerais.update(_numero(p.get("e164") or p.get("formatted"))
                          for p in empresa.phones or [] if isinstance(p, dict))
        vezes = Counter(_numero(d.phone) for d in lead.decision_makers)
        for d in decisores:
            numero = _numero(d.phone)
            d.phone_geral = bool(numero) and (numero in gerais or vezes[numero] > 1)
