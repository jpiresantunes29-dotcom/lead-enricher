"""Orçamentos: cada um pertence a um negócio e segue a permissão dele."""
import re
from datetime import date
from decimal import Decimal
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from models.database import Deal, Lead, Member, Org, Product, Quote, QuoteItem, get_db, utcnow
from routers.deals import VALOR_MAXIMO, membro_atual, travar_organizacao, utc_na_saida
from services.busca import contem
from services.contatos import opcional
from services.entrada import sem_nulo
from services.orcamentos import (
    ITENS_MAXIMO, TOTAL_MAXIMO, aplicar_situacao, copiar_item, numero_curto, total_da_linha,
    total_dos_itens, vencido,
)
from services.permissoes import alcance, condicao, conferir, pode_mexer

router = APIRouter(prefix="/api/quotes", tags=["quotes"])

Situacao = Literal["draft", "sent", "approved", "rejected"]

# ── Entrada ──────────────────────────────────────────────────────────────────
def _casas(valor: Decimal, casas: int) -> bool:
    return valor == round(valor, casas)


def _quantidade(valor: Decimal) -> Decimal:
    if not 0 < valor <= 1_000_000 or not _casas(valor, 3):
        raise ValueError("quantidade vai de 0,001 a 1.000.000, com até 3 casas")
    return valor


def _desconto(valor: Decimal) -> Decimal:
    if not 0 <= valor <= 100 or not _casas(valor, 2):
        raise ValueError("desconto vai de 0 a 100, com até 2 casas")
    return valor


def _validade(valor: Optional[date]) -> Optional[date]:
    if valor is not None and not date(2000, 1, 1) <= valor <= date(2100, 12, 31):
        raise ValueError("use uma data entre 2000 e 2100")
    return valor


class ItemIn(BaseModel):
    product_id: Optional[int] = None
    description: Annotated[Optional[str], Field(max_length=500), opcional(sem_nulo)] = None
    unit: Annotated[Optional[str], Field(max_length=20), opcional(sem_nulo)] = None
    quantity: Annotated[Decimal, AfterValidator(_quantidade)]
    unit_cents: Optional[int] = Field(None, ge=0, le=VALOR_MAXIMO)
    discount_pct: Annotated[Decimal, AfterValidator(_desconto)] = Decimal(0)


class QuoteIn(BaseModel):
    valid_until: Annotated[Optional[date], AfterValidator(_validade)] = None
    notes: Annotated[Optional[str], Field(max_length=5000), opcional(sem_nulo)] = None
    items: List[ItemIn] = Field(default_factory=list, max_length=ITENS_MAXIMO)


class QuoteCreate(QuoteIn):
    deal_id: int


class QuoteStatus(BaseModel):
    status: Situacao
    update_deal_value: bool = False


# ── Acesso ───────────────────────────────────────────────────────────────────
def _orcamento(db: Session, membro: Member, quote_id: int) -> Quote:
    orcamento = (db.query(Quote).join(Deal, Deal.id == Quote.deal_id)
                 .filter(Quote.id == quote_id, Quote.org_id == membro.org_id,
                         Deal.org_id == membro.org_id,
                         condicao(membro, "deals.view", Deal.owner_id)).first())
    if orcamento is None:
        raise HTTPException(status_code=404, detail="Orçamento não encontrado.")
    return orcamento


def _negocio_para_mudar(db: Session, membro: Member, deal_id: int) -> Deal:
    negocio = (db.query(Deal)
               .filter(Deal.id == deal_id, Deal.org_id == membro.org_id,
                       condicao(membro, "deals.view", Deal.owner_id))
               .with_for_update().first())
    if negocio is None:
        raise HTTPException(status_code=404, detail="Negócio não encontrado.")
    conferir(membro, "deals.edit")
    if not pode_mexer(db, membro, "deals.edit", negocio.owner_id):
        raise HTTPException(status_code=403, detail="Só o responsável pode alterar este negócio.")
    return negocio


def _para_mudar(db: Session, membro: Member, quote_id: int) -> tuple[Quote, Deal]:
    """Trava organização e negócio, nesta ordem, e só então relê o orçamento."""
    travar_organizacao(db, membro)
    deal_id = _orcamento(db, membro, quote_id).deal_id
    negocio = _negocio_para_mudar(db, membro, deal_id)
    db.expire_all()
    return _orcamento(db, membro, quote_id), negocio


