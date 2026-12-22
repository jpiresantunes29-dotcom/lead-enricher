"""Produtos e orçamentos: caminho inteiro, cálculo, numeração, isolamento e recusas."""
import io
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Base, DealEvent, Member, Quote, QuoteItem, get_db
from routers import products, quotes
from services.orcamentos import total_da_linha

# Enquanto main.py não ligar as rotas, o teste liga.
_rotas = {getattr(r, "path", "") for r in app.routes}
for _modulo in (products, quotes):
    if _modulo.router.prefix not in _rotas:
        app.include_router(_modulo.router)

ANA = "ana-111"
BIA = "bia-222"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    # Chaves estrangeiras ligadas, como no Postgres, para as cascatas valerem.
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture
def como(db):
    antes = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json() if status != 204 else None


def _produto(c, **campos):
    return _ok(c.post("/api/products", json={"name": "Licença", "price_cents": 1000, **campos}), 201)


def _negocio(c, titulo="Plano anual"):
    return _ok(c.post("/api/deals", json={"title": titulo, "value_cents": 100,
                                          "allow_duplicate": True}), 201)["id"]


def _orcamento(c, deal_id, *itens, **campos):
    return _ok(c.post("/api/quotes", json={"deal_id": deal_id, "items": list(itens), **campos}), 201)


ITEM = {"description": "Consultoria", "quantity": "2", "unit_cents": 5000}


def _colega(db, user_id=BIA):
    db.add(Member(user_id=user_id, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()


def _situacao(c, o, status, **campos):
    return c.post(f"/api/quotes/{o['id']}/status", json={"status": status, **campos})


# ── Cálculo ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("qtd,unit,desc,total", [
    ("1", 1000, "0", 1000), ("0.001", 500, "0", 1), ("0.001", 499, "0", 0),
    ("2.5", 333, "0", 833), ("3", 999, "33.33", 1998), ("1", 1000, "100", 0),
    ("1", 1, "50", 1), ("1000000", 10 ** 7, "0", 10 ** 13),
])
def test_total_da_linha_arredonda_metade_para_cima(qtd, unit, desc, total):
    assert total_da_linha(Decimal(qtd), unit, Decimal(desc)) == total


# ── Catálogo ─────────────────────────────────────────────────────────────────
def test_catalogo_cria_busca_edita_e_exclui(como, db):
    ana = como(ANA)
    p = _produto(ana, name="  Suporte   mensal ", code="SUP-1", kind="service", unit="mês")
    assert (p["name"], p["code"], p["unit"], p["active"]) == ("Suporte mensal", "SUP-1", "mês", True)
    _produto(ana, name="Antigo", active=False)
    _produto(ana, name="Sem código 1"), _produto(ana, name="Sem código 2")
    assert ana.post("/api/products", json={"name": "x", "code": "sup-1"}).status_code == 409
    nomes = lambda f: [x["name"] for x in _ok(ana.get(f"/api/products?{f}"))["products"]]
    assert nomes("q=sup") == ["Suporte mensal"]
    assert nomes("active=false") == ["Antigo"]
    assert len(nomes("per_page=3&page=2")) == 1
    editado = _ok(ana.patch(f"/api/products/{p['id']}", json={"code": "", "price_cents": 2500,
                                                             "name": None}))
    assert (editado["code"], editado["price_cents"], editado["name"]) == (
        None, 2500, "Suporte mensal")
    _ok(ana.delete(f"/api/products/{p['id']}"), 204)


@pytest.mark.parametrize("corpo", [
    {}, {"name": " "}, {"name": "x" * 201}, {"name": "x", "price_cents": -1},
    {"name": "x", "price_cents": 1.5}, {"name": "x", "price_cents": 10 ** 14},
    {"name": "x", "kind": "outro"}, {"name": "x", "code": "a" * 61}, {"name": "a\u0000"},
])
def test_produto_invalido(como, corpo):
    assert como(ANA).post("/api/products", json=corpo).status_code == 422


