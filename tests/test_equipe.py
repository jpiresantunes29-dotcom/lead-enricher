"""Equipe: convites, papéis, desativação e transferência de carteira."""
import logging
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import (
    Activity, Base, Contact, Deal, DealEvent, Invite, Member, Org, Product, get_db, utcnow,
)
from routers import team
from services import convites, mailer

# Enquanto main.py não ligar as rotas, o teste liga.
if "/api/team" not in {getattr(r, "path", "") for r in app.routes}:
    app.include_router(team.router)

ANA, BIA, CAIO, DUDA = "ana-111", "bia-222", "caio-333", "duda-444"


def _login(user_id, **campos):
    nome = user_id.split("-")[0]
    return {"sub": user_id, "email": f"{nome}@acme.com.br",
            "user_metadata": {"full_name": nome.capitalize(), "email_verified": True}, **campos}


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    # Chaves estrangeiras ligadas, como no Postgres, para as cascatas valerem.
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

    def _como(user_id, **campos):
        app.dependency_overrides[get_current_user] = lambda: _login(user_id, **campos)
        return cliente

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


@pytest.fixture(autouse=True)
def enviados(monkeypatch):
    """Nenhum teste envia e-mail: por padrão não há provedor configurado."""
    caixa = []
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.setenv("SITE_URL", "https://exemplo.test")
    monkeypatch.setattr(mailer, "send", lambda *a, **k: caixa.append(a) or True)
    return caixa


def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json() if status != 204 else None


def _recusa(resposta, status, trecho=""):
    assert resposta.status_code == status, resposta.text
    assert trecho in str(resposta.json()["detail"])


def _convidar(c, email="bia@acme.com.br", role="seller"):
    feito = _ok(c.post("/api/team/invites", json={"email": email, "role": role}), 201)
    return feito["invite"]["id"], feito["link"].split("#convite-")[1]


def _aceitar(c, codigo):
    return c.post("/api/team/invite/accept", json={"code": codigo})


def _entrar(como, user_id, role="seller", por=ANA):
    """A pessoa entra na equipe pelo caminho real: convite e aceite."""
    codigo = _convidar(como(por), _login(user_id)["email"], role)[1]
    return _ok(_aceitar(como(user_id), codigo))


def _negocio(c, titulo="Plano anual"):
    return _ok(c.post("/api/deals", json={"title": titulo, "allow_duplicate": True}), 201)["id"]


def _contato(c, nome="Rui"):
    return _ok(c.post("/api/contacts", json={"name": nome, "allow_duplicate": True}), 201)["id"]


def _papeis(c):
    return {m["user_id"]: (m["role"], m["active"]) for m in _ok(c.get("/api/team"))["members"]}


# ── Lista e organização ──────────────────────────────────────────────────────
def test_lista_a_equipe_e_so_o_administrador_ve_os_convites(como):
    _entrar(como, BIA)
    _convidar(como(ANA), "caio@acme.com.br")
    ana = _ok(como(ANA).get("/api/team"))
    assert ana["can_manage"] and ana["me"] == ANA
    assert [(m["name"], m["email"], m["role"], m["active"]) for m in ana["members"]] == [
        ("Ana", "ana@acme.com.br", "admin", True), ("Bia", "bia@acme.com.br", "seller", True)]
    assert [(i["email"], i["status"], i["invited_by"]) for i in ana["invites"]] == [
        ("caio@acme.com.br", "pending", "Ana")]
    assert "token" not in str(ana) and "code" not in str(ana)
    bia = _ok(como(BIA).get("/api/team"))
    assert not bia["can_manage"] and bia["invites"] == [] and len(bia["members"]) == 2


def test_renomeia_a_organizacao(como):
    assert _ok(como(ANA).patch("/api/team/org", json={"name": "  Acme   Ltda "}))["name"] == "Acme Ltda"
    assert _ok(como(ANA).get("/api/team"))["org"]["name"] == "Acme Ltda"
    for nome in ("", "  ", "x" * 121, "a\u0000"):
        assert como(ANA).patch("/api/team/org", json={"name": nome}).status_code == 422


