"""Linha do tempo, cópia, cadastro junto e permissões do negócio."""
from datetime import UTC, datetime, timedelta

import pytest

from models.database import (
    Activity, Contact, Conversation, Deal, DealEvent, EmailMessage, Lead, Member, Notification,
    Role,
)
from services.permissoes import arrumar
from tests.test_contatos import ANA, BIA, _colega, _lead, como, db  # noqa: F401 (fixtures)

CNPJ = "11.222.333/0001-81"
AMANHA = (datetime.now(UTC) + timedelta(days=1)).isoformat()


def _criar(cliente, **campos):
    resp = cliente.post("/api/deals", json={"title": "Plano anual", **campos})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _linha(cliente, negocio, **params):
    resp = cliente.get(f"/api/deals/{negocio}/timeline", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _papel(db, user_id, **permissoes):
    papel = Role(org_id=db.get(Member, user_id).org_id, name="Papel de teste",
                 permissions=arrumar(
                     {c.replace("_", ".", 1): v for c, v in permissoes.items()}))
    db.add(papel)
    db.flush()
    db.get(Member, user_id).role_id = papel.id
    db.commit()


# ── Linha do tempo ───────────────────────────────────────────────────────────
@pytest.fixture
def cheio(db, como):
    lead = _lead(db, ANA)
    negocio = _criar(como(ANA), lead_id=lead)["id"]
    base = f"/api/deals/{negocio}"
    como(ANA).post(f"{base}/activities", json={"type": "note", "notes": "Pediu desconto"})
    como(ANA).post(f"{base}/activities", json={"type": "task", "notes": "Aberta",
                                               "due_at": AMANHA})
    org = db.get(Member, ANA).org_id
    db.add_all([
        Activity(deal_id=negocio, user_id=ANA, type="call", outcome="no_answer",
                 completed_at=datetime.now(UTC)),
        EmailMessage(org_id=org, user_id=ANA, deal_id=negocio, direction="out", message_id="<1>",
                     from_address="ana@exemplo.com", to_address="cliente@exemplo.com",
                     subject="Proposta", body="TEXTO RESERVADO"),
        Conversation(lead_id=lead, user_id=ANA, phone_e164="+5511900000000",
                     contact_name="Cliente", last_message_body="Oi",
                     last_inbound_at=datetime.now(UTC))])
    db.commit()
    return negocio


def test_linha_junta_tudo_e_filtra(cheio, como):
    itens = _linha(como(ANA), cheio)["items"]
    assert {i["type"] for i in itens} == {"note", "activity", "change", "email", "whatsapp"}
    datas = [i["at"] for i in itens]
    assert datas == sorted(datas, reverse=True)
    assert "Aberta" not in str(itens)
    for tipo in ("note", "activity", "change", "email", "whatsapp"):
        assert {i["type"] for i in _linha(como(ANA), cheio, type=tipo)["items"]} == {tipo}
    assert _linha(como(ANA), cheio, type="file") == {"items": [], "has_more": False}
    assert como(ANA).get(f"/api/deals/{cheio}/timeline?type=outro").status_code == 422


def test_email_entra_sem_o_texto(cheio, como):
    item, = _linha(como(ANA), cheio, type="email")["items"]
    assert item["subject"] == "Proposta" and item["to"] == "cliente@exemplo.com"
    assert "RESERVADO" not in str(item)


def test_paginas_nao_repetem_nem_pulam(cheio, como):
    todos = [(i["type"], i["ref"]) for i in _linha(como(ANA), cheio)["items"]]
    vistos, pular = [], 0
    while True:
        pagina = _linha(como(ANA), cheio, offset=pular, limit=2)
        vistos += [(i["type"], i["ref"]) for i in pagina["items"]]
        pular += 2
        if not pagina["has_more"]:
            break
    assert vistos == todos and len(set(vistos)) == len(vistos)


def test_colega_ve_a_linha_mas_nao_a_conversa_do_numero_alheio(cheio, db, como):
    _colega(db)
    tipos = {i["type"] for i in _linha(como(BIA), cheio)["items"]}
    assert "note" in tipos and "whatsapp" not in tipos


def test_linha_de_outra_equipe_nao_existe(cheio, como):
    assert como(BIA).get(f"/api/deals/{cheio}/timeline").status_code == 404


# ── Cópia ────────────────────────────────────────────────────────────────────
def test_duplicar_leva_os_dados_e_nao_leva_a_historia(db, como):
    lead = _lead(db, ANA)
    original = _criar(como(ANA), lead_id=lead, value_cents=5000,
                      new_contact={"name": "Carla", "email": "carla@exemplo.com"})["id"]
    como(ANA).post(f"/api/deals/{original}/activities", json={"type": "note", "notes": "x"})
    resp = como(ANA).post(f"/api/deals/{original}/duplicate")
    assert resp.status_code == 201, resp.text
    copia = db.get(Deal, resp.json()["id"])
    antigo = db.get(Deal, original)
    assert copia.title == "Plano anual (cópia)" and copia.value_cents == 5000
    assert (copia.lead_id, copia.contact_id) == (antigo.lead_id, antigo.contact_id)
    assert copia.status == "open" and copia.owner_id == ANA
    assert db.query(Activity).filter_by(deal_id=copia.id).count() == 0
    assert como(BIA).post(f"/api/deals/{original}/duplicate").status_code == 404


# ── Empresa e pessoa no mesmo formulário ─────────────────────────────────────
def test_cria_negocio_empresa_e_pessoa_de_uma_vez(db, como):
    novo = _criar(como(ANA), new_company={"name": "Padaria Sol", "cnpj": CNPJ},
                  new_contact={"name": "Rui", "phone": "(11) 98888-7777"})
    negocio = db.get(Deal, novo["id"])
    assert db.get(Lead, negocio.lead_id).company_name == "Padaria Sol"
    assert db.get(Contact, negocio.contact_id).lead_id == negocio.lead_id


def test_recusa_no_meio_nao_deixa_cadastro_solto(db, como):
    antes = db.query(Lead).count()
    resp = como(ANA).post("/api/deals", json={
        "title": "X", "stage_id": 999999, "new_company": {"name": "Padaria Sol"},
        "new_contact": {"name": "Rui"}})
    assert resp.status_code in (404, 422)
    db.rollback()
    assert (db.query(Lead).count(), db.query(Contact).count(), db.query(Deal).count()) \
        == (antes, 0, 0)


def test_cnpj_repetido_avisa_e_aceita_cadastrar_mesmo_assim(db, como):
    primeiro = _criar(como(ANA), new_company={"name": "Padaria Sol", "cnpj": CNPJ})
    corpo = {"title": "Outro", "new_company": {"name": "Nome bem diferente", "cnpj": CNPJ}}
    resp = como(ANA).post("/api/deals", json=corpo)
    assert resp.status_code == 409, resp.text
    achado = resp.json()["detail"]["duplicates"][0]
    assert achado["kind"] == "company"
    assert achado["id"] == db.get(Deal, primeiro["id"]).lead_id
    assert como(ANA).post("/api/deals",
                          json={**corpo, "allow_duplicate": True}).status_code == 201


def test_cnpj_invalido_e_recusado(como):
    resp = como(ANA).post("/api/deals", json={
        "title": "X", "new_company": {"name": "Y", "cnpj": "11.111.111/1111-11"}})
    assert resp.status_code == 422


# ── Atividade para um colega ─────────────────────────────────────────────────
def test_tarefa_para_colega_avisa_e_ele_cuida_dela(db, como):
    negocio = _criar(como(ANA))["id"]
    _colega(db)
    base = f"/api/deals/{negocio}"
    resp = como(ANA).post(f"{base}/activities", json={
        "type": "task", "notes": "Ligar", "due_at": AMANHA, "assignee_id": BIA})
    assert resp.status_code in (200, 201), resp.text
    tarefa = db.query(Activity).filter_by(deal_id=negocio, user_id=BIA).one()
    assert db.query(Notification).filter_by(user_id=BIA, kind="task_assigned").count() == 1
    assert como(BIA).patch(f"/api/activities/{tarefa.id}",
                           json={"completed": True}).status_code == 200
    # Cuidar da tarefa não dá poder sobre o negócio.
    assert como(BIA).patch(base, json={"title": "Outro"}).status_code == 403


def test_tarefa_para_quem_nao_e_da_equipe_e_recusada(como):
    negocio = _criar(como(ANA))["id"]
    resp = como(ANA).post(f"/api/deals/{negocio}/activities", json={
        "type": "task", "due_at": AMANHA, "assignee_id": "fora-999"})
    assert resp.status_code in (404, 422)


# ── Quem pode ────────────────────────────────────────────────────────────────
def test_excluir_varios_so_administrador(db, como):
    _criar(como(ANA))
    _colega(db)
    dela = _criar(como(BIA), title="Da Bia")["id"]
    lote = {"ids": [dela], "action": "delete"}
    assert como(BIA).post("/api/deals/bulk", json=lote).status_code == 403
    assert como(ANA).post("/api/deals/bulk", json=lote).status_code == 200
    assert db.get(Deal, dela) is None


def test_papel_que_so_ve_os_proprios_negocios(db, como):
    da_ana = _criar(como(ANA))["id"]
    _colega(db)
    _papel(db, BIA, deals_view="mine")
    dela = _criar(como(BIA), title="Da Bia")["id"]
    assert [n["id"] for n in como(BIA).get("/api/deals").json()["deals"]] == [dela]
    for caminho in ("", "/timeline"):
        assert como(BIA).get(f"/api/deals/{da_ana}{caminho}").status_code == 404
    # O parecido aparece sem dizer qual é.
    lead = _lead(db, ANA)
    db.get(Deal, da_ana).lead_id = lead
    db.commit()
    resp = como(BIA).post("/api/deals", json={"title": "Novo", "lead_id": lead})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["duplicates"] == [{"kind": "deal", "id": None, "name": None}]


def test_papel_so_leitura_nao_cria_nem_muda(db, como):
    _criar(como(ANA))
    _colega(db)
    dela = _criar(como(BIA), title="Da Bia")["id"]
    _papel(db, BIA, deals_create=False, deals_edit="none", deals_delete="none")
    assert como(BIA).post("/api/deals", json={"title": "Y"}).status_code == 403
    assert como(BIA).post(f"/api/deals/{dela}/duplicate").status_code == 403
    assert como(BIA).patch(f"/api/deals/{dela}", json={"title": "Z"}).status_code == 403
    assert como(BIA).delete(f"/api/deals/{dela}").status_code == 403
    tela = como(BIA).get(f"/api/deals/{dela}").json()
    assert (tela["can_edit"], tela["can_delete"], tela["can_create"]) == (False, False, False)
    assert db.query(DealEvent).filter_by(deal_id=dela).count() >= 1
