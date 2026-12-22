"""Catálogo: campos do produto e importação por CSV ou XLSX, sem guardar o arquivo."""
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from models.database import Member, Product
from routers.deals import VALOR_MAXIMO
from services.contatos import opcional
from services.entrada import sem_nulo, texto
from services.importer import (
    MAX_ROWS, SpreadsheetError, _normalize_header, parse_spreadsheet,
)

# ── Campos ───────────────────────────────────────────────────────────────────
Nome = Annotated[str, Field(max_length=200), AfterValidator(texto)]
Codigo = Annotated[Optional[str], Field(max_length=60), opcional(texto)]
Categoria = Annotated[Optional[str], Field(max_length=60), opcional(texto)]
Descricao = Annotated[Optional[str], Field(max_length=2000), opcional(sem_nulo)]
Unidade = Annotated[str, Field(max_length=20), AfterValidator(texto)]
Preco = Annotated[int, Field(ge=0, le=VALOR_MAXIMO)]
Tipo = Literal["product", "service"]


class DadosDoProduto(BaseModel):
    name: Nome
    code: Codigo = None
    category: Categoria = None
    description: Descricao = None
    kind: Tipo = "product"
    unit: Unidade = "un"
    price_cents: Preco = 0
    active: bool = True


def categorias_da_org(db: Session, org_id: str) -> dict:
    """Categorias em uso: chave sem diferença de maiúscula, valor como foi escrita."""
    achadas = {}
    for (nome,) in (db.query(Product.category)
                    .filter(Product.org_id == org_id, Product.category.isnot(None))
                    .order_by(Product.id)):
        achadas.setdefault(nome.casefold(), nome)
    return achadas


# ── Leitura ──────────────────────────────────────────────────────────────────
APELIDOS = {
    "name": ("nome", "nome do produto", "produto", "servico", "item", "name"),
    "code": ("codigo", "cod", "sku", "referencia", "ref", "code"),
    "price": ("preco", "preco r", "preco de venda", "valor", "valor r", "price"),
    "kind": ("tipo", "kind"),
    "unit": ("unidade", "un", "unit"),
    "category": ("categoria", "grupo", "familia", "category"),
    "description": ("descricao", "detalhes", "description"),
    "active": ("ativo", "situacao", "status", "active"),
}
CAMPOS_IMPORTADOS = tuple(APELIDOS)
ROTULOS = {"name": "Nome", "code": "Código", "price_cents": "Preço", "kind": "Tipo",
           "unit": "Unidade", "category": "Categoria", "description": "Descrição",
           "active": "Ativo"}
_TIPOS = {"produto": "product", "product": "product", "servico": "service", "service": "service"}
_ATIVO = {"sim": True, "s": True, "ativo": True, "true": True, "1": True,
          "nao": False, "n": False, "inativo": False, "false": False, "0": False}


def ler_planilha(nome: str, conteudo: bytes):
    """Devolve (colunas, [(número da linha, [células])]); número continua número."""
    lida = parse_spreadsheet(nome, conteudo)
    if lida["truncated"]:
        raise SpreadsheetError(f"O arquivo passa de {MAX_ROWS} linhas. Divida em partes menores.")
    colunas = [c["label"] for c in lida["columns"]]
    linhas = [(r["row_number"], [r["cells"].get(c, "") for c in colunas]) for r in lida["rows"]]
    return colunas, linhas


def como_texto(valor) -> str:
    if isinstance(valor, float):
        return str(valor).replace(".", ",")
    return str(valor).strip()


def sugerir_colunas(colunas: list) -> dict:
    nomes = [_normalize_header(c) for c in colunas]
    escolhidas = {}
    # Nome igual vale mais que nome parecido, por isso são duas passadas.
    for exato in (True, False):
        for campo, apelidos in APELIDOS.items():
            if campo in escolhidas:
                continue
            for i, nome in enumerate(nomes):
                if i in escolhidas.values():
                    continue
                if nome in apelidos if exato else any(
                        nome.startswith(a + " ") for a in apelidos):
                    escolhidas[campo] = i
                    break
    return escolhidas