def test_vendedor_nao_administra_a_equipe(como):
    _entrar(como, BIA)
    convite, _ = _convidar(como(ANA), "caio@acme.com.br")
    bia = como(BIA)
    for metodo, rota, corpo in (
        ("PATCH", "/org", {"name": "x"}),
        ("PATCH", f"/members/{BIA}", {"role": "admin"}),
        ("GET", f"/members/{ANA}/portfolio", None),
        ("POST", f"/members/{ANA}/transfer", {"to_user_id": BIA}),
        ("POST", f"/members/{ANA}/deactivate", {}),
        ("POST", f"/members/{ANA}/reactivate", None),
        ("POST", "/invites", {"email": "x@acme.com.br"}),
        ("POST", f"/invites/{convite}/resend", None),
        ("DELETE", f"/invites/{convite}", None),
    ):
        _recusa(bia.request(metodo, "/api/team" + rota, json=corpo), 403, "administrador")
    assert _papeis(como(ANA)) == {ANA: ("admin", True), BIA: ("seller", True)}


def test_outra_organizacao_responde_404(como):
    _ok(como(DUDA).get("/api/team"))
    convite, _ = _convidar(como(DUDA), "caio@acme.com.br")
    ana = como(ANA)
    for metodo, rota, corpo in (
        ("PATCH", f"/members/{DUDA}", {"role": "seller"}),
        ("GET", f"/members/{DUDA}/portfolio", None),
        ("POST", f"/members/{DUDA}/transfer", {"to_user_id": ANA}),
        ("POST", f"/members/{ANA}/transfer", {"to_user_id": DUDA}),
        ("POST", f"/members/{DUDA}/deactivate", {}),
        ("POST", f"/members/{DUDA}/reactivate", None),
        ("POST", f"/invites/{convite}/resend", None),
        ("DELETE", f"/invites/{convite}", None),
    ):
        assert ana.request(metodo, "/api/team" + rota, json=corpo).status_code == 404, rota


# ── Convidar ─────────────────────────────────────────────────────────────────
def test_convite_sem_email_configurado_devolve_o_link_e_guarda_so_o_hash(como, db, enviados, caplog):
    caplog.set_level(logging.DEBUG)
    feito = _ok(como(ANA).post("/api/team/invites", json={"email": " Bia@Acme.com.br "}), 201)
    assert not feito["email_sent"] and enviados == []
    assert re.fullmatch(r"https://exemplo\.test/app#convite-[\w-]{43}", feito["link"])
    codigo = feito["link"].split("#convite-")[1]
    linha = db.query(Invite).one()
    assert linha.email == "bia@acme.com.br" and len(linha.token_hash) == 64
    assert codigo not in str(vars(linha))
    _ok(_aceitar(como(BIA), codigo))
    assert codigo not in caplog.text


def test_envio_aceito_nao_devolve_o_link(como, enviados, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "chave-de-teste")
    como(ANA).patch("/api/team/org", json={"name": "Acme"})
    feito = _ok(como(ANA).post("/api/team/invites", json={"email": "bia@acme.com.br"}), 201)
    assert feito["email_sent"] and feito["link"] is None
    (para, assunto, texto), = enviados
    assert para == "bia@acme.com.br" and "Acme" in assunto and "Ana convidou" in texto
    _ok(_aceitar(como(BIA), re.search(r"#convite-([\w-]+)", texto)[1]))


def test_falha_no_envio_devolve_o_link(como, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "chave-de-teste")
    monkeypatch.setattr(mailer, "send", lambda *a, **k: False)
    feito = _ok(como(ANA).post("/api/team/invites", json={"email": "bia@acme.com.br"}), 201)
    assert not feito["email_sent"] and "#convite-" in feito["link"]


