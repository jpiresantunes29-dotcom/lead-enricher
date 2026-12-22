"""Atendimento em equipe: transferência, quem vê, notas, etiquetas, adiar e filtros."""
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    AI_ACTIVE, HUMAN_HANDOFF, Base, Conversation, ConversationNote, Lead, Member,
    Notification, Org, Tag, WaMessage, get_db, utcnow,
)
from routers import wa
from services.conversas_da_equipe import devolver_conversas
from services.wa import client as wa_client

ANA, BIA, CAIO, FORA = "ana-111", "bia-222", "caio-333", "fora-999"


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
                                  (CAIO, "org-1", "admin", "Caio"), (FORA, "org-2", "admin", "Fora")):
        sessao.add(Member(user_id=uid, org_id=org, role=papel, name=nome))
    sessao.commit()
    yield sessao
    sessao.close()


@pytest.fixture
def como(db, monkeypatch):
    # Só a Ana é dona da instalação: só o número dela está conectado.
    monkeypatch.setenv("SERVER_OWNER_USER_ID", ANA)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "token-de-teste")
    monkeypatch.setenv("WHATSAPP_TEMPLATE_NAME", "primeiro_contato")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "s")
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
def envio():
    with patch("services.wa.client.send_text",
               return_value=wa_client.SendResult(True, wa_message_id="wamid.X")) as falso:
        yield falso


def _conversa(db, dono=ANA, telefone="+5511988887777", empresa=None, **campos):
    lead_id = None
    if empresa:
        lead = Lead(user_id=dono, raw_input_domain="a.com.br", domain="a.com.br",
                    company_name=empresa, status="enriched")
        db.add(lead)
        db.flush()
        lead_id = lead.id
    agora = utcnow()
    dados = {"ai_status": HUMAN_HANDOFF, "last_inbound_at": agora,
             "window_expires_at": agora + timedelta(hours=20), "updated_at": agora, **campos}
    conversa = Conversation(user_id=dono, phone_e164=telefone, lead_id=lead_id, **dados)
    db.add(conversa)
    db.commit()
    return conversa.id


def _ids(c, consulta=""):
    r = c.get("/api/wa/conversations" + consulta)
    assert r.status_code == 200, r.text
    return [x["id"] for x in r.json()]


def _passar(c, conversa_id, quem):
    return c.put(f"/api/conversation-team/{conversa_id}/assignee", json={"user_id": quem})


def test_transferir_ver_responder_pelo_numero_do_dono_e_devolver(db, como, envio):
    cid = _conversa(db, empresa="Acme", ai_status=AI_ACTIVE)
    assert _ids(como(BIA)) == []
    assert como(BIA).get(f"/api/wa/conversations/{cid}").status_code == 404

    estado = _passar(como(ANA), cid, BIA).json()
    assert estado["assignee"]["name"] == "Bia"
    assert db.get(Conversation, cid).ai_status == HUMAN_HANDOFF
    avisos = db.query(Notification).filter_by(user_id=BIA, kind="conversation_assigned").all()
    assert len(avisos) == 1 and avisos[0].link == "conversas" and "Acme" in avisos[0].title
    _passar(como(ANA), cid, BIA)   # repetir não avisa de novo
    assert db.query(Notification).count() == 1

    assert _ids(como(BIA)) == [cid] and _ids(como(BIA), "?de=transferidas") == [cid]
    assert _ids(como(BIA), "?de=minhas") == []
    assert como(BIA).get("/api/wa/status").json()["aguardando"] == 1
    assert como(ANA).get("/api/wa/status").json()["aguardando"] == 0
    assert como(ANA).get("/api/wa/conversations").json()[0]["selo"]["rotulo"] == "Com a equipe"

    r = como(BIA).post(f"/api/wa/conversations/{cid}/reply", json={"texto": "Oi, sou a Bia"})
    assert r.status_code == 200, r.text
    assert envio.call_args.kwargs["cred"].phone_number_id == "1234567890"
    assert r.json()["card"]["do_meu_numero"] is False and r.json()["numero_conectado"] is True

    assert como(BIA).put(f"/api/conversation-team/{cid}/assignee",
                         json={"user_id": CAIO}).status_code == 403
    for acao in ("retomar", "encerrar"):
        assert como(BIA).patch(f"/api/wa/conversations/{cid}", json={"acao": acao}).status_code == 403
    assert como(BIA).patch(f"/api/wa/conversations/{cid}/lead",
                           json={"lead_id": 1}).status_code == 404

    assert _passar(como(BIA), cid, None).json() == {"returned": True}
    assert _ids(como(BIA)) == []
    assert db.query(Notification).filter_by(user_id=ANA).count() == 1


def test_quem_nao_ve_e_para_quem_nao_vai(db, como, envio):
    cid = _conversa(db)   # contato pessoal, sem empresa
    for estranho in (BIA, CAIO, FORA):   # administrador também não
        c = como(estranho)
        assert _ids(c) == []
        assert c.get(f"/api/conversation-team/{cid}").status_code == 404
        assert c.get(f"/api/wa/conversations/{cid}").status_code == 404
        assert c.get(f"/api/wa/conversations/{cid}/audit").status_code == 404
        assert c.post(f"/api/wa/conversations/{cid}/reply", json={"texto": "x"}).status_code == 404
        assert c.post(f"/api/conversation-team/{cid}/notes", json={"body": "x"}).status_code == 404
        assert _passar(c, cid, estranho).status_code == 404
    assert _passar(como(ANA), cid, FORA).status_code == 404
    db.get(Member, BIA).active = False
    db.commit()
    assert _passar(como(ANA), cid, BIA).status_code == 409
    envio.assert_not_called()


