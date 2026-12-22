"""Relatórios de vendas: contas conferidas à mão, fuso, isolamento, recusas e CSV."""
import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Activity, Base, Deal, DealEvent, Member, get_db
from routers import reports

if not any(getattr(r, "path", "") == "/api/reports/sales" for r in app.routes):
    app.include_router(reports.router)

ANA = "ana-111"
BIA = "bia-222"
JAN_FEV = "start=2026-01-01&end=2026-02-28"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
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


def _em(mes, dia, hora=12):
    return datetime(2026, mes, dia, hora, tzinfo=UTC)


def _negocio(db, etapa, titulo, valor, criado, status="open", fechado=None, motivo=None,
             dono=ANA, caminho=()):
    negocio = Deal(org_id=db.get(Member, dono).org_id, owner_id=dono, stage_id=etapa["id"],
                   title=titulo, value_cents=valor, status=status, lost_reason=motivo,
                   created_at=criado, closed_at=fechado, stage_since=criado)
    db.add(negocio)
    db.flush()
    for de, para in zip(caminho, caminho[1:]):
        db.add(DealEvent(deal_id=negocio.id, user_id=dono, kind="moved",
                         detail={"from": de, "to": para}))
    db.commit()
    return negocio


@pytest.fixture
def cenario(como, db):
    funil = como(ANA).get("/api/pipelines").json()[0]
    e = funil["stages"]
    nomes = [s["name"] for s in e]
    _negocio(db, e[2], "Ganho A", 100_00, _em(1, 2), "won", _em(1, 12),
             caminho=nomes[:3])
    # 1º de fevereiro às 2h UTC ainda é 31 de janeiro em Brasília.
    _negocio(db, e[0], "=Ganho B", 300_00, _em(1, 12), "won", datetime(2026, 2, 1, 2, tzinfo=UTC))
    _negocio(db, e[1], "Perda 1", 50_00, _em(1, 3), "lost", _em(2, 10), "Preço alto")
    _negocio(db, e[0], "Perda 2", 70_00, _em(1, 4), "lost", _em(2, 11), "preco  ALTO",
             caminho=(nomes[0], nomes[1], "Etapa que sumiu", nomes[0]))
    _negocio(db, e[0], "Aberto", 200_00, _em(2, 5))
    # Fora do período: criado e encerrado antes.
    antigo = _negocio(db, e[0], "Antigo", 999_00, datetime(2025, 6, 1, tzinfo=UTC), "won",
                      datetime(2025, 7, 1, tzinfo=UTC))
    db.add_all([
        Activity(deal_id=antigo.id, user_id=ANA, type="call", completed_at=_em(1, 5)),
        Activity(deal_id=antigo.id, user_id=ANA, type="call", completed_at=_em(1, 6)),
        Activity(deal_id=antigo.id, user_id=ANA, type="meeting", completed_at=_em(2, 6)),
        Activity(deal_id=antigo.id, user_id=ANA, type="task", due_at=_em(2, 6)),
    ])
    db.commit()
    return funil


