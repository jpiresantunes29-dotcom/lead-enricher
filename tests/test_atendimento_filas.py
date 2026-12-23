"""Filas: cadastro, distribuição, transferência com recado e filtros das conversas."""
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from middleware.auth import get_current_user
from models.database import (
    AI_ACTIVE, HUMAN_HANDOFF, Base, Contact, Conversation, ConversationNote, Deal, Member,
    Notification, Org, Pipeline, Role, ServiceQueue, ServiceQueueMember, Stage, WaMessage, get_db,
    utcnow,
)
from routers import conversation_team, queues, wa
from services import filas
from services.wa import client as wa_client

ANA, BIA, CAIO, DAVI, FORA = "ana-111", "bia-222", "caio-333", "davi-444", "fora-999"
FILAS = "/api/service-queues"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    sessao.add_all([Org(id="org-1", name="Nossa"), Org(id="org-2", name="Outra")])
    sessao.flush()
    for uid, org, papel, nome in ((ANA, "org-1", "seller", "Ana"), (BIA, "org-1", "seller", "Bia"),
                                  (CAIO, "org-1", "admin", "Caio"), (DAVI, "org-1", "seller", "Davi"),
                                  (FORA, "org-2", "admin", "Fora")):
        sessao.add(Member(user_id=uid, org_id=org, role=papel, name=nome))
    sessao.commit()
    yield sessao
    sessao.close()


@pytest.fixture
def como(db, monkeypatch):
    monkeypatch.setenv("SERVER_OWNER_USER_ID", ANA)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "token-de-teste")
    app = FastAPI()
    for modulo in (wa, conversation_team, queues):
        app.include_router(modulo.router)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente
    return _como


@pytest.fixture
def envio():
    with patch("services.wa.client.send_text",
               return_value=wa_client.SendResult(True, wa_message_id="wamid.X")) as falso:
        yield falso


def _conversa(db, dono=ANA, telefone="+5511988887777", **campos):
    agora = utcnow()
    conversa = Conversation(user_id=dono, phone_e164=telefone, **{
        "ai_status": HUMAN_HANDOFF, "last_inbound_at": agora,
        "window_expires_at": agora + timedelta(hours=20), "updated_at": agora, **campos})
    db.add(conversa)
    db.commit()
    return conversa.id


def _fila(db, nome="Suporte", modo="manual", pessoas=(BIA, DAVI), padrao=False, org="org-1"):
    fila = ServiceQueue(org_id=org, name=nome, mode=modo, is_default=padrao)
    db.add(fila)
    db.flush()
    db.add_all([ServiceQueueMember(queue_id=fila.id, user_id=p) for p in pessoas])
    db.commit()
    return fila.id


def _chega(db, telefone, marca, dono=ANA):
    wa._processar(db, {"entry": [{"changes": [{"field": "messages", "value": {"messages": [
        {"from": telefone, "id": f"wamid.{marca}", "timestamp": str(int(utcnow().timestamp())),
         "type": "text", "text": {"body": "oi"}}]}}]}]}, dono)
    db.commit()


def _ids(c, consulta=""):
    r = c.get("/api/wa/conversations" + consulta)
    assert r.status_code == 200, r.text
    return [x["id"] for x in r.json()]


def _aceitar(como, ligado=True):
    return como(ANA).put(f"{FILAS}/my-number", json={"enabled": ligado})


