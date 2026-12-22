"""Contatos (pessoas) da organização: lista, cadastro, edição e descadastro."""
import re
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from models.database import Contact, Deal, Lead, Member, get_db, utcnow
from routers.deals import membro_atual, sem_nulo, travar_organizacao, utc_na_saida
from services.contatos import buscar_duplicado, validar_cpf, validar_email, validar_telefone
from services.people import optout

router = APIRouter(prefix="/api/contacts", tags=["contacts"])

OBRIGATORIOS = ("name", "source", "legal_basis")


# ── Entrada ──────────────────────────────────────────────────────────────────
def _texto(valor: str) -> str:
    valor = " ".join(sem_nulo(valor).split())
    if not valor:
        raise ValueError("não pode ficar em branco")
    return valor


def _opcional(limpar):
    return AfterValidator(lambda v: limpar(v.strip()) if v and v.strip() else None)


Nome = Annotated[str, Field(max_length=200), AfterValidator(_texto)]
Origem = Annotated[str, Field(max_length=60), AfterValidator(_texto)]
BaseLegal = Literal["consent", "legitimate_interest"]
Email = Annotated[Optional[str], Field(max_length=254), _opcional(validar_email)]
Telefone = Annotated[Optional[str], Field(max_length=40), _opcional(validar_telefone)]
Cpf = Annotated[Optional[str], Field(max_length=20), _opcional(validar_cpf)]
Cargo = Annotated[Optional[str], Field(max_length=120), _opcional(_texto)]


class ContactCreate(BaseModel):
    name: Nome
    email: Email = None
    phone: Telefone = None
    cpf: Cpf = None
    job_title: Cargo = None
    lead_id: Optional[int] = None
    source: Origem = "manual"
    legal_basis: BaseLegal = "legitimate_interest"
    allow_duplicate: bool = False


class ContactUpdate(BaseModel):
    name: Optional[Nome] = None
    email: Email = None
    phone: Telefone = None
    cpf: Cpf = None
    job_title: Cargo = None
    lead_id: Optional[int] = None
    source: Optional[Origem] = None
    legal_basis: Optional[BaseLegal] = None


# ── Acesso ───────────────────────────────────────────────────────────────────
def _pode_editar(membro: Member, contato: Contact) -> bool:
    return membro.role == "admin" or contato.owner_id == membro.user_id


def _contato(db: Session, membro: Member, contact_id: int, editar: bool = False) -> Contact:
    consulta = db.query(Contact).filter(Contact.id == contact_id, Contact.org_id == membro.org_id)
    if editar:
        consulta = consulta.with_for_update()
    contato = consulta.first()
    if contato is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    if editar and not _pode_editar(membro, contato):
        raise HTTPException(status_code=403, detail="Só o responsável pode alterar esta pessoa.")
    return contato


def _exigir_empresa(db: Session, membro: Member, lead_id: Optional[int]) -> None:
    if lead_id is not None and not db.query(Lead.id).filter(
        Lead.id == lead_id, Lead.user_id == membro.user_id
    ).first():
        raise HTTPException(status_code=422, detail="Empresa não encontrada.")


def _exigir_sem_bloqueio(db: Session, email: Optional[str], phone: Optional[str]) -> None:
    if (email and optout.is_blocked(db, "email", email)) or (
            phone and optout.is_blocked(db, "phone", phone)):
        raise HTTPException(status_code=422, detail=(
            "Este e-mail ou telefone está bloqueado por um pedido de remoção."))


# ── Saída ────────────────────────────────────────────────────────────────────
def _saida(c: Contact) -> dict:
    return {
        "id": c.id, "name": c.name, "email": c.email, "phone": c.phone_e164, "cpf": c.cpf,
        "job_title": c.job_title, "source": c.source, "legal_basis": c.legal_basis,
        "owner_id": c.owner_id, "opted_out_at": utc_na_saida(c.opted_out_at),
        "created_at": utc_na_saida(c.created_at), "updated_at": utc_na_saida(c.updated_at),
        "lead": {"id": c.lead.id, "name": c.lead.company_name or c.lead.domain,
                 "domain": c.lead.domain} if c.lead else None,
    }


