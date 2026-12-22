"""Funil de negócios: o caminho inteiro, as recusas e o isolamento entre contas."""
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Activity, Base, Deal, Lead, Member, Org, get_db
from services.people import optout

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


# ── Funis e etapas ───────────────────────────────────────────────────────────
def _funil(cliente):
    return cliente.get("/api/pipelines").json()[0]


def test_editar_etapas_troca_ordem_cria_e_remove(como):
    ana = como(ANA)
    funil = _funil(ana)
    a, b, c, d = funil["stages"]
    novas = [{**c, "name": "Orçamento"}, a, {"name": "Assinatura", "win_probability": 95}, b]
    salvo = ana.put(f"/api/pipelines/{funil['id']}", json={"name": "Comercial", "stages": novas})
    assert salvo.status_code == 200, salvo.text
    assert [e["name"] for e in salvo.json()["stages"]] == [
        "Orçamento", "Qualificação", "Assinatura", "Reunião"]
    assert salvo.json()["stages"][0]["id"] == c["id"]
    assert _funil(ana) == salvo.json()


def test_etapa_com_negocio_nao_sai(como):
    ana = como(ANA)
    funil = _funil(ana)
    _criar(ana)
    corpo = {"name": "Vendas", "stages": funil["stages"][1:]}
    resp = ana.put(f"/api/pipelines/{funil['id']}", json=corpo)
    assert resp.status_code == 409 and "Qualificação" in resp.json()["detail"]
    assert _funil(ana) == funil


@pytest.mark.parametrize("mexer", [
    lambda e: [], lambda e: [e[0], e[0]], lambda e: [e[0], {**e[1], "name": " qualificação "}],
    lambda e: [{**e[0], "win_probability": 101}], lambda e: [{**e[0], "stale_days": 0}],
    lambda e: [{**e[0], "id": 999}],
])
def test_etapas_invalidas(como, mexer):
    ana = como(ANA)
    funil = _funil(ana)
    resp = ana.put(f"/api/pipelines/{funil['id']}",
                   json={"name": "Vendas", "stages": mexer(funil["stages"])})
    assert resp.status_code in (409, 422)
    assert _funil(ana) == funil


def test_varios_funis(como):
    ana = como(ANA)
    primeiro = _funil(ana)["id"]
    assert ana.delete(f"/api/pipelines/{primeiro}").status_code == 409
    assert ana.post("/api/pipelines", json={"name": "Vendas"}).status_code == 409
    segundo = ana.post("/api/pipelines", json={"name": "Parcerias"}).json()
    _criar(ana, stage_id=segundo["stages"][0]["id"])
    assert ana.get("/api/deals").json()["deals"] == []
    assert len(ana.get(f"/api/deals?pipeline_id={segundo['id']}").json()["deals"]) == 1
    assert ana.delete(f"/api/pipelines/{segundo['id']}").status_code == 409
    assert ana.delete(f"/api/pipelines/{primeiro}").status_code == 204