def centavos(valor) -> Optional[int]:
    """Preço em centavos. No texto, a vírgula é o decimal (1.234,56)."""
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        numero = Decimal(str(valor))
    else:
        s = re.sub(r"R\$|\s", "", str(valor))
        if "," in s:
            if not re.fullmatch(r"(\d+|\d{1,3}(\.\d{3})+),\d{1,2}", s):
                return None
            s = s.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
            s = s.replace(".", "")
        if not re.fullmatch(r"\d+(\.\d{1,2})?", s):
            return None
        numero = Decimal(s)
    if not numero.is_finite() or numero < 0 or numero * 100 > VALOR_MAXIMO:
        return None
    return int((numero * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


# ── Gravação ─────────────────────────────────────────────────────────────────
class _Recusa(ValueError):
    pass


def _dados_da_linha(valores: list, colunas: dict) -> dict:
    """Só o que veio preenchido: célula vazia não apaga o que já existe."""
    dados = {}
    for campo, i in colunas.items():
        bruto = valores[i]
        escrito = como_texto(bruto)
        if not escrito:
            continue
        # A exportação põe um apóstrofo antes de sinais de fórmula; aqui ele sai.
        if re.match(r"'[=+\-@]", escrito):
            escrito = escrito[1:]
        if campo == "price":
            preco = centavos(bruto)
            if preco is None:
                raise _Recusa("Preço: valor inválido. Use o formato 1.234,56.")
            dados["price_cents"] = preco
        elif campo == "kind":
            tipo = _TIPOS.get(_normalize_header(escrito))
            if tipo is None:
                raise _Recusa("Tipo: use produto ou serviço.")
            dados["kind"] = tipo
        elif campo == "active":
            ativo = _ATIVO.get(_normalize_header(escrito))
            if ativo is None:
                raise _Recusa("Ativo: use sim ou não.")
            dados["active"] = ativo
        else:
            dados[campo] = escrito
    return dados


def _motivo(erro: ValidationError) -> str:
    primeiro = erro.errors()[0]
    rotulo = ROTULOS.get(primeiro["loc"][0], "Linha")
    if primeiro["type"] == "string_too_long":
        return f"{rotulo}: texto longo demais."
    return f"{rotulo}: {primeiro['msg'].removeprefix('Value error, ')}."


def importar(db: Session, membro: Member, linhas: list, colunas: dict,
             atualizar_repetidos: bool) -> dict:
    """Quem chama já travou a organização."""
    por_codigo = {p.code.casefold(): p for p in db.query(Product).filter(
        Product.org_id == membro.org_id, Product.code.isnot(None))}
    categorias = categorias_da_org(db, membro.org_id)
    vistos, erros = {}, []
    criados = atualizados = pulados = 0
    for numero, valores in linhas:
        try:
            dados = _dados_da_linha(valores, colunas)
            chave = " ".join(dados.get("code", "").split()).casefold()
            if chave and chave in vistos:
                raise _Recusa(f"Código repetido no arquivo (linha {vistos[chave]}).")
            atual = por_codigo.get(chave) if chave else None
            if atual is not None and not atualizar_repetidos:
                vistos[chave] = numero
                pulados += 1
                continue
            if atual is not None:
                dados = {**{c: getattr(atual, c) for c in DadosDoProduto.model_fields},
                         **dados, "code": atual.code}
            elif not dados.get("name"):
                raise _Recusa("Falta o nome.")
            produto = DadosDoProduto(**dados)
        except _Recusa as erro:
            erros.append({"row": numero, "message": str(erro)})
            continue
        except ValidationError as erro:
            erros.append({"row": numero, "message": _motivo(erro)})
            continue
        if produto.category:
            produto.category = categorias.setdefault(produto.category.casefold(), produto.category)
        if chave:
            vistos[chave] = numero
        if atual is None:
            db.add(Product(org_id=membro.org_id, **produto.model_dump()))
            criados += 1
        else:
            for campo, valor in produto.model_dump().items():
                setattr(atual, campo, valor)
            atualizados += 1
    db.commit()
    return {"created": criados, "updated": atualizados, "skipped": pulados, "errors": erros}
