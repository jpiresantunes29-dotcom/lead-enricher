"""Lista e exportação de atividades: filtros, intervalo, isolamento e CSV."""
from datetime import UTC, datetime, timedelta

from models.database import Activity, Deal, Lead, Member, Notification
from tests.test_contatos import ANA, BIA, como, db  # noqa: F401 (fixtures)

BASE = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _lead(db, user_id=ANA, nome="Acme", dominio="acme.com.br"):
    lead = Lead(user_id=user_id, raw_input_domain=dominio, domain=dominio,
                company_name=nome, status="enriched")
    db.add(lead)
    db.commit()
    return lead.id


def _atividade(db, user_id=ANA, dias=0, tipo="task", **campos):
    campos.setdefault("due_at", BASE + timedelta(days=dias))
    atividade = Activity(user_id=user_id, type=tipo, **campos)
    db.add(atividade)
    db.commit()
    return atividade.id


def _negocio(como, titulo="Plano anual"):
    resp = como(ANA).post("/api/deals", json={"title": titulo})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _ids(cliente, **params):
    resp = cliente.get("/api/activities", params=params)
    assert resp.status_code == 200, resp.text
    return [a["id"] for a in resp.json()["activities"]]


def test_situacao_tipo_ordem_e_sem_nota_nem_sem_prazo(db, como):
    lead = _lead(db)
    depois = _atividade(db, dias=2, lead_id=lead)
    antes = _atividade(db, dias=1, tipo="meeting", lead_id=lead)
    velha = _atividade(db, lead_id=lead, completed_at=BASE)
    nova = _atividade(db, lead_id=lead, completed_at=BASE + timedelta(days=1))
    _atividade(db, tipo="note", lead_id=lead)
    _atividade(db, lead_id=lead, due_at=None)

    assert _ids(como(ANA)) == [antes, depois]
    assert _ids(como(ANA), status="done") == [nova, velha]
    assert _ids(como(ANA), status="all") == [antes, depois, nova, velha]
    assert _ids(como(ANA), type="meeting") == [antes]


def test_item_tem_empresa_e_datas_com_fuso(db, como):
    lead = _lead(db)
    _atividade(db, lead_id=lead, notes="Ligar")
    item = como(ANA).get("/api/activities").json()["activities"][0]
    assert item["lead"] == {"id": lead, "name": "Acme", "domain": "acme.com.br"}
    assert item["deal"] is None and item["completed_at"] is None
    assert datetime.fromisoformat(item["due_at"].replace("Z", "+00:00")) == BASE


def test_intervalo_com_fuso_inclui_inicio_e_exclui_fim(db, como):
    primeira = _atividade(db)
    _atividade(db, dias=1)
    # 09:00 em -03:00 é o mesmo instante das 12:00 UTC.
    assert _ids(como(ANA), start="2026-12-10T09:00:00-03:00",
                end="2026-12-11T09:00:00-03:00") == [primeira]


def test_paginacao(db, como):
    ids = [_atividade(db) for _ in range(3)]
    corpo = como(ANA).get("/api/activities?per_page=2&page=2").json()
    assert (corpo["total"], corpo["page"], corpo["per_page"]) == (3, 2, 2)
    assert [a["id"] for a in corpo["activities"]] == ids[2:]


def test_busca_em_descricao_empresa_e_negocio(db, como):
    negocio = _negocio(como, "Renovação")
    a = _atividade(db, lead_id=_lead(db, nome="Padaria Sol", dominio="sol.com.br"))
    b = _atividade(db, dias=1, deal_id=negocio)
    c = _atividade(db, dias=2, notes="Enviar 100% da proposta")
    assert _ids(como(ANA), q="padaria") == [a]
    assert _ids(como(ANA), q="sol.com") == [a]
    assert _ids(como(ANA), q="renov", status="all") == [b]
    assert _ids(como(ANA), q="%") == [c]


def test_cada_usuario_ve_so_o_seu(db, como):
    minha = _atividade(db, lead_id=_lead(db))
    _atividade(db, user_id=BIA, lead_id=_lead(db, BIA))
    assert _ids(como(ANA), status="all") == [minha]
    assert minha not in _ids(como(BIA), status="all")
    csv = como(BIA).get("/api/activities/export.csv").content.decode("utf-8-sig")
    assert len(csv.splitlines()) == 2


