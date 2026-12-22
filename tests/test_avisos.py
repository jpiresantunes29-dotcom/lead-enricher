"""Avisos: lista, preferências, computador (envio substituído, sem rede) e tarefas vencendo."""
import base64
from datetime import timedelta
from pathlib import Path

import pytest
import pywebpush
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from py_vapid import Vapid02
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (Activity, Base, Member, Notification, PushSubscription, get_db,
                             utcnow)
from services import push
from services.notificacoes import TIPOS, avisar, avisar_tarefas_vencendo

ANA, BIA = "ana-111", "bia-222"


def _b64(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).decode().rstrip("=")


def _ponto(chave_publica) -> str:
    return _b64(chave_publica.public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.UncompressedPoint))


CHAVES = {"p256dh": _ponto(ec.generate_private_key(ec.SECP256R1()).public_key()),
          "auth": _b64(b"0" * 16)}
ENDERECO = "https://fcm.googleapis.com/fcm/send/abc:123"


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


@pytest.fixture
def chaves(monkeypatch):
    v = Vapid02()
    v.generate_keys()
    monkeypatch.setenv("VAPID_PUBLIC_KEY", _ponto(v.public_key))
    monkeypatch.setenv("VAPID_PRIVATE_KEY",
                       _b64(v.private_key.private_numbers().private_value.to_bytes(32, "big")))
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:dono@exemplo.test")


@pytest.fixture(autouse=True)
def sem_chaves(monkeypatch):
    for nome in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(nome, raising=False)


@pytest.fixture
def enviados(monkeypatch):
    lista = []

    def falso(assinatura, dados):
        lista.append((assinatura["endpoint"], dados))
        return 201

    monkeypatch.setattr(push, "_enviar_um", falso)
    return lista


def _ok(r, status=200):
    assert r.status_code == status, r.text
    return r.json() if status != 204 else None


def _membro(c):
    """A primeira chamada cria a organização da pessoa."""
    _ok(c.get("/api/notifications"))


def _org(db, user_id):
    return db.get(Member, user_id).org_id


def _avisar(db, user_id=ANA, kind="deal_assigned", titulo="Negócio Acme", link="negocio-1"):
    avisar(db, _org(db, user_id), user_id, kind, titulo, link)
    db.commit()
    return db.query(Notification).order_by(Notification.id.desc()).first().id


def _inscrever(c, endpoint=ENDERECO):
    return c.post("/api/notifications/push/subscribe", json={"endpoint": endpoint, "keys": CHAVES})


# ── Lista ────────────────────────────────────────────────────────────────────
def test_lista_marcar_e_isolamento(como, db):
    c = como(ANA)
    _membro(c)
    um = _avisar(db)
    _avisar(db, kind="tipo_que_nao_existe", titulo="Outro", link="javascript:alert(1)")
    dados = _ok(c.get("/api/notifications"))
    assert dados["unread"] == 2 and dados["more"] is False
    assert [a["link"] for a in dados["items"]] == ["", "negocio-1"]

    b = como(BIA)
    _membro(b)
    assert _ok(b.get("/api/notifications"))["items"] == []
    _ok(b.post(f"/api/notifications/{um}/read"), 404)
    _ok(b.post("/api/notifications/read-all"))

    c = como(ANA)
    assert _ok(c.post(f"/api/notifications/{um}/read"))["unread"] == 1
    assert _ok(c.post(f"/api/notifications/{um}/read"))["unread"] == 1
    assert len(_ok(c.get("/api/notifications?unread=true"))["items"]) == 1
    _ok(c.post("/api/notifications/read-all"))
    assert _ok(c.get("/api/notifications"))["unread"] == 0


def test_paginas(como, db):
    c = como(ANA)
    _membro(c)
    for n in range(23):
        _avisar(db, titulo=f"A{n}")
    primeira = _ok(c.get("/api/notifications"))
    assert len(primeira["items"]) == 20 and primeira["more"] and primeira["unread"] == 23
    resto = _ok(c.get(f"/api/notifications?before={primeira['items'][-1]['id']}"))
    assert len(resto["items"]) == 3 and not resto["more"]


def test_sem_login_nao_le():
    assert TestClient(app).get("/api/notifications").status_code in (401, 403)


