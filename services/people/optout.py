"""
LGPD — bloqueio permanente de contatos (art. 18: oposição e eliminação).

Guardamos apenas o SHA-256 do valor normalizado: o pedido de remoção não pode
virar mais uma base de dados pessoais. Para checar, hasheamos de novo e
comparamos — o valor original nunca é persistido.

O bloqueio é verificado em DOIS pontos:
  - antes de revelar qualquer contato (não entrega)
  - antes de gravar (não reentra na base por outra fonte)

Dois caminhos de entrada, com exigências diferentes:
  - `register()`  — bloqueio imediato, para origem já rastreável (usuário
                    autenticado reportando dado errado pela extensão)
  - `create_request()` + `confirm_request()` — formulário público: o pedido
                    fica pendente até o titular abrir o link enviado por
                    e-mail. Só bloqueio CONFIRMADO tem efeito.
"""
import hashlib
import re
import secrets
from datetime import timedelta, UTC
from typing import Iterable, List, Optional, Tuple

from sqlalchemy import String, cast, null
from sqlalchemy.orm import Session

from models.database import OptOut, utcnow
from services.phone_normalizer import normalize_input

KINDS = ("email", "phone", "linkedin")

STATUS_PENDING = "pending"
STATUS_CONFIRMED = "confirmed"

# Janela do link de confirmação. Curta o bastante para um link vazado não
# valer nada amanhã, longa o bastante para caber num "vi o e-mail à noite".
TOKEN_TTL_HOURS = 24


def normalize(kind: str, value: str) -> Optional[str]:
    """Forma canônica antes do hash — sem isso o bloqueio vaza por formatação."""
    if not value:
        return None
    value = value.strip().lower()
    if kind == "email":
        return value if "@" in value else None
    if kind == "phone":
        # Sem o +55 o número digitado à mão não bateria com o que está no cadastro.
        if numero := normalize_input(value):
            return numero["e164"]
        digits = re.sub(r"\D", "", value)
        return f"+{digits}" if digits else None
    if kind == "linkedin":
        m = re.search(r"linkedin\.com/in/([a-z0-9\-._%]+)", value)
        slug = m.group(1) if m else value.split("/")[-1]
        return slug.strip() or None
    return None


def hash_value(kind: str, value: str) -> Optional[str]:
    canonical = normalize(kind, value)
    if not canonical:
        return None
    return hashlib.sha256(f"{kind}:{canonical}".encode("utf-8")).hexdigest()


def _hashes(kind: str, value: str) -> List[str]:
    """O hash de hoje e, para telefone do Brasil, o de pedidos antigos gravados sem o 55."""
    canonical = normalize(kind, value)
    if not canonical:
        return []
    formas = [canonical]
    if kind == "phone" and canonical.startswith("+55"):
        formas.append(f"+{canonical[3:]}")
    return [hashlib.sha256(f"{kind}:{f}".encode("utf-8")).hexdigest() for f in formas]


def register(db: Session, kind: str, value: str, reason: Optional[str] = None,
             source: str = "interno") -> bool:
    """
    Registra um bloqueio JÁ CONFIRMADO. Idempotente. Não commita.

    Para o formulário público use `create_request()`: lá a titularidade ainda
    precisa ser provada.
    """
    if kind not in KINDS:
        return False
    digest = hash_value(kind, value)
    if not digest:
        return False
    row = db.query(OptOut).filter(OptOut.value_hash == digest).first()
    if row:
        # Pedido pendente que chega por caminho confiável vira confirmado.
        if row.status != STATUS_CONFIRMED:
            row.status = STATUS_CONFIRMED
            row.confirmed_at = utcnow()
            row.token_hash = None
        return True
    db.add(OptOut(
        kind=kind,
        value_hash=digest,
        reason=(reason or "")[:500],
        status=STATUS_CONFIRMED,
        confirmed_at=utcnow(),
        source=source,
    ))
    return True