# ── Cadastro ─────────────────────────────────────────────────────────────────
def test_cadastro_so_do_administrador_e_da_organizacao(db, como):
    novo = {"name": "Vendas", "mode": "rotation", "is_default": True, "member_ids": [BIA, BIA]}
    assert como(BIA).post(FILAS, json=novo).status_code == 403
    r = como(CAIO).post(FILAS, json=novo)
    assert r.status_code == 201, r.text
    fila = r.json()["queues"][0]
    assert [p["name"] for p in fila["members"]] == ["Bia"] and fila["is_default"]
    assert como(CAIO).post(FILAS, json={**novo, "name": "VENDAS"}).status_code == 409
    for ruim in ({"member_ids": [FORA]}, {"member_ids": []}, {"mode": "x"}, {"name": "  "}):
        assert como(CAIO).post(FILAS, json={**novo, "name": "Outra", **ruim}).status_code == 422

    outra = como(CAIO).post(FILAS, json={**novo, "name": "Suporte"}).json()["queues"]
    assert {f["name"]: f["is_default"] for f in outra} == {"Suporte": True, "Vendas": False}

    assert como(BIA).get(FILAS).json()["can_manage"] is False
    assert como(FORA).get(FILAS).json()["queues"] == []
    assert como(FORA).put(f"{FILAS}/{fila['id']}",
                          json={**novo, "member_ids": [FORA]}).status_code == 404
    assert como(FORA).delete(f"{FILAS}/{fila['id']}").status_code == 404
    assert como(BIA).delete(f"{FILAS}/{fila['id']}").status_code == 403


def test_excluir_fila_devolve_as_que_esperam_e_guarda_quem_atende(db, como):
    fila = _fila(db)
    espera = _conversa(db, queue_id=fila)
    atendida = _conversa(db, telefone="+5511977776666", queue_id=fila, assigned_to=BIA)
    assert como(CAIO).delete(f"{FILAS}/{fila}").status_code == 409
    assert _ids(como(BIA)) and como(CAIO).delete(f"{FILAS}/{fila}?confirm=true").status_code == 200
    assert _ids(como(BIA)) == [atendida]
    assert set(_ids(como(ANA))) == {espera, atendida}
    assert db.query(ServiceQueueMember).count() == 0


# ── Conversas novas ──────────────────────────────────────────────────────────
def test_conversa_nova_so_entra_na_fila_se_o_dono_aceitou(db, como):
    fila = _fila(db, padrao=True)
    db.get(Member, ANA).preferences = {"tema": "escuro"}
    db.commit()
    _chega(db, "5511900000001", "1")
    assert db.query(Conversation).one().queue_id is None and _ids(como(BIA)) == []

    assert _aceitar(como).json()["my_number"]["enabled"] is True
    assert db.get(Member, ANA).preferences["tema"] == "escuro"
    _chega(db, "5511900000001", "2")   # conversa que já existia não muda
    assert db.query(Conversation).one().queue_id is None

    _chega(db, "5511900000002", "3")
    nova = db.query(Conversation).order_by(Conversation.id.desc()).first()
    assert (nova.queue_id, nova.assigned_to) == (fila, None)
    assert _ids(como(BIA)) == [nova.id] == _ids(como(DAVI)) and _ids(como(CAIO)) == []
    assert {n.user_id for n in db.query(Notification)} == {BIA, DAVI}
    _chega(db, "5511900000002", "3")   # entrega repetida
    assert db.query(Notification).count() == 2 and db.query(WaMessage).count() == 3


def test_rodizio_alterna_entre_ativos_e_pula_quem_nao_pode(db, como):
    papel = Role(org_id="org-1", name="Leitura", permissions={"conversations.others": False})
    db.add(papel)
    db.flush()
    db.add_all([Member(user_id="eva-555", org_id="org-1", role="seller", name="Eva", active=False),
                Member(user_id="gil-666", org_id="org-1", role="seller", name="Gil",
                       role_id=papel.id)])
    db.commit()
    _fila(db, modo="rotation", padrao=True, pessoas=(BIA, DAVI, "eva-555", "gil-666"))
    _aceitar(como)
    for i in range(4):
        _chega(db, f"551190000010{i}", f"r{i}")
    donos = [c.assigned_to for c in db.query(Conversation).order_by(Conversation.id)]
    assert donos == [BIA, DAVI, BIA, DAVI]