@pytest.mark.parametrize("corpo", [
    {}, {"email": ""}, {"email": "bia"}, {"email": "a@b.com, c@d.com"},
    {"email": "bia@acme.com.br\nBcc: x@y.com"}, {"email": "a" * 250 + "@acme.com"},
    {"email": "bia@acme.com.br", "role": "owner"},
])
def test_convite_invalido(como, corpo):
    assert como(ANA).post("/api/team/invites", json=corpo).status_code == 422


def test_nao_convida_duas_vezes_nem_quem_ja_esta(como):
    _convidar(como(ANA), "caio@acme.com.br")
    _recusa(como(ANA).post("/api/team/invites", json={"email": "CAIO@acme.com.br"}), 409, "Reenviar")
    _recusa(como(ANA).post("/api/team/invites", json={"email": "ana@acme.com.br"}), 409, "já faz parte")
    _entrar(como, BIA)
    _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={}))
    _recusa(como(ANA).post("/api/team/invites", json={"email": "bia@acme.com.br"}), 409, "Reative")


def test_limite_de_convites_em_aberto(como, monkeypatch):
    monkeypatch.setattr(convites, "MAX_PENDENTES", 2)
    primeiro, _ = _convidar(como(ANA), "a@acme.com.br")
    _convidar(como(ANA), "b@acme.com.br")
    _recusa(como(ANA).post("/api/team/invites", json={"email": "c@acme.com.br"}), 409, "2 convites")
    _ok(como(ANA).delete(f"/api/team/invites/{primeiro}"), 204)
    _convidar(como(ANA), "c@acme.com.br")


def test_limite_de_frequencia(como, monkeypatch):
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    try:
        codigos = [como(ANA).post("/api/team/invites", json={"email": f"p{i}@acme.com.br"}).status_code
                   for i in range(11)]
    finally:
        limiter.reset()
    assert codigos == [201] * 10 + [429]


def test_reenviar_troca_o_codigo_e_renova_o_prazo(como, db):
    convite, antigo = _convidar(como(ANA))
    _recusa(como(ANA).post(f"/api/team/invites/{convite}/resend"), 429, "minuto")
    db.get(Invite, convite).expires_at = utcnow() - timedelta(days=1)
    db.commit()
    assert _ok(como(ANA).get("/api/team"))["invites"][0]["status"] == "expired"
    novo = _ok(como(ANA).post(f"/api/team/invites/{convite}/resend"))["link"].split("#convite-")[1]
    _recusa(_aceitar(como(BIA), antigo), 404, "não vale mais")
    _ok(_aceitar(como(BIA), novo))
    assert como(ANA).post(f"/api/team/invites/{convite}/resend").status_code == 404


# ── Aceitar ──────────────────────────────────────────────────────────────────
def test_mostra_o_convite_e_troca_de_organizacao(como, db):
    como(ANA).patch("/api/team/org", json={"name": "Acme"})
    _, codigo = _convidar(como(ANA), role="admin")
    # A pessoa já tinha a organização própria, criada no primeiro acesso.
    _ok(como(BIA).get("/api/pipelines"))
    antiga = db.get(Member, BIA).org_id
    ficha = _ok(como(BIA).post("/api/team/invite/preview", json={"code": codigo}))
    assert (ficha["org"], ficha["invited_by"], ficha["role"], ficha["blocked"]) == (
        "Acme", "Ana", "admin", None)
    assert ficha["leaving"] == "Minha empresa"
    assert db.get(Member, BIA).org_id == antiga
    assert _ok(_aceitar(como(BIA), codigo)) == {"org": "Acme", "role": "admin"}
    assert _papeis(como(BIA)) == {ANA: ("admin", True), BIA: ("admin", True)}
    assert db.get(Org, antiga) is not None
    _recusa(_aceitar(como(BIA), codigo), 409, "já foi usado")
    assert _ok(como(ANA).get("/api/team"))["invites"] == []


