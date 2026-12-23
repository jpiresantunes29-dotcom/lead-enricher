"""Negócios por planilha, histórico das importações e desfazer."""
import csv
import io
import json

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    Activity, Base, Contact, CustomField, Deal, DealEvent, ImportBatch, Lead, Member, Notification,
    Pipeline, Role, Stage, Tag, deal_tags, get_db,
)
from services.people import optout

ANA, BIA, CAIO = "ana-111", "bia-222", "caio-333"
TITULOS = ["Título", "Valor", "Etapa", "Empresa", "Pessoa", "E-mail da pessoa"]
LINHAS = [
    ["Plano anual", "2.500,00", "Proposta", "Acme", "Carla", "carla@exemplo.com.br"],
    ["Suporte", "100", "", "Acme", "Carla", "carla@exemplo.com.br"],
    ["Site novo", "", "", "", "", ""],
]


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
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

    _como(ANA).get("/api/pipelines")
    db.add(Member(user_id=BIA, org_id=_org(db), role="seller", name="Bia Lima",
                  email="bia@exemplo.com.br"))
    db.commit()
    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _org(db):
    return db.get(Member, ANA).org_id


def _csv(linhas, titulos=TITULOS):
    saida = io.StringIO()
    csv.writer(saida, delimiter=";").writerows([titulos, *linhas])
    return saida.getvalue().encode()


def _enviar(cliente, passo, conteudo, nome="negocios.csv", **dados):
    return cliente.post(f"/api/deals/import/{passo}", data=dados,
                        files={"file": (nome, conteudo, "application/octet-stream")})


def _rodar(cliente, passo, linhas=LINHAS, titulos=TITULOS, conteudo=None, nome="negocios.csv",
           **dados):
    conteudo = conteudo or _csv(linhas, titulos)
    previa = _enviar(cliente, "preview", conteudo, nome)
    assert previa.status_code == 200, previa.text
    previa = previa.json()
    dados = {"mapping": json.dumps(previa["mapping"]),
             "stage_id": previa["pipelines"][0]["stages"][0]["id"], **dados}
    r = _enviar(cliente, passo, conteudo, nome, **dados)
    assert r.status_code == 200, r.text
    return r.json()


def _erros(resposta):
    return {e["row"]: e["message"] for e in resposta["errors"]}


def _historico(cliente):
    return cliente.get("/api/import/history").json()["batches"]


def _desfazer(cliente, lote_id, metodo="post"):
    return getattr(cliente, metodo)(f"/api/import/history/{lote_id}/undo")


# ── Importar ─────────────────────────────────────────────────────────────────
def test_conferir_nao_grava_e_importar_cria_tudo_ligado(db, como):
    plano = _rodar(como(ANA), "check")
    assert (plano["ready"], plano["new_companies"], plano["new_contacts"]) == (3, 1, 1)
    assert plano["value_cents"] == 260000 and plano["errors"] == []
    assert plano["rows"][0]["stage"] == "Proposta" and plano["rows"][0]["company_new"]
    assert db.query(Deal).count() == db.query(Lead).count() == db.query(ImportBatch).count() == 0

    r = _rodar(como(ANA), "commit")
    assert (r["created"], r["new_companies"], r["new_contacts"]) == (3, 1, 1)
    empresa, pessoa = db.query(Lead).one(), db.query(Contact).one()
    assert empresa.org_id == _org(db) and pessoa.lead_id == empresa.id
    n = db.query(Deal).filter(Deal.title == "Plano anual").one()
    assert (n.value_cents, n.stage.name, n.lead_id, n.contact_id, n.owner_id) == (
        250000, "Proposta", empresa.id, pessoa.id, ANA)
    assert db.query(DealEvent).count() == 3


def test_liga_ao_que_ja_existe_e_pula_repetidos(db, como):
    empresa = Lead(user_id=ANA, raw_input_domain="acme.com.br", domain="acme.com.br",
                   company_name="ACME", status="enriched")
    db.add(empresa)
    db.commit()
    como(ANA).post("/api/contacts", json={"name": "Carla S.", "email": "carla@exemplo.com.br"})
    r = _rodar(como(ANA), "commit", [["A", "1", "", "https://www.acme.com.br/", "Carla",
                                      "CARLA@exemplo.com.br"], ["B", "1", "", "Acme", "", ""]])
    assert (r["created"], r["new_companies"], r["new_contacts"]) == (2, 0, 0)
    assert {n.lead_id for n in db.query(Deal)} == {empresa.id}
    _rodar(como(ANA), "commit")
    de_novo = _rodar(como(ANA), "commit")
    assert (de_novo["created"], de_novo["skipped"], de_novo["batch_id"]) == (0, 3, None)
    assert _rodar(como(ANA), "check", duplicates="create")["ready"] == 3