def test_produto_usado_so_pode_ser_desativado(como):
    ana = como(ANA)
    p = _produto(ana)
    deal = _negocio(ana)
    o = _orcamento(ana, deal, {"product_id": p["id"], "quantity": 1})
    resp = ana.delete(f"/api/products/{p['id']}")
    assert resp.status_code == 409 and "Desative" in resp.json()["detail"]
    _ok(ana.patch(f"/api/products/{p['id']}", json={"active": False}))
    # Não entra em orçamento novo, mas o rascunho que já o tinha continua salvável.
    assert ana.post("/api/quotes", json={
        "deal_id": deal, "items": [{"product_id": p["id"], "quantity": 1}]}).status_code == 422
    _ok(ana.put(f"/api/quotes/{o['id']}", json={"items": [{"product_id": p["id"], "quantity": 2}]}))


# ── Caminho inteiro ──────────────────────────────────────────────────────────
def test_orcamento_do_rascunho_a_aprovacao(como, db):
    ana = como(ANA)
    p = _produto(ana, price_cents=1999, unit="h")
    deal = _negocio(ana)
    o = _orcamento(ana, deal, {"product_id": p["id"], "quantity": "1.5", "discount_pct": "10"},
                   ITEM, valid_until="2027-01-31", notes="Pagamento em 30 dias.")
    assert (o["number"], o["status"], o["total_cents"]) == (1, "draft", 2699 + 10000)
    assert o["items"][0] == {"product_id": p["id"], "description": "Licença", "unit": "h",
                             "quantity": "1.5", "unit_cents": 1999, "discount_pct": "10",
                             "total_cents": 2699}

    # Mudar o produto não altera o que já foi orçado, nem na cópia.
    _ok(ana.patch(f"/api/products/{p['id']}", json={"price_cents": 9999, "name": "Outro"}))
    assert _ok(ana.get(f"/api/quotes/{o['id']}"))["total_cents"] == 12699
    copia = _ok(ana.post(f"/api/quotes/{o['id']}/duplicate"), 201)
    assert (copia["number"], copia["total_cents"], copia["valid_until"]) == (2, 12699, None)
    assert copia["items"] == o["items"]

    editado = _ok(ana.put(f"/api/quotes/{o['id']}", json={"items": [ITEM]}))
    assert editado["total_cents"] == 10000 and editado["notes"] is None
    assert _ok(_situacao(ana, o, "sent"))["status"] == "sent"
    assert ana.put(f"/api/quotes/{o['id']}", json={"items": []}).status_code == 409
    assert ana.delete(f"/api/quotes/{o['id']}").status_code == 409
    assert _situacao(ana, o, "sent", update_deal_value=True).status_code == 422
    assert _ok(_situacao(ana, o, "approved", update_deal_value=True))["deal"]["value_cents"] == 10000
    evento = db.query(DealEvent).filter(DealEvent.kind == "edited").one()
    assert (evento.deal_id, evento.detail) == (deal, {"value_cents": [100, 10000]})
    assert _situacao(ana, o, "rejected").status_code == 409
    assert _situacao(ana, o, "approved").status_code == 409
    _ok(_situacao(ana, o, "draft"))
    _ok(ana.delete(f"/api/quotes/{o['id']}"), 204)
    assert ana.get(f"/api/quotes/{o['id']}").status_code == 404


def test_numeracao_nao_repete_e_e_por_conta(como):
    ana = como(ANA)
    deal = _negocio(ana)
    assert [_orcamento(ana, deal)["number"] for _ in range(2)] == [1, 2]
    ultimo = _ok(ana.get("/api/quotes"))["quotes"][0]
    _ok(ana.delete(f"/api/quotes/{ultimo['id']}"), 204)
    assert _orcamento(ana, deal)["number"] == 3
    bia = como(BIA)
    assert _orcamento(bia, _negocio(bia))["number"] == 1


