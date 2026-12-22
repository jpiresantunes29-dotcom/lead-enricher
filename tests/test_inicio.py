"""Tela inicial e busca geral."""
from tests.test_contatos import ANA, BIA, _criar, _lead, como, db  # noqa: F401


def test_resumo_do_dia(como, db):  # noqa: F811
    ana = como(ANA)
    vazio = ana.get("/api/home").json()
    assert vazio["open"] == {"count": 0, "value_cents": 0}
    assert len(vazio["pipeline"]["stages"]) == 4

    aberto = ana.post("/api/deals", json={"title": "Site", "value_cents": 5000}).json()
    ganho = ana.post("/api/deals", json={"title": "Plano", "value_cents": 700}).json()
    ana.post("/api/deals", json={"title": "Sem tarefa"})
    for negocio in (aberto, ganho):
        ana.post(f"/api/deals/{negocio['id']}/activities",
                 json={"type": "call", "due_at": "2026-01-01T10:00:00Z"})
    ana.post(f"/api/deals/{ganho['id']}/close", json={"status": "won"})
    dados = ana.get("/api/home").json()
    assert dados["open"] == {"count": 2, "value_cents": 5000}
    assert dados["won_month"] == {"count": 1, "value_cents": 700}
    assert dados["no_task"] == 1
    assert dados["tasks"]["overdue"] == 1 and dados["tasks"]["today"] == 0
    assert dados["tasks"]["items"][0]["deal"] == {"id": aberto["id"], "title": "Site"}
    assert dados["pipeline"]["stages"][0]["count"] == 2
    assert como(BIA).get("/api/home").json()["open"]["count"] == 0


def test_busca_geral_so_na_propria_conta(como, db):  # noqa: F811
    lead = _lead(db, ANA)
    ana = como(ANA)
    pessoa = _criar(ana, name="Acácia", email="a@acme.com.br")["id"]
    negocio = ana.post("/api/deals", json={"title": "Acme anual"}).json()["id"]
    achados = ana.get("/api/search?q=acme").json()
    assert [achados[t][0]["id"] for t in ("deals", "contacts", "companies")] == [
        negocio, pessoa, lead]
    assert ana.get("/api/search?q=%25%25").json() == {"deals": [], "contacts": [], "companies": []}
    assert ana.get("/api/search?q=ACACIA").json()["contacts"][0]["id"] == pessoa
    assert ana.get("/api/contacts?q=acácia").json()["total"] == 1
    assert ana.get("/api/search?q=a").status_code == 422
    assert ana.get("/api/search?q=a%00b").status_code == 422
    assert como(BIA).get("/api/search?q=acme").json()["companies"] == []
