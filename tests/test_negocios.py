"""Funil de negócios: o caminho inteiro, as recusas e o isolamento entre contas."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Base, Lead, Member, Org, get_db

ANA = "ana-111"
BIA = "bia-222"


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
    """Cliente HTTP que troca de usuário a cada chamada: como(ANA).get(...)."""
    antes = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _lead(db, user_id):
    lead = Lead(user_id=user_id, raw_input_domain="acme.com.br", domain="acme.com.br",
                company_name="Acme", status="enriched")
    db.add(lead)
    db.commit()
    return lead.id


def _criar(cliente, **campos):
    resp = cliente.post("/api/deals", json={"title": "Site novo", **campos})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _etapas(cliente):
    return [e["id"] for e in cliente.get("/api/deals").json()["pipeline"]["stages"]]


def test_caminho_inteiro_da_empresa_ao_negocio_ganho(como, db):
    ana = como(ANA)
    etapas = _etapas(ana)
    negocio = _criar(ana, lead_id=_lead(db, ANA), value_cents=250000)
    assert negocio["stage_id"] == etapas[0]
    assert negocio["lead"]["name"] == "Acme"

    url = f"/api/deals/{negocio['id']}"
    movido = ana.patch(f"{url}/stage", json={"from_stage_id": etapas[0], "to_stage_id": etapas[2]})
    assert movido.json()["stage_id"] == etapas[2]
    assert ana.post(f"{url}/close", json={"status": "won"}).json()["closed_at"]

    quadro = ana.get("/api/deals?status=won").json()
    assert [n["id"] for n in quadro["deals"]] == [negocio["id"]]
    assert quadro["totals"]["won"] == {"count": 1, "value_cents": 250000}
    assert quadro["totals"]["open"]["count"] == 0
    assert [e["kind"] for e in ana.get(url).json()["events"]] == ["won", "moved", "created"]


def test_primeiro_acesso_cria_uma_organizacao_so(como, db):
    como(ANA).get("/api/deals")
    como(ANA).get("/api/deals")
    assert db.query(Org).count() == 1
    assert db.get(Member, ANA).role == "admin"


def test_perder_exige_motivo_e_reabrir_limpa(como):
    ana = como(ANA)
    url = f"/api/deals/{_criar(ana)['id']}"
    assert ana.post(f"{url}/close", json={"status": "lost", "reason": "  "}).status_code == 422
    perdido = ana.post(f"{url}/close", json={"status": "lost", "reason": "Preço"}).json()
    assert (perdido["status"], perdido["lost_reason"]) == ("lost", "Preço")
    reaberto = ana.post(f"{url}/close", json={"status": "open"}).json()
    assert (reaberto["status"], reaberto["lost_reason"], reaberto["closed_at"]) == ("open", None, None)
    assert ana.post(f"{url}/close", json={"status": "open"}).status_code == 409


def test_negocio_encerrado_nao_muda(como):
    ana = como(ANA)
    a, b, *_ = _etapas(ana)
    url = f"/api/deals/{_criar(ana)['id']}"
    ana.post(f"{url}/close", json={"status": "won"})
    assert ana.patch(f"{url}/stage", json={"from_stage_id": a, "to_stage_id": b}).status_code == 409
    assert ana.patch(url, json={"value_cents": 1}).status_code == 409
    assert ana.post(f"{url}/close", json={"status": "lost", "reason": "x"}).status_code == 409


def test_mudanca_a_partir_de_etapa_antiga_e_recusada(como):
    ana = como(ANA)
    a, b, c, _ = _etapas(ana)
    url = f"/api/deals/{_criar(ana)['id']}/stage"
    assert ana.patch(url, json={"from_stage_id": a, "to_stage_id": b}).status_code == 200
    assert ana.patch(url, json={"from_stage_id": a, "to_stage_id": c}).status_code == 409


def test_editar_registra_antes_e_depois(como):
    ana = como(ANA)
    url = f"/api/deals/{_criar(ana, value_cents=100)['id']}"
    ana.patch(url, json={"value_cents": 500, "title": "Site novo"})
    evento = ana.get(url).json()["events"][0]
    assert (evento["kind"], evento["detail"]) == ("edited", {"value_cents": [100, 500]})


@pytest.mark.parametrize("corpo", [
    {"title": "   "}, {"title": "x" * 201}, {"title": "x", "value_cents": -1},
    {"title": "x", "stage_id": 9999}, {"title": "x", "lead_id": 9999},
])
def test_entrada_invalida(como, corpo):
    assert como(ANA).post("/api/deals", json=corpo).status_code == 422


def test_uma_conta_nao_alcanca_o_negocio_da_outra(como, db):
    etapa_ana = _etapas(como(ANA))[0]
    lead_ana = _lead(db, ANA)
    url = f"/api/deals/{_criar(como(ANA))['id']}"

    bia = como(BIA)
    etapa_bia = _etapas(bia)[0]
    assert bia.get("/api/deals").json()["deals"] == []
    assert bia.get(url).status_code == 404
    assert bia.patch(url, json={"title": "x"}).status_code == 404
    assert bia.post(f"{url}/close", json={"status": "won"}).status_code == 404
    assert bia.delete(url).status_code == 404
    assert bia.post("/api/deals", json={"title": "x", "stage_id": etapa_ana}).status_code == 422
    assert bia.post("/api/deals", json={"title": "x", "lead_id": lead_ana}).status_code == 422
    assert como(ANA).patch(f"{url}/stage", json={
        "from_stage_id": etapa_ana, "to_stage_id": etapa_bia}).status_code == 422


def test_vendedor_ve_mas_nao_altera_negocio_do_colega(como, db):
    url = f"/api/deals/{_criar(como(ANA))['id']}"
    db.add(Member(user_id=BIA, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()
    assert como(BIA).get(url).status_code == 200
    assert como(BIA).delete(url).status_code == 403
    assert como(ANA).delete(url).status_code == 204
    assert como(ANA).get(url).status_code == 404