def create_request(db: Session, kind: str, value: str, contact_email: str,
                   reason: Optional[str] = None,
                   source: str = "form_publico") -> Optional[str]:
    """
    Abre um pedido de remoção pendente e devolve o token do link de
    confirmação (em claro — só aqui; no banco fica o hash).

    Enquanto não for confirmado, o pedido NÃO bloqueia nem apaga nada: sem
    isso, qualquer um esvaziaria a base alheia mandando formulário.
    """
    if kind not in KINDS:
        return None
    digest = hash_value(kind, value)
    if not digest:
        return None

    token = secrets.token_urlsafe(32)
    row = db.query(OptOut).filter(OptOut.value_hash == digest).first()
    if row and row.status == STATUS_CONFIRMED:
        return None  # já bloqueado: nada a confirmar

    if not row:
        row = OptOut(kind=kind, value_hash=digest)
        db.add(row)

    row.status = STATUS_PENDING
    row.reason = (reason or "")[:500]
    row.source = source
    row.token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row.token_expires_at = utcnow() + timedelta(hours=TOKEN_TTL_HOURS)
    row.requested_by_hash = hash_value("email", contact_email) if contact_email else None
    # Guardado só até a confirmação: a purga apaga registros que casam pelo
    # valor, e o hash é via de mão única.
    row.pending_value = (normalize(kind, value) or "")[:320]
    return token


def confirm_request(db: Session, token: str) -> Optional[Tuple[str, int]]:
    """
    Confirma um pedido pelo token do link e executa a remoção.

    Devolve (kind, registros_removidos) ou None quando o token é inválido, já
    usado ou expirado. Não commita.
    """
    if not token:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = db.query(OptOut).filter(OptOut.token_hash == digest).first()
    if not row:
        return None

    expires = row.token_expires_at
    if expires is not None:
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if expires < utcnow():
            return None

    value = row.pending_value or ""
    row.status = STATUS_CONFIRMED
    row.confirmed_at = utcnow()
    row.token_hash = None          # link de uso único
    row.token_expires_at = None

    removed = purge(db, row.kind, value) if value else 0
    # O link só prova a posse do e-mail que o recebeu. Sem esta conferência,
    # qualquer pessoa apagaria do cadastro das empresas o contato de outra.
    if row.kind == "email" and row.requested_by_hash == row.value_hash:
        removed += _limpar_contatos(db, value)
    # A partir daqui só o hash permanece — o dado em claro cumpriu seu papel.
    row.pending_value = None
    return row.kind, removed


def is_blocked(db: Session, kind: str, value: str) -> bool:
    digests = _hashes(kind, value)
    if not digests:
        return False
    return (
        db.query(OptOut.id)
        .filter(OptOut.value_hash.in_(digests), OptOut.status == STATUS_CONFIRMED)
        .first()
        is not None
    )


def blocked_hashes(db: Session, pairs: Iterable[tuple]) -> set:
    """
    Consulta em lote. `pairs` = [(kind, value), ...] → set dos `hash_value` bloqueados.
    Uma query só, para não multiplicar round-trips durante um reveal.
    """
    digests: dict = {}
    for kind, value in pairs:
        formas = _hashes(kind, value)
        for forma in formas:
            digests.setdefault(forma, set()).add(formas[0])
    if not digests:
        return set()
    rows = db.query(OptOut.value_hash).filter(
        OptOut.value_hash.in_(list(digests)), OptOut.status == STATUS_CONFIRMED).all()
    return {atual for (achado,) in rows for atual in digests[achado]}


