"""Meu trabalho: o dia em uma chamada, o resultado na própria tela e o fim do funil antigo."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    Activity, Base, Booking, BookingPage, Deal, DealEvent, DecisionMaker, Lead, Member,
    Notification, StageTask, get_db,
)
from routers import cadence as rotas_da_cadencia, my_work
from services.activity_rules import PIPELINE_STAGES

if not any(getattr(r, "path", "") == "/api/my-work" for r in app.routes):
    app.include_router(my_work.router)

ANA = "ana-111"
BIA = "bia-222"
CAIO = "caio-333"
HOJE = rotas_da_cadencia.dia_ou_hoje(None)
INICIO, FIM = rotas_da_cadencia.limites_do_dia(HOJE)
MEIO_DIA = INICIO + timedelta(hours=12)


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


@pytest.fixture
def equipe(como, db):
    """Ana administra; Bia é da mesma equipe; Caio é de outra."""
    for quem in (ANA, BIA, CAIO):
        como(quem).get("/api/deals")
    bia = db.get(Member, BIA)
    bia.org_id, bia.role = db.get(Member, ANA).org_id, "seller"
    db.commit()


def _lead(db, user_id, nome="Acme", **campos):
    lead = Lead(**{"user_id": user_id, "raw_input_domain": f"{nome.lower()}.com.br",
                   "domain": f"{nome.lower()}.com.br", "company_name": nome,
                   "status": "enriched", **campos})
    db.add(lead)
    db.commit()
    return lead


def _atividade(db, user_id=ANA, **campos):
    a = Activity(**{"user_id": user_id, "type": "task", "due_at": MEIO_DIA, **campos})
    db.add(a)
    db.commit()
    return a


def _etapas(cliente):
    return [e["id"] for e in cliente.get("/api/deals").json()["pipeline"]["stages"]]


def _dia(cliente, **params):
    resp = cliente.get("/api/my-work", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── O dia ────────────────────────────────────────────────────────────────────
def test_o_dia_separa_cada_coisa_no_seu_lugar(como, db, equipe):
    ana = como(ANA)
    lead = _lead(db, ANA, tier=1)
    db.add(DecisionMaker(lead_id=lead.id, name="Rita", phone="(11) 98888-7777", is_primary=True))
    negocio = ana.post("/api/deals", json={"title": "Plano", "lead_id": lead.id}).json()
    atrasada = _atividade(db, lead_id=lead.id, due_at=INICIO - timedelta(minutes=1))
    hoje = _atividade(db, deal_id=negocio["id"], type="call")
    cadencia = _atividade(db, lead_id=lead.id, type="call", step="primeiro_contato")
    _atividade(db, lead_id=lead.id, due_at=FIM)
    _atividade(db, user_id=BIA, lead_id=lead.id)
    db.get(Deal, negocio["id"]).stage_since = datetime.now(UTC) - timedelta(days=30)
    db.commit()

    d = _dia(ana)
    assert d["day"] == HOJE.isoformat() and d["is_today"] is True
    assert [a["id"] for a in d["overdue"]] == [atrasada.id]
    assert d["overdue"][0]["contato"]["name"] == "Rita"
    assert d["overdue"][0]["acao"]["tel_url"] == "tel:+5511988887777"
    assert [a["id"] for a in d["today"]] == [hoje.id]
    assert d["today"][0]["acao"] is None
    assert [i["activity"]["id"] for i in d["contacts"]["today"]] == [cadencia.id]
    assert d["contacts"]["overdue"] == []
    assert [n["days"] for n in d["stalled_deals"]] == [30]
    assert d["summary"] == {"overdue": 1, "today": 1, "contacts_overdue": 0, "contacts_today": 1,
                            "meetings": 0, "stalled": 1, "by_tier": {"1": 1}}
    assert ana.get("/api/my-work/count").json() == {"count": 3, "overdue": 1, "today": 2}


def test_o_dia_vira_a_meia_noite_de_brasilia(como, db, equipe, monkeypatch):
    """Às 22h de Brasília já é amanhã em UTC: a tarefa de amanhã cedo não é de hoje."""
    agora = datetime(2030, 3, 6, 1, 0, tzinfo=UTC)

    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return agora.astimezone(tz)

    monkeypatch.setattr(rotas_da_cadencia, "datetime", Relogio)
    noite = _atividade(db, due_at=datetime(2030, 3, 6, 2, 30, tzinfo=UTC))
    _atividade(db, due_at=datetime(2030, 3, 6, 12, 0, tzinfo=UTC))
    ana = como(ANA)
    assert _dia(ana)["day"] == "2030-03-05"
    assert [a["id"] for a in _dia(ana)["today"]] == [noite.id]
    assert ana.get("/api/my-work/count").json()["count"] == 1
    assert [a["id"] for a in ana.get("/api/followups/today").json()] == [noite.id]


def test_reuniao_do_link_aparece_uma_vez_e_depois_vira_atrasada(como, db, equipe):
    ana, org = como(ANA), db.get(Member, ANA).org_id
    pagina = BookingPage(org_id=org, user_id=ANA, slug="ana", title="Conversa")
    db.add(pagina)
    db.flush()

    def reservar(inicio, **campos):
        a = _atividade(db, type="meeting", due_at=inicio)
        db.add(Booking(**{"org_id": org, "page_id": pagina.id, "user_id": ANA,
                          "activity_id": a.id, "name": "Rita", "email": "rita@x.com",
                          "starts_at": inicio, "ends_at": inicio + timedelta(minutes=30),
                          "cancel_token": str(inicio), **campos}))
        db.commit()
        return a

    marcada = reservar(FIM - timedelta(hours=1))
    reservar(FIM + timedelta(days=2))
    reservar(FIM + timedelta(days=20))
    passada = reservar(INICIO - timedelta(hours=3))
    d = _dia(ana)
    assert d["today"] == [] and [a["id"] for a in d["overdue"]] == [passada.id]
    assert d["summary"]["meetings"] == 2
    assert d["meetings"][0]["title"] == "Conversa"
    assert ana.get("/api/my-work/count").json()["count"] == 2
    assert ana.patch(f"/api/activities/{marcada.id}", json={"completed": True}).status_code == 200
    assert _dia(ana)["summary"]["meetings"] == 1


def test_quantidade_de_consultas_nao_cresce_com_a_fila(como, db, equipe):
    ana = como(ANA)

    def encher(de, ate):
        for i in range(de, ate):
            lead = _lead(db, ANA, f"Empresa{i}", tier=1)
            db.add(DecisionMaker(lead_id=lead.id, name="Rita", phone="(11) 98888-7777"))
            _atividade(db, lead_id=lead.id, due_at=INICIO - timedelta(hours=1))
            _atividade(db, lead_id=lead.id, step="primeiro_contato", type="call")

    def contar(url):
        db.expire_all()
        feitas = []
        ouvir = lambda *a: feitas.append(a[2])  # noqa: E731
        event.listen(db.get_bind(), "before_cursor_execute", ouvir)
        assert ana.get(url).status_code == 200
        event.remove(db.get_bind(), "before_cursor_execute", ouvir)
        return len(feitas)

    encher(0, 2)
    antes = {url: contar(url) for url in ("/api/my-work", "/api/agenda")}
    encher(2, 40)
    assert {url: contar(url) for url in antes} == antes
    assert antes["/api/my-work"] <= 30


def test_lista_cortada_mantem_a_contagem(como, db, equipe, monkeypatch):
    monkeypatch.setattr(my_work, "LIMITE_POR_LISTA", 2)
    for _ in range(5):
        _atividade(db)
    d = _dia(como(ANA))
    assert len(d["today"]) == 2 and d["summary"]["today"] == 5


def test_tarefa_de_empresa_de_outra_equipe_nao_aparece(como, db, equipe):
    _atividade(db, lead_id=_lead(db, CAIO).id)
    assert _dia(como(ANA))["today"] == []


def test_dia_invalido_e_pessoa_desativada(como, db, equipe):
    assert como(ANA).get("/api/my-work?day=ontem").status_code == 422
    db.get(Member, BIA).active = False
    db.commit()
    assert como(BIA).get("/api/my-work").status_code == 403
    assert como(BIA).get("/api/my-work/count").status_code == 403


# ── Resultado ────────────────────────────────────────────────────────────────
def _resultado(cliente, a, **corpo):
    return cliente.post(f"/api/my-work/activities/{a.id}/result", json=corpo)


def test_resultado_conclui_e_marca_a_proxima(como, db, equipe):
    lead = _lead(db, ANA)
    tarefa = _atividade(db, lead_id=lead.id, notes="Refazer contato")
    resp = _resultado(como(ANA), tarefa, outcome="no_answer", notes="Caiu")
    assert resp.status_code == 200, resp.text
    assert resp.json()["created"][0]["type"] == "task"
    db.refresh(tarefa)
    db.refresh(lead)
    assert tarefa.completed_at and lead.stage == "contatado"
    assert db.query(Activity).filter_by(type="call", outcome="no_answer").count() == 1
    assert _resultado(como(ANA), tarefa, outcome="talked").status_code == 409
    assert db.query(Activity).count() == 3


def test_resultado_em_ligacao_de_negocio_marca_reuniao_no_negocio(como, db, equipe):
    ana = como(ANA)
    negocio = ana.post("/api/deals", json={"title": "Plano"}).json()
    ligacao = _atividade(db, deal_id=negocio["id"], type="call")
    assert _resultado(ana, ligacao, outcome="meeting_scheduled").status_code == 422
    quando = (FIM + timedelta(days=1)).isoformat()
    criada = _resultado(ana, ligacao, outcome="meeting_scheduled", meeting_at=quando).json()
    assert criada["created"][0]["deal_id"] == negocio["id"]
    assert criada["created"][0]["notes"] == "Reunião com Plano"
    db.refresh(ligacao)
    assert ligacao.outcome == "meeting_scheduled"


def test_resultado_recusa_vazio_cadencia_e_atividade_alheia(como, db, equipe):
    lead = _lead(db, ANA)
    assert _resultado(como(ANA), _atividade(db, lead_id=lead.id)).status_code == 422
    da_cadencia = _atividade(db, lead_id=lead.id, step="primeiro_contato")
    assert _resultado(como(ANA), da_cadencia, outcome="talked").status_code == 422
    assert _resultado(como(BIA), _atividade(db, lead_id=lead.id), notes="x").status_code == 404


def test_ligacao_nao_tira_a_empresa_do_fim_do_funil_antigo(como, db, equipe):
    lead = _lead(db, ANA, stage="ganho")
    _resultado(como(ANA), _atividade(db, lead_id=lead.id), outcome="talked")
    db.refresh(lead)
    assert lead.stage == "ganho"


# ── Oferta de negócio ────────────────────────────────────────────────────────
def test_cadencia_oferece_negocio_so_quando_passa_da_reuniao(como, db, equipe):
    ana, lead = como(ANA), _lead(db, ANA)

    def registrar(resultado):
        resp = ana.post(f"/api/leads/{lead.id}/cadencia", json={"resultado": resultado})
        assert resp.status_code == 200, resp.text
        return resp.json()["deal"]

    registrar("iniciar")
    assert registrar("reuniao_marcada") == {"offer": False, "open_id": None}
    assert registrar("qualificado_com_demanda") == {"offer": True, "open_id": None}
    negocio = ana.post("/api/deals", json={"title": "Plano", "lead_id": lead.id}).json()
    assert registrar("ganho") == {"offer": False, "open_id": negocio["id"]}


# ── Do funil antigo para Negócios ────────────────────────────────────────────
URL = "/api/my-work/leads-to-deals"


def test_estagios_antigos_continuam_aceitos(como, db, equipe):
    lead = _lead(db, ANA)
    for estagio in PIPELINE_STAGES:
        resp = como(ANA).patch(f"/api/leads/{lead.id}/stage", json={"stage": estagio})
        assert resp.json()["stage"] == estagio


def test_previa_conta_e_nao_grava(como, db, equipe):
    for estagio in ("oportunidade", "ganho", "perdido", "contatado"):
        _lead(db, ANA, estagio.title(), stage=estagio)
    _lead(db, BIA, "Beta", stage="oportunidade")
    _lead(db, CAIO, "Fora", stage="oportunidade")
    com = _lead(db, ANA, "Com", stage="oportunidade")
    como(ANA).post("/api/deals", json={"title": "Já tem", "lead_id": com.id})

    r = como(ANA).post(URL, json={}).json()
    assert r == {"preview": True, "total": 4, "with_deal": 1, "others": 0,
                 "counts": {"oportunidade": 2, "ganho": 1, "perdido": 1}}
    da_bia = como(BIA).post(URL, json={}).json()
    assert (da_bia["total"], da_bia["others"]) == (1, 3)
    assert db.query(Deal).count() == 1
    assert _dia(como(BIA))["leads_to_move"] == 1


def test_leva_uma_vez_so_com_eventos_tarefas_e_datas_antigas(como, db, equipe):
    ana = como(ANA)
    etapa = _etapas(ana)[1]
    db.add(StageTask(stage_id=etapa, type="task", notes="Preparar", due_days=1, position=0))
    velha = datetime(2024, 1, 10, 12, tzinfo=UTC)
    aberta = _lead(db, BIA, "Aberta", stage="oportunidade")
    ganha = _lead(db, ANA, "Ganha", stage="ganho", created_at=velha)
    perdida = _lead(db, ANA, "Perdida", stage="perdido", created_at=velha)
    _atividade(db, lead_id=ganha.id, created_at=velha + timedelta(days=20))

    corpo = {"preview": False, "stage_id": etapa}
    assert ana.post(URL, json=corpo).status_code == 422
    corpo["lost_reason"] = "Preço"
    assert ana.post(URL, json=corpo).json() == {"preview": False, "done": 3, "remaining": 0}
    assert ana.post(URL, json=corpo).json() == {"preview": False, "done": 0, "remaining": 0}

    por_empresa = {n.lead_id: n for n in db.query(Deal)}
    assert len(por_empresa) == 3
    a, g, p = (por_empresa[x.id] for x in (aberta, ganha, perdida))
    assert (a.status, a.owner_id, a.stage_id, a.title) == ("open", BIA, etapa, "Aberta")
    assert (g.status, p.status, p.lost_reason) == ("won", "lost", "Preço")
    assert g.closed_at.date() == (velha + timedelta(days=20)).date()
    assert p.closed_at.date() == p.created_at.date() == velha.date()
    assert [e.kind for e in db.query(DealEvent).filter_by(deal_id=g.id)] == ["created", "won"]
    assert [t.deal_id for t in db.query(Activity).filter_by(notes="Preparar")] == [a.id]
    assert db.query(Notification).filter_by(user_id=BIA, kind="deal_assigned").count() == 1
    db.refresh(aberta)
    assert aberta.stage == "oportunidade"


def test_quem_nao_administra_leva_so_as_suas(como, db, equipe):
    _lead(db, ANA, "Dela", stage="oportunidade")
    minha = _lead(db, BIA, "Minha", stage="oportunidade")
    etapa = _etapas(como(BIA))[0]
    assert como(BIA).post(URL, json={"preview": False, "stage_id": etapa}).json()["done"] == 1
    assert [n.lead_id for n in db.query(Deal)] == [minha.id]


def test_exige_etapa_da_propria_equipe(como, db, equipe):
    _lead(db, ANA, stage="oportunidade")
    de_fora = _etapas(como(CAIO))[0]
    assert como(ANA).post(URL, json={"preview": False}).status_code == 422
    assert como(ANA).post(URL, json={"preview": False, "stage_id": de_fora}).status_code == 422
    assert db.query(Deal).count() == 0


def test_muda_em_partes_quando_sao_muitas(como, db, equipe, monkeypatch):
    monkeypatch.setattr(my_work, "LIMITE_DA_MUDANCA", 2)
    for i in range(3):
        _lead(db, ANA, f"E{i}", stage="oportunidade")
    ana = como(ANA)
    corpo = {"preview": False, "stage_id": _etapas(ana)[0], "include": ["oportunidade"]}
    assert ana.post(URL, json=corpo).json() == {"preview": False, "done": 2, "remaining": 1}
    assert ana.post(URL, json=corpo).json() == {"preview": False, "done": 1, "remaining": 0}
