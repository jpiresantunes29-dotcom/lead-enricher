"""Contatos (pessoas): validação dos dados e aviso de duplicado."""
import re
import unicodedata
from typing import Optional

from sqlalchemy.engine import Row
from sqlalchemy.orm import Session

from models.database import Contact
from services.phone_normalizer import normalize_input

_EMAIL = re.compile(
    r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)


# ── Validação ────────────────────────────────────────────────────────────────
def validar_cpf(valor: str) -> str:
    cpf = re.sub(r"[.\-\s]", "", valor)
    if not re.fullmatch(r"[0-9]{11}", cpf) or len(set(cpf)) == 1:
        raise ValueError("CPF inválido")
    for tamanho in (9, 10):
        soma = sum(int(d) * peso for d, peso in zip(cpf, range(tamanho + 1, 1, -1)))
        if soma * 10 % 11 % 10 != int(cpf[tamanho]):
            raise ValueError("CPF inválido")
    return cpf


def validar_email(valor: str) -> str:
    email = valor.strip().lower()
    if not _EMAIL.fullmatch(email):
        raise ValueError("e-mail inválido")
    return email


def validar_telefone(valor: str) -> str:
    numero = normalize_input(valor) if re.fullmatch(r"[0-9\s()+.\-/]+", valor) else None
    if numero is None:
        raise ValueError("telefone inválido (informe o DDD)")
    return numero["e164"]


# ── Duplicado ────────────────────────────────────────────────────────────────
def _digitos(valor):
    return "".join(c for c in (valor or "") if c.isdigit())


def _texto(valor):
    return " ".join((valor or "").lower().split())


def _telefone(valor):
    numero = _digitos(valor).lstrip("0")
    if len(numero) > 11 and numero.startswith("55"):
        return numero[2:]
    return numero


def _nome(valor):
    sem_acento = unicodedata.normalize("NFKD", _texto(valor))
    return "".join(c for c in sem_acento if not unicodedata.combining(c))


def mesmo_contato(novo: dict, existente: dict) -> bool:
    chaves = (
        ("cpf", _digitos),
        ("email", _texto),
        ("phone", _telefone),
        ("name", _nome),
    )
    for campo, limpar in chaves:
        valor = limpar(novo.get(campo))
        if valor and valor == limpar(existente.get(campo)):
            return True
    return False


def buscar_duplicado(db: Session, org_id: str, novo: dict) -> Optional[Row]:
    linhas = (db.query(Contact.id, Contact.name, Contact.email,
                       Contact.phone_e164.label("phone"), Contact.cpf)
              .filter(Contact.org_id == org_id)
              .order_by(Contact.id.desc())
              .yield_per(1000))
    return next((c for c in linhas if mesmo_contato(novo, c._asdict())), None)