# ── Lista e cadastro ─────────────────────────────────────────────────────────
def _filtro_de_busca(termo: str):
    campos = [campo.icontains(termo, autoescape=True)
              for campo in (Contact.name, Contact.email, Contact.job_title)]
    digitos = re.sub(r"\D", "", termo)
    if len(digitos) >= 3 and re.fullmatch(r"[0-9\s()+.\-/]+", termo):
        campos += [Contact.phone_e164.contains(digitos), Contact.cpf.contains(digitos)]
    return or_(*campos)


@router.get("")
def listar(
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    lead_id: Optional[int] = Query(None),
    opted_out: Optional[bool] = Query(None),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    consulta = db.query(Contact).filter(Contact.org_id == membro.org_id)
    if q.strip():
        consulta = consulta.filter(_filtro_de_busca(q.strip()))
    if lead_id is not None:
        consulta = consulta.filter(Contact.lead_id == lead_id)
    if opted_out is not None:
        consulta = consulta.filter(Contact.opted_out_at.isnot(None) if opted_out
                                   else Contact.opted_out_at.is_(None))
    total = consulta.count()
    contatos = (consulta.options(joinedload(Contact.lead))
                .order_by(func.lower(Contact.name), Contact.id)
                .offset((page - 1) * per_page).limit(per_page).all())
    return {"contacts": [_saida(c) for c in contatos], "total": total,
            "page": page, "per_page": per_page}


@router.post("", status_code=201)
def criar(body: ContactCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    _exigir_empresa(db, membro, body.lead_id)
    _exigir_sem_bloqueio(db, body.email, body.phone)
    dados = body.model_dump(exclude={"allow_duplicate"})
    if not body.allow_duplicate and (igual := buscar_duplicado(db, membro.org_id, dados)):
        raise HTTPException(status_code=409, detail={
            "message": "Já existe uma pessoa parecida.",
            "duplicate": {"id": igual.id, "name": igual.name}})
    contato = Contact(org_id=membro.org_id, owner_id=membro.user_id,
                      phone_e164=dados.pop("phone"), **dados)
    db.add(contato)
    db.commit()
    return _saida(contato)


# ── Uma pessoa ───────────────────────────────────────────────────────────────
@router.get("/{contact_id}")
def detalhe(contact_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id)
    negocios = (db.query(Deal).filter(Deal.contact_id == contato.id)
                .order_by(Deal.id.desc()).limit(100).all())
    return {**_saida(contato), "can_edit": _pode_editar(membro, contato),
            "deals": [{"id": n.id, "title": n.title, "value_cents": n.value_cents,
                       "status": n.status} for n in negocios]}


@router.patch("/{contact_id}")
def editar(contact_id: int, body: ContactUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id, editar=True)
    mudancas = body.model_dump(exclude_unset=True)
    _exigir_sem_bloqueio(db, mudancas.get("email"), mudancas.get("phone"))
    if "lead_id" in mudancas and mudancas["lead_id"] != contato.lead_id:
        _exigir_empresa(db, membro, mudancas["lead_id"])
    for campo, valor in mudancas.items():
        if valor is not None or campo not in OBRIGATORIOS:
            setattr(contato, "phone_e164" if campo == "phone" else campo, valor)
    db.commit()
    return _saida(contato)


@router.delete("/{contact_id}", status_code=204)
def excluir(contact_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id, editar=True)
    db.query(Deal).filter(Deal.contact_id == contato.id).update({Deal.contact_id: None})
    db.delete(contato)
    db.commit()


# ── Descadastro ──────────────────────────────────────────────────────────────
@router.post("/{contact_id}/opt-out")
def descadastrar(contact_id: int, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    """Qualquer colega registra a recusa; só o responsável ou admin desfaz."""
    contato = _contato(db, membro, contact_id)
    contato.opted_out_at = contato.opted_out_at or utcnow()
    db.commit()
    return _saida(contato)


@router.delete("/{contact_id}/opt-out")
def recadastrar(contact_id: int, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id, editar=True)
    contato.opted_out_at = None
    db.commit()
    return _saida(contato)