def test_funil_de_outra_conta_e_de_vendedor(como, db):
    funil = _funil(como(ANA))
    corpo = {"name": "x", "stages": funil["stages"]}
    url = f"/api/pipelines/{funil['id']}"
    assert como("caio-3").put(url, json=corpo).status_code == 404
    assert como("caio-3").delete(url).status_code == 404
    assert como("caio-3").get(f"/api/deals?pipeline_id={funil['id']}").status_code == 404
    db.add(Member(user_id=BIA, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()
    assert como(BIA).put(url, json=corpo).status_code == 403
    assert como(BIA).post("/api/pipelines", json={"name": "y"}).status_code == 403


# ── Filtros, lote e duplicado ────────────────────────────────────────────────
def _titulos(cliente, filtro):
    return {n["title"] for n in cliente.get(f"/api/deals?{filtro}").json()["deals"]}


def test_filtros(como, db):
    ana = como(ANA)
    url = f"/api/deals/{_criar(ana, title='Site 100%', value_cents=500)['id']}"
    _criar(ana, title="Contrato", value_cents=9000, lead_id=_lead(db, ANA))
    parado = _criar(ana, title="Antigo")["id"]
    ana.post(f"{url}/activities", json={"type": "task", "due_at": "2020-01-01T10:00:00Z"})
    db.get(Deal, parado).stage_since = datetime(2020, 1, 1, tzinfo=UTC)
    db.commit()
    assert _titulos(ana, "q=acme") == {"Contrato"}
    assert _titulos(ana, "q=%25") == {"Site 100%"}
    assert _titulos(ana, "min_cents=500&max_cents=8000") == {"Site 100%"}
    assert _titulos(ana, "attention=overdue") == {"Site 100%"}
    assert _titulos(ana, "attention=no_task") == {"Contrato", "Antigo"}
    assert _titulos(ana, "attention=stale") == {"Antigo"}
    assert ana.get("/api/deals").json()["forecast_cents"] == 950


def test_lote_pula_o_que_nao_pode(como):
    ana = como(ANA)
    a, b = _criar(ana, title="A")["id"], _criar(ana, title="B")["id"]
    alheio = _criar(como(BIA), title="C")["id"]
    ana = como(ANA)
    ana.post(f"/api/deals/{b}/close", json={"status": "won"})
    ids = [a, b, alheio]

    def lote(**corpo):
        return ana.post("/api/deals/bulk", json={"ids": ids, **corpo})

    assert lote(action="move", to_stage_id=_etapas(ana)[2]).json() == {"done": 1, "skipped": 2}
    assert lote(action="lost").status_code == 422
    assert lote(action="move").status_code == 422
    assert lote(action="lost", reason="Preço").json()["done"] == 1
    assert lote(action="open").json()["done"] == 2
    assert lote(action="delete").json() == {"done": 2, "skipped": 1}
    assert como(BIA).get(f"/api/deals/{alheio}").status_code == 200


def test_avisa_duplicado_e_deixa_confirmar(como, db):
    ana = como(ANA)
    lead = _lead(db, ANA)
    primeiro = _criar(ana, lead_id=lead)
    corpo = {"title": "Outro", "lead_id": lead}
    aviso = ana.post("/api/deals", json=corpo)
    assert aviso.status_code == 409
    assert aviso.json()["detail"]["duplicates"] == [
        {"kind": "deal", "id": primeiro["id"], "name": primeiro["title"]}]
    assert ana.post("/api/deals", json={**corpo, "allow_duplicate": True}).status_code == 201
    _criar(ana, title="Avulso")
    assert ana.post("/api/deals", json={"title": " avulso "}).status_code == 409
    assert como(BIA).post("/api/deals", json={"title": "Avulso"}).status_code == 201


# ── Notas e tarefas ──────────────────────────────────────────────────────────
def test_notas_e_tarefas_do_negocio(como, db):
    ana = como(ANA)
    lead = _lead(db, ANA)
    url = f"/api/deals/{_criar(ana, lead_id=lead)['id']}"
    assert ana.post(f"{url}/activities", json={"type": "note", "notes": " "}).status_code == 422
    assert ana.post(f"{url}/activities", json={"type": "task"}).status_code == 422
    nota = ana.post(f"{url}/activities", json={"type": "note", "notes": "Pediu desconto"}).json()
    tarefa = ana.post(f"{url}/activities", json={
        "type": "call", "due_at": "2020-01-01T10:00:00-03:00"}).json()
    assert tarefa["due_at"].startswith("2020-01-01T13:00:00")
    assert ana.get("/api/deals").json()["deals"][0]["next_due_at"].startswith("2020-01-01T13")
    pendente, = ana.get("/api/activities/pending").json()
    assert (pendente["deal_title"], pendente["lead_id"]) == ("Site novo", None)
    assert "Site novo" in ana.get(f"/api/activities/{tarefa['id']}/ics").text

    ana.patch(f"/api/activities/{tarefa['id']}", json={"completed": True})
    assert ana.get("/api/deals").json()["deals"][0]["next_due_at"] is None
    assert como(BIA).post(f"{url}/activities", json={
        "type": "note", "notes": "x"}).status_code == 404
    assert como(ANA).delete(f"{url}/activities/{nota['id']}").status_code == 204
    assert [a["id"] for a in ana.get(url).json()["activities"]] == [tarefa["id"]]
    ana.delete(url)
    assert db.query(Activity).count() == 0


# ── Achados da revisão ───────────────────────────────────────────────────────
def test_tarefa_de_negocio_encerrado_sai_das_filas(como):
    ana = como(ANA)
    url = f"/api/deals/{_criar(ana)['id']}"
    ana.post(f"{url}/activities", json={"type": "call", "due_at": "2026-01-01T10:00:00Z"})

    def filas():
        painel = ana.get("/api/dashboard/metrics").json()
        return (len(ana.get("/api/activities/pending").json()),
                len(ana.get("/api/agenda").json()["negocios"]), painel["followups_atrasados"])

    assert filas() == (1, 1, 1)
    assert ana.get("/api/dashboard/metrics").json()["ligacoes_realizadas"] == 0
    ana.post(f"{url}/close", json={"status": "won"})
    assert filas() == (0, 0, 0)
    ana.post(f"{url}/close", json={"status": "open"})
    assert filas() == (1, 1, 1)


def test_tarefa_segue_as_permissoes_do_negocio(como, db):
    org = (como(ANA).get("/api/deals"), db.get(Member, ANA).org_id)[1]
    db.add_all([Member(user_id=BIA, org_id=org, role="seller"),
                Member(user_id="caio-3", org_id=org, role="seller")])
    db.commit()
    url = f"/api/deals/{_criar(como(BIA))['id']}"
    tarefa = como(ANA).post(f"{url}/activities", json={
        "type": "task", "due_at": "2026-01-01T10:00:00Z"}).json()
    alvo = f"/api/activities/{tarefa['id']}"
    assert [a["id"] for a in como(BIA).get("/api/activities/pending").json()] == [tarefa["id"]]
    assert como("caio-3").patch(alvo, json={"completed": True}).status_code == 403
    assert como("de-fora").patch(alvo, json={"completed": True}).status_code == 404
    assert como(BIA).patch(alvo, json={"completed": True}).status_code == 200


def test_entradas_que_derrubavam_o_servidor(como):
    ana = como(ANA)
    url = f"/api/deals/{_criar(ana)['id']}"
    for data in ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-03:00"):
        assert ana.post(f"{url}/activities", json={"type": "task", "due_at": data}).status_code == 422
    assert ana.post("/api/deals", json={"title": "a\0b"}).status_code == 422
    assert ana.post(f"{url}/activities", json={"type": "note", "notes": "a\0b"}).status_code == 422
    assert ana.post(f"{url}/close", json={"status": "lost", "reason": "\0"}).status_code == 422
    assert ana.get("/api/deals?q=%00").status_code == 422


# ── Empresa e pessoa criadas junto ───────────────────────────────────────────
NOVOS = {"title": "Plano anual",
         "new_company": {"name": "Ótica Exemplo", "domain": "https://www.otica.com.br/contato"},
         "new_contact": {"name": "Carla Souza", "email": "carla@otica.com.br"}}


def test_cria_empresa_e_pessoa_junto(como, db):
    ana = como(ANA)
    negocio = ana.post("/api/deals", json=NOVOS).json()
    assert negocio["lead"]["domain"] == "otica.com.br"
    pessoa = ana.get(f"/api/contacts/{negocio['contact']['id']}").json()
    assert pessoa["lead"]["id"] == negocio["lead"]["id"]
    assert ana.get(f"/api/leads/{negocio['lead']['id']}").status_code == 200

    repetido = {"title": "Outro", "new_company": {"name": "otica exemplo"},
                "new_contact": {"name": "CARLA SOUZA"}}
    aviso = ana.post("/api/deals", json=repetido)
    assert aviso.status_code == 409
    assert [d["kind"] for d in aviso.json()["detail"]["duplicates"]] == ["company", "contact"]
    assert db.query(Lead).count() == 1
    assert ana.post("/api/deals", json={**repetido, "allow_duplicate": True}).status_code == 201
    assert como(BIA).post("/api/deals", json=NOVOS).status_code == 201


def test_recusa_cadastro_junto_invalido_sem_deixar_sobra(como, db):
    ana = como(ANA)
    lead = _lead(db, ANA)
    antes = db.query(Lead).count()
    for troca in ({"lead_id": lead}, {"new_company": {"name": " "}},
                  {"new_company": {"name": "X", "domain": "sem ponto"}},
                  {"new_contact": {"name": "Carla", "phone": "999"}}, {"stage_id": 9999}):
        assert ana.post("/api/deals", json={**NOVOS, **troca}).status_code in (404, 422), troca
    optout.register(db, "email", "carla@otica.com.br")
    db.commit()
    assert ana.post("/api/deals", json=NOVOS).status_code == 422
    assert db.query(Lead).count() == antes
    assert ana.get("/api/contacts").json()["total"] == 0
