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
from models.database import Activity, Base, Deal, DealEvent, Member, Quote, QuoteItem, get_db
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


# ── Atividades, equipe e orçamentos ──────────────────────────────────────────
ABAS = ("activities", "team", "quotes")


@pytest.fixture
def equipe(como, db, cenario):
    """Bia vendedora, Caio desativado com números e Duda desativado sem nada."""
    org = db.get(Member, ANA).org_id
    db.get(Member, ANA).name = "Ana"
    db.add_all([
        Member(user_id=BIA, org_id=org, role="seller", name="Bia"),
        Member(user_id="caio", org_id=org, role="seller", name="=Caio", active=False),
        Member(user_id="duda", org_id=org, role="seller", name="Duda", active=False),
    ])
    db.commit()
    e = cenario["stages"]
    _negocio(db, e[0], "Da Bia", 40_00, _em(1, 5), "won", _em(1, 9), dono=BIA)
    caio = _negocio(db, e[0], "Do Caio", 30_00, _em(1, 5), "lost", _em(1, 9), "x", dono="caio")
    for tipo, extra in (("call", {"completed_at": _em(1, 8)}), ("task", {"due_at": _em(1, 8)}),
                        ("note", {"completed_at": _em(1, 8)})):
        db.add(Activity(deal_id=caio.id, user_id=BIA, type=tipo, created_at=_em(1, 7), **extra))
    for numero, situacao, total in ((1, "approved", 270_00), (2, "rejected", 50_00),
                                    (3, "approved", 100_00), (4, "draft", 10_00)):
        orcamento = Quote(org_id=org, deal_id=caio.id, number=numero, status=situacao,
                          total_cents=total, created_at=_em(1, 10))
        orcamento.items = [QuoteItem(position=1, description="=Plano", quantity=3 if numero == 1 else 1,
                                     unit_cents=100_00, discount_pct=10 if numero == 1 else 0)]
        db.add(orcamento)
    db.commit()


def _aba(cliente, aba, query=JAN_FEV):
    resp = cliente.get(f"/api/reports/{aba}?{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_atividades(como, equipe):
    r = _aba(como(ANA), "activities")
    # Só a ligação e a tarefa da Bia foram criadas no período; a nota não conta.
    assert r["totals"] == {"created": 2, "completed": 4, "overdue": 2}
    tipos = {t["type"]: (t["created"], t["completed"], t["overdue"]) for t in r["types"]}
    assert tipos == {"call": (1, 3, 0), "meeting": (0, 1, 0), "task": (1, 0, 2)}
    assert [(p["name"], p["completed"], p["overdue"]) for p in r["people"]] == [
        ("Ana", 3, 1), ("Bia", 1, 1)]
    assert [p["name"] for p in _aba(como(BIA), "activities")["people"]] == ["Bia"]


def test_equipe_com_desativado_e_vendedor(como, equipe):
    pessoas = {p["name"]: p for p in _aba(como(ANA), "team")["people"]}
    assert set(pessoas) == {"Ana", "Bia", "=Caio"}
    assert pessoas["Ana"]["won"] == {"count": 2, "value_cents": 400_00}
    assert pessoas["Ana"]["open"] == {"count": 1, "value_cents": 200_00}
    assert (pessoas["Ana"]["win_rate"], pessoas["Ana"]["completed"]) == (0.5, 3)
    assert (pessoas["Bia"]["win_rate"], pessoas["Bia"]["completed"]) == (1.0, 1)
    assert (pessoas["=Caio"]["active"], pessoas["=Caio"]["win_rate"]) == (False, 0.0)
    assert [p["name"] for p in _aba(como(BIA), "team")["people"]] == ["Bia"]
    csv_da_bia = como(BIA).get(f"/api/reports/team.csv?{JAN_FEV}").text
    assert "Bia" in csv_da_bia and "Ana" not in csv_da_bia


def test_orcamentos(como, equipe):
    r = _aba(como(ANA), "quotes")
    assert r["total"] == {"count": 4, "value_cents": 430_00}
    assert [(s["status"], s["count"], s["value_cents"]) for s in r["statuses"]] == [
        ("draft", 1, 10_00), ("sent", 0, 0), ("approved", 2, 370_00), ("rejected", 1, 50_00)]
    assert r["approval_rate"] == 2 / 3
    # 3 × 100 com 10% de desconto mais 1 × 100.
    assert r["products"] == [{"name": "=Plano", "quantity": 4.0, "value_cents": 370_00}]


def test_abas_sem_dados_no_periodo_e_em_outra_organizacao(como, equipe):
    for cliente, query in ((como(ANA), "start=2024-01-01&end=2024-01-31"),
                           (como("outra-org"), JAN_FEV)):
        assert _aba(cliente, "activities", query)["types"] == []
        orcamentos = _aba(cliente, "quotes", query)
        assert (orcamentos["approval_rate"], orcamentos["products"]) == (None, [])
    alheia = _aba(como("outra-org"), "team")["people"]
    assert [(p["won"]["count"], p["open"]["count"], p["win_rate"]) for p in alheia] == [(0, 0, None)]


@pytest.mark.parametrize("aba", ABAS)
def test_csv_das_abas(como, equipe, aba):
    resp = como(ANA).get(f"/api/reports/{aba}.csv?{JAN_FEV}")
    assert resp.status_code == 200 and "attachment" in resp.headers["content-disposition"]
    celulas = [c for linha in csv.reader(io.StringIO(resp.content.decode("utf-8-sig")),
                                         delimiter=";") for c in linha]
    assert not [c for c in celulas if c.startswith("=")]
    assert como(ANA).get(f"/api/reports/{aba}.csv?start=2026-02-01&end=2026-01-01").status_code == 422
