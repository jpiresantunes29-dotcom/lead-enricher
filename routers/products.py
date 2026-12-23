"""Catálogo de produtos e serviços da organização."""
import csv
import io
import json
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import Query as Consulta, Session

from middleware.limites import limiter
from models.database import Member, PriceTable, PriceTableItem, Product, QuoteItem, get_db
from routers.deals import membro_atual, travar_organizacao, utc_na_saida
from services.busca import contem
from services.entrada import sem_nulo
from services.exporter import _sanitize
from services.importar_produtos import (
    CAMPOS_IMPORTADOS, Categoria, Codigo, DadosDoProduto, Descricao, Nome, Preco, Tipo, Unidade,
    categorias_da_org, como_texto, importar, ler_planilha, sugerir_colunas,
)
from services.importer import MAX_FILE_BYTES, SpreadsheetError
from services.permissoes import exigir, pode

router = APIRouter(prefix="/api/products", tags=["products"])


# ── Entrada ──────────────────────────────────────────────────────────────────
ProductCreate = DadosDoProduto
LIMITE_EXPORTACAO = 20000
AMOSTRA_IMPORTACAO = 5
Busca = Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)]


class ProductUpdate(BaseModel):
    name: Optional[Nome] = None
    code: Codigo = None
    category: Categoria = None
    description: Descricao = None
    kind: Optional[Tipo] = None
    unit: Optional[Unidade] = None
    price_cents: Optional[Preco] = None
    active: Optional[bool] = None


#: Campos que podem ser apagados; nos demais, null significa "não mexer".
APAGAVEIS = ("code", "category", "description")


# ── Acesso ───────────────────────────────────────────────────────────────────
def _exigir_gestao(membro: Member) -> None:
    if not pode(membro, "products.manage"):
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


def _grafia(db: Session, membro: Member, categoria: Optional[str]) -> Optional[str]:
    """Reaproveita a escrita de uma categoria que já existe ("bebidas" vira "Bebidas")."""
    if categoria is None:
        return None
    return categorias_da_org(db, membro.org_id).get(categoria.casefold(), categoria)


def _filtrar(db: Session, membro: Member, q: str, active: Optional[bool],
             category: str) -> Consulta:
    consulta = db.query(Product).filter(Product.org_id == membro.org_id)
    if termo := q.strip():
        consulta = consulta.filter(or_(*(contem(campo, termo)
                                         for campo in (Product.name, Product.code))))
    if active is not None:
        consulta = consulta.filter(Product.active.is_(active))
    if category:
        consulta = consulta.filter(Product.category == category)
    return consulta.order_by(func.lower(Product.name), Product.id)


