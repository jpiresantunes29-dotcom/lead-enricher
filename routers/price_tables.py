"""Tabelas de preço: preço próprio por produto; sem ele vale o preço normal."""
import hashlib
from decimal import Decimal
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from models.database import Member, PriceTable, PriceTableItem, Product, get_db, utcnow
from routers.deals import VALOR_MAXIMO, membro_atual, travar_organizacao
from services.busca import contem
from services.entrada import sem_nulo, texto
from services.permissoes import pode

router = APIRouter(prefix="/api/price-tables", tags=["price_tables"])

LIMITE_DE_TABELAS = 30
AMOSTRA_DA_PREVIA = 20


# ── Entrada ──────────────────────────────────────────────────────────────────
Nome = Annotated[str, Field(max_length=80), AfterValidator(texto)]
Busca = Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)]


class Nova(BaseModel):
    name: Nome


class Mudanca(BaseModel):
    name: Optional[Nome] = None
    active: Optional[bool] = None


class PrecoProprio(BaseModel):
    #: Nulo volta a usar o preço normal.
    price_cents: Optional[int] = Field(..., ge=0, le=VALOR_MAXIMO)


class Ajuste(BaseModel):
    percent: Decimal = Field(ge=-100, le=1000, decimal_places=2, allow_inf_nan=False)
    base: Literal["normal", "table"] = "normal"
    category: Annotated[str, Field(max_length=60), AfterValidator(sem_nulo)] = ""
    #: Vem da prévia. Sem ele nada é gravado.
    version: Optional[str] = Field(None, max_length=64)


# ── Acesso ───────────────────────────────────────────────────────────────────
def _exigir_gestao(membro: Member) -> None:
    if not pode(membro, "products.manage"):
        raise HTTPException(status_code=403,
                            detail="Só um administrador pode mudar as tabelas de preço.")


def _tabela(db: Session, membro: Member, table_id: int) -> PriceTable:
    tabela = db.query(PriceTable).filter(
        PriceTable.id == table_id, PriceTable.org_id == membro.org_id).first()
    # Quem não gerencia preços não enxerga tabela desligada.
    if tabela is None or (not tabela.active and not pode(membro, "products.manage")):
        raise HTTPException(status_code=404, detail="Tabela de preço não encontrada.")
    return tabela


def _exigir_nome_livre(db: Session, membro: Member, nome: str,
                       menos: Optional[int] = None) -> None:
    usados = db.query(PriceTable.id, PriceTable.name).filter(PriceTable.org_id == membro.org_id)
    if any(i != menos and n.casefold() == nome.casefold() for i, n in usados):
        raise HTTPException(status_code=409, detail="Já existe uma tabela com esse nome.")


def _saida(t: PriceTable, proprios: int = 0) -> dict:
    return {"id": t.id, "name": t.name, "active": t.active, "own_prices": proprios}


def _quantos(db: Session, table_id: int) -> int:
    return db.query(PriceTableItem).filter(PriceTableItem.table_id == table_id).count()