def test_pessoa_so_pelo_nome_nao_se_mistura_com_homonimo(db, como):
    for nome in ("Acme", "Beta"):
        db.add(Lead(user_id=ANA, raw_input_domain=nome, company_name=nome))
    db.commit()
    ids = {e.company_name: e.id for e in db.query(Lead)}
    for nome in ids:
        como(ANA).post("/api/contacts", json={"name": "José", "lead_id": ids[nome],
                                              "allow_duplicate": True})
    r = _rodar(como(ANA), "commit", [["A", "", "", "Beta", "Jose", ""],
                                     ["B", "", "", "Gama", "José", ""],
                                     ["C", "", "", "", "José", ""]])
    assert (r["created"], r["new_contacts"]) == (2, 1)
    assert "mais de uma" in _erros(r)[4]
    pessoa = db.get(Contact, db.query(Deal).filter(Deal.title == "A").one().contact_id)
    assert pessoa.lead_id == ids["Beta"]


def test_erros_por_linha_dizem_o_que_corrigir(db, como):
    titulos = ["Título", "Valor", "Funil", "Etapa", "Responsável", "Previsão", "Etiquetas",
               "Pessoa", "E-mail"]
    v = [""] * 8
    linhas = [["", "1", *v[:7]], ["A", "-5", *v[:7]], ["B", "", "Nada", *v[:6]],
              ["C", "", "", "Nada", *v[:5]], ["D", "", "", "", "Zé", *v[:4]],
              ["E", "", "", "", "", "31/02/2027", *v[:3]], ["F", "", "", "", "", "", "VIP", "", ""],
              ["G", "", "", "", "", "", "", "Carla", "carla@"],
              ["H", "", "", "", "", "", "", "", "sem.nome@exemplo.com.br"], ["I" * 201, *v]]
    r = _rodar(como(ANA), "check", linhas, titulos)
    erros = _erros(r)
    assert r["ready"] == 0 and len(erros) == 10
    for linha, trecho in {2: "título", 3: "Valor", 4: "Funil", 5: "Etapa", 6: "Responsável",
                          7: "Previsão", 8: "Etiquetas", 9: "E-mail", 10: "falta o nome",
                          11: "longo"}.items():
        assert trecho in erros[linha], erros[linha]


def test_responsavel_previsao_etiqueta_origem_campo_e_outro_funil(db, como):
    org = _org(db)
    db.add_all([Tag(org_id=org, name="Quente", key="quente"),
                CustomField(org_id=org, entity="deal", label="Contrato", kind="number"),
                Pipeline(org_id=org, name="Renovação", stages=[Stage(name="Início", position=0)])])
    db.commit()
    titulos = ["Título", "Funil", "Responsável", "Previsão", "Etiquetas", "Origem", "Contrato"]
    linha = ["A", "renovacao", "BIA@exemplo.com.br", "31/12/2030", "quente; Quente", "Feira", "12"]
    r = _rodar(como(ANA), "commit", [linha], titulos)
    assert r["created"] == 1, r
    n = db.query(Deal).one()
    assert (n.stage.name, n.owner_id, str(n.expected_close), n.source) == (
        "Início", BIA, "2030-12-31", "Feira")
    assert [t.name for t in n.tags] == ["Quente"] and list(n.custom.values()) == [12]
    assert db.query(Notification).filter(Notification.user_id == BIA).count() == 1


def test_xlsx_com_numero_e_data_de_verdade(db, como):
    from datetime import datetime
    livro = Workbook()
    livro.active.append(["Título", "Valor", "Previsão"])
    livro.active.append(["A", 1234.5, datetime(2030, 1, 2)])
    saida = io.BytesIO()
    livro.save(saida)
    _rodar(como(ANA), "commit", conteudo=saida.getvalue(), nome="n.xlsx")
    n = db.query(Deal).one()
    assert (n.value_cents, str(n.expected_close)) == (123450, "2030-01-02")


