"""Várias pessoas na mesma atividade: quem vê, quem muda, avisos e isolamento."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select

from models.database import (
    Activity, Deal, Lead, Member, Notification, Org, activity_participants as ligacao,
)
from tests.test_contatos import ANA, BIA, _lead, como, db  # noqa: F401 (fixtures)

CAIO, FORA = "caio-333", "fora-999"
AGORA = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def equipe(db, como):
    negocio = como(ANA).post("/api/deals", json={"title": "Plano anual"}).json()["id"]
    org = db.get(Member, ANA).org_id
    db.add_all([Member(user_id=u, org_id=org, role="seller", name=n)
                for u, n in ((BIA, "Bia"), (CAIO, "Caio"))])
    db.commit()
    return negocio


def _marcar(cliente, negocio, pessoas, **campos):
    corpo = {"type": "task", "notes": "Visita", "due_at": AGORA.isoformat(),
             "participant_ids": pessoas, **campos}
    return cliente.post(f"/api/deals/{negocio}/activities", json=corpo)


def _pessoas(db, atividade):
    return set(db.execute(select(ligacao.c.user_id).where(
        ligacao.c.activity_id == atividade)).scalars())


def _avisos(db, user_id):
    return db.query(Notification).filter_by(user_id=user_id, kind="task_assigned").count()


def _lista(cliente, **params):
    resp = cliente.get("/api/activities", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["activities"]


def test_participante_ve_na_lista_no_calendario_e_no_meu_trabalho(db, como, equipe):
    resp = _marcar(como(ANA), equipe, [BIA, ANA, BIA])
    assert resp.status_code == 201, resp.text
    tarefa = resp.json()["id"]
    assert _pessoas(db, tarefa) == {BIA}
    assert (_avisos(db, BIA), _avisos(db, ANA)) == (1, 0)

    calendario = {"status": "all", "start": (AGORA - timedelta(days=1)).isoformat(),
                  "end": (AGORA + timedelta(days=1)).isoformat()}
    for params in ({}, calendario, {"owner": BIA}, {"owner": "all"}):
        item, = _lista(como(BIA), **params)
        assert item["id"] == tarefa and item["can_edit"] is False
        assert item["owner"]["id"] == ANA
        assert item["participants"] == [{"id": BIA, "name": "Bia"}]

    dia = como(BIA).get("/api/my-work").json()
    item, = dia["overdue"] + dia["today"]
    assert item["id"] == tarefa and item["can_edit"] is False
    assert como(BIA).get("/api/my-work/count").json()["count"] == 1
    assert _lista(como(CAIO)) == []
    assert como(BIA).get(f"/api/activities/{tarefa}/ics").status_code == 200


def test_participante_nao_muda_nada(db, como, equipe):
    tarefa = _marcar(como(ANA), equipe, [BIA]).json()["id"]
    for corpo in ({"completed": True}, {"participant_ids": [BIA, CAIO]}, {"participant_ids": []}):
        assert como(BIA).patch(f"/api/activities/{tarefa}", json=corpo).status_code == 403
    lote = como(BIA).post("/api/activities/bulk", json={"ids": [tarefa], "action": "complete"})
    assert lote.json()["done"] == 0
    assert _pessoas(db, tarefa) == {BIA} and db.get(Activity, tarefa).completed_at is None


def test_editar_troca_a_lista_e_avisa_so_quem_entrou(db, como, equipe):
    tarefa = _marcar(como(ANA), equipe, [BIA]).json()["id"]
    endereco = f"/api/activities/{tarefa}"
    assert como(ANA).patch(endereco, json={"participant_ids": [BIA, CAIO]}).status_code == 200
    assert (_avisos(db, BIA), _avisos(db, CAIO)) == (1, 1)
    como(ANA).patch(endereco, json={"notes": "Outra"})
    assert _pessoas(db, tarefa) == {BIA, CAIO}
    como(ANA).patch(endereco, json={"participant_ids": []})
    assert _pessoas(db, tarefa) == set() and _lista(como(BIA)) == []


def test_recebeu_a_atividade_pode_chamar_colega(db, como, equipe):
    tarefa = _marcar(como(ANA), equipe, [], assignee_id=BIA).json()["id"]
    resp = como(BIA).patch(f"/api/activities/{tarefa}", json={"participant_ids": [CAIO]})
    assert resp.status_code == 200, resp.text
    assert _pessoas(db, tarefa) == {CAIO}


def test_recusa_quem_nao_e_ativo_da_equipe_e_nota(db, como, equipe):
    db.get(Member, CAIO).active = False
    db.commit()
    for pessoa in (FORA, CAIO):
        assert _marcar(como(ANA), equipe, [BIA, pessoa]).status_code == 422
        db.rollback()
    assert _marcar(como(ANA), equipe, [BIA], type="note").status_code == 422
    db.rollback()
    assert db.query(Activity).count() == 0
    assert db.query(Notification).filter_by(kind="task_assigned").count() == 0


def test_quem_foi_desativado_depois_nao_trava_a_edicao(db, como, equipe):
    tarefa = _marcar(como(ANA), equipe, [CAIO]).json()["id"]
    db.get(Member, CAIO).active = False
    db.commit()
    resp = como(ANA).patch(f"/api/activities/{tarefa}", json={"participant_ids": [CAIO, BIA]})
    assert resp.status_code == 200, resp.text
    assert _pessoas(db, tarefa) == {CAIO, BIA}


def test_quem_mudou_de_equipe_nao_leva_a_agenda(db, como, equipe):
    lead = _lead(db, ANA)
    _marcar(como(ANA), equipe, [BIA])
    resp = como(ANA).post(f"/api/leads/{lead}/activities", json={
        "type": "task", "due_at": AGORA.isoformat(), "participant_ids": [BIA]})
    assert resp.status_code == 200, resp.text
    assert len(_lista(como(BIA))) == 2
    db.add(Org(id="outra-org", name="Outra"))
    db.flush()
    db.get(Member, BIA).org_id = "outra-org"
    db.commit()
    assert _lista(como(BIA)) == [] and _lista(como(BIA), owner="all") == []
    assert como(BIA).get("/api/my-work/count").json()["count"] == 0


def test_proxima_tentativa_leva_os_participantes(db, como, equipe):
    primeira = _marcar(como(ANA), equipe, [BIA]).json()["id"]
    proxima = como(ANA).post(f"/api/activities/{primeira}/attempt", json={}).json()["next"]["id"]
    assert _pessoas(db, proxima) == {BIA}
    resp = como(ANA).post(f"/api/my-work/activities/{proxima}/result", json={"outcome": "busy"})
    assert _pessoas(db, resp.json()["created"][0]["id"]) == {BIA}
    assert _avisos(db, BIA) == 1


def test_responsavel_novo_que_ja_participava_aparece_uma_vez(como, equipe):
    tarefa = _marcar(como(ANA), equipe, [BIA]).json()["id"]
    como(ANA).post("/api/activities/bulk",
                   json={"ids": [tarefa], "action": "set_owner", "owner_id": BIA})
    item, = _lista(como(BIA))
    assert item["owner"]["id"] == BIA and item["participants"] == []


def test_lista_nao_consulta_participantes_por_linha(db, como, equipe):
    def _consultas():
        feitas = []
        ouvir = lambda *a: feitas.append(a[2])  # noqa: E731
        event.listen(db.get_bind(), "before_cursor_execute", ouvir)
        try:
            for endereco in ("/api/activities", "/api/my-work", f"/api/deals/{equipe}"):
                assert como(ANA).get(endereco).status_code == 200
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", ouvir)
        return len(feitas)

    _marcar(como(ANA), equipe, [BIA])
    db.expire_all()
    com_uma = _consultas()
    for _ in range(6):
        _marcar(como(ANA), equipe, [BIA, CAIO])
    db.expire_all()
    assert _consultas() <= com_uma + 1


def test_apagar_solta_os_participantes(db, como, equipe):
    tarefa = _marcar(como(ANA), equipe, [BIA]).json()["id"]
    _marcar(como(ANA), equipe, [CAIO])
    assert como(ANA).delete(f"/api/deals/{equipe}/activities/{tarefa}").status_code == 204
    assert _pessoas(db, tarefa) == set()
    assert como(ANA).delete(f"/api/deals/{equipe}").status_code == 204
    assert db.execute(select(ligacao)).all() == []


def test_carteira_transferida_nao_leva_a_tarefa_de_terceiro(db, como, equipe):
    from services.equipe import transferir_carteira
    da_ana = _marcar(como(ANA), equipe, []).json()["id"]
    do_caio = _marcar(como(ANA), equipe, [], assignee_id=CAIO).json()["id"]
    ana, bia = db.get(Member, ANA), db.get(Member, BIA)
    feito = transferir_carteira(db, ana, ana, bia, False)
    db.commit()
    db.expire_all()
    assert feito["tasks"] == 1 and db.get(Deal, equipe).owner_id == BIA
    assert db.get(Activity, da_ana).user_id == BIA
    assert db.get(Activity, do_caio).user_id == CAIO


# ── Empresa e pessoa do negócio ──────────────────────────────────────────────
def test_troca_empresa_e_pessoa_e_registra(db, como, equipe):
    lead = _lead(db, ANA)
    pessoa = como(ANA).post("/api/contacts", json={"name": "Carla"}).json()["id"]
    base = f"/api/deals/{equipe}"
    resp = como(ANA).patch(base, json={"lead_id": lead, "contact_id": pessoa})
    assert resp.status_code == 200, resp.text
    assert resp.json()["lead"]["id"] == lead and resp.json()["contact"]["id"] == pessoa
    como(ANA).patch(base, json={"title": "Outro nome"})
    assert db.get(Deal, equipe).lead_id == lead
    assert como(ANA).patch(base, json={"lead_id": None}).json()["lead"] is None
    linha = como(ANA).get(f"{base}/timeline?type=change").json()["items"]
    assert [i["detail"]["company"] for i in linha if "company" in i["detail"]] \
        == [["Acme", None], [None, "Acme"]]


def test_empresa_ou_pessoa_de_outra_equipe_e_recusada(db, como, equipe):
    alheia = Lead(user_id=FORA, raw_input_domain="x.com.br", domain="x.com.br", status="enriched")
    db.add(alheia)
    db.commit()
    pessoa = como(FORA).post("/api/contacts", json={"name": "Rui"}).json()["id"]
    base = f"/api/deals/{equipe}"
    assert como(ANA).patch(base, json={"lead_id": alheia.id}).status_code == 422
    assert como(ANA).patch(base, json={"contact_id": pessoa}).status_code == 422
    assert como(BIA).patch(base, json={"lead_id": None, "title": "x"}).status_code == 403
    assert db.get(Deal, equipe).lead_id is None


def test_pessoa_criada_no_negocio_usa_a_base_legal_da_organizacao(db, como, equipe):
    from models.database import Contact
    org = db.get(Org, db.get(Member, ANA).org_id)
    org.settings = {"privacy": {"default_legal_basis": "consent"}}
    db.commit()

    def _base(**pessoa):
        resp = como(ANA).post("/api/deals", json={"title": pessoa["name"], "new_contact": pessoa})
        assert resp.status_code == 201, resp.text
        return db.get(Contact, resp.json()["contact"]["id"]).legal_basis
    assert _base(name="Lia") == "consent"
    assert _base(name="Davi", legal_basis="legitimate_interest") == "legitimate_interest"


def test_quem_perde_o_acesso_devolve_as_tarefas_ao_dono_do_negocio(db):
    from models.database import Activity, Deal, Member, Org, Pipeline, Stage, utcnow
    from services.equipe import devolver_tarefas
    db.add(Org(id="org-sai", name="Equipe"))
    db.flush()
    sai, fica = (Member(user_id=u, org_id="org-sai", name=u) for u in ("sai", "fica"))
    funil = Pipeline(org_id="org-sai", name="Funil")
    db.add_all([sai, fica, funil])
    db.flush()
    etapa = Stage(pipeline_id=funil.id, name="Etapa", position=0)
    db.add(etapa)
    db.flush()
    do_colega = Deal(org_id="org-sai", stage_id=etapa.id, owner_id="fica", title="Do colega")
    proprio = Deal(org_id="org-sai", stage_id=etapa.id, owner_id="sai", title="Próprio")
    db.add_all([do_colega, proprio])
    db.flush()
    tarefas = [Activity(user_id="sai", deal_id=d.id, type="task", notes="Ligar",
                        due_at=utcnow()) for d in (do_colega, proprio)]
    db.add_all(tarefas)
    db.commit()
    assert devolver_tarefas(db, sai) == 1
    db.commit()
    db.expire_all()
    assert [t.user_id for t in tarefas] == ["fica", "sai"]