def test_travas_de_envio_valem_para_o_colega(db, como, envio):
    fechada = _conversa(db, window_expires_at=utcnow() - timedelta(hours=1))
    bloqueada = _conversa(db, telefone="+5511911112222")
    sem_numero = _conversa(db, dono=CAIO, telefone="+5511933334444")
    _passar(como(ANA), fechada, BIA)
    _passar(como(ANA), bloqueada, BIA)
    _passar(como(CAIO), sem_numero, BIA)
    with patch("routers.wa.optout.is_blocked", lambda d, k, v: v == "+5511911112222"):
        responder = lambda i: como(BIA).post(f"/api/wa/conversations/{i}/reply", json={"texto": "oi"})
        assert responder(fechada).status_code == 409
        assert responder(bloqueada).status_code == 409
        r = responder(sem_numero)
        assert r.status_code == 503 and "dono" in r.json()["detail"]
    envio.assert_not_called()


def test_desativar_devolve_e_tira_o_acesso(db, como):
    cid = _conversa(db)
    _passar(como(ANA), cid, BIA)
    db.get(Member, BIA).active = False
    db.commit()
    assert _ids(como(BIA)) == []
    assert devolver_conversas(db, "org-2", BIA) == 0
    assert devolver_conversas(db, "org-1", BIA) == 1
    db.commit()
    assert db.get(Conversation, cid).assigned_to is None


def test_notas_so_da_equipe_e_fora_das_mensagens(db, como, envio):
    cid = _conversa(db)
    _passar(como(ANA), cid, BIA)
    r = como(BIA).post(f"/api/conversation-team/{cid}/notes", json={"body": "  cliente difícil "})
    assert r.status_code == 201
    nota = como(ANA).get(f"/api/conversation-team/{cid}").json()["notes"][0]
    assert (nota["author"], nota["body"]) == ("Bia", "cliente difícil") and nota["created_at"]
    for ruim in ("", "   ", "x" * 2001):
        assert como(ANA).post(f"/api/conversation-team/{cid}/notes",
                              json={"body": ruim}).status_code == 422
    assert db.query(WaMessage).count() == 0 and db.query(ConversationNote).count() == 1
    assert "difícil" not in como(ANA).get(f"/api/wa/conversations/{cid}").text
    envio.assert_not_called()


def test_etiquetas_prioridade_e_filtros(db, como):
    db.add_all([Tag(id=1, org_id="org-1", name="Quente", key="quente"),
                Tag(id=2, org_id="org-2", name="Alheia", key="alheia")])
    db.commit()
    ontem = utcnow() - timedelta(days=1)
    antiga = _conversa(db, empresa="Padaria São João", last_inbound_at=ontem - timedelta(days=2),
                       updated_at=ontem)
    nova = _conversa(db, telefone="+5511900000001", contact_name="Zeca")
    respondida = _conversa(db, telefone="+5511900000002", last_outbound_at=utcnow(),
                           updated_at=utcnow() + timedelta(minutes=1))
    c = como(ANA)
    base = f"/api/conversation-team/{antiga}"
    assert c.put(base + "/tags", json={"tag_ids": [2]}).status_code == 404
    assert c.put(base + "/tags", json={"tag_ids": list(range(1, 30))}).status_code == 422
    assert c.put(base + "/tags", json={"tag_ids": [1, 1]}).json()["tags"][0]["name"] == "Quente"
    antes = db.get(Conversation, antiga).updated_at
    assert c.put(base + "/priority", json={"priority": True}).json()["priority"] is True
    db.expire_all()
    assert db.get(Conversation, antiga).updated_at == antes

    assert _ids(c) == [respondida, nova, antiga]
    assert _ids(c, "?ordem=espera") == [antiga, nova, respondida]
    assert _ids(c, "?nao_respondidas=true") == [nova, antiga]
    assert _ids(c, "?prioridade=true") == [antiga]
    assert _ids(c, "?etiqueta=1") == [antiga]
    assert _ids(c, "?q=sao joao") == [antiga]
    assert _ids(c, "?q=zec") == [nova]
    assert _ids(c, "?q=%25") == []
    assert c.get("/api/wa/conversations?ordem=xx").status_code == 422
    assert c.put(base + "/tags", json={"tag_ids": []}).json()["tags"] == []


def test_adiar_some_volta_sozinha_ou_com_resposta(db, como):
    cid = _conversa(db)
    c = como(ANA)
    url = f"/api/conversation-team/{cid}/snooze"
    futuro = (utcnow() + timedelta(days=2)).isoformat()
    for ruim in (utcnow() - timedelta(hours=1), utcnow() + timedelta(days=500)):
        assert c.put(url, json={"until": ruim.isoformat()}).status_code == 422
    assert c.put(url, json={"until": "2030-01-01T10:00:00"}).status_code == 422
    assert c.put(url, json={"until": futuro}).json()["snoozed_until"]
    assert _ids(c) == [] and _ids(c, "?adiadas=true") == [cid]
    assert c.get("/api/wa/status").json()["aguardando"] == 0

    # Passado o horário, volta sozinha.
    db.query(Conversation).update({Conversation.snoozed_until: utcnow() - timedelta(minutes=1)})
    db.commit()
    assert _ids(c) == [cid]

    c.put(url, json={"until": futuro})
    wa._guardar_recebida(db, {"id": "wamid.IN", "from": "5511988887777", "type": "text",
                              "text": {"body": "voltei"}}, ANA)
    db.commit()
    assert _ids(c) == [cid]