def test_formula_vira_texto_e_bloqueado_nao_volta(db, como):
    optout.register(db, "email", "saiu@exemplo.com.br")
    db.commit()
    r = _rodar(como(ANA), "commit", [["'=1+1", "", "", "", "", ""],
                                     ["B", "", "", "Nova", "Saiu", "saiu@exemplo.com.br"]])
    assert db.query(Deal).one().title == "=1+1"
    assert "bloqueado" in _erros(r)[3]
    assert db.query(Contact).count() == db.query(Lead).count() == 0


def test_entradas_ruins_e_permissao(db, como):
    conteudo = _csv(LINHAS)
    etapa = db.query(Stage).first().id
    assert _enviar(como(ANA), "preview", b"x", "a.pdf").status_code == 422
    for mapping in ("x", "{}", '{"title":99}', '{"title":true}', '{"title":0,"nada":1}'):
        assert _enviar(como(ANA), "commit", conteudo, mapping=mapping,
                       stage_id=etapa).status_code == 422
    alheia = _enviar(como(CAIO), "preview", conteudo).json()["pipelines"][0]["stages"][0]["id"]
    assert _enviar(como(ANA), "commit", conteudo, mapping='{"title":0}',
                   stage_id=alheia).status_code == 422
    papel = Role(org_id=_org(db), name="Sem importar", permissions={"deals.import": False})
    db.add(papel)
    db.flush()
    db.get(Member, BIA).role_id = papel.id
    db.commit()
    assert _enviar(como(BIA), "preview", conteudo).status_code == 403
    assert db.query(Deal).count() == 0


def test_cadastro_de_outro_responsavel_nao_e_ligado_escondido(db, como):
    como(ANA).post("/api/contacts", json={"name": "Carla", "email": "carla@exemplo.com.br"})
    papel = Role(org_id=_org(db), name="Só meus", permissions={"contacts.view": "mine"})
    db.add(papel)
    db.flush()
    db.get(Member, BIA).role_id = papel.id
    db.commit()
    r = _rodar(como(BIA), "check", LINHAS[:1])
    assert "outro responsável" in _erros(r)[2]


@pytest.mark.parametrize("formato", ["csv", "xlsx"])
def test_modelo_e_lido_pelo_proprio_importador(como, formato):
    r = como(ANA).get(f"/api/deals/import/template?format={formato}")
    assert r.status_code == 200
    if formato == "xlsx":
        assert load_workbook(io.BytesIO(r.content)).active["A1"].value == "Título"
    plano = _rodar(como(ANA), "check", conteudo=r.content, nome=f"modelo.{formato}")
    assert plano["ready"] == 1 and plano["errors"] == []


# ── Histórico e desfazer ─────────────────────────────────────────────────────
def test_desfaz_so_o_que_criou_e_uma_vez(db, como):
    antiga = Lead(user_id=ANA, raw_input_domain="Acme", company_name="Acme")
    db.add(antiga)
    db.commit()
    lote = _rodar(como(ANA), "commit")["batch_id"]
    assert _historico(como(ANA))[0]["created"] == {"deal": 3, "contact": 1, "company": 0}
    previa = _desfazer(como(ANA), lote, "get").json()
    assert previa["remove"] == {"deal": 3, "contact": 1} and previa["keeps"] == []
    assert db.query(Deal).count() == 3
    assert _desfazer(como(ANA), lote).status_code == 200
    assert db.query(Deal).count() == db.query(Contact).count() == db.query(DealEvent).count() == 0
    assert db.query(Lead).one().id == antiga.id
    assert _desfazer(como(ANA), lote).status_code == 409
    item = _historico(como(ANA))[0]
    assert item["reverted_at"] and item["can_undo"] is False
    assert item["result"]["removed"] == {"deal": 3, "contact": 1}


def test_preserva_o_que_mudou_ou_ganhou_vinculo(db, como):
    lote = _rodar(como(ANA), "commit")["batch_id"]
    ids = {n.title: n.id for n in db.query(Deal)}
    como(ANA).post(f"/api/deals/{ids['Plano anual']}/activities",
                   json={"type": "note", "notes": "Ligou"})
    como(ANA).patch(f"/api/deals/{ids['Site novo']}", json={"value_cents": 9})
    r = _desfazer(como(ANA), lote).json()
    assert r["remove"] == {"deal": 1, "contact": 0, "company": 0} and r["keeps_total"] == 4
    motivos = {(k["kind"], k["name"]): k["reason"] for k in r["keeps"]}
    assert motivos == {("deal", "Plano anual"): "tem atividade",
                       ("deal", "Site novo"): "foi alterado depois",
                       ("contact", "Carla"): "tem negócio ligado",
                       ("company", "Acme"): "tem pessoa ligada"}
    assert {n.title for n in db.query(Deal)} == {"Plano anual", "Site novo"}
    assert db.query(Activity).count() == 1


