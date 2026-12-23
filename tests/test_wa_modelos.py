"""Modelos oficiais: regras da Meta, aprovação, situação e envio com a janela fechada."""
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from middleware.auth import get_current_user
from models.database import (
    HUMAN_HANDOFF, Base, Contact, Conversation, Lead, Member, Org, ServiceQueue, ServiceQueueMember,
    WaMessage, WaTemplate, WhatsAppConnection, get_db, utcnow,
)
from routers import wa, wa_templates
from services.wa import client as wa_client, modelos, webhook

ANA, BIA, CAIO, FORA = "ana-111", "bia-222", "caio-333", "fora-999"
TOKEN = "segredo-que-nao-pode-vazar"
BASE = {"name": "retomar_contato", "category": "UTILITY", "language": "pt_BR",
        "body": "Olá {{1}}, seu pedido {{2}} mudou.", "body_examples": ["Maria", "42"]}


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    sessao.add_all([Org(id="org-1", name="Nossa"), Org(id="org-2", name="Outra")])
    sessao.flush()
    for uid, org, nome in ((ANA, "org-1", "Ana"), (BIA, "org-1", "Bia"),
                           (CAIO, "org-1", "Caio"), (FORA, "org-2", "Fora")):
        sessao.add(Member(user_id=uid, org_id=org, role="seller", name=nome))
    sessao.commit()
    yield sessao
    sessao.close()


@pytest.fixture
def como(db, monkeypatch):
    for nome in ("SERVER_OWNER_USER_ID", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_ACCESS_TOKEN",
                 "WHATSAPP_WABA_ID"):
        monkeypatch.delenv(nome, raising=False)
    app = FastAPI()
    app.include_router(wa.router)
    app.include_router(wa_templates.router)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente
    return _como


@pytest.fixture
def conta(db):
    db.add(WhatsAppConnection(user_id=ANA, phone_number_id="111", waba_id="waba-1",
                              access_token=TOKEN, app_secret="s", verify_token="v",
                              is_active=True))
    db.commit()


@pytest.fixture
def meta():
    with patch("services.wa.modelos.requests.request") as falso:
        falso.return_value = _resposta({})
        yield falso


@pytest.fixture
def envio():
    with patch("services.wa.client.send_template",
               return_value=wa_client.SendResult(True, wa_message_id="wamid.T")) as falso:
        yield falso


def _resposta(dados, status=200):
    return MagicMock(status_code=status, json=lambda: dados)


def _modelo(db, dono=ANA, org="org-1", status="approved", **mudancas):
    dados = {**BASE, **mudancas}
    m = WaTemplate(org_id=org, user_id=dono, name=dados["name"], language="pt_BR",
                   category="UTILITY", status=status, meta_id=mudancas.get("meta_id", "m-1"),
                   components=modelos.montar(dados))
    db.add(m)
    db.commit()
    return m.id


def _conversa(db, aberta=False, **campos):
    agora = utcnow()
    c = Conversation(user_id=ANA, phone_e164="+5511988887777", ai_status=HUMAN_HANDOFF,
                     last_inbound_at=agora - timedelta(hours=1 if aberta else 48),
                     window_expires_at=agora + timedelta(hours=23 if aberta else -24), **campos)
    db.add(c)
    db.commit()
    return c.id


def _enviar(c, cid, tid, corpo=("Zé", "7")):
    return c.post(f"/api/wa/conversations/{cid}/template",
                  json={"template_id": tid, "body": list(corpo)})


# ── Regras ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("mudanca,campo", [
    ({"name": "Com Espaço"}, "name"), ({"language": "xx"}, "language"),
    ({"body": "{{1}} oi {{2}} ok"}, "body"), ({"body": "oi {{1}} e {{2}}"}, "body"),
    ({"body": "oi {{1}} {{2}} ok"}, "body"), ({"body": "oi {{2}} e {{1}} ok"}, "body"),
    ({"body": "oi {{nome}} ok"}, "body"), ({"body": "a" * 1025}, "body"),
    ({"body_examples": ["Maria"]}, "body_examples"), ({"header": "*oi*"}, "header"),
    ({"header": "a" * 61}, "header"), ({"header": "Oi {{1}}"}, "header_example"),
    ({"footer": "oi {{1}}"}, "footer"),
    ({"buttons": [{"type": "URL", "text": "Ver", "url": "javascript:alert(1)"}]}, "buttons"),
    ({"buttons": [{"type": "URL", "text": "Ver", "url": "https://a.com/{{1}}"}]}, "buttons"),
    ({"buttons": [{"type": "PHONE_NUMBER", "text": f"L{i}", "phone": "+5511999990000"}
                  for i in range(2)]}, "buttons"),
])
def test_recusa_o_que_a_meta_recusaria(como, mudanca, campo):
    r = como(ANA).post("/api/wa/templates", json={**BASE, **mudanca})
    assert r.status_code == 422 and r.json()["detail"][0]["loc"][1] == campo, r.text