def _exigir_rascunho(orcamento: Quote, acao: str) -> None:
    if orcamento.status != "draft":
        raise HTTPException(status_code=409, detail=f"Só um rascunho pode ser {acao}.")


# ── Itens ────────────────────────────────────────────────────────────────────
def _montar_itens(db: Session, membro: Member, entradas: List[ItemIn],
                  ja_usados: frozenset = frozenset()) -> List[QuoteItem]:
    ids = {i.product_id for i in entradas if i.product_id is not None}
    produtos = {p.id: p for p in db.query(Product).filter(
        Product.id.in_(ids), Product.org_id == membro.org_id)}
    itens = []
    for posicao, entrada in enumerate(entradas):
        linha = f"Item {posicao + 1}: "
        produto = produtos.get(entrada.product_id)
        if entrada.product_id is not None:
            if produto is None:
                raise HTTPException(status_code=422, detail=linha + "produto não encontrado.")
            if not produto.active and produto.id not in ja_usados:
                raise HTTPException(status_code=422, detail=linha + "produto desativado.")
        descricao = (entrada.description or "").strip() or (produto.name if produto else "")
        if not descricao:
            raise HTTPException(status_code=422, detail=linha + "escreva a descrição.")
        preco = entrada.unit_cents
        if preco is None:
            if produto is None:
                raise HTTPException(status_code=422, detail=linha + "informe o preço.")
            preco = produto.price_cents
        itens.append(QuoteItem(
            product_id=entrada.product_id, position=posicao, description=descricao,
            unit=entrada.unit or (produto.unit if produto else "un"),
            quantity=entrada.quantity, unit_cents=preco, discount_pct=entrada.discount_pct))
    return itens


def _gravar_total(orcamento: Quote) -> None:
    total = total_dos_itens(orcamento.items)
    if total > TOTAL_MAXIMO:
        raise HTTPException(status_code=422, detail="O total passou do limite permitido.")
    orcamento.total_cents = total
    orcamento.updated_at = utcnow()


def _proximo_numero(db: Session, membro: Member) -> int:
    """Chamar só com a organização travada."""
    org = db.query(Org).filter(Org.id == membro.org_id).populate_existing().one()
    org.last_quote_number += 1
    return org.last_quote_number


# ── Saída ────────────────────────────────────────────────────────────────────
def _empresa(n: Deal) -> Optional[str]:
    return (n.lead.company_name or n.lead.domain) if n.lead else None


def _resumo(o: Quote, pode_editar: bool) -> dict:
    n = o.deal
    return {"id": o.id, "number": o.number, "status": o.status,
            "valid_until": o.valid_until, "total_cents": o.total_cents,
            "created_at": utc_na_saida(o.created_at), "updated_at": utc_na_saida(o.updated_at),
            "can_edit": pode_editar,
            "deal": {"id": n.id, "title": n.title, "status": n.status,
                     "value_cents": n.value_cents, "company": _empresa(n)}}


def _completo(db: Session, o: Quote, membro: Member) -> dict:
    contato = o.deal.contact
    pode_editar = pode_mexer(db, membro, "deals.edit", o.deal.owner_id)
    return {
        **_resumo(o, pode_editar),
        # Quem tem o link consegue aprovar: só vai para quem pode editar.
        "link_path": f"/orcamento/{o.public_token}"
                     if o.public_token and pode_editar else None,
        "sent_at": utc_na_saida(o.sent_at), "viewed_at": utc_na_saida(o.viewed_at),
        "answered_at": utc_na_saida(o.answered_at), "answered_by": o.answered_by,
        "answer_note": o.answer_note, "expired": vencido(o),
        "notes": o.notes,
        "seller": db.query(Org.name).filter(Org.id == membro.org_id).scalar(),
        "contact": {"name": contato.name, "email": contato.email,
                    "phone": contato.phone_e164} if contato else None,
        "items": [{
            "product_id": i.product_id, "description": i.description, "unit": i.unit,
            "quantity": numero_curto(i.quantity), "unit_cents": i.unit_cents,
            "discount_pct": numero_curto(i.discount_pct),
            "total_cents": total_da_linha(i.quantity, i.unit_cents, i.discount_pct),
        } for i in o.items],
    }


