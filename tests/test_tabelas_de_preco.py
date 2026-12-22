"""Tabelas de preço: cadastro, preço próprio, ajuste em massa, isolamento e recusas."""
from decimal import Decimal

import pytest

from models.database import Member, PriceTableItem
from routers.price_tables import reajustar
from tests.test_produtos import ANA, BIA, _ok, _produto, como, db  # noqa: F401


def _tabela(c, nome="Atacado"):
    return _ok(c.post("/api/price-tables", json={"name": nome}), 201)["id"]


def _precos(c, t, filtro=""):
    return {p["name"]: p["table_cents"]
            for p in _ok(c.get(f"/api/price-tables/{t}/products?{filtro}"))["products"]}


def _preco(c, t, p, valor):
    return c.put(f"/api/price-tables/{t}/products/{p}", json={"price_cents": valor})


def _ajustar(c, t, **corpo):
    return c.post(f"/api/price-tables/{t}/adjust", json=corpo)


def test_criar_renomear_desligar_excluir(como, db):
    ana = como(ANA)
    t = _tabela(ana)
    assert ana.post("/api/price-tables", json={"name": "atacado"}).status_code == 409
    for nome in (" ", "a" * 81):
        assert ana.post("/api/price-tables", json={"name": nome}).status_code == 422
    assert _ok(ana.patch(f"/api/price-tables/{t}", json={"name": "Varejo"}))["name"] == "Varejo"
    assert _ok(ana.patch(f"/api/price-tables/{t}", json={"active": False}))["active"] is False
    p = _produto(ana)["id"]
    _ok(_preco(ana, t, p, 500))
    assert _ok(ana.get("/api/price-tables"))["tables"][0]["own_prices"] == 1
    _ok(ana.delete(f"/api/price-tables/{t}"), 204)
    assert db.query(PriceTableItem).count() == 0


def test_preco_proprio_ou_normal_e_no_catalogo(como):
    ana = como(ANA)
    t = _tabela(ana)
    a = _produto(ana, name="A", price_cents=1000)["id"]
    _produto(ana, name="B", price_cents=2000)
    _ok(_preco(ana, t, a, 800))
    assert _precos(ana, t) == {"A": 800, "B": None}
    catalogo = _ok(ana.get(f"/api/products?price_table={t}"))["products"]
    assert [(p["price_cents"], p["table_cents"]) for p in catalogo] == [(1000, 800), (2000, None)]
    assert "table_cents" not in _ok(ana.get("/api/products"))["products"][0]
    _ok(_preco(ana, t, a, None))
    assert _precos(ana, t)["A"] is None
    assert _preco(ana, t, a, -1).status_code == 422
    assert _preco(ana, t, 999, 1).status_code == 404
    # Excluir o produto leva o preço dele junto.
    _ok(_preco(ana, t, a, 1))
    _ok(ana.delete(f"/api/products/{a}"), 204)
    assert _precos(ana, t) == {"B": None}


@pytest.mark.parametrize("centavos,pct,novo", [
    (1005, "10", 1106), (1, "50", 2), (1, "-50", 1), (999, "-100", 0),
    (333, "0.5", 335), (100, "1000", 1100),
])
def test_reajuste_arredonda_em_centavos(centavos, pct, novo):
    assert reajustar(centavos, Decimal(pct)) == novo


def test_ajuste_em_massa_com_previa(como):
    ana = como(ANA)
    t = _tabela(ana)
    a = _produto(ana, name="A", price_cents=1005, category="Bebidas")["id"]
    _produto(ana, name="B", price_cents=2000)
    _produto(ana, name="Desligado", price_cents=100, active=False)
    previa = _ok(_ajustar(ana, t, percent="10"))
    assert previa["count"] == 2
    assert previa["changes"][0] == {"name": "A", "from_cents": 1005, "to_cents": 1106}
    assert _precos(ana, t) == {"A": None, "B": None}
    assert _ok(_ajustar(ana, t, percent="10", version=previa["version"]))["count"] == 2
    assert _precos(ana, t) == {"A": 1106, "B": 2200}
    # Sobre o preço da tabela, repetir o mesmo pedido não aplica duas vezes.
    outra = _ok(_ajustar(ana, t, percent="-10", base="table", category="Bebidas"))
    assert outra["changes"] == [{"name": "A", "from_cents": 1106, "to_cents": 995}]
    pedido = dict(percent="-10", base="table", category="Bebidas", version=outra["version"])
    _ok(_ajustar(ana, t, **pedido))
    assert _ajustar(ana, t, **pedido).status_code == 409
    assert _precos(ana, t) == {"A": 995, "B": 2200}
    # Preço mudou entre a prévia e o gravar: recusa.
    previa = _ok(_ajustar(ana, t, percent="5"))
    _ok(ana.patch(f"/api/products/{a}", json={"price_cents": 5000}))
    assert _ajustar(ana, t, percent="5", version=previa["version"]).status_code == 409


@pytest.mark.parametrize("corpo", [
    {}, {"percent": "-100.01"}, {"percent": "1000.01"}, {"percent": "1.005"},
    {"percent": "NaN"}, {"percent": "Infinity"}, {"percent": "1", "base": "outra"},
])
def test_ajuste_invalido(como, corpo):
    ana = como(ANA)
    assert _ajustar(ana, _tabela(ana), **corpo).status_code == 422


def test_limite_de_tabelas(como):
    ana = como(ANA)
    for n in range(30):
        _tabela(ana, f"T{n}")
    assert ana.post("/api/price-tables", json={"name": "Mais uma"}).status_code == 422


def test_outra_equipe_nao_ve_nem_altera(como):
    ana = como(ANA)
    t = _tabela(ana)
    p = _produto(ana)["id"]
    bia = como(BIA)
    assert _ok(bia.get("/api/price-tables"))["tables"] == []
    for resposta in (
        bia.patch(f"/api/price-tables/{t}", json={"name": "x"}),
        bia.delete(f"/api/price-tables/{t}"),
        bia.get(f"/api/price-tables/{t}/products"),
        bia.get(f"/api/products?price_table={t}"),
        _preco(bia, t, p, 1),
        _ajustar(bia, t, percent="1"),
        _preco(bia, _tabela(bia), p, 1),
    ):
        assert resposta.status_code == 404, resposta.text


def test_vendedor_le_as_ligadas_e_nao_altera(como, db):
    ana = como(ANA)
    ligada, desligada = _tabela(ana, "Ligada"), _tabela(ana, "Desligada")
    _ok(ana.patch(f"/api/price-tables/{desligada}", json={"active": False}))
    p = _produto(ana)["id"]
    assert ana.get(f"/api/products?price_table={desligada}").status_code == 404
    db.add(Member(user_id=BIA, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()
    bia = como(BIA)
    lista = _ok(bia.get("/api/price-tables"))
    assert [t["id"] for t in lista["tables"]] == [ligada] and lista["can_manage"] is False
    _ok(bia.get(f"/api/price-tables/{ligada}/products"))
    assert bia.get(f"/api/price-tables/{desligada}/products").status_code == 404
    for resposta in (
        bia.post("/api/price-tables", json={"name": "x"}),
        bia.patch(f"/api/price-tables/{ligada}", json={"name": "x"}),
        bia.delete(f"/api/price-tables/{ligada}"),
        _preco(bia, ligada, p, 1),
        _ajustar(bia, ligada, percent="1"),
    ):
        assert resposta.status_code == 403, resposta.text