def test_negocio_encerrado_sai_das_abertas_mas_fica_nas_concluidas(db, como):
    negocio = _negocio(como)
    aberta = _atividade(db, deal_id=negocio)
    feita = _atividade(db, deal_id=negocio, completed_at=BASE)
    assert _ids(como(ANA)) == [aberta]
    db.get(Deal, negocio).status = "won"
    db.commit()
    assert _ids(como(ANA)) == []
    assert _ids(como(ANA), status="all") == [feita]
    assert _ids(como(ANA), status="done") == [feita]
    item = como(ANA).get("/api/activities?status=done").json()["activities"][0]
    assert item["deal"] == {"id": negocio, "title": "Plano anual"}


def test_csv_neutraliza_formula_e_usa_fuso_local(db, como):
    lead = _lead(db, nome="=cmd|' /C calc'!A1")
    _atividade(db, lead_id=lead, notes="+SOMA(A1)")
    resp = como(ANA).get("/api/activities/export.csv")
    assert resp.status_code == 200
    assert resp.content.startswith(b"\xef\xbb\xbf")
    texto = resp.content.decode("utf-8-sig")
    assert texto.splitlines()[0].startswith("Data e hora;Tipo;")
    assert "'=cmd" in texto and "'+SOMA(A1)" in texto
    assert "10/12/2026 09:00" in texto


def test_entradas_invalidas(como):
    for consulta in (
        "status=x", "type=note", "start=2026-12-10T09:00:00", "end=1900-01-01T00:00:00Z",
        "start=ontem", "q=%00", "q=" + "a" * 201, "per_page=201", "page=0",
    ):
        for rota in ("/api/activities", "/api/activities/export.csv"):
            if rota.endswith("csv") and consulta.startswith(("per_page", "page")):
                continue
            assert como(ANA).get(f"{rota}?{consulta}").status_code == 422, (rota, consulta)


