"""Link público do orçamento: enviar, ver, responder, isolamento e recusas."""
import threading
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from main import app
from middleware.auth import get_current_user
from models.database import Base, Deal, DealEvent, Member, Notification, Quote, get_db

ANA, BIA, CAIO = "ana-111", "bia-222", "caio-333"
ITEM = {"description": "Consultoria", "quantity": "2", "unit_cents": 5000, "discount_pct": "10"}


@pytest.fixture
def fabrica(tmp_path):
    # Arquivo, e uma sessão por requisição: as respostas juntas disputam de verdade.
    engine = create_engine(f"sqlite:///{tmp_path / 'link.db'}",
                           connect_args={"check_same_thread": False, "timeout": 20})
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA synchronous=OFF"))
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture
def db(fabrica):
    sessao = fabrica()
    yield sessao
    sessao.close()


@pytest.fixture
def como(fabrica):
    antes = dict(app.dependency_overrides)

    def _banco():
        sessao = fabrica()
        try:
            yield sessao
        finally:
            sessao.close()

    app.dependency_overrides[get_db] = _banco
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _ok(r, status=200):
    assert r.status_code == status, r.text
    return r.json()


def _orcamento(c, **campos):
    negocio = _ok(c.post("/api/deals", json={"title": "Negócio secreto", "value_cents": 100,
                                              "allow_duplicate": True}), 201)["id"]
    corpo = {"deal_id": negocio, "items": [ITEM], **campos}
    return _ok(c.post("/api/quotes", json=corpo), 201)


def _enviado(c, **campos):
    o = _orcamento(c, **campos)
    return _ok(c.post(f"/api/quotes/{o['id']}/link"))


def _responder(c, caminho, decision="approve", name="Carla", **cabecalhos):
    return c.post(f"{caminho}/resposta", json={"decision": decision, "name": name},
                  headers=cabecalhos)


def _avisos(db, kind):
    db.expire_all()
    return db.query(Notification).filter_by(kind=kind).count()


def test_criar_link_marca_enviado_e_repetir_devolve_o_mesmo(como):
    c = como(ANA)
    o = _enviado(c)
    assert o["status"] == "sent" and o["sent_at"]
    assert len(o["link_path"].rsplit("/", 1)[1]) >= 43
    assert _ok(c.post(f"/api/quotes/{o['id']}/link"))["link_path"] == o["link_path"]


def test_sem_item_ou_vencido_nao_ganha_link(como):
    c = como(ANA)
    vazio = _orcamento(c, items=[])
    _ok(c.post(f"/api/quotes/{vazio['id']}/link"), 422)
    velho = _orcamento(c, valid_until="2020-01-01")
    _ok(c.post(f"/api/quotes/{velho['id']}/link"), 409)


def test_pagina_mostra_o_orcamento_sem_dado_interno_e_conta_uma_visita(como, db):
    c = como(ANA)
    o = _enviado(c, notes="Pagamento em 2x")
    r = c.get(o["link_path"])
    assert r.status_code == 200
    for texto in ("Consultoria", "R$ 90,00", "Descontos: R$ 10,00", "Pagamento em 2x"):
        assert texto in r.text
    assert "Negócio secreto" not in r.text and ANA not in r.text
    assert r.headers["cache-control"] == "no-store"
    primeira = _ok(c.get(f"/api/quotes/{o['id']}"))["viewed_at"]
    c.get(o["link_path"])
    assert _ok(c.get(f"/api/quotes/{o['id']}"))["viewed_at"] == primeira
    assert _avisos(db, "quote_viewed") == 1
    assert db.query(DealEvent).filter_by(kind="quote").count() == 1


def test_get_nunca_responde(como):
    c = como(ANA)
    o = _enviado(c)
    assert c.get(o["link_path"] + "/resposta?decision=approve&name=x").status_code == 405
    assert _ok(c.get(f"/api/quotes/{o['id']}"))["status"] == "sent"


def test_aprovar_vale_uma_vez_e_atualiza_o_negocio(como, db):
    c = como(ANA)
    o = _enviado(c)
    assert _ok(_responder(c, o["link_path"]))["status"] == "approved"
    _ok(_responder(c, o["link_path"], "reject"), 409)
    depois = _ok(c.get(f"/api/quotes/{o['id']}"))
    assert depois["answered_by"] == "Carla" and depois["deal"]["value_cents"] == 9000
    assert _avisos(db, "quote_approved") == 1
    assert "aprovado por Carla" in c.get(o["link_path"]).text


def test_recusar_nao_mexe_no_valor(como, db):
    c = como(ANA)
    o = _enviado(c)
    _ok(_responder(c, o["link_path"], "reject"))
    depois = _ok(c.get(f"/api/quotes/{o['id']}"))
    assert depois["status"] == "rejected" and depois["deal"]["value_cents"] == 100
    assert _avisos(db, "quote_rejected") == 1