def test_lista_filtra_por_situacao_busca_e_negocio(como):
    ana = como(ANA)
    um, dois = _negocio(ana, "Plano anual"), _negocio(ana, "Treinamento")
    a = _orcamento(ana, um, ITEM)
    _orcamento(ana, dois, ITEM)
    _ok(_situacao(ana, a, "sent"))
    numeros = lambda f: [x["number"] for x in _ok(ana.get(f"/api/quotes?{f}"))["quotes"]]
    assert numeros("") == [2, 1]
    assert numeros("status=sent") == [1]
    assert numeros("q=trein") == [2]
    assert numeros("q=%231") == [1]
    assert numeros(f"deal_id={dois}") == [2]
    assert numeros("per_page=1&page=2") == [1]
    assert [n["id"] for n in _ok(ana.get("/api/quotes/deals?q=trein"))] == [dois]


@pytest.mark.parametrize("item", [
    {**ITEM, "quantity": 0}, {**ITEM, "quantity": "-1"}, {**ITEM, "quantity": "0.0001"},
    {**ITEM, "quantity": 1000001}, {**ITEM, "quantity": "NaN"}, {**ITEM, "discount_pct": 100.01},
    {**ITEM, "discount_pct": -1}, {**ITEM, "discount_pct": "0.001"}, {**ITEM, "unit_cents": -1},
    {**ITEM, "description": "x" * 501}, {**ITEM, "description": " "},
    {"description": "x", "quantity": 1}, {**ITEM, "product_id": 9999},
    {**ITEM, "quantity": 2, "unit_cents": 10 ** 13},
])
def test_item_invalido_nao_grava_nem_gasta_numero(como, db, item):
    ana = como(ANA)
    deal = _negocio(ana)
    assert ana.post("/api/quotes", json={"deal_id": deal, "items": [item]}).status_code == 422
    assert db.query(Quote).count() == 0
    assert _orcamento(ana, deal)["number"] == 1


def test_limites_de_quantidade_data_e_situacao_vazia(como):
    ana = como(ANA)
    deal = _negocio(ana)
    for corpo in ({"items": [ITEM] * 101}, {"valid_until": "1999-12-31"},
                  {"valid_until": "2101-01-01"}, {"notes": "x" * 5001}):
        assert ana.post("/api/quotes", json={"deal_id": deal, **corpo}).status_code == 422
    assert len(_orcamento(ana, deal, *[ITEM] * 100)["items"]) == 100
    vazio = _orcamento(ana, deal)
    assert _situacao(ana, vazio, "sent").status_code == 422
    assert _situacao(ana, vazio, "cancelado").status_code == 422


# ── Isolamento e permissão ───────────────────────────────────────────────────
def test_outra_conta_nao_ve_nem_altera(como):
    ana = como(ANA)
    p = _produto(ana, code="A1")
    deal = _negocio(ana)
    o = _orcamento(ana, deal, ITEM)
    bia = como(BIA)
    assert _ok(bia.get("/api/products"))["total"] == 0
    assert _ok(bia.get("/api/quotes"))["total"] == 0
    assert _ok(bia.get(f"/api/quotes?deal_id={deal}"))["total"] == 0
    assert _ok(bia.get("/api/quotes/deals")) == []
    for resposta in (
        bia.patch(f"/api/products/{p['id']}", json={"name": "x"}),
        bia.delete(f"/api/products/{p['id']}"),
        bia.get(f"/api/quotes/{o['id']}"),
        bia.put(f"/api/quotes/{o['id']}", json={"items": []}),
        bia.post(f"/api/quotes/{o['id']}/duplicate"),
        _situacao(bia, o, "approved"),
        bia.delete(f"/api/quotes/{o['id']}"),
        bia.post("/api/quotes", json={"deal_id": deal}),
    ):
        assert resposta.status_code == 404, resposta.text
    _produto(bia, code="A1")
    assert bia.post("/api/quotes", json={
        "deal_id": _negocio(bia), "items": [{"product_id": p["id"], "quantity": 1}]}).status_code == 422