# ── Lista ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(
    status: Optional[Situacao] = Query(None),
    deal_id: Optional[int] = Query(None),
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    consulta = (db.query(Quote).join(Deal, Deal.id == Quote.deal_id)
                .outerjoin(Lead, Lead.id == Deal.lead_id)
                .filter(Quote.org_id == membro.org_id, Deal.org_id == membro.org_id,
                        condicao(membro, "deals.view", Deal.owner_id)))
    if status:
        consulta = consulta.filter(Quote.status == status)
    if deal_id is not None:
        consulta = consulta.filter(Quote.deal_id == deal_id)
    if termo := q.strip():
        campos = [contem(campo, termo)
                  for campo in (Deal.title, Lead.company_name, Lead.domain)]
        if numero := re.fullmatch(r"#?([0-9]{1,9})", termo):
            campos.append(Quote.number == int(numero[1]))
        consulta = consulta.filter(or_(*campos))
    total = consulta.count()
    orcamentos = (consulta.options(joinedload(Quote.deal).joinedload(Deal.lead))
                  .order_by(Quote.number.desc())
                  .offset((page - 1) * per_page).limit(per_page).all())
    donos = alcance(db, membro, "deals", "edit")
    return {"quotes": [_resumo(o, donos is None or o.deal.owner_id in donos)
                       for o in orcamentos], "total": total,
            "page": page, "per_page": per_page}


@router.get("/deals")
def negocios_para_orcar(
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """Negócios abertos de qualquer funil em que a pessoa pode criar orçamento."""
    consulta = (db.query(Deal).outerjoin(Lead, Lead.id == Deal.lead_id)
                .filter(Deal.org_id == membro.org_id, Deal.status == "open",
                        condicao(membro, "deals.edit", Deal.owner_id)))
    if termo := q.strip():
        consulta = consulta.filter(or_(*(contem(c, termo)
                                         for c in (Deal.title, Lead.company_name, Lead.domain))))
    negocios = consulta.order_by(Deal.updated_at.desc(), Deal.id.desc()).limit(20).all()
    return [{"id": n.id, "title": n.title, "company": _empresa(n)} for n in negocios]


# ── Um orçamento ─────────────────────────────────────────────────────────────
@router.post("", status_code=201)
def criar(body: QuoteCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    negocio = _negocio_para_mudar(db, membro, body.deal_id)
    orcamento = Quote(
        org_id=membro.org_id, deal=negocio, status="draft", valid_until=body.valid_until,
        notes=body.notes, items=_montar_itens(db, membro, body.items))
    _gravar_total(orcamento)
    orcamento.number = _proximo_numero(db, membro)
    db.add(orcamento)
    db.commit()
    return _completo(db, orcamento, membro)


@router.get("/{quote_id}")
def detalhe(quote_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    return _completo(db, _orcamento(db, membro, quote_id), membro)


@router.put("/{quote_id}")
def editar(quote_id: int, body: QuoteIn, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    """Recebe o orçamento inteiro: a ordem da lista é a ordem das linhas."""
    orcamento, _ = _para_mudar(db, membro, quote_id)
    _exigir_rascunho(orcamento, "alterado")
    usados = frozenset(i.product_id for i in orcamento.items if i.product_id)
    orcamento.items = _montar_itens(db, membro, body.items, usados)
    orcamento.valid_until = body.valid_until
    orcamento.notes = body.notes
    _gravar_total(orcamento)
    db.commit()
    return _completo(db, orcamento, membro)


@router.post("/{quote_id}/duplicate", status_code=201)
def duplicar(quote_id: int, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    """A cópia mantém os preços da origem e nasce sem validade."""
    origem, negocio = _para_mudar(db, membro, quote_id)
    copia = Quote(org_id=membro.org_id, deal=negocio, status="draft", notes=origem.notes,
                  items=[copiar_item(i) for i in origem.items])
    _gravar_total(copia)
    copia.number = _proximo_numero(db, membro)
    db.add(copia)
    db.commit()
    return _completo(db, copia, membro)


@router.post("/{quote_id}/status")
def mudar_situacao(quote_id: int, body: QuoteStatus, db: Session = Depends(get_db),
                   membro: Member = Depends(membro_atual)):
    orcamento, negocio = _para_mudar(db, membro, quote_id)
    aplicar_situacao(db, orcamento, negocio, body.status, body.update_deal_value, membro.user_id)
    db.commit()
    return _completo(db, orcamento, membro)


@router.delete("/{quote_id}", status_code=204)
def excluir(quote_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    orcamento, _ = _para_mudar(db, membro, quote_id)
    _exigir_rascunho(orcamento, "excluído")
    db.delete(orcamento)
    db.commit()