# ── Preferências ─────────────────────────────────────────────────────────────
def test_preferencias_preservam_outras_chaves(como, db):
    c = como(ANA)
    _membro(c)
    membro = db.get(Member, ANA)
    membro.preferences = {"tema": "escuro"}
    db.commit()
    assert [t["kind"] for t in _ok(c.get("/api/notifications/prefs"))["types"]] == list(TIPOS)
    _ok(c.put("/api/notifications/prefs",
              json={"types": {"deal_assigned": {"system": False}, "nao_existe": {"system": False}}}))
    dados = _ok(c.put("/api/notifications/prefs",
                      json={"types": {"deal_assigned": {"computer": False}}}))
    assert dados["types"][0] == {"kind": "deal_assigned", "label": TIPOS["deal_assigned"][0],
                                 "system": False, "computer": False}
    db.expire_all()
    assert db.get(Member, ANA).preferences == {
        "tema": "escuro", "notifications": {"deal_assigned": {"system": False, "computer": False}}}
    _avisar(db)
    assert _ok(c.get("/api/notifications")) == {"items": [], "more": False, "unread": 0}


# ── Computador ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("endereco", [
    "http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://localhost/x",
    "https://169.254.169.254/latest", "https://evil.com/fcm.googleapis.com",
    "https://fcm.googleapis.com.evil.com/x", "https://127.0.0.1\\@fcm.googleapis.com/x",
    "https://fcm.googleapis.com@10.0.0.1/x", "https://fcm.googleapis.com:8080/x",
    "https://push.apple.com.evil.com/x", "https://[::1]/x",
])
def test_endereco_de_fora_recusado(como, chaves, endereco):
    c = como(ANA)
    assert not push.endereco_permitido(endereco)
    _ok(_inscrever(c, endereco), 422)


def test_servicos_conhecidos():
    for endereco in (ENDERECO, "https://updates.push.services.mozilla.com/wpush/v2/a",
                     "https://web.push.apple.com/QGx", "https://wns2-bl2p.notify.windows.com/w/?token=a%3d"):
        assert push.endereco_permitido(endereco), endereco


def test_sem_chaves_no_servidor(como, db, enviados):
    c = como(ANA)
    _ok(_inscrever(c), 503)
    assert _ok(c.get("/api/notifications/prefs"))["push"] == {"available": False, "public_key": ""}
    _avisar(db)
    assert enviados == []


def test_chave_do_navegador_invalida(como, chaves):
    c = como(ANA)
    _ok(c.post("/api/notifications/push/subscribe",
               json={"endpoint": ENDERECO, "keys": {"p256dh": "curta", "auth": "x"}}), 422)


def test_inscricao_unica_troca_de_dono_e_desliga(como, db, chaves):
    c = como(ANA)
    _ok(_inscrever(c), 204)
    _ok(_inscrever(c), 204)
    assert db.query(PushSubscription).count() == 1
    b = como(BIA)
    _ok(b.post("/api/notifications/push/unsubscribe", json={"endpoint": ENDERECO}), 204)
    assert db.query(PushSubscription).count() == 1          # não era dela
    _ok(_inscrever(b), 204)
    assert db.query(PushSubscription).one().user_id == BIA
    _ok(b.post("/api/notifications/push/unsubscribe", json={"endpoint": ENDERECO}), 204)
    assert db.query(PushSubscription).count() == 0


def test_limite_de_navegadores(como, db, chaves):
    c = como(ANA)
    for n in range(12):
        _ok(_inscrever(c, f"{ENDERECO}{n}"), 204)
    assert db.query(PushSubscription).count() == 10


def test_envia_so_depois_do_commit_sem_dado_de_cliente(como, db, chaves, enviados):
    c = como(ANA)
    _ok(_inscrever(c), 204)
    org = _org(db, ANA)
    avisar(db, org, ANA, "deal_assigned", "Negócio Acme Segredo", "negocio-1")
    db.flush()
    assert enviados == []
    db.commit()
    assert len(enviados) == 1
    assert "Acme" not in enviados[0][1] and "negocio-1" in enviados[0][1]

    avisar(db, org, ANA, "deal_assigned", "desfeito", None)
    db.flush()
    db.rollback()
    avisar(db, org, ANA, "deal_assigned", "nem gravado", None)
    db.rollback()
    ponto = db.begin_nested()
    avisar(db, org, ANA, "deal_assigned", "savepoint", None)
    ponto.rollback()
    db.commit()
    assert len(enviados) == 1

    ponto = db.begin_nested()
    avisar(db, org, ANA, "tipo_novo", "savepoint aceito", None)
    ponto.commit()
    assert len(enviados) == 1
    db.commit()
    assert len(enviados) == 2


