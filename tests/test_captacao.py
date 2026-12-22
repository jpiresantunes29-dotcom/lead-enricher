"""Captação: formulário público, caixa de leads, isolamento e abusos."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import (Activity, Base, Contact, Deal, DealEvent, FormSubmission, LeadForm,
                             Member, Notification, Pipeline, Stage, get_db, utcnow)

ANA, BIA, OUTRO = "ana-111", "bia-222", "outro-333"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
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
    return resposta.json()


@pytest.fixture
def equipe(db, como):
    """Ana administra, Bia vende, na mesma organização."""
    _ok(como(ANA).get("/api/lead-forms"))
    org = db.query(Member).filter_by(user_id=ANA).one().org_id
    db.add(Member(user_id=BIA, org_id=org, role="seller", name="Bia"))
    db.commit()
    return org


def _etapa(db, como, quem=ANA):
    org = db.query(Member).filter_by(user_id=quem).one().org_id
    funil = Pipeline(org_id=org, name=f"Funil {quem}")
    funil.stages = [Stage(name="Entrada", position=0)]
    db.add(funil)
    db.commit()
    return funil.stages[0].id


def _form(como, **campos):
    corpo = {"name": "Site", "title": "Fale conosco", **campos}
    return _ok(como(ANA).post("/api/lead-forms", json=corpo), 201)


def _enviar(como, form, utm=None, website="", **valores):
    valores = {"name": "Carla", "email": "carla@exemplo.com", **valores}
    return como(ANA).post(f"/f/{form['slug']}",
                          json={"values": valores, "utm": utm or {}, "website": website})


def _caixa(como, quem=ANA, **filtros):
    return _ok(como(quem).get("/api/lead-forms/inbox", params=filtros))


# ── Formulários ─────────────────────────────────────────────────────────────
def test_nome_e_email_sempre_entram_e_campos_sao_validados(como, equipe):
    f = _form(como, fields=[{"type": "text", "label": "Cidade"}])
    assert [c["type"] for c in f["fields"]] == ["name", "email", "text"]
    assert f["fields"][2]["key"] == "q1" and f["fields"][0]["required"]
    for campos in ([{"type": "choice", "label": "X", "options": ["a"]}],
                   [{"type": "phone"}, {"type": "phone"}], [{"type": "text"}]):
        assert como(ANA).post("/api/lead-forms", json={
            "name": "n", "title": "t", "fields": campos}).status_code == 422


def test_vendedor_nao_cria_nem_edita_e_outra_organizacao_nao_ve(db, como, equipe):
    f = _form(como)
    corpo = {"name": "x", "title": "y"}
    assert como(BIA).post("/api/lead-forms", json=corpo).status_code == 403
    assert como(BIA).put(f"/api/lead-forms/{f['id']}", json=corpo).status_code == 403
    assert como(OUTRO).put(f"/api/lead-forms/{f['id']}", json=corpo).status_code == 404
    _ok(_enviar(como, f))
    envio = _caixa(como)["items"][0]["id"]
    assert _caixa(como, OUTRO)["items"] == []
    for acao in ("accept", "discard", "restore"):
        assert como(OUTRO).post(f"/api/lead-forms/inbox/{envio}/{acao}",
                                json={}).status_code == 404
        assert como(BIA).post(f"/api/lead-forms/inbox/{envio}/{acao}",
                              json={}).status_code == 403


def test_etapa_e_responsavel_de_outra_organizacao(db, como, equipe):
    _ok(como(OUTRO).get("/api/lead-forms"))
    alheia = _etapa(db, como, OUTRO)
    base = {"name": "n", "title": "t", "owner_id": ANA}
    assert como(ANA).post("/api/lead-forms", json={**base, "stage_id": alheia}).status_code == 422
    assert como(ANA).post("/api/lead-forms",
                          json={**base, "owner_id": OUTRO}).status_code == 404
    _ok(_enviar(como, _form(como)))
    envio = _caixa(como)["items"][0]["id"]
    assert como(ANA).post(f"/api/lead-forms/inbox/{envio}/accept",
                          json={"stage_id": alheia}).status_code == 422
    assert _caixa(como)["total"] == 1 and db.query(Contact).count() == 0


# ── Página pública ──────────────────────────────────────────────────────────
def test_pagina_publica_escapa_texto_e_esconde_dado_interno(como, equipe):
    f = _form(como, name="SEGREDO", title="<script>alert(1)</script>",
              fields=[{"type": "choice", "label": '"><img>', "options": ["<b>", "ok"]}])
    r = como(ANA).get(f"/f/{f['slug']}")
    assert r.status_code == 200
    assert "<script>alert" not in r.text and "<img>" not in r.text and "<b>" not in r.text
    assert "SEGREDO" not in r.text and equipe not in r.text and "/privacidade" in r.text
    assert "frame-ancestors *" in r.headers["content-security-policy"]


def test_desligado_e_inexistente_respondem_igual(como, equipe):
    f = _form(como, active=False)
    desligado = como(ANA).get(f"/f/{f['slug']}")
    nada = como(ANA).get("/f/nao-existe")
    assert desligado.status_code == nada.status_code == 404 and desligado.text == nada.text
    assert _enviar(como, f).status_code == 404


def test_envio_guarda_utm_avisa_admin_e_ignora_campo_inexistente(db, como, equipe):
    f = _form(como)
    _ok(_enviar(como, f, utm={"utm_source": "google", "outro": "x"}, is_admin="1",
                phone="11 91234-5678", name="<b>Zé</b>"))
    envio = db.query(FormSubmission).one()
    assert envio.utm == {"utm_source": "google"}
    # Telefone não está no formulário padrão deste teste: é ignorado.
    assert envio.data == {"name": "<b>Zé</b>", "email": "carla@exemplo.com"}
    aviso = db.query(Notification).one()
    assert (aviso.user_id, aviso.kind, aviso.link) == (ANA, "lead_new", "captacao")


def test_validacao_do_envio(db, como, equipe):
    f = _form(como, fields=[{"type": "phone", "required": True},
                            {"type": "choice", "label": "Plano", "options": ["A", "B"]},
                            {"type": "yesno", "label": "Ok?"}])
    base = {"phone": "11 91234-5678"}
    for errado in ({"email": "x"}, {"name": ""}, {"name": "a" * 201}, {"phone": ""},
                   {"phone": "abc"}, {"q1": "C"}, {"q2": "talvez"}, {"name": ["lista"]}):
        assert _enviar(como, f, **{**base, **errado}).status_code == 422, errado
    c = como(ANA)
    url = f"/f/{f['slug']}"
    json_ = {"Content-Type": "application/json"}
    for cru, status in ((b"{", 422), (b"[]", 422), (b"x" * 40_000, 413),
                        (b'{"values":{"name":"\\ud800"}}', 422)):
        assert c.post(url, content=cru, headers=json_).status_code == status
    assert c.post(url, data={"name": "a"}).status_code == 415
    assert db.query(FormSubmission).count() == 0


def test_robo_e_envio_repetido(db, como, equipe):
    f = _form(como)
    assert _ok(_enviar(como, f, website="http://spam"))["message"] == f["success_text"]
    assert db.query(FormSubmission).count() == 0
    _ok(_enviar(como, f))
    _ok(_enviar(como, f))
    assert db.query(FormSubmission).count() == 1 and db.query(Notification).count() == 1


def test_limite_por_ip_mesmo_trocando_o_token(como, equipe, monkeypatch):
    f = _form(como)
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    codigos = [como(ANA).post(f"/f/{f['slug']}", json={"values": {}},
                              headers={"Authorization": f"Bearer {i}"}).status_code
               for i in range(7)]
    limiter.reset()
    assert codigos[-1] == 429


# ── Envio com etapa ─────────────────────────────────────────────────────────
def test_envio_com_etapa_cria_contato_negocio_e_historico(db, como, equipe, monkeypatch):
    chamados = []
    monkeypatch.setattr("services.captacao.ao_entrar_na_etapa",
                        lambda _db, n: chamados.append(n.id))
    etapa = _etapa(db, como)
    f = _form(como, owner_id=BIA, stage_id=etapa)
    _ok(_enviar(como, f))
    negocio = db.query(Deal).one()
    assert (negocio.owner_id, negocio.stage_id, chamados) == (BIA, etapa, [negocio.id])
    assert db.query(Contact).one().owner_id == BIA
    assert db.query(DealEvent).one().kind == "created"
    assert "carla@exemplo.com" in db.query(Activity).one().notes
    assert _caixa(como, status="accepted")["items"][0]["deal_id"] == negocio.id
    aviso = db.query(Notification).one()
    assert (aviso.user_id, aviso.link) == (BIA, f"negocio-{negocio.id}")


@pytest.mark.parametrize("estraga", ["responsavel", "etapa", "falha"])
def test_envio_nunca_se_perde(db, como, equipe, monkeypatch, estraga):
    etapa = _etapa(db, como)
    f = _form(como, owner_id=BIA, stage_id=etapa)
    if estraga == "responsavel":
        db.query(Member).filter_by(user_id=BIA).update({"active": False})
    elif estraga == "etapa":
        db.query(Stage).filter_by(id=etapa).delete()
    else:
        def quebra(*_):
            raise RuntimeError("tarefa da etapa falhou")
        monkeypatch.setattr("services.captacao.ao_entrar_na_etapa", quebra)
    db.commit()
    _ok(_enviar(como, f))
    assert _caixa(como)["total"] == 1
    assert db.query(Deal).count() == 0 and db.query(Contact).count() == 0
    assert db.query(Notification).count() == 1


def test_quem_pediu_para_nao_ser_contatado_fica_na_caixa(db, como, equipe):
    db.add(Contact(org_id=equipe, owner_id=ANA, name="C", email="carla@exemplo.com",
                   opted_out_at=utcnow()))
    db.commit()
    _ok(_enviar(como, _form(como, owner_id=ANA, stage_id=_etapa(db, como))))
    item = _caixa(como)["items"][0]
    assert item["opted_out"] and db.query(Deal).count() == 0
    _ok(como(ANA).post(f"/api/lead-forms/inbox/{item['id']}/accept", json={}))
    assert db.query(Contact).one().opted_out_at is not None


# ── Caixa ───────────────────────────────────────────────────────────────────
def test_aceitar_reaproveita_contato_sem_sobrescrever(db, como, equipe):
    db.add(Contact(org_id=equipe, owner_id=ANA, name="Carla Antiga",
                   email="carla@exemplo.com"))
    db.add(Contact(org_id=equipe, owner_id=ANA, name="Pelo fone", phone_e164="+5511912345678"))
    db.commit()
    f = _form(como, fields=[{"type": "phone"}])
    _ok(_enviar(como, f))
    _ok(_enviar(como, f, name="Duda", email="duda@exemplo.com", phone="11 91234-5678"))
    for item in _caixa(como)["items"]:
        _ok(como(ANA).post(f"/api/lead-forms/inbox/{item['id']}/accept", json={}))
    assert sorted(c.name for c in db.query(Contact)) == ["Carla Antiga", "Pelo fone"]
    assert all(e.contact_id for e in db.query(FormSubmission))


def test_aceite_duplo_so_vale_uma_vez(db, como, equipe):
    etapa = _etapa(db, como)
    _ok(_enviar(como, _form(como, owner_id=BIA)))
    envio = _caixa(como)["items"][0]["id"]
    url = f"/api/lead-forms/inbox/{envio}/accept"
    r = _ok(como(BIA).post(url, json={"stage_id": etapa}))
    assert r["deal_id"] and r["contact_id"]
    assert como(ANA).post(url, json={"stage_id": etapa}).status_code == 409
    assert db.query(Deal).count() == 1 and db.query(Contact).count() == 1


def test_descartar_desfazer_lote_e_busca(db, como, equipe):
    f = _form(como)
    _ok(_enviar(como, f, name="João Ávila"))
    _ok(_enviar(como, f, name="Maria", email="maria@exemplo.com"))
    assert [i["data"]["name"] for i in _caixa(como, q="joao avila")["items"]] == ["João Ávila"]
    ids = [i["id"] for i in _caixa(como)["items"]]
    r = _ok(como(ANA).post("/api/lead-forms/inbox/bulk",
                           json={"ids": ids + [999], "action": "discard"}))
    assert sorted(r["done"]) == sorted(ids) and r["skipped"][0]["id"] == 999
    assert _caixa(como, status="discarded", form_id=f["id"])["total"] == 2
    _ok(como(ANA).post(f"/api/lead-forms/inbox/{ids[0]}/restore"))
    assert _caixa(como)["total"] == 1
    r = _ok(como(BIA).post("/api/lead-forms/inbox/bulk",
                           json={"ids": ids, "action": "accept"}))
    assert r["done"] == [] and len(r["skipped"]) == 2
    assert como(ANA).post("/api/lead-forms/inbox/bulk",
                          json={"ids": list(range(1, 102)), "action": "discard"}).status_code == 422
    assert db.query(LeadForm).count() == 1