def _saida(p: Product) -> dict:
    return {"id": p.id, "name": p.name, "code": p.code, "description": p.description,
            "category": p.category, "kind": p.kind, "unit": p.unit, "price_cents": p.price_cents, "active": p.active,
            "updated_at": utc_na_saida(p.updated_at)}


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(
    q: Busca = "",
    active: Optional[bool] = Query(None),
    category: Busca = "",
    price_table: Optional[int] = Query(None, ge=1, le=2147483647),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    if price_table is not None and not db.query(PriceTable.id).filter(
            PriceTable.id == price_table, PriceTable.org_id == membro.org_id,
            PriceTable.active.is_(True)).first():
        raise HTTPException(status_code=404, detail="Tabela de preço não encontrada.")
    consulta = _filtrar(db, membro, q, active, category)
    total = consulta.count()
    produtos = consulta.offset((page - 1) * per_page).limit(per_page).all()
    saida = [_saida(p) for p in produtos]
    if price_table is not None:
        proprios = dict(db.query(PriceTableItem.product_id, PriceTableItem.price_cents).filter(
            PriceTableItem.table_id == price_table,
            PriceTableItem.product_id.in_([p.id for p in produtos])).all())
        for linha in saida:
            linha["table_cents"] = proprios.get(linha["id"])
    return {"products": saida, "total": total, "page": page,
            "per_page": per_page, "can_manage": pode(membro, "products.manage")}


@router.get("/categories")
def categorias(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    return {"categories": sorted(categorias_da_org(db, membro.org_id).values(), key=str.casefold)}


# ── Exportação ───────────────────────────────────────────────────────────────
@router.get("/export.csv")
@limiter.limit("10/minute")
def exportar(
    request: Request,
    q: Busca = "",
    active: Optional[bool] = Query(None),
    category: Busca = "",
    db: Session = Depends(get_db),
    membro: Member = Depends(exigir("products.export")),
):
    saida = io.StringIO()
    planilha = csv.writer(saida, delimiter=";")
    planilha.writerow(["Nome", "Código", "Categoria", "Tipo", "Unidade", "Preço",
                       "Descrição", "Ativo"])
    for p in _filtrar(db, membro, q, active, category).limit(LIMITE_EXPORTACAO):
        preco = f"{p.price_cents // 100},{p.price_cents % 100:02d}"
        planilha.writerow([_sanitize(v or "") for v in (
            p.name, p.code, p.category, "Serviço" if p.kind == "service" else "Produto",
            p.unit, preco, p.description, "sim" if p.active else "não")])
    return Response(
        saida.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="produtos.csv"',
                 "Cache-Control": "no-store"})


# ── Importação ───────────────────────────────────────────────────────────────
def _ler_envio(arquivo: UploadFile):
    # Um byte além do limite basta para o leitor recusar sem carregar o resto.
    conteudo = arquivo.file.read(MAX_FILE_BYTES + 1)
    try:
        return ler_planilha(arquivo.filename or "", conteudo)
    except SpreadsheetError as erro:
        raise HTTPException(status_code=422, detail=str(erro))
    except Exception:
        raise HTTPException(status_code=422, detail="Não consegui ler esta planilha.")


@router.post("/import/preview")
@limiter.limit("20/minute")
def previa_da_importacao(request: Request, file: UploadFile = File(...),
                         membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    colunas, linhas = _ler_envio(file)
    return {"columns": colunas, "mapping": sugerir_colunas(colunas), "total": len(linhas),
            "rows": [[como_texto(v) for v in valores]
                     for _, valores in linhas[:AMOSTRA_IMPORTACAO]]}


@router.post("/import/commit")
@limiter.limit("10/minute")
def confirmar_importacao(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(..., max_length=2000),
    duplicates: Literal["skip", "update"] = Form(...),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    _exigir_gestao(membro)
    colunas, linhas = _ler_envio(file)
    try:
        campos = json.loads(mapping)
        valido = bool({"name", "code"} & set(campos)) and all(
            campo in CAMPOS_IMPORTADOS and type(i) is int and 0 <= i < len(colunas)
            for campo, i in campos.items())
    except (ValueError, TypeError, AttributeError):
        valido = False
    if not valido:
        raise HTTPException(status_code=422, detail="Escolha a coluna do nome e confira as demais.")
    travar_organizacao(db, membro)
    return importar(db, membro, linhas, campos, duplicates == "update")


@router.post("", status_code=201)
def criar(body: ProductCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    travar_organizacao(db, membro)
    _exigir_codigo_livre(db, membro, body.code)
    body.category = _grafia(db, membro, body.category)
    produto = Product(org_id=membro.org_id, **body.model_dump())
    db.add(produto)
    db.commit()
    return _saida(produto)


@router.patch("/{product_id}")
def editar(product_id: int, body: ProductUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    travar_organizacao(db, membro)
    produto = _produto(db, membro, product_id)
    mudancas = body.model_dump(exclude_unset=True)
    _exigir_codigo_livre(db, membro, mudancas.get("code"), menos=produto.id)
    if mudancas.get("category"):
        mudancas["category"] = _grafia(db, membro, mudancas["category"])
    for campo, valor in mudancas.items():
        if valor is not None or campo in APAGAVEIS:
            setattr(produto, campo, valor)
    db.commit()
    return _saida(produto)


@router.delete("/{product_id}", status_code=204)
def excluir(product_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    _exigir_gestao(membro)
    # A mesma trava de quem grava orçamento: o produto não entra em um enquanto sai.
    travar_organizacao(db, membro)
    produto = _produto(db, membro, product_id)
    if db.query(QuoteItem.id).filter(QuoteItem.product_id == produto.id).first():
        raise HTTPException(status_code=409, detail=(
            "Este produto já está em um orçamento. Desative em vez de excluir."))
    db.delete(produto)
    db.commit()