def test_nao_envia_para_outra_organizacao_nem_tipo_desligado(como, db, chaves, enviados):
    b = como(BIA)
    _membro(b)
    c = como(ANA)
    _ok(_inscrever(c), 204)
    avisar(db, _org(db, BIA), ANA, "deal_assigned", "x")
    db.commit()
    _ok(c.put("/api/notifications/prefs", json={"types": {"deal_assigned": {"computer": False}}}))
    _avisar(db)
    assert enviados == []


@pytest.mark.parametrize("status, sobra", [(404, 0), (410, 0), (500, 1), (0, 1)])
def test_apaga_inscricao_morta(como, db, chaves, monkeypatch, status, sobra):
    c = como(ANA)
    _ok(_inscrever(c), 204)
    monkeypatch.setattr(push, "_enviar_um", lambda *a: status)
    _avisar(db)
    assert db.query(PushSubscription).count() == sobra
    assert db.query(Notification).count() == 1


def test_falha_no_envio_nao_derruba(como, db, chaves, monkeypatch):
    c = como(ANA)
    _ok(_inscrever(c), 204)

    def quebra(*a):
        raise RuntimeError("fora do ar")

    monkeypatch.setattr(push, "enviar", quebra)
    _avisar(db)
    assert db.query(Notification).count() == 1


def test_biblioteca_assina_e_nao_segue_redirecionamento(chaves, monkeypatch):
    """Usa a biblioteca de verdade; só o POST é substituído."""
    pedidos = []

    class Resposta:
        status_code, reason, text, headers = 307, "Temporary Redirect", "", {}

    def post(self, url, *args, **kwargs):
        pedidos.append(kwargs)
        return Resposta()

    monkeypatch.setattr(push.requests.Session, "post", post)
    assinatura = {"endpoint": ENDERECO, "keys": CHAVES}
    assert push._enviar_um(assinatura, "{}") == 307
    assert pedidos[0]["allow_redirects"] is False and pedidos[0]["timeout"] == push.TEMPO_POR_ENVIO
    assert "authorization" in {k.lower() for k in pedidos[0]["headers"]}
    assert pywebpush.webpush


# ── Tarefas vencendo ─────────────────────────────────────────────────────────
def test_tarefa_vencendo_sem_repetir(como, db, chaves, enviados):
    c = como(ANA)
    _ok(_inscrever(c), 204)
    agora = utcnow()
    perto = Activity(user_id=ANA, type="task", due_at=agora + timedelta(hours=3))
    db.add_all([
        perto,
        Activity(user_id=ANA, type="task", due_at=agora + timedelta(days=5)),
        Activity(user_id=ANA, type="task", due_at=agora - timedelta(days=5)),
        Activity(user_id=ANA, type="note", due_at=agora),
        Activity(user_id=ANA, type="task", due_at=agora, completed_at=agora),
        Activity(user_id="sem-equipe", type="task", due_at=agora),
    ])
    db.commit()
    assert avisar_tarefas_vencendo(db) == 1
    assert avisar_tarefas_vencendo(db) == 0
    assert len(enviados) == 1
    assert _ok(c.get("/api/notifications"))["items"][0]["link"] == "followups"
    perto.due_at = agora + timedelta(hours=5)       # remarcada: avisa de novo
    db.commit()
    assert avisar_tarefas_vencendo(db) == 1


# ── Navegador ────────────────────────────────────────────────────────────────
def test_service_worker_nao_intercepta_e_permissao_so_no_clique():
    raiz = Path(__file__).resolve().parent.parent / "static"
    assert "addEventListener('fetch'" not in (raiz / "sw.js").read_text(encoding="utf-8")
    js = (raiz / "js" / "notifications.js").read_text(encoding="utf-8")
    assert js.count("requestPermission") == 1