def test_falha_na_fila_nao_perde_a_mensagem(db, como):
    _fila(db, padrao=True)
    _aceitar(como)
    with patch("services.filas.colocar_na_fila", side_effect=RuntimeError("x")):
        _chega(db, "5511900000009", "f")
    assert db.query(WaMessage).count() == 1
    assert db.query(Conversation).one().queue_id is None


# ── Assumir e transferir ─────────────────────────────────────────────────────
def test_so_a_primeira_pessoa_assume(db, como, envio):
    cid = _conversa(db, queue_id=_fila(db))
    estado = como(BIA).get(f"/api/conversation-team/{cid}").json()
    assert estado["waiting"] and estado["can_take"] and estado["queue"]["name"] == "Suporte"
    assert como(CAIO).post(f"/api/conversation-team/{cid}/take").status_code == 404
    r = como(BIA).post(f"/api/conversation-team/{cid}/take")
    assert r.status_code == 200 and r.json()["assignee"]["id"] == BIA
    assert como(DAVI).post(f"/api/conversation-team/{cid}/take").status_code == 404
    assert como(ANA).post(f"/api/conversation-team/{cid}/take").status_code == 409
    assert _ids(como(DAVI)) == []

    conversa = db.get(Conversation, cid)
    assert filas.assumir(db, conversa, DAVI) is False and conversa.assigned_to == BIA


def test_responder_assume_e_quem_chega_depois_nao_envia(db, como, envio):
    cid = _conversa(db, queue_id=_fila(db))
    assert como(BIA).post(f"/api/wa/conversations/{cid}/reply",
                          json={"texto": "Oi"}).status_code == 200
    assert db.get(Conversation, cid).assigned_to == BIA
    assert como(DAVI).post(f"/api/wa/conversations/{cid}/reply",
                           json={"texto": "Oi"}).status_code == 404

    outra = _conversa(db, telefone="+5511955554444", queue_id=db.get(Conversation, cid).queue_id)
    with patch("services.filas.assumir", return_value=False):
        assert como(DAVI).post(f"/api/wa/conversations/{outra}/reply",
                               json={"texto": "Oi"}).status_code == 409
    assert envio.call_count == 1


def test_dono_que_assume_da_fila_nao_aparece_como_colega(db, como, envio):
    cid = _conversa(db, queue_id=_fila(db))
    estado = como(ANA).post(f"/api/conversation-team/{cid}/take").json()
    assert estado["assignee"] is None and estado["waiting"] is False
    card = como(ANA).get("/api/wa/conversations").json()[0]
    assert card["para_mim"] is False and card["responsavel"] is None and card["fila"] == "Suporte"
    assert _ids(como(ANA), "?de=transferidas") == []


def test_transferir_com_recado_para_pessoa_e_fila(db, como):
    cid, fila = _conversa(db, ai_status=AI_ACTIVE), _fila(db)
    url = f"/api/conversation-team/{cid}/assignee"
    assert como(ANA).put(url, json={"user_id": BIA, "queue_id": fila}).status_code == 422
    assert como(ANA).put(url, json={"queue_id": _fila(db, org="org-2", pessoas=())}).status_code == 404

    estado = como(ANA).put(url, json={"queue_id": fila, "note": "Pediu preço"}).json()
    assert estado["waiting"] and estado["notes"][0]["body"] == "Pediu preço"
    assert db.get(Conversation, cid).ai_status == HUMAN_HANDOFF
    assert {n.user_id for n in db.query(Notification)} == {BIA, DAVI}
    assert como(BIA).put(url, json={"user_id": DAVI}).status_code == 409   # assumir antes

    como(BIA).post(f"/api/conversation-team/{cid}/take")
    assert como(BIA).put(url, json={"user_id": CAIO}).status_code == 403   # fora da fila
    assert como(BIA).put(url, json={"user_id": DAVI, "note": "Segue"}).json() == {"returned": True}
    assert _ids(como(BIA)) == [] and _ids(como(DAVI)) == [cid]
    assert como(DAVI).put(url, json={"user_id": None}).json() == {"returned": True}
    conversa = db.get(Conversation, cid)
    assert (conversa.queue_id, conversa.assigned_to) == (None, None)
    assert db.query(ConversationNote).count() == 2