def test_monta_no_formato_da_meta_e_volta_ao_formulario():
    dados = {**BASE, "header": "Pedido {{1}}", "header_example": "42", "footer": "Loja", "buttons": [
        {"type": "URL", "text": "Ver", "url": "https://a.com/{{1}}", "url_example": "x"},
        {"type": "QUICK_REPLY", "text": "Ok"}]}
    partes = modelos.montar(dados)
    assert [p["type"] for p in partes] == ["HEADER", "BODY", "FOOTER", "BUTTONS"]
    assert partes[1]["example"] == {"body_text": [["Maria", "42"]]}
    assert [b["type"] for b in partes[3]["buttons"]] == ["QUICK_REPLY", "URL"]
    volta = modelos.desmontar(partes)
    assert volta["header_example"] == "42" and volta["buttons"][1]["url_example"] == "x"

    envio, texto = modelos.preencher(partes, ["7"], ["Zé\n da Silva", "7"], ["a b"])
    assert texto == "Pedido 7\n\nOlá Zé da Silva, seu pedido 7 mudou.\n\nLoja"
    assert envio[-1]["index"] == "1" and envio[-1]["parameters"][0]["text"] == "a%20b"


# ── Aprovação ────────────────────────────────────────────────────────────────
def test_rascunho_sem_conta_e_aprovacao_so_com_conta(db, como, meta):
    r = como(ANA).post("/api/wa/templates", json=BASE)
    assert r.status_code == 201 and r.json()["status"] == "draft"
    assert como(ANA).post("/api/wa/templates", json=BASE).status_code == 409
    assert como(ANA).post(f"/api/wa/templates/{r.json()['id']}/submit").status_code == 503
    assert como(ANA).get("/api/wa/templates").json()["connected"] is False
    meta.assert_not_called()


def test_aprovacao_pela_conta_da_pessoa_e_recusa_sem_vazar_segredo(db, como, conta, meta):
    tid = como(ANA).post("/api/wa/templates", json=BASE).json()["id"]
    url = f"/api/wa/templates/{tid}/submit"
    for estranho in (BIA, FORA):
        assert como(estranho).post(url).status_code == 404
        assert como(estranho).delete(f"/api/wa/templates/{tid}").status_code == 404

    meta.return_value = _resposta({"error": {"code": 100, "message": f"token {TOKEN} ruim"}}, 400)
    r = como(ANA).post(url)
    assert r.status_code == 502 and TOKEN not in r.text
    assert db.get(WaTemplate, tid).status == "draft"
    meta.side_effect = requests.ConnectTimeout(TOKEN)
    r = como(ANA).post(url)
    assert r.status_code == 502 and TOKEN not in r.text

    meta.side_effect = None
    meta.return_value = _resposta({"id": "m-9", "status": "PENDING", "category": "MARKETING"})
    r = como(ANA).post(url).json()
    assert (r["status"], r["category"], r["can_edit"]) == ("pending", "MARKETING", False)
    metodo, endereco = meta.call_args.args
    assert metodo == "POST" and endereco.endswith("/waba-1/message_templates")
    assert meta.call_args.kwargs["json"]["name"] == "retomar_contato"
    assert como(ANA).post(url).status_code == 409
    assert como(ANA).put(f"/api/wa/templates/{tid}", json=BASE).status_code == 409