def test_colega_le_mas_so_o_responsavel_altera(como, db):
    ana = como(ANA)
    p = _produto(ana)
    deal = _negocio(ana)
    o = _orcamento(ana, deal, ITEM)
    _colega(db)
    bia = como(BIA)
    assert _ok(bia.get(f"/api/quotes/{o['id']}"))["can_edit"] is False
    assert _ok(bia.get("/api/products"))["can_manage"] is False
    for resposta in (
        bia.post("/api/products", json={"name": "x"}),
        bia.patch(f"/api/products/{p['id']}", json={"price_cents": 1}),
        bia.delete(f"/api/products/{p['id']}"),
        bia.post("/api/quotes", json={"deal_id": deal}),
        bia.put(f"/api/quotes/{o['id']}", json={"items": []}),
        bia.post(f"/api/quotes/{o['id']}/duplicate"),
        _situacao(bia, o, "approved", update_deal_value=True),
        bia.delete(f"/api/quotes/{o['id']}"),
    ):
        assert resposta.status_code == 403, resposta.text
    # O vendedor cuida dos próprios orçamentos com o catálogo da organização.
    _orcamento(bia, _negocio(bia), {"product_id": p["id"], "quantity": 1})


def test_negocio_encerrado_nao_recebe_valor(como):
    ana = como(ANA)
    deal = _negocio(ana)
    o = _orcamento(ana, deal, ITEM)
    _ok(ana.post(f"/api/deals/{deal}/close", json={"status": "won"}))
    assert _situacao(ana, o, "approved", update_deal_value=True).status_code == 409
    assert _ok(ana.get(f"/api/quotes/{o['id']}"))["status"] == "draft"


def test_excluir_o_negocio_apaga_os_orcamentos(como, db):
    ana = como(ANA)
    deal = _negocio(ana)
    o = _orcamento(ana, deal, ITEM)
    _ok(ana.delete(f"/api/deals/{deal}"), 204)
    assert ana.get(f"/api/quotes/{o['id']}").status_code == 404
    assert db.query(Quote).count() == 0 and db.query(QuoteItem).count() == 0


# ── Categoria ────────────────────────────────────────────────────────────────
def test_categoria_sugere_filtra_e_reaproveita_a_escrita(como):
    ana = como(ANA)
    a = _produto(ana, name="Suco", category="  Bebidas  ")
    b = _produto(ana, name="Água", category="BEBIDAS")
    _produto(ana, name="Solto", category=" ")
    assert (a["category"], b["category"]) == ("Bebidas", "Bebidas")
    assert _ok(ana.get("/api/products/categories")) == {"categories": ["Bebidas"]}
    assert _ok(ana.get("/api/products?category=Bebidas"))["total"] == 2
    assert _ok(ana.patch(f"/api/products/{a['id']}", json={"category": ""}))["category"] is None
    assert ana.post("/api/products", json={"name": "x", "category": "a" * 61}).status_code == 422
    assert _ok(como(BIA).get("/api/products/categories")) == {"categories": []}


# ── Importar e exportar ──────────────────────────────────────────────────────
def _importar(c, conteudo, mapping, duplicates="skip", nome="p.csv"):
    return c.post("/api/products/import/commit",
                  files={"file": (nome, conteudo, "application/octet-stream")},
                  data={"mapping": json.dumps(mapping), "duplicates": duplicates})


COLUNAS = {"name": 0, "code": 1, "price": 2, "category": 3, "kind": 4}
CSV = ("Nome;Código;Preço;Categoria;Tipo\n"
       "Novo nome;a1;1.234,56;bebidas;Serviço\n"
       "Outro;B2;10,5;;\n"
       "Repetido;b2;1;;\n"
       ";C3;5;;\n"
       "Caro;D4;doze;;\n"
       "Estranho;E5;1;;combo\n").encode("utf-8-sig")


