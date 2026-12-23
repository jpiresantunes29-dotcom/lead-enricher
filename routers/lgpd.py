"""
Privacidade dentro do CRM (LGPD): regras da organização, permissão de contato
por canal e pedidos do titular. O formulário público de remoção fica em
routers/privacy.py.
"""
import json
import logging
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import Contact, ContactConsent, Member, get_db, utcnow
from routers.contacts import _contato
from routers.deals import membro_atual, nomes_da_equipe, responsavel, utc_na_saida
from services import titular
from services.consentimentos import (
    NOMES_DOS_CANAIS, configuracao, consentimentos, permissoes, salvar_configuracao,
)
from services.contatos import BaseLegal, Email, opcional
from services.entrada import sem_nulo, texto
from services.permissoes import pode_mexer

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/privacy", tags=["lgpd"])

Canal = Literal["email", "whatsapp", "phone", "sms"]


# ── Entrada ──────────────────────────────────────────────────────────────────
class AceiteExigido(BaseModel):
    email: bool = False
    whatsapp: bool = False
    phone: bool = False
    sms: bool = False


class Configuracao(BaseModel):
    default_legal_basis: BaseLegal
    purpose: Annotated[str, Field(max_length=2000), AfterValidator(sem_nulo),
                       AfterValidator(str.strip)] = ""
    officer_name: Annotated[Optional[str], Field(max_length=200), opcional(texto)] = None
    officer_email: Email = None
    require_consent: AceiteExigido = AceiteExigido()


class Consentimento(BaseModel):
    channel: Canal
    #: Nulo apaga o registro: a pessoa volta a seguir a regra geral.
    status: Optional[Literal["in", "out"]]
    source: Annotated[Optional[str], Field(max_length=40), opcional(texto)] = None
    note: Annotated[Optional[str], Field(max_length=300), opcional(texto)] = None


class Consentimentos(BaseModel):
    consents: List[Consentimento] = Field(min_length=1, max_length=4)


class Confirmacao(BaseModel):
    confirm: Literal["ANONIMIZAR"]


# ── Acesso ───────────────────────────────────────────────────────────────────
def _so_admin(membro: Member = Depends(membro_atual)) -> Member:
    if membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador pode fazer isso.")
    return membro


def _travar(db: Session, contato: Contact) -> None:
    """Dois registros do mesmo canal ao mesmo tempo se enfileiram na pessoa."""
    if db.query(Contact).filter(Contact.id == contato.id).populate_existing().with_for_update(
            of=Contact).first() is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")


# ── Configuração ─────────────────────────────────────────────────────────────
@router.get("/settings")
def ler_configuracao(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Todos leem: o cadastro de pessoas começa pela base legal padrão."""
    return {**configuracao(db, membro.org_id), "can_manage": membro.role == "admin"}


@router.put("/settings")
def gravar_configuracao(body: Configuracao, db: Session = Depends(get_db),
                        membro: Member = Depends(_so_admin)):
    dados = body.model_dump()
    dados["officer_name"] = dados["officer_name"] or ""
    dados["officer_email"] = dados["officer_email"] or ""
    salva = salvar_configuracao(db, membro.org_id, dados)
    db.commit()
    return {**salva, "can_manage": True}


# ── Permissão por canal ──────────────────────────────────────────────────────
def _saida(db: Session, membro: Member, contato: Contact) -> dict:
    registros = consentimentos(db, contato.id)
    nomes = nomes_da_equipe(db, contato.org_id)
    canais = []
    for canal, (pode, motivo) in permissoes(db, contato).items():
        c = registros.get(canal)
        canais.append({
            "channel": canal, "label": NOMES_DOS_CANAIS[canal], "allowed": pode, "reason": motivo,
            "status": c.status if c else None, "source": c.source if c else None,
            "note": c.note if c else None,
            "updated_at": utc_na_saida(c.updated_at) if c else None,
            "changed_by": responsavel(nomes, c.user_id)["name"] if c and c.user_id else None})
    return {"contact_id": contato.id, "opted_out_at": utc_na_saida(contato.opted_out_at),
            "can_edit": pode_mexer(db, membro, "contacts.edit", contato.owner_id),
            "can_manage": membro.role == "admin", "channels": canais}


@router.get("/contacts/{contact_id}/consents")
def ler_consentimentos(contact_id: int, db: Session = Depends(get_db),
                       membro: Member = Depends(membro_atual)):
    return _saida(db, membro, _contato(db, membro, contact_id))


@router.put("/contacts/{contact_id}/consents")
def gravar_consentimentos(contact_id: int, body: Consentimentos, db: Session = Depends(get_db),
                          membro: Member = Depends(membro_atual)):
    """Quem vê a pessoa registra a recusa; aceite e correção são de quem pode editar."""
    if len({c.channel for c in body.consents}) != len(body.consents):
        raise HTTPException(status_code=422, detail="Envie cada canal uma vez só.")
    so_recusa = all(c.status == "out" for c in body.consents)
    contato = _contato(db, membro, contact_id, "view" if so_recusa else "edit")
    _travar(db, contato)
    registros = consentimentos(db, contato.id)
    for pedido in body.consents:
        atual = registros.get(pedido.channel)
        if pedido.status is None:
            if atual:
                db.delete(atual)
            continue
        if atual is None:
            atual = ContactConsent(org_id=contato.org_id, contact_id=contato.id,
                                   channel=pedido.channel)
            db.add(atual)
        atual.status, atual.note = pedido.status, pedido.note
        atual.source = pedido.source or "manual"
        atual.user_id, atual.updated_at = membro.user_id, utcnow()
    db.commit()
    return _saida(db, membro, contato)


# ── Pedidos do titular ───────────────────────────────────────────────────────
@router.get("/contacts/{contact_id}/export")
@limiter.limit("10/minute")
def exportar_dados(request: Request, contact_id: int, db: Session = Depends(get_db),
                   membro: Member = Depends(_so_admin)):
    dados = titular.exportar(db, membro, _contato(db, membro, contact_id))
    return Response(
        json.dumps(dados, ensure_ascii=False, indent=2, default=str).encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="dados-da-pessoa-{contact_id}.json"',
                 "Cache-Control": "no-store"})


@router.get("/contacts/{contact_id}/anonymize")
def previa_da_anonimizacao(contact_id: int, db: Session = Depends(get_db),
                           membro: Member = Depends(_so_admin)):
    return titular.previa(db, membro, _contato(db, membro, contact_id))


@router.post("/contacts/{contact_id}/anonymize")
@limiter.limit("10/minute")
def anonimizar(request: Request, contact_id: int, body: Confirmacao,
               db: Session = Depends(get_db), membro: Member = Depends(_so_admin)):
    contato = _contato(db, membro, contact_id)
    _travar(db, contato)
    if titular.ja_anonimizado(contato):
        raise HTTPException(status_code=409, detail="Esta pessoa já foi anonimizada.")
    feito = titular.anonimizar(db, membro, contato)
    db.commit()
    logger.info("Pessoa anonimizada user=%s contato=%s", membro.user_id, contact_id)
    return {"id": contact_id, "counts": feito}