def test_sincroniza_traz_novos_motivo_e_some_com_excluidos(db, como, conta, meta):
    tid = _modelo(db, status="pending")
    sumiu = _modelo(db, name="antigo", meta_id="m-2")
    corpo = [{"type": "BODY", "text": "Oi"}]
    meta.return_value = _resposta({"data": [
        {"id": "m-1", "name": "retomar_contato", "language": "pt_BR", "status": "REJECTED",
         "category": "UTILITY", "rejected_reason": "PROMOTIONAL", "components": corpo},
        {"id": "m-3", "name": "com_foto", "language": "pt_BR", "status": "APPROVED",
         "category": "MARKETING", "components": [{"type": "HEADER", "format": "IMAGE"}, *corpo]}]})
    assert como(ANA).post("/api/wa/templates/sync").json()["new"] == 1
    linhas = {m["name"]: m for m in como(ANA).get("/api/wa/templates").json()["templates"]}
    assert linhas["retomar_contato"]["status"] == "rejected"
    assert "Marketing" in linhas["retomar_contato"]["rejected_reason"]
    assert linhas["com_foto"]["unsupported"] and not linhas["com_foto"]["can_edit"]
    assert db.get(WaTemplate, sumiu).status == "deleted"
    assert db.get(WaTemplate, tid).meta_id == "m-1"


def test_aviso_da_meta_muda_so_os_modelos_do_dono(db, como):
    meu, alheio = _modelo(db, status="pending"), _modelo(db, dono=BIA, status="pending")
    aviso = {"entry": [{"changes": [{"field": modelos.CAMPO_DE_SITUACAO, "value": {
        "event": "APPROVED", "message_template_id": "m-1", "reason": "NONE"}}]}]}
    wa._processar(db, aviso, ANA)
    db.commit()
    assert db.get(WaTemplate, meu).status == "approved"
    assert db.get(WaTemplate, alheio).status == "pending"


def test_excluir_apaga_na_meta_so_o_que_foi_enviado(db, como, conta, meta):
    rascunho = como(ANA).post("/api/wa/templates", json={**BASE, "name": "novo"}).json()["id"]
    assert como(ANA).delete(f"/api/wa/templates/{rascunho}").status_code == 204
    meta.assert_not_called()
    tid = _modelo(db)
    meta.return_value = _resposta({"error": {"message": "não"}}, 400)
    assert como(ANA).delete(f"/api/wa/templates/{tid}").status_code == 502
    assert db.get(WaTemplate, tid) is not None
    meta.return_value = _resposta({"success": True})
    assert como(ANA).delete(f"/api/wa/templates/{tid}").status_code == 204
    assert meta.call_args.kwargs["params"] == {"hsm_id": "m-1", "name": "retomar_contato"}


# ── Janela de 24 horas ───────────────────────────────────────────────────────
def test_janela_fechada_recusa_texto_e_aceita_modelo_uma_vez(db, como, conta, envio):
    cid, tid = _conversa(db), _modelo(db)
    with patch("services.wa.client.send_text") as texto:
        r = como(ANA).post(f"/api/wa/conversations/{cid}/reply", json={"texto": "oi"})
        assert r.status_code == 409 and "modelo aprovado" in r.json()["detail"]
        texto.assert_not_called()
    escolha = como(ANA).get(f"/api/wa/conversations/{cid}/templates").json()
    assert escolha["blocked"] is None and [m["id"] for m in escolha["templates"]] == [tid]
    assert _enviar(como(ANA), cid, tid, ["Zé"]).status_code == 422
    envio.assert_not_called()

    r = _enviar(como(ANA), cid, tid)
    assert r.status_code == 200, r.text
    assert envio.call_args.kwargs["idioma"] == "pt_BR"
    assert envio.call_args.kwargs["componentes"][0]["parameters"][1]["text"] == "7"
    msg = db.query(WaMessage).one()
    assert (msg.status, msg.body) == ("sent", "Olá Zé, seu pedido 7 mudou.")
    assert _enviar(como(ANA), cid, tid).status_code == 409   # sem resposta ainda
    assert envio.call_count == 1


def test_modelo_recusado_nao_deixa_rastro_e_janela_aberta_dispensa(db, como, conta, envio):
    cid, tid = _conversa(db), _modelo(db)
    envio.return_value = wa_client.SendResult(False, error="x")
    assert _enviar(como(ANA), cid, tid).status_code == 502
    assert db.query(WaMessage).count() == 0
    db.get(Conversation, cid).window_expires_at = utcnow() + timedelta(hours=2)
    db.commit()
    assert _enviar(como(ANA), cid, tid).status_code == 409
    assert envio.call_count == 1


