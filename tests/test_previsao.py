"""Previsão de fechamento e origem no negócio."""
import json
from datetime import timedelta

from models.database import CatalogItem, Contact, Deal, Member, utcnow
from services.filtros import FUSO
from tests.test_cadastros import ANA, BIA, ORIGENS, _itens, _ok, como, db  # noqa: F401


def _criar(c, titulo, status=201, **extra):
    return _ok(c.post("/api/deals", json={"title": titulo, **extra}), status)


def _titulos(c, campo, op, valor=None):
    cond = {"field": campo, "op": op, **({} if valor is None else {"value": valor})}
    filtro = {"match": "and", "groups": [{"match": "and", "conditions": [cond]}]}
    quadro = _ok(c.get("/api/deals", params={"filter": json.dumps(filtro)}))
    return sorted(d["title"] for d in quadro["deals"])


def test_criar_editar_e_limpar(como):
    ana = como(ANA)
    vazio = _criar(ana, "Sem nada")
    assert vazio["expected_close"] is None and vazio["source"] is None
    n = _criar(ana, "Com tudo", expected_close="2026-03-01", source="  Feira  de  maio ")
    assert (n["expected_close"], n["source"]) == ("2026-03-01", "Feira de maio")
    url = f"/api/deals/{n['id']}"
    # Campo não enviado fica como está.
    assert _ok(ana.patch(url, json={"title": "Outro"}))["expected_close"] == "2026-03-01"
    novo = _ok(ana.patch(url, json={"expected_close": "2026-04-02", "source": "Site"}))
    assert (novo["expected_close"], novo["source"]) == ("2026-04-02", "Site")
    limpo = _ok(ana.patch(url, json={"expected_close": "", "source": ""}))
    assert limpo["expected_close"] is None and limpo["source"] is None
    detalhe = _ok(ana.get(url))["events"][0]["detail"]
    assert detalhe == {"expected_close": ["2026-04-02", None], "source": ["Site", None]}
    for ruim in ("01/03/2026", "2026-02-30", "2026-03-01T00:00:00", 0, "1800-01-01"):
        _ok(ana.patch(url, json={"expected_close": ruim}), 422)
    _ok(ana.patch(url, json={"source": "x" * 61}), 422)


def test_lista_fechada_renomear_e_uso(como, db):  # noqa: F811
    ana = como(ANA)
    antigo = _criar(ana, "Antigo", source="Rádio")
    _ok(ana.post(ORIGENS + "/customize"), 200)
    _criar(ana, "Fora", status=422, source="Jornal")
    n = _criar(ana, "Dentro", source="feira")
    assert n["source"] == "Feira"
    _ok(ana.patch(f"/api/deals/{n['id']}", json={"source": "Jornal"}), 422)
    # O valor que o negócio já tinha continua aceito.
    _ok(ana.patch(f"/api/deals/{antigo['id']}", json={"source": "Rádio"}))
    org = db.get(Member, ANA).org_id
    db.add(Contact(org_id=org, owner_id=ANA, name="Lia", source="Feira"))
    db.commit()
    item = _itens(ana, ORIGENS)["Feira"]
    assert item["used_by"] == 2
    _ok(ana.patch(f"{ORIGENS}/{item['id']}", json={"name": "Evento"}))
    assert db.get(Deal, n["id"]).source == "Evento"
    assert db.query(Contact.source).scalar() == "Evento"
    # Usada só em negócio: também não se exclui.
    db.query(Contact).delete()
    db.commit()
    _ok(ana.delete(f"{ORIGENS}/{item['id']}"))
    assert db.get(CatalogItem, item["id"]).active is False


def test_filtro_e_outra_organizacao(como):
    hoje = utcnow().astimezone(FUSO).date()
    ana = como(ANA)
    n = _criar(ana, "Ontem", expected_close=str(hoje - timedelta(days=1)), source="Site")
    _criar(ana, "Hoje", expected_close=str(hoje))
    _criar(ana, "Sem data")
    assert _titulos(ana, "expected_close", "before", str(hoje)) == ["Ontem"]
    assert _titulos(ana, "expected_close", "eq", str(hoje)) == ["Hoje"]
    assert _titulos(ana, "expected_close", "between", [str(hoje - timedelta(days=1)), str(hoje)]) == [
        "Hoje", "Ontem"]
    assert _titulos(ana, "expected_close", "next_days", 7) == ["Hoje"]
    assert _titulos(ana, "expected_close", "empty") == ["Sem data"]
    assert _titulos(ana, "source", "eq", "site") == ["Ontem"]
    bia = como(BIA)
    _ok(bia.patch(f"/api/deals/{n['id']}", json={"source": "x"}), 404)
    assert _titulos(bia, "expected_close", "before", str(hoje)) == []
