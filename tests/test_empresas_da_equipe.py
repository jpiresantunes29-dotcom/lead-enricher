"""
As empresas são da equipe: colega vê e edita, outra organização não enxerga,
desativado perde o acesso e a empresa sem organização é só de quem a cadastrou.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    Activity, Base, Company, Conversation, CRMConnection, DecisionMaker, ImportBatch, Job, Lead, Member,
    Org, Person, Profile, get_db, utcnow,
)
from routers.extension import get_ext_user
from services import (
    cadence, crm_chat, digest, empresas, enrichment_service, importar_contatos, jobs, orgs,
)
from services.dns_intel import FULL_REPORT_VERSION
from services.enricher import ENRICHMENT_VERSION
from services.people import company_lookup

# Ana administra; Bia é vendedora da mesma equipe; Caio é de outra organização;
# Duda foi desativada da equipe da Ana.
ANA, BIA, CAIO, DUDA = "ana-111", "bia-222", "caio-333", "duda-444"
TITULO_DO_LOTE = "carteira.xlsx"


def _login(user_id):
    nome = user_id.split("-")[0]
    return {"sub": user_id, "email": f"{nome}@acme.com.br",
            "user_metadata": {"full_name": nome.capitalize(), "email_verified": True}}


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
        app.dependency_overrides[get_current_user] = lambda: _login(user_id)
        app.dependency_overrides[get_ext_user] = lambda: _login(user_id)
        return cliente

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


@pytest.fixture
def equipe(db):
    ana = orgs.membro_do_usuario(db, ANA)
    ana.name, org = "Ana", ana.org_id
    db.add_all([Member(user_id=BIA, org_id=org, role="seller", name="Bia"),
                Member(user_id=DUDA, org_id=org, role="seller", name="Duda", active=False)])
    db.commit()
    orgs.membro_do_usuario(db, CAIO)
    return org


def _empresa(db, dono, nome="Padaria Sol", **campos):
    dados = {"raw_input_domain": "sol.com.br", "domain": "sol.com.br", "status": "enriched",
             "stage": "novo", **campos}
    empresa = Lead(user_id=dono, company_name=nome, **dados)
    db.add(empresa)
    db.commit()
    return empresa


def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json() if resposta.content else None


# ── Nascimento ───────────────────────────────────────────────────────────────
def test_toda_empresa_nasce_na_organizacao_de_quem_cadastra(db, equipe):
    ana, bia, caio = (_empresa(db, quem) for quem in (ANA, BIA, CAIO))
    assert ana.org_id == bia.org_id == equipe
    assert caio.org_id == db.get(Member, CAIO).org_id != equipe
    assert _empresa(db, "sem-organizacao").org_id is None


def test_organizacao_informada_nao_e_trocada(db, equipe):
    outra = db.get(Member, CAIO).org_id
    assert _empresa(db, ANA, org_id=outra).org_id == outra


def test_quem_ganha_a_organizacao_leva_as_proprias_empresas(db, como):
    antiga, alheia = _empresa(db, ANA), _empresa(db, "outra-pessoa")
    assert antiga.org_id is None
    assert [e["id"] for e in _ok(como(ANA).get("/api/leads"))] == [antiga.id]
    db.expire_all()
    assert antiga.org_id == db.get(Member, ANA).org_id
    assert alheia.org_id is None


def test_se_a_criacao_da_organizacao_falhar_as_empresas_ficam_como_estavam(db, monkeypatch):
    empresa = _empresa(db, ANA)
    monkeypatch.setattr(orgs, "adotar_empresas", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        orgs.membro_do_usuario(db, ANA)
    db.rollback()
    assert db.query(Member).count() == db.query(Org).count() == 0
    assert db.get(Lead, empresa.id).org_id is None


def test_troca_de_equipe_no_meio_da_gravacao_usa_a_organizacao_nova(db, equipe):
    """A pessoa muda de equipe enquanto a gravação espera a trava."""
    nova = db.get(Member, CAIO).org_id
    leituras = []

    class Falsa:
        def execute(self, consulta):
            texto = str(consulta)
            if "FROM members" in texto:
                leituras.append(1)
                return type("R", (), {"scalar": lambda _: equipe if len(leituras) == 1 else nova})()

    assert empresas._organizacao_para_gravar(Falsa(), BIA) == nova
    assert len(leituras) == 3


# ── A condição ───────────────────────────────────────────────────────────────
def test_condicao_de_visibilidade(db, equipe):
    da_ana, do_caio = _empresa(db, ANA), _empresa(db, CAIO)
    solta = _empresa(db, BIA, org_id=None)
    solta_da_duda = _empresa(db, DUDA)
    for e in (solta, solta_da_duda):
        e.org_id = None
    db.commit()

    def ve(user_id):
        return {i for (i,) in db.query(Lead.id).filter(empresas.visiveis(user_id))}

    assert ve(ANA) == {da_ana.id}
    assert ve(BIA) == {da_ana.id, solta.id}
    assert ve(CAIO) == {do_caio.id}
    assert ve(DUDA) == ve(None) == ve("") == ve("ninguem") == set()


def test_condicao_nao_se_mistura_com_a_consulta_de_fora(db, equipe):
    """Uma consulta que também usa Member não pode trocar a pessoa logada."""
    _empresa(db, ANA)
    juntas = db.query(Lead.id).join(Member, Member.user_id == Lead.user_id)
    assert juntas.filter(empresas.visiveis(BIA)).count() == 1
    assert juntas.filter(empresas.visiveis(CAIO)).count() == 0
    assert juntas.filter(empresas.visiveis(DUDA)).count() == 0


# ── Cada rota da ficha ───────────────────────────────────────────────────────
@pytest.fixture
def ficha(db, equipe, monkeypatch):
    """Empresa da Ana com decisor, planilha e relatório DNS prontos: nada vai à rede."""
    db.add_all([Profile(id=u, email=_login(u)["email"]) for u in (ANA, BIA, CAIO, DUDA)])
    db.add(ImportBatch(id="lote-1", user_id=ANA, filename=TITULO_DO_LOTE, sheet_name="A",
                       columns=[], status="committed"))
    db.commit()
    empresa = _empresa(db, ANA, tier=1, import_batch_id="lote-1", sheet_row=2,
                       ai_summary="Padaria com duas lojas.",
                       dns_report={"full": {"version": FULL_REPORT_VERSION}})
    db.add(DecisionMaker(lead_id=empresa.id, name="Rui", phone="(11) 98888-7777",
                         revealed=True, source="lusha", lusha_contact_id="v1.x"))
    db.commit()
    monkeypatch.setattr("services.enrichment_service.enrich_company",
                        lambda dominio: {"status": "enriched", "sector": "Alimentos"})
    monkeypatch.setattr("routers.enrichment.find_decision_makers", lambda **k: [])
    return empresa


ROTAS_DA_FICHA = [
    ("GET", "/api/leads/{e}", None),
    ("PATCH", "/api/leads/{e}", {"phone": "(11) 97777-6666"}),
    ("PATCH", "/api/leads/{e}/tier", {"tier": 2}),
    ("POST", "/api/leads/{e}/reclassificar", None),
    ("PATCH", "/api/leads/{e}/stage", {"stage": "contatado"}),
    ("GET", "/api/leads/{e}/decisores", None),
    ("POST", "/api/leads/{e}/decisores", {"name": "Lia"}),
    ("PATCH", "/api/decisores/{d}", {"title": "Dona"}),
    ("DELETE", "/api/decisores/{d}", None),
    ("POST", "/api/leads/{e}/activities", {"type": "note", "notes": "oi"}),
    ("GET", "/api/leads/{e}/activities", None),
    ("GET", "/api/leads/{e}/cadencia", None),
    ("POST", "/api/leads/{e}/cadencia", {"resultado": "iniciar"}),
    ("GET", "/api/leads/{e}/dns", None),
    ("POST", "/api/leads/{e}/enrich", None),
    ("POST", "/api/decisores", {"lead_id": "{e}", "roles": ["ceo"]}),
    ("GET", "/api/leads/{e}/contacts", None),
    ("POST", "/api/decision-makers/{d}/reveal", None),
    ("POST", "/api/leads/{e}/ai-summary", None),
    ("PATCH", "/api/sheet/cell", {"lead_id": "{e}", "column": "Setor", "value": "Pães"}),
]


@pytest.mark.parametrize("metodo,rota,corpo", ROTAS_DA_FICHA,
                         ids=[f"{m} {r}" for m, r, _ in ROTAS_DA_FICHA])
def test_rota_da_ficha(como, db, ficha, metodo, rota, corpo):
    decisor = ficha.decision_makers[0].id
    if corpo and "lead_id" in corpo:
        corpo = {**corpo, "lead_id": ficha.id}

    def chamar(user_id, empresa=ficha.id, dm=decisor):
        dados = {**corpo, "lead_id": empresa} if corpo and "lead_id" in corpo else corpo
        return como(user_id).request(metodo, rota.format(e=empresa, d=dm), json=dados)

    assert chamar(CAIO).status_code == 404
    assert chamar(DUDA).status_code == 403
    assert chamar(BIA).status_code in (200, 201, 204)

    # Ainda sem organização: nem o colega nem o administrador; só quem cadastrou.
    solta = _empresa(db, BIA, dns_report=ficha.dns_report, ai_summary="Resumo.", tier=1)
    dm = DecisionMaker(lead_id=solta.id, name="Eva", revealed=True, source="lusha")
    db.add(dm)
    solta.org_id = None
    db.commit()
    assert chamar(ANA, solta.id, dm.id).status_code == 404
    assert chamar(CAIO, solta.id, dm.id).status_code == 404
    assert chamar(BIA, solta.id, dm.id).status_code in (200, 201, 204)


# ── Listas, painel, exportação e busca ───────────────────────────────────────
def test_listas_mostram_as_da_equipe_e_so_elas(como, ficha):
    for quem, quantas in ((ANA, 1), (BIA, 1), (CAIO, 0)):
        c = como(quem)
        assert len(_ok(c.get("/api/leads"))) == quantas
        assert _ok(c.get("/api/sheet?batch_id=all"))["total"] == quantas
        assert len(_ok(c.get("/api/search?q=padaria"))["companies"]) == quantas
        assert len(_ok(c.get("/api/import/batches"))) == quantas
        assert _ok(c.get("/api/dashboard/metrics"))["leads_pesquisados"] == quantas
        assert _ok(c.get("/api/dashboard/metrics"))["funil_por_estagio"] == (
            {"novo": 1} if quantas else {})
        assert _ok(c.get("/api/tiers/resumo"))["por_tier"]["1"] == quantas
        assert _ok(c.post("/api/tiers/reclassificar"))["reclassificados"] == quantas
        for rota in ("/api/export", "/api/export?format=csv", "/api/sheet/export"):
            assert c.get(rota).status_code == (200 if quantas else 404), rota
        assert c.get("/api/sheet?batch_id=lote-1").status_code == (200 if quantas else 404)


@pytest.mark.parametrize("rota", [
    "/api/leads", "/api/export", "/api/sheet", "/api/sheet/export", "/api/import/batches",
    "/api/dashboard/metrics", "/api/tiers/resumo", "/api/agenda", "/api/activities",
    "/api/activities/pending", "/api/activities/export.csv", "/api/followups/today",
    "/api/search?q=padaria", "/api/home",
])
def test_desativado_nao_le_nenhuma_lista(como, ficha, rota):
    assert como(DUDA).get(rota).status_code == 403


def test_desativado_nao_cria_nem_cadastra(como, db, ficha):
    c = como(DUDA)
    assert c.post("/api/enrich", json={"domain": "nova.com.br"}).status_code == 403
    assert c.post("/api/sheet/row", json={"values": {"Domínio": "nova.com.br"}}).status_code == 403
    assert c.post("/api/agenda/lote", json={"dia": "2030-01-07"}).status_code == 403
    resultado = enrichment_service.enrich_for_user(db, db.get(Profile, DUDA), "nova.com.br")
    assert resultado.error == "acesso_desativado"
    assert db.query(Lead).count() == 1


# ── Exclusão ─────────────────────────────────────────────────────────────────
def test_so_quem_cadastrou_ou_administrador_exclui(como, db, equipe):
    da_ana, da_bia, outra = _empresa(db, ANA), _empresa(db, BIA), _empresa(db, BIA)
    ids = [da_ana.id, da_bia.id, outra.id]
    assert como(BIA).delete(f"/api/leads/{ids[0]}").status_code == 403
    assert como(CAIO).delete(f"/api/leads/{ids[0]}").status_code == 404
    assert como(DUDA).delete(f"/api/leads/{ids[0]}").status_code == 403
    assert como(BIA).delete(f"/api/leads/{ids[1]}").status_code == 204
    assert como(ANA).delete(f"/api/leads/{ids[2]}").status_code == 204
    assert [e.id for e in db.query(Lead)] == [ids[0]]


def test_exclusao_em_lote_e_tudo_ou_nada(como, db, equipe):
    ids = [_empresa(db, ANA).id, _empresa(db, BIA).id, _empresa(db, CAIO).id]
    assert como(BIA).post("/api/sheet/rows/delete", json={"ids": ids}).status_code == 403
    assert db.query(Lead).count() == 3
    assert _ok(como(BIA).post("/api/sheet/rows/delete", json={"ids": [ids[1]]}))["deleted"] == 1
    assert _ok(como(ANA).post("/api/sheet/rows/delete", json={"ids": ids}))["deleted"] == 1
    assert [e.user_id for e in db.query(Lead)] == [CAIO]


def test_excluir_planilha_do_colega_so_administrador(como, db, ficha):
    assert como(BIA).delete("/api/import/batches/lote-1").status_code == 403
    assert como(CAIO).delete("/api/import/batches/lote-1").status_code == 404
    db.add(ImportBatch(id="lote-2", user_id=BIA, status="committed", columns=[]))
    db.commit()
    _empresa(db, ANA, import_batch_id="lote-2")
    assert como(BIA).delete("/api/import/batches/lote-2").status_code == 403
    assert como(ANA).delete("/api/import/batches/lote-2").status_code == 204
    assert db.query(ImportBatch).count() == db.query(Lead).count() == 1


def test_rascunho_de_importacao_e_so_do_autor(como, db, ficha):
    linha = {"status": "ok", "row_number": 2, "cells": {}, "lead": {"domain": "nova.com.br"}}
    db.add(ImportBatch(id="rascunho", user_id=ANA, status="draft", columns=[], draft_rows=[linha]))
    db.commit()
    assert como(BIA).post("/api/import/rascunho/commit", json={}).status_code == 404
    assert _ok(como(ANA).post("/api/import/rascunho/commit", json={}))["created"] == 1
    nova = db.query(Lead).filter(Lead.domain == "nova.com.br").one()
    assert nova.org_id == db.get(Member, ANA).org_id


def test_importacao_reconhece_a_empresa_do_colega(como, ficha):
    planilha = {"file": ("x.csv", "Domínio\nsol.com.br\nlua.com.br\n".encode(), "text/csv")}
    assert _ok(como(BIA).post("/api/import/preview", files=planilha))["counts"]["duplicate_db"] == 1
    assert _ok(como(CAIO).post("/api/import/preview", files=planilha))["counts"]["duplicate_db"] == 0


# ── O mesmo site pesquisado por duas pessoas ─────────────────────────────────
def test_reaproveita_a_ficha_do_colega_sem_mudar_quem_cadastrou(como, db, ficha):
    velha = utcnow() - timedelta(days=90)
    ficha.created_at, ficha.stage = velha, "oportunidade"
    db.commit()
    dados = _ok(como(BIA).post("/api/enrich", json={"domain": "sol.com.br"}))["data"]
    assert dados["id"] == ficha.id
    db.refresh(ficha)
    assert (ficha.user_id, ficha.sector, ficha.stage) == (ANA, "Alimentos", "oportunidade")

    # Coletada agora há pouco: a segunda pessoa recebe pronta, com o aviso.
    ficha.enrichment_version = ENRICHMENT_VERSION
    db.commit()
    resposta = _ok(como(BIA).post("/api/enrich", json={"domain": "sol.com.br"}))
    assert (resposta["data"]["id"], "Ana já cadastrou" in resposta["message"]) == (ficha.id, True)

    outra = _ok(como(CAIO).post("/api/enrich", json={"domain": "sol.com.br"}))["data"]
    assert outra["id"] != ficha.id
    assert db.query(Lead).count() == 2


def test_empresa_parecida_e_empresa_do_negocio_valem_para_a_equipe(como, db, ficha):
    nova = {"title": "Plano", "new_company": {"name": "Padaria Sol"}}
    assert como(BIA).post("/api/deals", json=nova).status_code == 409
    _ok(como(CAIO).post("/api/deals", json=nova), 201)
    existente = {"title": "Plano", "lead_id": ficha.id}
    assert como(CAIO).post("/api/deals", json=existente).status_code == 422
    _ok(como(BIA).post("/api/deals", json=existente), 201)
    pessoa = {"name": "Rui", "lead_id": ficha.id, "legal_basis": "legitimate_interest"}
    assert como(CAIO).post("/api/contacts", json=pessoa).status_code == 422
    _ok(como(BIA).post("/api/contacts", json=pessoa), 201)


# ── Continua de cada pessoa ──────────────────────────────────────────────────
def test_fila_e_tarefas_continuam_de_cada_um(como, db, ficha):
    _ok(como(ANA).post(f"/api/leads/{ficha.id}/cadencia", json={"resultado": "iniciar"}))
    tarefa = db.query(Activity).filter(Activity.step.isnot(None)).one()

    def na_agenda(quem):
        r = _ok(como(quem).get("/api/agenda"))
        return len(r["atrasadas"]) + len(r["hoje"])

    assert (na_agenda(ANA), na_agenda(BIA)) == (1, 0)
    assert len(_ok(como(ANA).get("/api/activities/pending"))) == 1
    assert _ok(como(BIA).get("/api/activities/pending")) == []
    assert como(BIA).patch(f"/api/activities/{tarefa.id}", json={"completed": True}).status_code == 404
    # O histórico da ficha é de todos.
    assert len(_ok(como(BIA).get(f"/api/leads/{ficha.id}/activities"))) == 2


def test_lote_de_primeiro_contato_so_tira_empresa_propria(como, db, ficha):
    minha = _empresa(db, BIA, tier=1)
    assert [e.id for e in cadence.candidatos_do_lote(db, BIA)[1]] == [minha.id]
    resumo = _ok(como(BIA).get("/api/tiers/resumo"))
    assert (resumo["por_tier"]["1"], resumo["nao_executados"]["1"]) == (2, 1)
    assert not any(cadence.candidatos_do_lote(db, DUDA).values())


def test_atualizacao_automatica_fica_no_nome_de_quem_cadastrou(db, ficha):
    ficha.created_at = utcnow() - timedelta(days=90)
    db.commit()
    assert jobs.enqueue_stale_refreshes(db) == 1
    assert db.query(Job).one().user_id == ANA


def test_resumo_diario_conta_so_o_que_a_pessoa_cadastrou(db, ficha, monkeypatch):
    desde = utcnow() - timedelta(days=1)
    assert digest._resumo_do_usuario(db, ANA, desde)["novos_leads"] == 1
    assert digest._resumo_do_usuario(db, BIA, desde)["novos_leads"] == 0
    db.add(Conversation(user_id=DUDA, lead_id=ficha.id, phone_e164="5511988887777"))
    db.commit()
    para = []
    monkeypatch.setattr(digest.mailer, "send", lambda to, **k: para.append(to) or True)
    digest.enviar_para_todos(db)
    assert para == ["ana@acme.com.br"]


# ── Consultas indiretas ──────────────────────────────────────────────────────
def test_assistente_usa_as_empresas_da_equipe(db, ficha):
    assert ficha.id in crm_chat.montar_contexto(db, BIA, [])["citaveis"]
    for fora in (CAIO, DUDA):
        contexto = crm_chat.montar_contexto(db, fora, [ficha.id])
        assert contexto["citaveis"] == {} and "Padaria" not in contexto["texto"]


def test_descoberta_de_site_e_importacao_de_contatos(db, ficha):
    for quem, achado in ((BIA, "sol.com.br"), (CAIO, None), (DUDA, None)):
        assert company_lookup.from_database(
            db, company_name="Padaria Sol", user_id=quem) == achado
        assert bool(importar_contatos._empresas(db, db.get(Member, quem))) is bool(achado)


def test_extensao_salva_na_ficha_da_equipe(como, db, ficha):
    db.add(Company(domain="sol.com.br", name="Padaria Sol"))
    pessoa = Person(dedupe_key="rui", full_name="Rui", company_domain="sol.com.br")
    db.add(pessoa)
    db.commit()
    corpo = {"person_id": pessoa.id, "lead_id": ficha.id}
    assert como(DUDA).post("/api/extension/save", json=corpo).status_code == 403
    assert _ok(como(BIA).post("/api/extension/save", json=corpo))["lead_id"] == ficha.id
    # A captura não trouxe telefone: o que a equipe já tinha continua lá.
    assert [d.phone for d in ficha.decision_makers] == ["(11) 98888-7777"]
    assert _ok(como(CAIO).post("/api/extension/save", json=corpo))["lead_id"] != ficha.id


# ── Convite ──────────────────────────────────────────────────────────────────
def _convite(como, email="caio@acme.com.br"):
    r = _ok(como(ANA).post("/api/team/invites", json={"email": email}), 201)
    return r["link"].split("#convite-")[1]


def test_quem_aceita_o_convite_leva_as_empresas_depois_de_confirmar(como, db, ficha):
    da_org, solta = _empresa(db, CAIO, "Loja Lua"), _empresa(db, CAIO, "Loja Mar")
    solta.org_id = None
    db.commit()
    codigo = _convite(como)
    aviso = _ok(como(CAIO).post("/api/team/invite/preview", json={"code": codigo}))["companies_notice"]
    assert "As 2 empresas" in aviso and "Toda a equipe" in aviso

    # Sem a confirmação, nada muda de lugar.
    recusa = como(CAIO).post("/api/team/invite/accept", json={"code": codigo})
    assert recusa.status_code == 409 and "As 2 empresas" in recusa.json()["detail"]
    db.expire_all()
    assert db.get(Member, CAIO).org_id != ficha.org_id and da_org.org_id != ficha.org_id
    assert como(BIA).get(f"/api/leads/{da_org.id}").status_code == 404

    _ok(como(CAIO).post("/api/team/invite/accept", json={"code": codigo, "share_companies": True}))
    db.expire_all()
    assert da_org.org_id == solta.org_id == ficha.org_id == db.get(Member, CAIO).org_id
    assert da_org.user_id == CAIO
    for quem in (ANA, BIA, CAIO):
        assert len(_ok(como(quem).get("/api/leads"))) == 3


def test_convite_sem_empresas_nao_pede_confirmacao(como, db, equipe):
    codigo = _convite(como)
    assert _ok(como(CAIO).post("/api/team/invite/preview",
                               json={"code": codigo}))["companies_notice"] is None
    _ok(como(CAIO).post("/api/team/invite/accept", json={"code": codigo}))


def test_quem_nunca_abriu_o_sistema_mas_tem_empresas_ve_o_aviso(como, db, equipe):
    antiga = _empresa(db, "eva-555")
    codigo = _convite(como, "eva@acme.com.br")
    c = como("eva-555")
    assert _ok(c.post("/api/team/invite/preview", json={"code": codigo}))["companies_notice"]
    assert db.get(Member, "eva-555") is None
    _ok(c.post("/api/team/invite/accept", json={"code": codigo, "share_companies": True}))
    db.expire_all()
    assert antiga.org_id == equipe


def test_desativar_e_reativar(como, db, ficha):
    assert como(BIA).get(f"/api/leads/{ficha.id}").status_code == 200
    _ok(como(ANA).post(f"/api/team/members/{BIA}/deactivate", json={}))
    assert como(BIA).get(f"/api/leads/{ficha.id}").status_code == 403
    _ok(como(ANA).post(f"/api/team/members/{BIA}/reactivate"))
    assert como(BIA).get(f"/api/leads/{ficha.id}").status_code == 200


def test_envio_ao_crm_usa_a_conexao_de_quem_envia(como, db, ficha, monkeypatch):
    enviados = []
    monkeypatch.setattr("routers.integrations.crm_webhook.push_lead",
                        lambda lead, dms, atividades, url, secret: enviados.append(url)
                        or {"ok": True, "status_code": 200})
    db.add(CRMConnection(user_id=ANA, provider="webhook", is_active=True,
                         webhook_url="https://crm.exemplo/ana"))
    db.add_all([CRMConnection(user_id=u, provider="webhook", is_active=True,
                              webhook_url="https://crm.exemplo/outro") for u in (CAIO, DUDA)])
    db.commit()
    rota = f"/api/leads/{ficha.id}/push"
    assert como(BIA).post(rota).status_code == 503      # a conexão da Ana não serve à Bia
    assert como(CAIO).post(rota).status_code == 404
    assert como(DUDA).post(rota).status_code == 403
    _ok(como(ANA).post(rota))
    assert enviados == ["https://crm.exemplo/ana"]