def test_ver_o_convite_nao_cria_organizacao(como, db):
    _, codigo = _convidar(como(ANA))
    _ok(como(BIA).post("/api/team/invite/preview", json={"code": codigo}))
    assert db.get(Member, BIA) is None


@pytest.mark.parametrize("login,trecho", [
    ({"email": "outra@acme.com.br"}, "outro e-mail"),
    ({"email": None}, "outro e-mail"),
    ({"user_metadata": {"email_verified": False}}, "Confirme"),
    ({"email_verified": False}, "Confirme"),
    ({"is_anonymous": True}, "Confirme"),
])
def test_so_o_dono_do_email_ve_e_aceita(como, db, login, trecho):
    _, codigo = _convidar(como(ANA))
    for rota in ("preview", "accept"):
        _recusa(como(BIA, **login).post(f"/api/team/invite/{rota}", json={"code": codigo}), 403, trecho)
    assert db.query(Invite).one().accepted_at is None
    _ok(_aceitar(como(BIA, email="BIA@acme.com.br"), codigo))


def test_letra_parecida_nao_passa_pelo_email(como):
    """O sinal de Kelvin vira um "k" comum em lower()."""
    _, codigo = _convidar(como(ANA), "kaka@acme.com.br")
    _recusa(_aceitar(como(BIA, email="\u212aaka@acme.com.br"), codigo), 403, "outro e-mail")


def test_convite_vencido_cancelado_ou_inexistente(como, db):
    convite, codigo = _convidar(como(ANA))
    db.get(Invite, convite).expires_at = utcnow()
    db.commit()
    _recusa(_aceitar(como(BIA), codigo), 410, "venceu")
    convite, codigo = _convidar(como(ANA), "caio@acme.com.br")
    _ok(como(ANA).delete(f"/api/team/invites/{convite}"), 204)
    for ruim in (codigo, "", "x", "a\u0000"):
        assert _aceitar(como(CAIO), ruim).status_code == 404
    assert _aceitar(como(CAIO), "x" * 201).status_code == 422
    assert db.get(Member, BIA) is None and db.get(Member, CAIO) is None


@pytest.mark.parametrize("perda", ["papel", "acesso"])
def test_convite_de_quem_deixou_de_ser_administrador_nao_vale(como, perda):
    _entrar(como, BIA, "admin")
    convite, codigo = _convidar(como(BIA), "caio@acme.com.br", "admin")
    if perda == "papel":
        _ok(como(ANA).patch(f"/api/team/members/{BIA}", json={"role": "seller"}))
    else:
        _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={}))
    _recusa(_aceitar(como(CAIO), codigo), 404, "não vale mais")
    assert _ok(como(ANA).get("/api/team"))["invites"][0]["status"] == "void"


@pytest.mark.parametrize("dado,trecho", [
    ("negocio", "1 negócio"), ("contato", "1 contato"), ("produto", "1 produto"),
    ("colega", "1 colega"), ("varios", "2 negócios e 1 contato"),
])
def test_organizacao_com_dados_recusa_e_nao_mexe_em_nada(como, db, dado, trecho):
    bia = como(BIA)
    if dado in ("negocio", "varios"):
        _negocio(bia)
    if dado == "varios":
        _negocio(bia, "Outro")
    if dado in ("contato", "varios"):
        _contato(bia)
    if dado == "produto":
        _ok(bia.post("/api/products", json={"name": "Licença"}), 201)
    if dado == "colega":
        _entrar(como, CAIO, por=BIA)
    antes = (db.get(Member, BIA).org_id, db.query(Deal).count(), db.query(Contact).count(),
             db.query(Product).count())
    _, codigo = _convidar(como(ANA))
    ficha = _ok(como(BIA).post("/api/team/invite/preview", json={"code": codigo}))
    assert trecho in ficha["blocked"]
    _recusa(_aceitar(como(BIA), codigo), 409, trecho)
    db.expire_all()
    assert antes == (db.get(Member, BIA).org_id, db.query(Deal).count(),
                     db.query(Contact).count(), db.query(Product).count())
    assert db.query(Invite).filter(Invite.email == "bia@acme.com.br").one().accepted_at is None