def _relatorio(cliente, query=JAN_FEV):
    resp = cliente.get(f"/api/reports/sales?{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_numeros_do_periodo(como, cenario):
    r = _relatorio(como(ANA))
    s = r["summary"]
    assert s["created"] == {"count": 5, "value_cents": 720_00}
    assert s["won"] == {"count": 2, "value_cents": 400_00}
    assert s["lost"] == {"count": 2, "value_cents": 120_00}
    assert (s["win_rate"], s["avg_ticket_cents"]) == (0.5, 200_00)
    # Ganho A levou 10 dias; Ganho B, 19 dias e 14 horas.
    assert s["avg_cycle_days"] == 14.8
    assert r["loss_reasons"] == [{"reason": r["loss_reasons"][0]["reason"],
                                  "count": 2, "value_cents": 120_00}]
    assert r["activities"] == [{"type": "call", "count": 2}, {"type": "meeting", "count": 1}]


def test_mes_no_fuso_local_e_meses_zerados(como, cenario):
    meses = _relatorio(como(ANA), "start=2026-01-01&end=2026-03-31")["months"]
    assert [(m["month"], m["won"]["count"], m["lost"]["count"]) for m in meses] == [
        ("2026-01", 2, 0), ("2026-02", 0, 2), ("2026-03", 0, 0)]
    fevereiro = _relatorio(como(ANA), "start=2026-02-01&end=2026-02-28")
    assert fevereiro["summary"]["won"]["count"] == 0
    assert _relatorio(como(ANA), "start=2026-01-31&end=2026-01-31")["summary"]["won"]["count"] == 1


def test_etapas_e_conversao(como, cenario):
    funil = _relatorio(como(ANA))["funnels"][0]
    etapas = funil["stages"]
    probabilidade = cenario["stages"][0]["win_probability"]
    assert (etapas[0]["open"], etapas[0]["value_cents"]) == (1, 200_00)
    assert etapas[0]["forecast_cents"] == 200_00 * probabilidade // 100
    parado = (datetime.now(UTC) - _em(2, 5)) / timedelta(days=1)
    assert etapas[0]["avg_days"] == pytest.approx(parado, abs=0.2)
    assert etapas[1]["avg_days"] is None
    # Chegaram: 5 na primeira; Ganho A, Perda 1 e Perda 2 na segunda; só Ganho A na terceira.
    assert [e["reached"] for e in etapas[:4]] == [5, 3, 1, 0]
    assert [e["conversion"] for e in etapas[:4]] == [None, 0.6, pytest.approx(1 / 3), 0]
    # Os dois movimentos que citam a etapa apagada.
    assert funil["unmatched_events"] == 2


def test_isolamento_e_filtro_de_funil(como, db, cenario):
    bia = como(BIA)
    r = _relatorio(bia)
    assert r["summary"]["created"]["count"] == 0 and r["summary"]["won"]["count"] == 0
    assert r["activities"] == [] and r["loss_reasons"] == []
    assert bia.get(f"/api/reports/sales?pipeline_id={cenario['id']}").status_code == 404
    assert bia.get(f"/api/reports/sales.csv?pipeline_id={cenario['id']}").status_code == 404
    assert len(como(BIA).get(f"/api/reports/sales.csv?{JAN_FEV}").text.splitlines()) == 1

    ana = como(ANA)
    outro = ana.post("/api/pipelines", json={"name": "Parceiros"}).json()
    r = _relatorio(ana, f"{JAN_FEV}&pipeline_id={outro['id']}")
    assert r["summary"]["created"]["count"] == 0 and r["activities"] == []
    assert [f["name"] for f in r["funnels"]] == ["Parceiros"]
    assert len(_relatorio(ana)["funnels"]) == 2


def test_vazio(como):
    r = _relatorio(como(ANA), "")
    assert r["summary"] == {
        "created": {"count": 0, "value_cents": 0}, "won": {"count": 0, "value_cents": 0},
        "lost": {"count": 0, "value_cents": 0}, "win_rate": None,
        "avg_ticket_cents": None, "avg_cycle_days": None}
    assert (datetime.fromisoformat(r["end"]) - datetime.fromisoformat(r["start"])).days == 89
    assert all(e["conversion"] is None and e["reached"] == 0 for e in r["funnels"][0]["stages"])


@pytest.mark.parametrize("query", [
    "start=2026-02-01&end=2026-01-01", "start=2023-01-01&end=2026-01-01",
    "start=1999-12-31&end=2000-01-31", "end=2101-01-01", "start=ontem", "pipeline_id=x",
])
@pytest.mark.parametrize("rota", ["sales", "sales.csv"])
def test_entradas_invalidas(como, rota, query):
    assert como(ANA).get(f"/api/reports/{rota}?{query}").status_code == 422


def test_csv(como, cenario):
    resp = como(ANA).get(f"/api/reports/sales.csv?{JAN_FEV}")
    assert resp.status_code == 200
    assert resp.content.startswith(b"\xef\xbb\xbf")
    assert "attachment" in resp.headers["content-disposition"]
    linhas = list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig")), delimiter=";"))
    assert linhas[0][0] == "Negócio" and len(linhas) == 5
    assert [linha[0] for linha in linhas[1:]] == ["Perda 2", "Perda 1", "'=Ganho B", "Ganho A"]
    assert linhas[3][5:10] == ["Ganho", "300,00", "12/01/2026", "31/01/2026", "19"]


def test_csv_respeita_o_limite(como, cenario, monkeypatch):
    monkeypatch.setattr(reports, "LIMITE_DO_CSV", 2)
    resp = como(ANA).get(f"/api/reports/sales.csv?{JAN_FEV}")
    assert resp.headers["x-truncated"] == "2"
    assert len(resp.text.splitlines()) == 3