# ── Tabelas ──────────────────────────────────────────────────────────────────
@router.get("")
def listar(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    consulta = db.query(PriceTable).filter(PriceTable.org_id == membro.org_id)
    if not pode(membro, "products.manage"):
        consulta = consulta.filter(PriceTable.active.is_(True))
    tabelas = consulta.order_by(func.lower(PriceTable.name), PriceTable.id).all()
    contagem = dict(db.query(PriceTableItem.table_id, func.count())
                    .filter(PriceTableItem.table_id.in_([t.id for t in tabelas]))
                    .group_by(PriceTableItem.table_id).all())
    return {"tables": [_saida(t, contagem.get(t.id, 0)) for t in tabelas],
            "can_manage": pode(membro, "products.manage")}


@router.post("", status_code=201)
def criar(body: Nova, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    travar_organizacao(db, membro)
    if db.query(PriceTable).filter(
            PriceTable.org_id == membro.org_id).count() >= LIMITE_DE_TABELAS:
        raise HTTPException(status_code=422,
                            detail=f"Cada equipe pode ter até {LIMITE_DE_TABELAS} tabelas.")
    _exigir_nome_livre(db, membro, body.name)
    tabela = PriceTable(org_id=membro.org_id, name=body.name)
    db.add(tabela)
    db.commit()
    return _saida(tabela)


@router.patch("/{table_id}")
def editar(table_id: int, body: Mudanca, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    travar_organizacao(db, membro)
    tabela = _tabela(db, membro, table_id)
    if body.name is not None:
        _exigir_nome_livre(db, membro, body.name, menos=tabela.id)
        tabela.name = body.name
    if body.active is not None:
        tabela.active = body.active
    db.commit()
    return _saida(tabela, _quantos(db, tabela.id))


@router.delete("/{table_id}", status_code=204)
def excluir(table_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    travar_organizacao(db, membro)
    db.delete(_tabela(db, membro, table_id))
    db.commit()


# ── Preços ───────────────────────────────────────────────────────────────────
@router.get("/{table_id}/products")
def precos(
    table_id: int,
    q: Busca = "",
    category: Busca = "",
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    tabela = _tabela(db, membro, table_id)
    consulta = (db.query(Product, PriceTableItem.price_cents)
                .outerjoin(PriceTableItem, (PriceTableItem.product_id == Product.id)
                           & (PriceTableItem.table_id == tabela.id))
                .filter(Product.org_id == membro.org_id, Product.active.is_(True)))
    if termo := q.strip():
        consulta = consulta.filter(or_(contem(Product.name, termo), contem(Product.code, termo)))
    if category:
        consulta = consulta.filter(Product.category == category)
    total = consulta.count()
    linhas = (consulta.order_by(func.lower(Product.name), Product.id)
              .offset((page - 1) * per_page).limit(per_page).all())
    return {"table": _saida(tabela, _quantos(db, tabela.id)),
            "products": [{"id": p.id, "name": p.name, "code": p.code, "category": p.category,
                          "unit": p.unit, "price_cents": p.price_cents, "table_cents": proprio}
                         for p, proprio in linhas],
            "total": total, "page": page, "per_page": per_page,
            "can_manage": pode(membro, "products.manage")}


@router.put("/{table_id}/products/{product_id}")
def definir_preco(table_id: int, product_id: int, body: PrecoProprio,
                  db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    travar_organizacao(db, membro)
    tabela = _tabela(db, membro, table_id)
    if not db.query(Product.id).filter(
            Product.id == product_id, Product.org_id == membro.org_id).first():
        raise HTTPException(status_code=404, detail="Produto não encontrado.")
    item = db.get(PriceTableItem, (tabela.id, product_id))
    if body.price_cents is None:
        if item is not None:
            db.delete(item)
    elif item is None:
        db.add(PriceTableItem(table_id=tabela.id, product_id=product_id,
                              price_cents=body.price_cents))
    else:
        item.price_cents = body.price_cents
    tabela.updated_at = utcnow()
    db.commit()
    return {"product_id": product_id, "table_cents": body.price_cents}


def reajustar(centavos: int, percent: Decimal) -> int:
    """Conta com inteiros; meio centavo arredonda para cima."""
    centesimos = int(percent * 100)
    return (centavos * (10000 + centesimos) + 5000) // 10000


@router.post("/{table_id}/adjust")
def ajustar(table_id: int, body: Ajuste, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Sem `version` devolve a prévia; com ela grava exatamente o que a prévia mostrou."""
    _exigir_gestao(membro)
    if body.version is not None:
        travar_organizacao(db, membro)
    tabela = _tabela(db, membro, table_id)
    consulta = db.query(Product.id, Product.name, Product.price_cents).filter(
        Product.org_id == membro.org_id, Product.active.is_(True))
    if body.category:
        consulta = consulta.filter(Product.category == body.category)
    itens = {i.product_id: i for i in
             db.query(PriceTableItem).filter(PriceTableItem.table_id == tabela.id)}
    mudancas = []
    for id_, nome, normal in consulta.order_by(func.lower(Product.name), Product.id):
        proprio = itens[id_].price_cents if id_ in itens else None
        atual = normal if proprio is None else proprio
        novo = reajustar(atual if body.base == "table" else normal, body.percent)
        if novo > VALOR_MAXIMO:
            raise HTTPException(status_code=422, detail=f"O preço de {nome} passa do limite.")
        if novo != proprio:
            mudancas.append((id_, nome, atual, novo))
    versao = hashlib.sha256(repr([(m[0], m[2], m[3]) for m in mudancas]).encode()).hexdigest()
    previa = {"count": len(mudancas), "version": versao,
              "changes": [{"name": n, "from_cents": de, "to_cents": para}
                          for _, n, de, para in mudancas[:AMOSTRA_DA_PREVIA]]}
    if body.version is None:
        return previa
    if body.version != versao:
        raise HTTPException(status_code=409,
                            detail="Os preços mudaram. Veja a prévia de novo.")
    for id_, _, _, novo in mudancas:
        if id_ in itens:
            itens[id_].price_cents = novo
        else:
            db.add(PriceTableItem(table_id=tabela.id, product_id=id_, price_cents=novo))
    tabela.updated_at = utcnow()
    db.commit()
    return {"count": len(mudancas)}
