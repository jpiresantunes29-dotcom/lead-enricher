"""Link de agendamento: horários, reserva, cancelamento, isolamento e recusas."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import (
    Activity, Base, Booking, Contact, Member, Notification, get_db,
)
from routers import booking
from services import agendamento, mailer
from services.people import optout

if "/api/booking/pages" not in {getattr(r, "path", "") for r in app.routes}:
    app.include_router(booking.router)

ANA, BIA, FORA = "ana-111", "bia-222", "fora-999"
#: Segunda-feira, 09:00 em Brasília.
AGORA = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
TERCA_9H = "2027-03-02T12:00:00Z"
SEMANA = {str(d): [["09:00", "12:00"]] for d in range(5)}


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine, autoflush=False)()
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


@pytest.fixture(autouse=True)
def relogio(monkeypatch):
    monkeypatch.setattr(agendamento, "agora", lambda: AGORA)


@pytest.fixture(autouse=True)
def correio(monkeypatch):
    """Nenhum e-mail de verdade: guarda o que seria enviado."""
    enviados = []
    monkeypatch.setattr(mailer, "is_configured", lambda: False)
    monkeypatch.setattr(mailer, "send", lambda *a, **k: enviados.append(a) or True)
    return enviados


def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json() if status != 204 else None


def _pagina(c, slug="ana-30", **campos):
    dados = {"slug": slug, "title": "Conversa", "availability": SEMANA, "notice_hours": 0,
             "max_days": 7, **campos}
    return _ok(c.post("/api/booking/pages", json=dados), 201)


def _horarios(c, slug="ana-30"):
    livres = _ok(c.get(f"/api/public/agendar/{slug}/horarios"))["slots"]
    return [h.replace("+00:00", "Z") for h in livres]


def _pedido(quando=TERCA_9H, email="cliente@exemplo.com.br", **campos):
    return {"starts_at": quando, "name": "Carla Cliente", "email": email, **campos}


def _reservar(c, slug="ana-30", **campos):
    return c.post(f"/api/public/agendar/{slug}", json=_pedido(**campos))


def _colega(db, user_id=BIA):
    db.add(Member(user_id=user_id, org_id=db.get(Member, ANA).org_id, role="seller", name="Bia"))
    db.commit()


def test_caminho_inteiro(como, db):
    c = como(ANA)
    pagina = _pagina(c, slug="Ana-30")
    assert pagina["slug"] == "ana-30"
    assert c.get("/agendar/ana-30").status_code == 200
    assert TERCA_9H in _horarios(c)
    r = _ok(_reservar(c, phone="(11) 98765-4321", note="Quero ver preços"), 201)
    assert r["starts_at"].startswith("2027-03-02T12:00:00") and r["email_sent"] is False
    assert TERCA_9H not in _horarios(c)

    atividade = db.query(Activity).one()
    assert (atividade.type, atividade.user_id, atividade.lead_id, atividade.deal_id) == \
        ("meeting", ANA, None, None)
    assert "Carla Cliente" in atividade.notes and "Quero ver preços" in atividade.notes
    contato = db.query(Contact).one()
    assert (contato.email, contato.phone_e164, contato.source) == \
        ("cliente@exemplo.com.br", "+5511987654321", "agendamento")
    assert db.query(Notification).one().link == "agendamento"
    lista = _ok(c.get("/api/booking/reservations"))["reservations"]
    assert lista[0]["contact_id"] == contato.id
    assert _ok(c.get("/api/activities"))["total"] == 1

    ics = c.get(r["cancel_url"] + "/convite.ics")
    assert "DTSTART:20270302T120000Z" in ics.text and "DTEND:20270302T123000Z" in ics.text
    # Abrir o link não cancela.
    assert c.get(r["cancel_url"]).status_code == 200
    assert db.query(Booking).one().status == "confirmed"
    token = r["cancel_url"].rsplit("/", 1)[1]
    for _ in range(2):
        _ok(c.post(f"/api/public/agendamentos/{token}/cancelar", json={}))
    assert db.query(Booking).one().status == "cancelled"
    assert db.query(Activity).count() == 0
    assert db.query(Notification).count() == 2
    assert TERCA_9H in _horarios(c)
    assert c.get(r["cancel_url"] + "/convite.ics").status_code == 404
    assert "foi cancelada" in c.get(r["cancel_url"]).text
    _ok(_reservar(c), 201)
    assert db.query(Contact).count() == 1


def test_virada_do_dia(como, db):
    c = como(ANA)
    _pagina(c, availability={"0": [["22:00", "24:00"]]}, duration_min=60, max_days=7)
    # Segunda 22h e 23h em Brasília já são terça em UTC.
    assert _horarios(c)[:2] == ["2027-03-02T01:00:00Z", "2027-03-02T02:00:00Z"]
    db.add(Activity(user_id=ANA, type="call", due_at=datetime(2027, 3, 2, 2, 0, tzinfo=UTC)))
    db.commit()
    assert _horarios(c)[:2] == ["2027-03-02T01:00:00Z", "2027-03-09T01:00:00Z"]


def test_antecedencia_alcance_e_atividades(como, db):
    c = como(ANA)
    _pagina(c, notice_hours=2, max_days=1)
    # Agora é segunda 9h: com 2h de antecedência sobra 11h e 11h30; amanhã, o dia todo.
    livres = _horarios(c)
    assert livres[:2] == ["2027-03-01T14:00:00Z", "2027-03-01T14:30:00Z"] and len(livres) == 8
    db.add_all([
        Activity(user_id=ANA, type="meeting", due_at=datetime(2027, 3, 2, 12, 15, tzinfo=UTC)),
        Activity(user_id=ANA, type="task", due_at=datetime(2027, 3, 2, 14, 0, tzinfo=UTC)),
        Activity(user_id=ANA, type="call", due_at=datetime(2027, 3, 2, 14, 0, tzinfo=UTC),
                 completed_at=AGORA),
    ])
    db.commit()
    livres = _horarios(c)
    assert TERCA_9H not in livres and "2027-03-02T12:30:00Z" not in livres
    assert "2027-03-02T14:00:00Z" in livres
    assert _reservar(c).status_code == 409
    for fora in ("2027-03-02T12:40:00Z", "2027-03-01T13:00:00Z", "2027-03-09T12:00:00Z"):
        assert _reservar(c, quando=fora).status_code == 409, fora


def test_sobreposicao_e_intervalo_entre_paginas(como, db):
    c = como(ANA)
    _pagina(c)
    _pagina(c, slug="ana-60", duration_min=60, buffer_min=30)
    _ok(_reservar(c, quando="2027-03-02T12:30:00Z"), 201)
    # 9h-10h cruza a reunião das 9h30, mesmo começando em outra hora.
    assert _reservar(c, slug="ana-60", email="b@exemplo.com.br").status_code == 409
    # 10h30 começa 30 min depois do fim: respeita o intervalo.
    assert "2027-03-02T13:30:00Z" in _horarios(c, "ana-60")
    assert db.query(Booking).count() == 1


def test_corrida_cai_no_indice_unico(como, db, monkeypatch):
    c = como(ANA)
    _pagina(c)
    _ok(_reservar(c), 201)
    # Como se as duas requisições tivessem passado pela conferência juntas.
    monkeypatch.setattr(agendamento, "ocupados", lambda *a: [])
    r = _reservar(c, email="outra@exemplo.com.br")
    assert r.status_code == 409 and "ocupado" in r.json()["detail"]
    assert (db.query(Booking).count(), db.query(Activity).count(),
            db.query(Contact).count()) == (1, 1, 1)


def test_slug_repetido_e_validacao(como, db):
    c = como(ANA)
    _pagina(c)
    outra = como(FORA)
    r = outra.post("/api/booking/pages", json={"slug": "ana-30", "title": "Minha"})
    assert r.status_code == 409 and "em uso" in r.json()["detail"]
    for ruim in ({"slug": "a b"}, {"slug": "ab"}, {"duration_min": 5}, {"max_days": 500},
                 {"title": "  "}, {"availability": {"7": []}},
                 {"availability": {"0": [["10:00", "09:00"]]}},
                 {"availability": {"0": [["09:00", "11:00"], ["10:00", "12:00"]]}},
                 {"availability": {"0": [["9h", "10:00"]]}}):
        dados = {"slug": "valida", "title": "T", **ruim}
        assert outra.post("/api/booking/pages", json=dados).status_code == 422, ruim
    for ruim in ({"email": "x"}, {"name": " "}, {"phone": "123"}, {"note": "a" * 501},
                 {"starts_at": "2027-03-02T12:00:00"}):
        assert outra.post("/api/public/agendar/ana-30",
                          json={**_pedido(), **ruim}).status_code == 422, ruim


def test_outra_organizacao_e_colega(como, db):
    c = como(ANA)
    pagina = _pagina(c)
    _ok(_reservar(c), 201)
    reserva = db.query(Booking).one().id
    _colega(db)
    for quem, status in ((FORA, 404), (BIA, 403)):
        outro = como(quem)
        assert outro.patch(f"/api/booking/pages/{pagina['id']}",
                           json={"title": "X"}).status_code == status
        assert outro.delete(f"/api/booking/pages/{pagina['id']}").status_code == status
        assert outro.post(f"/api/booking/reservations/{reserva}/cancel").status_code == status
        assert _ok(outro.get("/api/booking/pages"))["pages"] == []
        assert _ok(outro.get("/api/booking/reservations"))["reservations"] == []


def test_pagina_desligada_ou_membro_desativado(como, db):
    _ok(como(ANA).get("/api/booking/pages"))
    _colega(db)
    pagina = _pagina(como(BIA), slug="bia-30")
    c = como(BIA)
    r = _ok(_reservar(c, slug="bia-30"), 201)
    db.get(Member, BIA).active = False
    db.commit()
    inexistente = c.get("/api/public/agendar/nada/horarios")
    for resposta in (c.get("/api/public/agendar/bia-30/horarios"), _reservar(c, slug="bia-30")):
        assert (resposta.status_code, resposta.json()) == (404, inexistente.json())
    assert c.get("/agendar/bia-30").status_code == 404
    # O cliente ainda consegue cancelar o que marcou.
    assert c.get(r["cancel_url"]).status_code == 200
    db.get(Member, BIA).active = True
    db.commit()
    _ok(c.patch(f"/api/booking/pages/{pagina['id']}", json={"active": False}))
    assert c.get("/api/public/agendar/bia-30/horarios").status_code == 404
    assert c.post("/api/public/agendamentos/codigo-errado/cancelar").status_code == 404


def test_limite_por_email_robo_e_excluir(como, db):
    c = como(ANA)
    pagina = _pagina(c)
    for hora in ("12:00", "12:30", "13:00"):
        _ok(_reservar(c, quando=f"2027-03-02T{hora}:00Z"), 201)
    r = _reservar(c, quando="2027-03-02T13:30:00Z", email="Cliente@Exemplo.com.br")
    assert r.status_code == 409 and "máximo" in r.json()["detail"]
    _ok(_reservar(c, quando="2027-03-02T14:00:00Z", email="robo@exemplo.com.br",
                  website="http://spam"), 201)
    assert db.query(Booking).count() == 3
    assert c.delete(f"/api/booking/pages/{pagina['id']}").status_code == 409
    for item in _ok(c.get("/api/booking/reservations"))["reservations"]:
        _ok(c.post(f"/api/booking/reservations/{item['id']}/cancel"))
    _ok(c.delete(f"/api/booking/pages/{pagina['id']}"), 204)


def test_contato_existente_e_quem_pediu_para_nao_ser_contatado(como, db, monkeypatch, correio):
    c = como(ANA)
    _pagina(c)
    org = db.get(Member, ANA).org_id
    db.add(Contact(org_id=org, owner_id=ANA, name="Nome Antigo", email="cliente@exemplo.com.br"))
    db.commit()
    monkeypatch.setattr(mailer, "is_configured", lambda: True)
    assert _ok(_reservar(c), 201)["email_sent"] is True
    contato = db.query(Contact).one()
    assert contato.name == "Nome Antigo" and contato.phone_e164 is None
    assert "Carla" not in correio[0][2] and "/agendar/cancelar/" in correio[0][2]

    monkeypatch.setattr(optout, "is_blocked",
                        lambda _db, tipo, valor: valor == "nao@exemplo.com.br")
    r = _ok(_reservar(c, quando="2027-03-02T13:00:00Z", email="nao@exemplo.com.br"), 201)
    assert r["email_sent"] is False and len(correio) == 1
    assert db.query(Contact).count() == 1
    assert "não ser contatada" in db.query(Activity).order_by(Activity.id.desc()).first().notes


def test_falha_no_email_nao_derruba_a_reserva(como, db, monkeypatch):
    c = como(ANA)
    _pagina(c)
    monkeypatch.setattr(mailer, "is_configured", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda *a: (_ for _ in ()).throw(RuntimeError("fora")))
    assert _ok(_reservar(c), 201)["email_sent"] is False
    assert db.query(Booking).count() == 1


def test_reuniao_passada_nao_cancela(como, db, monkeypatch):
    c = como(ANA)
    _pagina(c)
    r = _ok(_reservar(c), 201)
    monkeypatch.setattr(agendamento, "agora", lambda: AGORA + timedelta(days=3))
    token = r["cancel_url"].rsplit("/", 1)[1]
    assert c.post(f"/api/public/agendamentos/{token}/cancelar").status_code == 409
    assert "já passou" in c.get(r["cancel_url"]).text


def test_texto_do_dono_sai_escapado(como):
    c = como(ANA)
    _pagina(c, title="<script>x</script>")
    assert "<script>x" not in c.get("/agendar/ana-30").text


def test_limite_por_ip(como, monkeypatch):
    c = como(ANA)
    _pagina(c)
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    codigos = [c.post("/api/public/agendar/ana-30", json=_pedido(website="x")).status_code
               for _ in range(6)]
    limiter.reset()
    assert codigos == [201] * 5 + [429]
