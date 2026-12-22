"""Lista e exportação de atividades: filtros, intervalo, isolamento e CSV."""
from datetime import UTC, datetime, timedelta

from models.database import Activity, Deal, Lead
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