def test_papel_sem_atendimento_nao_ve_nem_recebe(db, como):
    papel = Role(org_id="org-1", name="Leitura", permissions={"conversations.others": False})
    db.add(papel)
    db.flush()
    db.get(Member, BIA).role_id = papel.id
    db.commit()
    propria = _conversa(db, dono=BIA, telefone="+5511911112222")
    _conversa(db, queue_id=_fila(db))
    cid = _conversa(db, telefone="+5511933334444", assigned_to=BIA)
    assert _ids(como(BIA)) == [propria]
    assert como(BIA).get(f"/api/wa/conversations/{cid}").status_code == 404
    db.get(Conversation, cid).assigned_to = None
    db.commit()
    assert como(ANA).put(f"/api/conversation-team/{cid}/assignee",
                         json={"user_id": BIA}).status_code == 409


# ── Filtros ──────────────────────────────────────────────────────────────────
def test_filtros_e_ordem(db, como):
    agora, fila = utcnow(), _fila(db)
    a = _conversa(db, telefone="+5511900000001", queue_id=fila,
                  window_expires_at=agora + timedelta(hours=1),
                  last_inbound_at=agora - timedelta(hours=23))
    b = _conversa(db, telefone="+5511900000002", queue_id=fila, assigned_to=BIA,
                  last_inbound_at=agora - timedelta(hours=4))
    c = _conversa(db, telefone="+5511900000003", priority=True,
                  window_expires_at=agora - timedelta(hours=1),
                  last_inbound_at=agora - timedelta(hours=2))
    funil = Pipeline(org_id="org-1", name="F")
    funil.stages = [Stage(name="E", position=0)]
    pessoa = Contact(org_id="org-1", owner_id=ANA, name="Zé", phone_e164="+5511900000003")
    db.add_all([funil, pessoa])
    db.flush()
    negocio = Deal(org_id="org-1", owner_id=ANA, title="N", stage_id=funil.stages[0].id,
                   contact_id=pessoa.id)
    db.add(negocio)
    db.commit()

    ana = como(ANA)
    assert set(_ids(ana, f"?fila={fila}")) == {a, b}
    assert _ids(ana, "?sem_responsavel=true") == [a]
    assert set(_ids(ana, "?janela=aberta")) == {a, b} and _ids(ana, "?janela=fechada") == [c]
    assert _ids(ana, "?fecha_em=2") == [a]
    assert _ids(ana, "?negocio=com") == [c] and set(_ids(ana, "?negocio=sem")) == {a, b}
    assert _ids(ana, "?ordem=espera")[0] == a
    assert _ids(ana, "?ordem=prioridade") == [c, a, b]
    assert ana.get("/api/wa/conversations?fecha_em=0").status_code == 422
    negocio.status = "won"
    db.commit()
    assert _ids(ana, "?negocio=com") == []


def test_fila_excluida_no_meio_da_transferencia_avisa(db, como, monkeypatch):
    fila, conversa = _fila(db), _conversa(db)
    original = conversation_team._exigir_destino

    def excluida_logo_depois(*args):
        destino = original(*args)
        db.query(ServiceQueueMember).delete()
        db.query(ServiceQueue).delete(synchronize_session=False)
        return destino

    monkeypatch.setattr(conversation_team, "_exigir_destino", excluida_logo_depois)
    r = como(ANA).put(f"/api/conversation-team/{conversa}/assignee", json={"queue_id": fila})
    assert r.status_code == 409 and "excluída" in r.json()["detail"]
    db.expire_all()
    assert db.get(Conversation, conversa).queue_id is None