def test_negocio_encerrado_aprova_sem_mudar_o_valor(como, db):
    c = como(ANA)
    o = _enviado(c)
    negocio = db.get(Deal, o["deal"]["id"])
    negocio.status, negocio.lost_reason = "lost", "Preço"
    db.commit()
    _ok(_responder(c, o["link_path"]))
    assert _ok(c.get(f"/api/quotes/{o['id']}"))["deal"]["value_cents"] == 100


def test_duas_respostas_ao_mesmo_tempo(como, db):
    c = como(ANA)
    for _ in range(5):
        o = _enviado(c)
        largada, saidas = threading.Barrier(2), []

        def _ir(decision):
            largada.wait()
            saidas.append(_responder(TestClient(app), o["link_path"], decision).status_code)

        fios = [threading.Thread(target=_ir, args=(d,)) for d in ("approve", "reject")]
        [f.start() for f in fios]
        [f.join() for f in fios]
        assert sorted(saidas) == [200, 409]
    assert _avisos(db, "quote_approved") + _avisos(db, "quote_rejected") == 5


def test_vencido_nao_aprova_mas_recusa(como, db):
    c = como(ANA)
    o = _enviado(c)
    db.get(Quote, o["id"]).valid_until = date.today() - timedelta(days=2)
    db.commit()
    assert 'value="approve"' not in c.get(o["link_path"]).text
    _ok(_responder(c, o["link_path"]), 409)
    _ok(_responder(c, o["link_path"], "reject"))


def test_rascunho_desligado_e_codigo_errado_respondem_igual(como):
    c = como(ANA)
    desligado = _enviado(c)
    _ok(c.delete(f"/api/quotes/{desligado['id']}/link"))
    rascunho = _enviado(c)
    _ok(c.post(f"/api/quotes/{rascunho['id']}/status", json={"status": "draft"}))
    paginas = [c.get(p) for p in (desligado["link_path"], rascunho["link_path"],
                                  "/orcamento/" + "x" * 43, "/orcamento/curto")]
    assert {p.status_code for p in paginas} == {404}
    assert len({p.text for p in paginas}) == 1
    for o in (desligado, rascunho):
        _ok(_responder(c, o["link_path"]), 404)


def test_editar_exige_rascunho_e_o_link_antigo_morre(como):
    c = como(ANA)
    o = _enviado(c)
    corpo = {"items": [{**ITEM, "unit_cents": 9999}]}
    _ok(c.put(f"/api/quotes/{o['id']}", json=corpo), 409)
    _ok(c.post(f"/api/quotes/{o['id']}/status", json={"status": "draft"}))
    _ok(c.put(f"/api/quotes/{o['id']}", json=corpo))
    novo = _ok(c.post(f"/api/quotes/{o['id']}/link"))
    assert novo["link_path"] != o["link_path"] and novo["viewed_at"] is None
    _ok(_responder(c, o["link_path"]), 404)


def test_outra_organizacao_e_vendedor_sem_permissao(como, db):
    o = _enviado(como(ANA))
    rascunho = _orcamento(como(ANA))
    for metodo in ("post", "delete"):
        _ok(getattr(como(CAIO), metodo)(f"/api/quotes/{o['id']}/link"), 404)
    db.add(Member(user_id=BIA, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()
    bia = como(BIA)
    assert _ok(bia.get(f"/api/quotes/{o['id']}"))["link_path"] is None
    for metodo, alvo in (("post", rascunho), ("delete", o)):
        _ok(getattr(bia, metodo)(f"/api/quotes/{alvo['id']}/link"), 403)


@pytest.mark.parametrize("cabecalhos", [
    {"origin": "https://outro.example"}, {"origin": "null"},
    {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"},
])
def test_resposta_vinda_de_outro_site_e_recusada(como, cabecalhos):
    c = como(ANA)
    o = _enviado(c)
    _ok(_responder(c, o["link_path"], **cabecalhos), 403)


def test_formulario_comum_e_recusado_e_o_proprio_site_passa(como):
    c = como(ANA)
    o = _enviado(c)
    r = c.post(o["link_path"] + "/resposta", data={"decision": "approve", "name": "x"})
    assert r.status_code == 415
    _ok(_responder(c, o["link_path"], origin="http://testserver"))


@pytest.mark.parametrize("corpo", [
    {"decision": "approve", "name": "   "}, {"decision": "approve", "name": "a" * 201},
    {"decision": "approve", "name": "a\u0000b"}, {"decision": "talvez", "name": "a"},
    {"decision": "approve", "name": "a", "note": "n" * 501},
])
def test_entrada_invalida(como, corpo):
    c = como(ANA)
    o = _enviado(c)
    assert c.post(o["link_path"] + "/resposta", json=corpo).status_code == 422


def test_texto_malicioso_sai_escapado(como):
    c = como(ANA)
    o = _enviado(c, notes="<img src=x onerror=alert(1)>",
                 items=[{**ITEM, "description": "<script>alert(2)</script>"}])
    _ok(_responder(c, o["link_path"], name="<script>alert(3)</script>"))
    pagina = c.get(o["link_path"]).text
    assert "<script>alert" not in pagina and "<img src=x" not in pagina
    assert "&lt;script&gt;alert(3)" in pagina