def test_convite_nao_serve_para_voltar_depois_de_desativado(como, db):
    _entrar(como, BIA)
    _, codigo = _convidar(como(ANA), "nova@acme.com.br", "admin")
    _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={}))
    _recusa(_aceitar(como(BIA, email="nova@acme.com.br"), codigo), 409, "desativado")
    assert _papeis(como(ANA))[BIA] == ("seller", False)


# ── Papel, desativar e reativar ──────────────────────────────────────────────
def test_sempre_sobra_um_administrador(como):
    _recusa(como(ANA).patch(f"/api/team/members/{ANA}", json={"role": "seller"}), 409, "administrador ativo")
    _entrar(como, BIA)
    _recusa(como(ANA).patch(f"/api/team/members/{ANA}", json={"role": "seller"}), 409, "administrador ativo")
    _ok(como(ANA).patch(f"/api/team/members/{BIA}", json={"role": "admin"}))
    # Administrador desativado não conta.
    _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={}))
    _recusa(como(ANA).patch(f"/api/team/members/{ANA}", json={"role": "seller"}), 409, "administrador ativo")
    _ok(como(ANA).post(f"/api/team/members/{BIA}/reactivate"))
    _ok(como(ANA).patch(f"/api/team/members/{ANA}", json={"role": "seller"}))
    _recusa(como(ANA).patch(f"/api/team/members/{ANA}", json={"role": "admin"}), 403)


def test_desativar_tira_o_acesso_e_reativar_devolve(como):
    _entrar(como, BIA)
    _recusa(como(ANA).post(f"/api/team/members/{ANA}/deactivate", json={}), 409, "próprio acesso")
    feito = _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={}))
    assert not feito["member"]["active"] and feito["transferred"] is None
    for rota in ("/api/team", "/api/deals", "/api/contacts"):
        _recusa(como(BIA).get(rota), 403, "desativado")
    _ok(como(ANA).post(f"/api/team/members/{BIA}/reactivate"))
    _ok(como(BIA).get("/api/team"))


# ── Carteira ─────────────────────────────────────────────────────────────────
def _carteira_da_bia(como, db):
    _entrar(como, BIA), _entrar(como, CAIO)
    bia = como(BIA)
    aberto, ganho = _negocio(bia, "Aberto"), _negocio(bia, "Ganho")
    for deal in (aberto, ganho):
        for tipo in ("task", "note"):
            _ok(bia.post(f"/api/deals/{deal}/activities", json={
                "type": tipo, "notes": "ver", "due_at": "2026-12-30T10:00:00Z"}), 201)
    _ok(bia.post(f"/api/deals/{ganho}/close", json={"status": "won"}))
    _contato(bia)
    da_ana = _negocio(como(ANA), "Da Ana")
    return aberto, ganho, da_ana