def purge(db: Session, kind: str, value: str) -> int:
    """
    Apaga fisicamente o contato bloqueado das tabelas de pessoas.
    O bloqueio por hash impede a reentrada por outra fonte. Não commita.
    Devolve quantos registros foram removidos.
    """
    from models.database import Booking, Person, PersonEmail, PersonPhone, Reveal

    canonical = normalize(kind, value)
    if not canonical:
        return 0

    removed = 0
    if kind == "email":
        removed = db.query(PersonEmail).filter(
            PersonEmail.email == canonical
        ).delete(synchronize_session=False)
        removed += db.query(Booking).filter(
            Booking.email == canonical).delete(synchronize_session=False)
    elif kind == "phone":
        removed = db.query(PersonPhone).filter(
            PersonPhone.e164 == canonical
        ).delete(synchronize_session=False)
        removed += db.query(Booking).filter(
            Booking.phone == canonical).delete(synchronize_session=False)
    elif kind == "linkedin":
        person = db.query(Person).filter(Person.linkedin_slug == canonical).first()
        if person:
            removed += db.query(PersonEmail).filter(
                PersonEmail.person_id == person.id
            ).delete(synchronize_session=False)
            removed += db.query(PersonPhone).filter(
                PersonPhone.person_id == person.id
            ).delete(synchronize_session=False)
    if kind in ("email", "phone", "linkedin"):
        # O contato pago guarda o perfil do LinkedIn dentro do próprio dado.
        trecho = f'"linkedin_slug": "{canonical}"' if kind == "linkedin" else canonical
        removed += db.query(Reveal).filter(
            cast(Reveal.contacts, String).contains(trecho, autoescape=True)
        ).update({Reveal.contacts: null()}, synchronize_session=False)
    if kind == "linkedin" and person:
        removed += db.query(Reveal).filter(
            Reveal.person_id == person.id, Reveal.contacts.isnot(None)
        ).update({Reveal.contacts: null()}, synchronize_session=False)
    return removed


def _limpar_contatos(db: Session, email: str) -> int:
    """Tira o e-mail do cadastro de clientes e marca o descadastro."""
    from models.database import Contact

    return db.query(Contact).filter(Contact.email == normalize("email", email)).update(
        {Contact.email: None, Contact.opted_out_at: utcnow()}, synchronize_session=False)


def filter_contacts(db: Session, emails: List[str], phones: List[str],
                    linkedin: Optional[str] = None) -> dict:
    """
    Aplica o bloqueio a um conjunto de contatos.
    Retorna {emails, phones, person_blocked} — person_blocked quando a própria
    pessoa (perfil do LinkedIn) pediu remoção: nada dela pode ser entregue.
    """
    pairs = [("email", e) for e in emails] + [("phone", p) for p in phones]
    if linkedin:
        pairs.append(("linkedin", linkedin))
    blocked = blocked_hashes(db, pairs)

    if linkedin and hash_value("linkedin", linkedin) in blocked:
        return {"emails": [], "phones": [], "person_blocked": True}

    return {
        "emails": [e for e in emails if hash_value("email", e) not in blocked],
        "phones": [p for p in phones if hash_value("phone", p) not in blocked],
        "person_blocked": False,
    }


# ── Saída de uma organização só ────────────────────────────────
def _hash_da_organizacao(org_id: str, valor: str, tipo: str) -> Optional[str]:
    canonical = normalize(tipo, valor)
    if not canonical:
        return None
    return hashlib.sha256(f"{tipo}_org:{org_id}:{canonical}".encode("utf-8")).hexdigest()


def sair_da_organizacao(db: Session, org_id: str, valor: str, tipo: str = "email") -> None:
    """
    A pessoa não quer mais contato desta organização por este e-mail ou
    telefone; as outras não são afetadas. Fica por hash para valer mesmo que o cadastro dela seja apagado e
    criado de novo. Não commita.
    """
    digest = _hash_da_organizacao(org_id, valor, tipo)
    if not digest:
        return
    row = db.query(OptOut).filter(OptOut.value_hash == digest).first()
    if row is None:
        db.add(OptOut(kind=f"{tipo}_org", value_hash=digest, status=STATUS_CONFIRMED,
                      confirmed_at=utcnow(),
                      source="link_do_email" if tipo == "email" else "interno"))
    else:
        row.confirmed_at = utcnow()


def saiu_da_organizacao(db: Session, org_id: str, valor: str, tipo: str = "email"):
    """Quando a pessoa saiu, ou None."""
    digest = _hash_da_organizacao(org_id, valor, tipo)
    quando = digest and db.query(OptOut.confirmed_at).filter(OptOut.value_hash == digest).scalar()
    if quando and quando.tzinfo is None:
        quando = quando.replace(tzinfo=UTC)
    return quando or None
