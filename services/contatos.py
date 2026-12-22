"""Contatos (pessoas): validação, bloqueio por LGPD, cadastro e aviso de duplicado."""
import re
import unicodedata
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session

from models.database import Contact, Member
from services.entrada import texto
from services.people import optout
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


def opcional(limpar):
    return AfterValidator(lambda v: limpar(v.strip()) if v and v.strip() else None)


# ── Cadastro ─────────────────────────────────────────────────────────────────
Nome = Annotated[str, Field(max_length=200), AfterValidator(texto)]
Origem = Annotated[str, Field(max_length=60), AfterValidator(texto)]
BaseLegal = Literal["consent", "legitimate_interest"]
Email = Annotated[Optional[str], Field(max_length=254), opcional(validar_email)]
Telefone = Annotated[Optional[str], Field(max_length=40), opcional(validar_telefone)]
Cpf = Annotated[Optional[str], Field(max_length=20), opcional(validar_cpf)]
Cargo = Annotated[Optional[str], Field(max_length=120), opcional(texto)]


class DadosDoContato(BaseModel):
    name: Nome
    email: Email = None
    phone: Telefone = None
    cpf: Cpf = None
    job_title: Cargo = None
    source: Origem = "manual"
    legal_basis: BaseLegal = "legitimate_interest"


AVISO_BLOQUEIO = "Este e-mail ou telefone está bloqueado por um pedido de remoção."


def esta_bloqueado(db: Session, email: Optional[str], phone: Optional[str]) -> bool:
    return bool((email and optout.is_blocked(db, "email", email))
                or (phone and optout.is_blocked(db, "phone", phone)))


def novo_contato(membro: Member, dados: DadosDoContato, lead_id: Optional[int]) -> Contact:
    campos = dados.model_dump(include=set(DadosDoContato.model_fields))
    return Contact(org_id=membro.org_id, owner_id=membro.user_id, lead_id=lead_id,
                   phone_e164=campos.pop("phone"), **campos)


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


def nome_comparavel(valor):
    sem_acento = unicodedata.normalize("NFKD", _texto(valor))
    return "".join(c for c in sem_acento if not unicodedata.combining(c))


def chaves_de_duplicado(dados: dict) -> set:
    """Dois cadastros são parecidos quando têm ao menos uma chave em comum."""
    chaves = (
        ("cpf", _digitos),
        ("email", _texto),
        ("phone", _telefone),
        ("name", nome_comparavel),
    )
    return {(campo, valor) for campo, limpar in chaves if (valor := limpar(dados.get(campo)))}


def mesmo_contato(novo: dict, existente: dict) -> bool:
    return bool(chaves_de_duplicado(novo) & chaves_de_duplicado(existente))


def buscar_duplicado(db: Session, org_id: str, novo: dict) -> Optional[Row]:
    linhas = (db.query(Contact.id, Contact.name, Contact.email,
                       Contact.phone_e164.label("phone"), Contact.cpf)
              .filter(Contact.org_id == org_id)
              .order_by(Contact.id.desc())
              .yield_per(1000))
    return next((c for c in linhas if mesmo_contato(novo, c._asdict())), None)