def test_conta_e_transfere_os_abertos_com_historico_e_tarefas(como, db):
    aberto, ganho, da_ana = _carteira_da_bia(como, db)
    ana = como(ANA)
    assert _ok(ana.get(f"/api/team/members/{BIA}/portfolio")) == {
        "open_deals": 1, "closed_deals": 1, "companies": 0, "contacts": 1}
    assert _ok(ana.post(f"/api/team/members/{BIA}/transfer", json={"to_user_id": CAIO})) == {
        "deals": 1, "companies": 0, "contacts": 1, "tasks": 1}
    db.expire_all()
    assert [db.get(Deal, i).owner_id for i in (aberto, ganho, da_ana)] == [CAIO, BIA, ANA]
    assert db.query(Contact).one().owner_id == CAIO
    ultimo = db.query(DealEvent).filter(DealEvent.deal_id == aberto).order_by(DealEvent.id.desc()).first()
    assert (ultimo.kind, ultimo.user_id, ultimo.detail) == ("edited", ANA, {"owner_id": [BIA, CAIO]})
    assert db.query(DealEvent).filter(DealEvent.kind == "edited").count() == 1
    # A nota continua com quem escreveu; a tarefa vai para a fila de quem recebeu.
    assert {a.type: a.user_id for a in db.query(Activity).filter(Activity.deal_id == aberto)} == {
        "task": CAIO, "note": BIA}
    # Repetir não transfere nem registra de novo.
    assert _ok(ana.post(f"/api/team/members/{BIA}/transfer", json={"to_user_id": CAIO})) == {
        "deals": 0, "companies": 0, "contacts": 0, "tasks": 0}


def test_desativa_passando_a_carteira_inteira(como, db):
    aberto, ganho, _ = _carteira_da_bia(como, db)
    feito = _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={
        "transfer_to": CAIO, "include_closed": True}))
    assert feito["transferred"]["deals"] == 2 and not feito["member"]["active"]
    db.expire_all()
    assert {db.get(Deal, i).owner_id for i in (aberto, ganho)} == {CAIO}


def test_destino_invalido_nao_transfere_nem_desativa(como, db):
    aberto, *_ = _carteira_da_bia(como, db)
    ana = como(ANA)
    _ok(ana.post(f"/api/team/members/{CAIO}/deactivate", json={}))
    for destino, status in ((BIA, 422), (CAIO, 409), ("ninguem", 404)):
        assert ana.post(f"/api/team/members/{BIA}/transfer",
                        json={"to_user_id": destino}).status_code == status
        assert ana.post(f"/api/team/members/{BIA}/deactivate",
                        json={"transfer_to": destino}).status_code == status
        db.rollback()
    for ruim in ("", "a\u0000", "x" * 65, None):
        assert ana.post(f"/api/team/members/{BIA}/transfer",
                        json={"to_user_id": ruim}).status_code == 422
    db.expire_all()
    assert db.get(Deal, aberto).owner_id == BIA and db.get(Member, BIA).active
    # De quem já foi desativado também dá para tirar a carteira.
    _ok(ana.post(f"/api/team/members/{BIA}/deactivate", json={}))
    assert _ok(ana.post(f"/api/team/members/{BIA}/transfer", json={"to_user_id": ANA}))["deals"] == 1


def test_pessoa_desativada_nao_mexe_em_atividade_de_negocio(como):
    ana = como(ANA)
    _entrar(como, BIA)
    bia = como(BIA)
    negocio = _negocio(bia)
    tarefa = _ok(bia.post(f"/api/deals/{negocio}/activities",
                          json={"type": "call", "notes": "Ligar",
                                "due_at": "2030-01-10T12:00:00Z"}), 201)
    _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={}))
    _recusa(como(BIA).patch(f"/api/activities/{tarefa['id']}", json={"completed": True}), 403)


def test_troca_de_equipe_durante_a_espera_e_recusada(como, db, monkeypatch):
    """Quem muda de equipe enquanto espera a trava não grava na antiga."""
    import routers.deals as deals

    ana = como(ANA)
    _negocio(ana)
    como(CAIO).get("/api/team")
    destino = db.get(Member, CAIO).org_id
    membro = db.get(Member, ANA)

    def muda_na_espera(alvo):
        db.query(Member).filter(Member.user_id == ANA).update({"org_id": destino})
        original(alvo)

    original = db.refresh
    monkeypatch.setattr(db, "refresh", muda_na_espera)
    with pytest.raises(deals.HTTPException) as erro:
        deals.travar_organizacao(db, membro)
    assert erro.value.status_code == 409
