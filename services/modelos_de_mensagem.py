"""Modelos de mensagem: variáveis {{...}}, preenchimento e bloqueio de quem pediu para sair."""
import re
from typing import Optional

from sqlalchemy.orm import Session

from models.database import (RELATIONSHIP_DO_NOT_CONTACT, Contact, Deal, Member)
from services.consentimentos import email_recusado, pode_contatar, telefone_recusado
from services.contatos import esta_bloqueado
from services.equipe import nome_do_membro

VARIAVEIS = ("nome", "primeiro_nome", "empresa", "cargo", "negocio", "valor", "meu_nome")
LIMITE_DE_MODELOS = 200
TAMANHO_DO_CORPO = {"email": 10000, "whatsapp": 4096}

AVISO_BLOQUEADO = "Este contato pediu para não receber mensagens."

_VARIAVEL = re.compile(r"\{\{([^{}]*)\}\}")


# ── Variáveis ────────────────────────────────────────────────────────────────
def exigir_variaveis_conhecidas(texto: str) -> str:
    """Recusa variável desconhecida ou pela metade, dizendo qual."""
    desconhecidas = dict.fromkeys(
        m.group(0) for m in _VARIAVEL.finditer(texto) if m.group(1).strip() not in VARIAVEIS)
    if desconhecidas:
        raise ValueError("variável desconhecida: " + ", ".join(list(desconhecidas)[:5])[:200])
    resto = _VARIAVEL.sub("", texto)
    if "{{" in resto or "}}" in resto:
        raise ValueError("há uma variável incompleta: confira as chaves {{ }}")
    return texto


def preencher(texto: str, valores: dict) -> tuple[str, list]:
    """Troca simples, em uma passada: o que vem do cadastro nunca é reinterpretado."""
    vazias = {}

    def trocar(m):
        nome = m.group(1).strip()
        if nome not in VARIAVEIS:
            return m.group(0)
        valor = valores.get(nome) or ""
        if not valor:
            vazias[nome] = True
        return valor

    return _VARIAVEL.sub(trocar, texto), list(vazias)


# ── Dados ────────────────────────────────────────────────────────────────────
def dinheiro(centavos: int, moeda: str = "BRL") -> str:
    inteiro, resto = divmod(abs(centavos), 100)
    milhares = f"{inteiro:,}".replace(",", ".")
    simbolo = "R$" if moeda == "BRL" else moeda
    return f"{'-' if centavos < 0 else ''}{simbolo} {milhares},{resto:02d}"


def bloqueado(db: Session, contato: Optional[Contact]) -> bool:
    if contato is None:
        return False
    if contato.opted_out_at is not None:
        return True
    if contato.lead and contato.lead.relationship == RELATIONSHIP_DO_NOT_CONTACT:
        return True
    return esta_bloqueado(db, contato.email, contato.phone_e164)


def impedimento(db: Session, contato: Optional[Contact], canal: str) -> Optional[str]:
    """Por que esta pessoa não pode receber mensagem por este canal, ou None."""
    if contato is None:
        return None
    if bloqueado(db, contato):
        return AVISO_BLOQUEADO
    pode, motivo = pode_contatar(db, contato, canal)
    if not pode:
        return motivo
    # A recusa pode estar em outro cadastro com o mesmo e-mail ou telefone.
    if canal == "email":
        recusou = contato.email and email_recusado(db, contato.org_id, contato.email)
    else:
        recusou = contato.phone_e164 and telefone_recusado(
            db, contato.org_id, contato.phone_e164, respondendo=False)
    return AVISO_BLOQUEADO if recusou else None


def valores_de(membro: Member, contato: Optional[Contact], negocio: Optional[Deal]) -> dict:
    nome = " ".join((contato.name or "").split()) if contato else ""
    lead = (contato.lead if contato else None) or (negocio.lead if negocio else None)
    empresa = (lead.company_name or lead.domain) if lead else ""
    return {
        "nome": nome,
        "primeiro_nome": nome.split()[0] if nome else "",
        "empresa": " ".join((empresa or "").split()),
        "cargo": (contato.job_title if contato else "") or "",
        "negocio": negocio.title if negocio else "",
        # Zero é negócio sem valor informado: não vira "R$ 0,00" na mensagem.
        "valor": dinheiro(negocio.value_cents, negocio.currency)
        if negocio and negocio.value_cents else "",
        "meu_nome": nome_do_membro(membro),
    }