# ── Equipe, tentativa e lote ─────────────────────────────────────────────────
def _colega(db):
    db.add(Member(user_id=BIA, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()


def test_filtro_por_responsavel_so_mostra_o_que_a_equipe_compartilha(db, como):
    negocio = _negocio(como)
    _colega(db)
    da_ana = _atividade(db, deal_id=negocio)
    da_bia = _atividade(db, BIA, dias=1, deal_id=negocio)
    particular = _atividade(db, BIA, dias=2, tipo="meeting")

    assert _ids(como(ANA)) == [da_ana]
    assert _ids(como(ANA), owner="all") == [da_ana, da_bia]
    assert _ids(como(ANA), owner=BIA) == [da_bia]
    assert _ids(como(BIA)) == [da_bia, particular]
    itens = {a["id"]: a for a in
             como(BIA).get("/api/activities", params={"owner": "all"}).json()["activities"]}
    assert itens[da_ana]["can_edit"] is False and itens[da_bia]["can_edit"] is True
    assert itens[da_ana]["owner"]["id"] == ANA
    assert _ids(como("fora-333"), owner="all") == []
    assert _ids(como("fora-333"), owner=ANA) == []


def test_tentativa_fecha_e_marca_a_proxima(db, como):
    lead = _lead(db)
    tarefa = _atividade(db, lead_id=lead, notes="Ligar para o dono")
    resp = como(ANA).post(f"/api/activities/{tarefa}/attempt", json={})
    assert resp.status_code == 200, resp.text
    assert db.get(Activity, tarefa).outcome == "no_answer"
    assert db.get(Activity, tarefa).completed_at is not None
    assert resp.json()["next"]["due_at"]
    assert _ids(como(ANA), status="attempt") == [tarefa]
    assert _ids(como(ANA)) == [resp.json()["next"]["id"]]
    assert db.query(Activity).filter_by(type="call", outcome="no_answer").count() == 1
    assert como(ANA).post(f"/api/activities/{tarefa}/attempt", json={}).status_code == 409


def test_tentativa_com_data_escolhida_e_de_email(db, como):
    negocio = _negocio(como)
    email = _atividade(db, tipo="email", deal_id=negocio, notes="Mandar proposta")
    quando = "2027-01-15T13:00:00+00:00"
    proxima = como(ANA).post(f"/api/activities/{email}/attempt",
                             json={"due_at": quando}).json()["next"]
    assert proxima["type"] == "email" and proxima["due_at"].startswith("2027-01-15T13:00")
    assert db.get(Activity, proxima["id"]).deal_id == negocio


def test_tentativa_recusa_nota_cadencia_e_atividade_alheia(db, como):
    lead = _lead(db)
    nota = _atividade(db, tipo="note", lead_id=lead)
    passo = _atividade(db, lead_id=lead, step="d0_call")
    comum = _atividade(db, lead_id=lead)
    assert como(ANA).post(f"/api/activities/{nota}/attempt", json={}).status_code == 422
    assert como(ANA).post(f"/api/activities/{passo}/attempt", json={}).status_code == 422
    assert como(BIA).post(f"/api/activities/{comum}/attempt", json={}).status_code == 404


def _lote(cliente, ids, action, **campos):
    return cliente.post("/api/activities/bulk", json={"ids": ids, "action": action, **campos})


def test_lote_conclui_e_reabre_e_conta_as_que_ficaram_de_fora(db, como):
    negocio = _negocio(como)
    abertas = [_atividade(db, dias=i, deal_id=negocio) for i in range(2)]
    feita = _atividade(db, deal_id=negocio, completed_at=BASE)
    alheia = _atividade(db, BIA)
    resp = _lote(como(ANA), [*abertas, feita, alheia, 99999], "complete").json()
    assert resp == {"done": 2, "skipped": 3, "ids": abertas}
    assert db.get(Activity, alheia).completed_at is None
    assert _lote(como(ANA), abertas, "reopen").json()["done"] == 2
    assert _ids(como(ANA)) == abertas


def test_lote_reagenda_e_guarda_a_hora_de_cada_uma(db, como):
    negocio = _negocio(como)
    manha = _atividade(db, deal_id=negocio, due_at=datetime(2026, 12, 10, 12, 30, tzinfo=UTC))
    noite = _atividade(db, deal_id=negocio, due_at=datetime(2026, 12, 11, 1, 0, tzinfo=UTC))
    assert _lote(como(ANA), [manha, noite], "reschedule").status_code == 422
    assert _lote(como(ANA), [manha], "reschedule", date="2026-02-31").status_code == 422
    assert _lote(como(ANA), [manha, noite], "reschedule", date="2027-01-05").json()["done"] == 2
    db.expire_all()

    def _quando(i):
        return db.get(Activity, i).due_at.replace(tzinfo=None)
    assert _quando(manha) == datetime(2027, 1, 5, 12, 30)
    # 22h em Brasília já é o dia seguinte em UTC.
    assert _quando(noite) == datetime(2027, 1, 6, 1, 0)
    _lote(como(ANA), [manha], "reschedule", date="2027-01-05", time="15:00")
    db.expire_all()
    assert _quando(manha) == datetime(2027, 1, 5, 18, 0)


def test_lote_passa_para_colega_e_avisa_uma_vez(db, como):
    negocio = _negocio(como)
    _colega(db)
    ids = [_atividade(db, dias=i, deal_id=negocio) for i in range(3)]
    solta = _atividade(db, tipo="meeting")
    assert _lote(como(ANA), ids, "set_owner").status_code == 422
    assert _lote(como(ANA), ids, "set_owner", owner_id="fora-333").status_code in (404, 422)
    resp = _lote(como(ANA), [*ids, solta], "set_owner", owner_id=BIA).json()
    assert (resp["done"], resp["skipped"]) == (3, 1)
    assert db.get(Activity, solta).user_id == ANA
    assert db.query(Notification).filter_by(user_id=BIA, kind="task_assigned").count() == 1


def test_lote_de_vendedor_nao_mexe_na_atividade_do_colega(db, como):
    negocio = _negocio(como)
    _colega(db)
    da_ana = _atividade(db, deal_id=negocio)
    assert _lote(como(BIA), [da_ana], "complete").json()["done"] == 0
    assert _lote(como(BIA), [da_ana], "set_owner", owner_id=BIA).json()["done"] == 0
    assert db.get(Activity, da_ana).completed_at is None


def test_quem_saiu_da_equipe_nao_mexe_na_atividade_do_negocio(db, como):
    negocio = _negocio(como)
    _colega(db)
    da_bia = _atividade(db, BIA, deal_id=negocio)
    assert como(BIA).patch(f"/api/activities/{da_bia}", json={"notes": "a"}).status_code == 200
    db.get(Member, BIA).active = False
    db.commit()
    assert como(BIA).patch(f"/api/activities/{da_bia}", json={"notes": "b"}).status_code == 403


def test_empresa_sem_equipe_criada_ainda_aceita_atividade(db, como):
    lead = _lead(db, "nova-444")
    resp = como("nova-444").post(f"/api/leads/{lead}/activities",
                                 json={"type": "note", "notes": "Primeira"})
    assert resp.status_code == 200, resp.text
