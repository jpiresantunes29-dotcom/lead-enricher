"""
Privacidade (LGPD): configuração da organização e permissão por canal.

`pode_contatar` é o único lugar que decide se dá para falar com uma pessoa.
Quem envia por qualquer canal pergunta aqui antes.
"""
from datetime import UTC
from typing import Dict, Iterable, Optional, Tuple

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from models.database import Contact, ContactConsent, Org
from services.people import optout

CANAIS = ("email", "whatsapp", "phone", "sms")
NOMES_DOS_CANAIS = {"email": "e-mail", "whatsapp": "WhatsApp", "phone": "ligação", "sms": "SMS"}
CHAVE = "privacy"
PADRAO = {"default_legal_basis": "legitimate_interest", "purpose": "", "officer_name": "",
          "officer_email": "", "require_consent": {canal: False for canal in CANAIS}}


# ── Configuração ─────────────────────────────────────────────────────────────
def configuracao(db: Session, org_id: str) -> dict:
    org = db.get(Org, org_id)
    salva = ((org.settings if org else None) or {}).get(CHAVE) or {}
    exigidos = salva.get("require_consent") or {}
    return {**PADRAO, **{k: v for k, v in salva.items() if k in PADRAO},
            "require_consent": {canal: exigidos.get(canal) is True for canal in CANAIS}}


def salvar_configuracao(db: Session, org_id: str, dados: dict) -> dict:
    """Troca só a parte de privacidade; as outras configurações ficam. Não commita."""
    org = (db.query(Org).filter(Org.id == org_id).populate_existing().with_for_update(key_share=True).one())
    org.settings = {**(org.settings or {}), CHAVE: {k: dados[k] for k in PADRAO}}
    db.flush()
    return configuracao(db, org_id)


def base_padrao(db: Session, org_id: str) -> str:
    """Base legal de quem é cadastrado sem que alguém escolha uma."""
    return configuracao(db, org_id)["default_legal_basis"]


# ── Permissão ────────────────────────────────────────────────────────────────
def consentimentos(db: Session, contact_id: int) -> Dict[str, ContactConsent]:
    return {c.channel: c for c in db.query(ContactConsent).filter(
        ContactConsent.contact_id == contact_id)}


def _saiu(db: Session, contact: Contact, tipo: str, valor: Optional[str],
          registro: Optional[ContactConsent]) -> bool:
    """A saída vale mesmo se a pessoa for cadastrada de novo; um aceite posterior a desfaz."""
    saiu = valor and optout.saiu_da_organizacao(db, contact.org_id, valor, tipo)
    if not saiu:
        return False
    if registro is None or registro.updated_at is None:
        return True
    aceite = registro.updated_at
    return (aceite if aceite.tzinfo else aceite.replace(tzinfo=UTC)) <= saiu


def _decidir(db: Session, contact: Contact, canal: str, registro: Optional[ContactConsent],
             exigidos: dict) -> Tuple[bool, str]:
    nome = NOMES_DOS_CANAIS[canal]
    if contact.opted_out_at is not None:
        return False, "Esta pessoa pediu para não receber contato."
    if registro is not None and registro.status == "out":
        return False, f"Esta pessoa não autorizou contato por {nome}."
    tipo, valor = (("email", contact.email) if canal == "email"
                   else ("phone", contact.phone_e164))
    if valor and optout.is_blocked(db, tipo, valor):
        return False, "Este e-mail ou telefone está bloqueado por um pedido de remoção."
    if _saiu(db, contact, tipo, valor, registro):
        return False, ("Esta pessoa se descadastrou dos e-mails da sua empresa." if canal == "email"
                       else "Este telefone pediu para não receber contato da sua empresa.")
    if registro is None and exigidos[canal]:
        return False, f"Falta registrar o aceite desta pessoa para contato por {nome}."
    return True, ""


def pode_contatar(db: Session, contact: Contact, canal: str) -> Tuple[bool, str]:
    """(pode, motivo). O motivo vem pronto para a tela e é vazio quando pode."""
    if canal not in CANAIS:
        raise ValueError(f"canal desconhecido: {canal}")
    return _decidir(db, contact, canal, consentimentos(db, contact.id).get(canal),
                    configuracao(db, contact.org_id)["require_consent"])


def permissoes(db: Session, contact: Contact) -> Dict[str, Tuple[bool, str]]:
    """`pode_contatar` de todos os canais, com uma leitura só dos registros."""
    registros = consentimentos(db, contact.id)
    exigidos = configuracao(db, contact.org_id)["require_consent"]
    return {canal: _decidir(db, contact, canal, registros.get(canal), exigidos)
            for canal in CANAIS}


def guardar_recusas(db: Session, contatos: Iterable[Contact]) -> None:
    """
    Antes de excluir: a recusa mora no cadastro, mas vale para o e-mail e o
    telefone, que continuam nas conversas e podem ser cadastrados de novo. Não commita.
    """
    contatos = list(contatos)
    recusados = {(c, canal) for c, canal in db.query(
        ContactConsent.contact_id, ContactConsent.channel).filter(
        ContactConsent.contact_id.in_([c.id for c in contatos]), ContactConsent.status == "out")}
    for c in contatos:
        for tipo, canal, valor in (("email", "email", c.email), ("phone", "whatsapp", c.phone_e164)):
            if valor and (c.opted_out_at is not None or (c.id, canal) in recusados):
                optout.sair_da_organizacao(db, c.org_id, valor, tipo)


def telefone_recusado(db: Session, org_id: Optional[str], telefone: str, respondendo: bool) -> bool:
    """
    Alguma pessoa da equipe com este telefone recusou WhatsApp? Quem escreveu
    primeiro pode ser respondido sem aceite registrado, mas nunca após recusar.
    """
    if not org_id or not telefone:
        return False
    exigidos = (PADRAO if respondendo else configuracao(db, org_id))["require_consent"]
    pessoas = db.query(Contact).filter(
        Contact.org_id == org_id, Contact.phone_e164 == telefone).all()
    if not pessoas:
        return optout.saiu_da_organizacao(db, org_id, telefone, "phone") is not None
    return any(not _decidir(db, p, "whatsapp", consentimentos(db, p.id).get("whatsapp"),
                            exigidos)[0] for p in pessoas)


def email_recusado(db: Session, org_id: str, email: str) -> bool:
    """A mesma pessoa pode ter dois cadastros: a recusa em um vale para o endereço."""
    return db.query(Contact.id).outerjoin(ContactConsent, and_(
        ContactConsent.contact_id == Contact.id, ContactConsent.channel == "email")).filter(
        Contact.org_id == org_id, Contact.email == email.strip().lower(),
        or_(Contact.opted_out_at.isnot(None), ContactConsent.status == "out")).first() is not None
