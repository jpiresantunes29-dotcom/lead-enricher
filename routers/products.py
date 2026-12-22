"""Catálogo de produtos e serviços da organização."""
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from models.database import Member, Product, QuoteItem, get_db
from routers.deals import VALOR_MAXIMO, membro_atual, travar_organizacao, utc_na_saida
from services.busca import contem
from services.contatos import opcional
from services.entrada import sem_nulo, texto

router = APIRouter(prefix="/api/products", tags=["products"])


# ── Entrada ──────────────────────────────────────────────────────────────────
Nome = Annotated[str, Field(max_length=200), AfterValidator(texto)]
Codigo = Annotated[Optional[str], Field(max_length=60), opcional(texto)]
Descricao = Annotated[Optional[str], Field(max_length=2000), opcional(sem_nulo)]
Unidade = Annotated[str, Field(max_length=20), AfterValidator(texto)]
Preco = Annotated[int, Field(ge=0, le=VALOR_MAXIMO)]
Tipo = Literal["product", "service"]


class ProductCreate(BaseModel):
    name: Nome
    code: Codigo = None
    description: Descricao = None
    kind: Tipo = "product"
    unit: Unidade = "un"
    price_cents: Preco = 0
    active: bool = True


class ProductUpdate(BaseModel):
    name: Optional[Nome] = None
    code: Codigo = None
    description: Descricao = None
    kind: Optional[Tipo] = None
    unit: Optional[Unidade] = None
    price_cents: Optional[Preco] = None
    active: Optional[bool] = None


#: Campos que podem ser apagados; nos demais, null significa "não mexer".
APAGAVEIS = ("code", "description")


# ── Acesso ───────────────────────────────────────────────────────────────────
def _so_admin(membro: Member) -> None:
    if membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador pode mudar o catálogo.")


def _produto(db: Session, membro: Member, product_id: int) -> Product:
    produto = db.query(Product).filter(
        Product.id == product_id, Product.org_id == membro.org_id).first()
    if produto is None:
        raise HTTPException(status_code=404, detail="Produto não encontrado.")
    return produto


def _exigir_codigo_livre(db: Session, membro: Member, codigo: Optional[str],
                         menos: Optional[int] = None) -> None:
    if codigo is None:
        return
    consulta = db.query(Product.id).filter(
        Product.org_id == membro.org_id, func.lower(Product.code) == func.lower(codigo))
    if menos is not None:
        consulta = consulta.filter(Product.id != menos)
    if consulta.first():
        raise HTTPException(status_code=409, detail="Já existe um produto com esse código.")


def _saida(p: Product) -> dict:
    return {"id": p.id, "name": p.name, "code": p.code, "description": p.description,
            "kind": p.kind, "unit": p.unit, "price_cents": p.price_cents, "active": p.active,
            "updated_at": utc_na_saida(p.updated_at)}


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    active: Optional[bool] = Query(None),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    consulta = db.query(Product).filter(Product.org_id == membro.org_id)
    if termo := q.strip():
        consulta = consulta.filter(or_(*(contem(campo, termo)
                                         for campo in (Product.name, Product.code))))
    if active is not None:
        consulta = consulta.filter(Product.active.is_(active))
    total = consulta.count()
    produtos = (consulta.order_by(func.lower(Product.name), Product.id)
                .offset((page - 1) * per_page).limit(per_page).all())
    return {"products": [_saida(p) for p in produtos], "total": total, "page": page,
            "per_page": per_page, "can_manage": membro.role == "admin"}


@router.post("", status_code=201)
def criar(body: ProductCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    _exigir_codigo_livre(db, membro, body.code)
    produto = Product(org_id=membro.org_id, **body.model_dump())
    db.add(produto)
    db.commit()
    return _saida(produto)


@router.patch("/{product_id}")
def editar(product_id: int, body: ProductUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    produto = _produto(db, membro, product_id)
    mudancas = body.model_dump(exclude_unset=True)
    _exigir_codigo_livre(db, membro, mudancas.get("code"), menos=produto.id)
    for campo, valor in mudancas.items():
        if valor is not None or campo in APAGAVEIS:
            setattr(produto, campo, valor)
    db.commit()
    return _saida(produto)


@router.delete("/{product_id}", status_code=204)
def excluir(product_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    # A mesma trava de quem grava orçamento: o produto não entra em um enquanto sai.
    travar_organizacao(db, membro)
    produto = _produto(db, membro, product_id)
    if db.query(QuoteItem.id).filter(QuoteItem.product_id == produto.id).first():
        raise HTTPException(status_code=409, detail=(
            "Este produto já está em um orçamento. Desative em vez de excluir."))
    db.delete(produto)
    db.commit()