def test_quem_pode_enviar_modelo(db, como, conta, envio):
    cid, tid = _conversa(db), _modelo(db)
    pendente, alheio = _modelo(db, name="b", status="pending"), _modelo(db, dono=BIA, name="c")
    for estranho in (BIA, CAIO, FORA):
        assert _enviar(como(estranho), cid, tid).status_code == 404
    for errado in (pendente, alheio):
        assert _enviar(como(ANA), cid, errado).status_code == 404
    db.get(Conversation, cid).assigned_to = BIA
    db.commit()
    assert _enviar(como(BIA), cid, tid).status_code == 200
    assert envio.call_args.kwargs["cred"].phone_number_id == "111"


def test_numero_do_servidor_so_o_dono_usa(db, como, envio, monkeypatch):
    monkeypatch.setenv("SERVER_OWNER_USER_ID", ANA)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "999")
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", TOKEN)
    cid, tid = _conversa(db, assigned_to=BIA), _modelo(db)
    assert _enviar(como(BIA), cid, tid).status_code == 403
    assert como(BIA).get(f"/api/wa/conversations/{cid}/templates").json()["blocked"]
    assert como(BIA).get("/api/wa/templates").json()["connected"] is False
    envio.assert_not_called()
    assert _enviar(como(ANA), cid, tid).status_code == 200


def test_modelo_da_fila_assume_e_perder_a_vez_nao_envia(db, como, conta, envio):
    fila = ServiceQueue(org_id="org-1", name="S", mode="manual")
    db.add(fila)
    db.flush()
    db.add(ServiceQueueMember(queue_id=fila.id, user_id=BIA))
    cid, tid = _conversa(db, queue_id=fila.id), _modelo(db)
    with patch("services.filas.assumir", return_value=False):
        assert _enviar(como(BIA), cid, tid).status_code == 409
    envio.assert_not_called()
    assert db.query(WaMessage).count() == 0
    assert _enviar(como(BIA), cid, tid).status_code == 200
    assert db.get(Conversation, cid).assigned_to == BIA


def test_sem_resposta_da_meta_nao_libera_segundo_envio_pago(db, como, conta):
    cid, tid = _conversa(db), _modelo(db)
    with patch("services.wa.client.requests.post", side_effect=requests.ReadTimeout()) as post:
        r = _enviar(como(ANA), cid, tid)
        assert r.status_code == 504 and "não repita" in r.json()["detail"]
        assert _enviar(como(ANA), cid, tid).status_code == 409
    assert post.call_count == 1 and db.query(WaMessage).one().status == "sending"


def test_pedido_que_nem_saiu_pode_ser_repetido(db, como, conta):
    cid, tid = _conversa(db), _modelo(db)
    with patch("services.wa.client.requests.post", side_effect=requests.ConnectTimeout()):
        assert _enviar(como(ANA), cid, tid).status_code == 502
    assert not db.query(WaMessage).count()


def test_quem_recusou_whatsapp_nao_recebe_resposta_manual(db, como, conta):
    db.add(Contact(org_id="org-1", owner_id=BIA, name="Zé", phone_e164="+5511988887777",
                   opted_out_at=utcnow()))
    cid = _conversa(db, aberta=True)
    with patch("services.wa.client.send_text") as texto:
        r = como(ANA).post(f"/api/wa/conversations/{cid}/reply", json={"texto": "Promoção"})
    assert r.status_code == 409 and not texto.called


# ── Quando a Meta não responde ───────────────────────────────────────────────
def _empresa(db):
    empresa = Lead(user_id=ANA, org_id="org-1", raw_input_domain="a.com", domain="a.com",
                   company_name="Acme", status="enriched", phone="+5511988887777",
                   relationship="LEAD")
    db.add(empresa)
    db.query(WhatsAppConnection).one().template_name = "primeiro"
    db.commit()
    return empresa.id


def _mudo():
    return patch("services.wa.client.requests.post", side_effect=requests.ReadTimeout())


def test_convite_sem_resposta_nao_sai_duas_vezes(db, como, conta):
    empresa = _empresa(db)
    with _mudo() as post:
        r = [como(ANA).post("/api/wa/start", json={"lead_id": empresa}) for _ in range(2)]
    assert [x.status_code for x in r] == [504, 409] and post.call_count == 1
    assert db.query(WaMessage).one().status == "sending"