def test_etiqueta_da_planilha_nao_segura_mas_a_nova_segura(db, como):
    org = _org(db)
    velha, nova = (Tag(org_id=org, name=n, key=n.lower()) for n in ("Velha", "Nova"))
    db.add_all([velha, nova])
    db.commit()
    lote = _rodar(como(ANA), "commit", [["A", "Velha"], ["B", "Velha"]],
                  ["Título", "Etiquetas"])["batch_id"]
    b = db.query(Deal).filter(Deal.title == "B").one().id
    como(ANA).put(f"/api/deals/{b}/tags/{nova.id}")
    r = _desfazer(como(ANA), lote).json()
    assert r["remove"]["deal"] == 1 and r["keeps"][0]["reason"] == "ganhou etiqueta"
    assert db.query(deal_tags).count() == 2


def test_tudo_alterado_nao_gasta_o_desfazer(db, como):
    lote = _rodar(como(ANA), "commit", [["A"]], ["Título"])["batch_id"]
    n = db.query(Deal).one().id
    como(ANA).patch(f"/api/deals/{n}", json={"title": "B"})
    assert _desfazer(como(ANA), lote).status_code == 409
    assert db.get(ImportBatch, lote).reverted_at is None
    como(ANA).patch(f"/api/deals/{n}", json={"title": "A"})
    # O histórico do negócio também conta como mudança.
    assert _desfazer(como(ANA), lote, "get").json()["keeps_total"] == 1


def test_quem_pode_desfazer(db, como):
    da_bia = _rodar(como(BIA), "commit", LINHAS[:1])["batch_id"]
    da_ana = _rodar(como(ANA), "commit", LINHAS[2:])["batch_id"]
    assert _desfazer(como(BIA), da_ana).status_code == 403
    assert {b["id"]: b["can_undo"] for b in _historico(como(BIA))} == {da_bia: True, da_ana: False}
    assert _historico(como(CAIO)) == []
    assert _desfazer(como(CAIO), da_ana).status_code == 404
    assert _desfazer(como(ANA), da_bia).status_code == 200


def test_importacao_de_pessoas_entra_no_historico(db, como):
    r = como(ANA).post("/api/contacts/import/commit",
                       files={"file": ("p.csv", b"Nome;E-mail\nCarla;c@exemplo.com.br\n", "text/csv")},
                       data={"mapping": '{"name":0,"email":1}', "legal_basis": "consent"})
    assert r.json()["created"] == 1, r.text
    lote = _historico(como(ANA))[0]
    assert (lote["entity"], lote["created"]) == ("contact", {"contact": 1})
    como(ANA).post("/api/deals", json={"title": "X", "contact_id": db.query(Contact).one().id})
    assert _desfazer(como(ANA), lote["id"]).status_code == 409
    # Pessoas e negócios não viram planilha de empresas.
    assert como(ANA).get("/api/import/batches").json() == []
    assert como(ANA).delete(f"/api/import/batches/{lote['id']}").status_code == 404


def test_importacao_de_empresas_desfaz_e_guarda_a_que_mudou(db, como):
    previa = como(ANA).post("/api/import/preview", files={"file": (
        "e.csv", b"Empresa;Setor\nAcme;TI\nBeta;TI\n", "text/csv")}).json()
    assert como(ANA).post(f"/api/import/{previa['batch_id']}/commit", json={}).json()["created"] == 2
    acme = db.query(Lead).filter(Lead.company_name == "Acme").one()
    acme.phone = "1133334444"
    db.commit()
    r = _desfazer(como(ANA), previa["batch_id"]).json()
    assert r["remove"] == {"company": 1} and r["keeps"][0]["name"] == "Acme"
    assert [e.company_name for e in db.query(Lead)] == ["Acme"]


def test_lote_antigo_aparece_sem_desfazer(db, como):
    db.add(ImportBatch(id="velho", user_id=ANA, filename="v.xlsx", row_count=7,
                       status="committed"))
    db.commit()
    item = _historico(como(ANA))[0]
    assert item["created"] == {"company": 7} and item["can_undo"] is False and item["note"]
    assert _desfazer(como(ANA), "velho").status_code == 404