def test_importar_previa_sugere_colunas(como):
    r = _ok(como(ANA).post("/api/products/import/preview", files={"file": ("p.csv", CSV)}))
    assert r["mapping"] == COLUNAS and r["total"] == 6 and r["rows"][0][2] == "1.234,56"


@pytest.mark.parametrize("modo,esperado", [
    ("skip", {"created": 1, "updated": 0, "skipped": 1}),
    ("update", {"created": 1, "updated": 1, "skipped": 0}),
])
def test_importar_codigo_repetido_e_erros_por_linha(como, modo, esperado):
    ana = como(ANA)
    _produto(ana, name="Antigo", code="A1", description="Fica", category="Bebidas")
    r = _ok(_importar(ana, CSV, COLUNAS, modo))
    assert {k: r[k] for k in esperado} == esperado
    assert [e["row"] for e in r["errors"]] == [4, 5, 6, 7]
    produtos = {p["code"]: p for p in _ok(ana.get("/api/products"))["products"]}
    assert produtos["B2"]["price_cents"] == 1050
    antigo = produtos["A1"]
    if modo == "skip":
        assert (antigo["name"], antigo["price_cents"]) == ("Antigo", 1000)
    else:
        assert (antigo["name"], antigo["price_cents"], antigo["kind"], antigo["category"],
                antigo["description"]) == ("Novo nome", 123456, "service", "Bebidas", "Fica")


def test_importar_xlsx_com_numero_e_so_codigo_e_preco(como):
    ana = como(ANA)
    _produto(ana, name="Antigo", code="A1")
    livro = Workbook()
    for linha in (["Código", "Preço"], ["A1", 1.125], ["Z9", 3]):
        livro.active.append(linha)
    arquivo = io.BytesIO()
    livro.save(arquivo)
    r = _ok(_importar(ana, arquivo.getvalue(), {"code": 0, "price": 1}, "update", "p.xlsx"))
    assert (r["updated"], r["created"], r["errors"][0]["message"]) == (1, 0, "Falta o nome.")
    assert _ok(ana.get("/api/products"))["products"][0]["price_cents"] == 113


@pytest.mark.parametrize("mapping", [{}, {"price": 0}, {"name": 9}, {"name": "0"}, {"x": 0}, []])
def test_importar_mapeamento_invalido(como, mapping):
    assert _importar(como(ANA), CSV, mapping).status_code == 422


def test_importar_so_admin_e_so_na_propria_equipe(como, db):
    ana = como(ANA)
    _produto(ana, code="A1")
    bia = como(BIA)
    r = _ok(_importar(bia, CSV, COLUNAS, "update"))
    assert r["updated"] == 0 and r["created"] == 2
    assert _ok(como(ANA).get("/api/products"))["total"] == 1
    como(ANA)
    db.add(Member(user_id="caio", org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()
    caio = como("caio")
    assert _importar(caio, CSV, COLUNAS).status_code == 403
    assert caio.post("/api/products/import/preview",
                     files={"file": ("p.csv", CSV)}).status_code == 403


def test_exportar_neutraliza_formula_e_volta_na_importacao(como):
    ana = como(ANA)
    _produto(ana, name="=1+1", code="X", price_cents=123456, category="@cat")
    resposta = ana.get("/api/products/export.csv")
    assert resposta.status_code == 200
    texto = resposta.content.decode("utf-8-sig")
    assert "'=1+1;X;'@cat;Produto;un;1234,56;;sim" in texto
    assert "=1+1" not in como(BIA).get("/api/products/export.csv").text
    colunas = {"name": 0, "code": 1, "category": 2, "price": 5}
    r = _ok(_importar(como(ANA), resposta.content, colunas, "update"))
    assert r["updated"] == 1 and r["errors"] == []
    p = _ok(como(ANA).get("/api/products"))["products"][0]
    assert (p["name"], p["category"], p["price_cents"]) == ("=1+1", "@cat", 123456)