def test_modelo_sem_resposta_segura_o_convite(db, como, conta):
    empresa = _empresa(db)
    cid, tid = _conversa(db, lead_id=empresa), _modelo(db)
    with _mudo() as post:
        assert _enviar(como(ANA), cid, tid).status_code == 504
        assert como(ANA).post("/api/wa/start", json={"lead_id": empresa}).status_code == 409
    assert post.call_count == 1


@pytest.mark.parametrize("corpo, esperado, envios", [
    (ValueError(), 504, 1), ({"error": {"code": 131000, "message": "x"}}, 502, 2)])
def test_queda_da_meta_so_e_recusa_quando_ela_diz(db, como, conta, corpo, esperado, envios):
    cid, tid = _conversa(db), _modelo(db)
    resposta = MagicMock(status_code=503)
    resposta.json.side_effect = [corpo] * 2
    with patch("services.wa.client.requests.post", return_value=resposta) as post:
        assert _enviar(como(ANA), cid, tid).status_code == esperado
        _enviar(como(ANA), cid, tid)
    assert post.call_count == envios


def test_resposta_manual_sem_confirmacao_fica_no_historico(db, como, conta):
    cid = _conversa(db, aberta=True)
    with _mudo():
        r = como(ANA).post(f"/api/wa/conversations/{cid}/reply", json={"texto": "Oi"})
    assert r.status_code == 504 and "não confirmou" in r.json()["detail"]
    mensagem = db.query(WaMessage).filter_by(direction="out").one()
    assert (mensagem.body, mensagem.status) == ("Oi", "sending")


# ── Avisos e lista da Meta ───────────────────────────────────────────────────
def _remoto(corpo, situacao):
    return _resposta({"data": [{
        "id": "m-1", "name": BASE["name"], "language": "pt_BR", "status": situacao,
        "category": "UTILITY", "components": modelos.montar({**BASE, "body": corpo})}]})


@pytest.mark.parametrize("chegou", [True, False])
def test_correcao_sem_resposta_segue_o_que_a_meta_tem(db, como, conta, meta, chegou):
    c, novo = como(ANA), "Olá {{1}}, pedido {{2}} novo."
    tid = _modelo(db, status="rejected")
    assert c.put(f"/api/wa/templates/{tid}", json={**BASE, "body": novo}).status_code == 200
    meta.side_effect = requests.ReadTimeout()
    assert c.post(f"/api/wa/templates/{tid}/submit").status_code == 502
    db.expire_all()
    assert db.get(WaTemplate, tid).status == modelos.ENVIANDO
    meta.side_effect = None
    meta.return_value = _remoto(novo, "APPROVED") if chegou else _remoto(BASE["body"], "REJECTED")
    db.query(WaTemplate).update({WaTemplate.synced_at: utcnow() - timedelta(minutes=5)})
    db.commit()
    assert c.post("/api/wa/templates/sync").status_code == 200
    modelo = c.get("/api/wa/templates").json()["templates"][0]
    assert modelo["status"] == ("approved" if chegou else "draft") and modelo["body"] == novo


def _aviso(c, segredo, evento, conta="waba-1"):
    corpo = json.dumps({"entry": [{"id": conta, "changes": [{
        "field": "message_template_status_update",
        "value": {"event": evento, "message_template_id": "m-1", "reason": "NONE"}}]}]}).encode()
    return c.post("/api/wa/webhook", content=corpo, headers={
        webhook.SIGNATURE_HEADER: webhook.expected_signature(corpo, segredo)})


def test_aviso_de_modelo_usa_o_segredo_da_conta(db, como, conta):
    tid = _modelo(db, status="pending")
    assert _aviso(como(ANA), "errado", "APPROVED").status_code == 403
    assert _aviso(como(ANA), "s", "APPROVED", conta="outra").status_code == 403
    assert _aviso(como(ANA), "s", "APPROVED").status_code == 200
    db.expire_all()
    assert db.get(WaTemplate, tid).status == "approved"


def test_modelo_reativado_volta_a_valer(db, como, conta):
    tid = _modelo(db)
    for evento, situacao in (("FLAGGED", "approved"), ("PAUSED", "paused"), ("NOVIDADE", "paused"),
                             ("REINSTATED", "approved"), ("DISABLED", "disabled")):
        assert _aviso(como(ANA), "s", evento).status_code == 200
        db.expire_all()
        assert db.get(WaTemplate, tid).status == situacao
