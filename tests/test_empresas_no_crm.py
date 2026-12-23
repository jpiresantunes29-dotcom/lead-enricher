"""Empresas no CRM: responsável, etiquetas, cadastro à mão, repetidas, união, filtros e planilha."""
import io
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from middleware.auth import get_current_user
from models.database import (
    RELATIONSHIP_DO_NOT_CONTACT, Activity, AuditLog, Base, Company, Contact, Conversation,
    CreditEntry, CustomField, Deal, DecisionMaker, EmailMessage, ImportBatch, Job, Lead, Member,
    Notification, Pipeline, Quote, Role, SavedFilter, Stage, Tag, get_db, lead_tags, utcnow,
)
from routers import cnpj as rota_cnpj, companies, company_page, contacts, custom_fields, filters
from services import cnpj as cartoes, empresas, orgs, unir_empresas
from services import historico_importacoes as historico
from services.cadastro_empresas import chave_do_nome
from services.empresas import levar_empresas
from services.etiquetas import excluir_etiqueta
from services.permissoes import arrumar

ANA, BIA, CAIO, DUDA = "ana-111", "bia-222", "caio-333", "duda-444"
CNPJ, OUTRO_CNPJ = "11222333000181", "11444777000161"
URL = "/api/companies"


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
    app = FastAPI()
    for r in (companies, company_page, contacts, custom_fields, filters):
        app.include_router(r.router)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente
    return _como


@pytest.fixture
def org(db):
    """Ana é a administradora; Bia vende; Duda foi desativada; Caio é de outra equipe."""
    ana = orgs.membro_do_usuario(db, ANA)
    ana.name, org = "Ana", ana.org_id
    db.add_all([Member(user_id=BIA, org_id=org, role="seller", name="Bia"),
                Member(user_id=DUDA, org_id=org, role="seller", name="Duda", active=False)])
    db.commit()
    orgs.membro_do_usuario(db, CAIO)
    return org


def _empresa(db, nome="Padaria Sol", quem=ANA, dominio=None, **campos):
    e = Lead(**{"user_id": quem, "company_name": nome, "domain": dominio, "status": "enriched",
                "stage": "novo", "raw_input_domain": dominio or nome, **campos})
    db.add(e)
    db.commit()
    return e


def _etiqueta(db, org, nome="Quente"):
    t = Tag(org_id=org, name=nome, key=nome.lower(), color="red")
    db.add(t)
    db.commit()
    return t


def _campo(db, org, tipo, nome=None, entidade="company", **campos):
    c = CustomField(org_id=org, entity=entidade, label=nome or tipo, kind=tipo,
                    **{"options": [], **campos})
    db.add(c)
    db.commit()
    return c


def _negocio(db, org, empresa, dono=ANA):
    etapa = db.query(Stage).join(Pipeline).filter(Pipeline.org_id == org).first()
    n = Deal(org_id=org, stage_id=etapa.id, lead_id=empresa.id, owner_id=dono, title="Plano")
    db.add(n)
    db.commit()
    return n


def _nomes(cliente, **params):
    r = cliente.get(URL, params=params)
    assert r.status_code == 200, r.text
    return sorted(e["name"] for e in r.json()["companies"])


# ── Responsável ──────────────────────────────────────────────────────────────
def test_empresa_nova_nasce_com_responsavel_e_antiga_mostra_quem_cadastrou(db, org, como):
    e = _empresa(db, quem=BIA)
    assert e.owner_id == BIA
    db.query(Lead).update({"owner_id": None})
    db.commit()
    linha = como(ANA).get(URL).json()["companies"][0]
    assert (linha["owner"]["name"], linha["created_by"]) == ("Bia", "Bia")
    assert como(ANA).get(f"/api/leads/{e.id}/ficha").json()["owner"]["name"] == "Bia"
    assert _nomes(como(BIA), owner_id="me") == ["Padaria Sol"]


def test_trocar_responsavel_avisa_e_leva_so_as_tarefas_dele(db, org, como):
    e = _empresa(db)
    for quem, tipo, feita in ((ANA, "task", None), (ANA, "task", utcnow()), (BIA, "call", None),
                              (ANA, "note", None)):
        db.add(Activity(lead_id=e.id, user_id=quem, type=tipo, due_at=utcnow(),
                        completed_at=feita))
    negocio = _negocio(db, org, e)
    db.add(Activity(deal_id=negocio.id, lead_id=e.id, user_id=ANA, type="task", due_at=utcnow()))
    db.commit()
    r = como(ANA).patch(f"{URL}/{e.id}/owner", json={"owner_id": BIA})
    assert r.status_code == 200 and r.json()["owner"]["name"] == "Bia"
    db.expire_all()
    assert (e.owner_id, e.user_id, negocio.owner_id) == (BIA, ANA, ANA)
    donos = [a.user_id for a in db.query(Activity).order_by(Activity.id)]
    assert donos == [BIA, ANA, BIA, ANA, ANA]
    aviso = db.query(Notification).one()
    assert (aviso.user_id, aviso.kind, aviso.link) == (BIA, "company_assigned", f"lead-{e.id}")
    assert _nomes(como(ANA), owner_id=BIA) == ["Padaria Sol"]
    assert _nomes(como(ANA), owner_id="me") == []
    assert _nomes(como(ANA), created_by="me") == ["Padaria Sol"]

    # Passar para si mesmo, ou de novo para a mesma pessoa, não gera aviso.
    como(BIA).patch(f"{URL}/{e.id}/owner", json={"owner_id": BIA})
    como(ANA).patch(f"{URL}/{e.id}/owner", json={"owner_id": ANA})
    assert db.query(Notification).count() == 1


@pytest.mark.parametrize("novo, status", [(DUDA, 422), (CAIO, 404), ("ninguem", 404), ("", 422)])
def test_responsavel_precisa_ser_membro_ativo_da_equipe(db, org, como, novo, status):
    e = _empresa(db)
    assert como(ANA).patch(f"{URL}/{e.id}/owner", json={"owner_id": novo}).status_code == status
    r = como(ANA).post(f"{URL}/bulk", json={"ids": [e.id], "action": "set_owner",
                                            "owner_id": novo})
    assert r.status_code == status
    db.expire_all()
    assert e.owner_id == ANA


def test_em_massa_pula_o_que_nao_e_da_equipe(db, org, como):
    a, b = _empresa(db, "A"), _empresa(db, "B")
    alheia = _empresa(db, "De fora", CAIO)
    ids = [a.id, b.id, b.id, alheia.id, 9999]
    r = como(ANA).post(f"{URL}/bulk", json={"ids": ids, "action": "set_owner", "owner_id": BIA})
    assert r.json() == {"done": 2, "skipped": 2}
    aviso = db.query(Notification).one()
    assert (aviso.title, aviso.link) == ("Você recebeu 2 empresas", "empresas")
    db.expire_all()
    assert alheia.owner_id == CAIO

    t = _etiqueta(db, org)
    r = como(ANA).post(f"{URL}/bulk", json={"ids": ids, "action": "add_tags", "tag_ids": [t.id]})
    assert r.json()["done"] == 2 and db.query(lead_tags).count() == 2
    assert _nomes(como(BIA), tag_id=t.id) == ["A", "B"]
    r = como(ANA).post(f"{URL}/bulk",
                       json={"ids": [a.id], "action": "remove_tags", "tag_ids": [t.id]})
    assert r.json()["done"] == 1 and _nomes(como(BIA), tag_id=t.id) == ["B"]
    for corpo in ({"tag_ids": []}, {"tag_ids": [t.id, 9999]}):
        r = como(ANA).post(f"{URL}/bulk", json={"ids": [a.id], "action": "add_tags", **corpo})
        assert r.status_code in (404, 422)


def test_quem_troca_de_equipe_leva_as_empresas_sem_o_que_era_da_antiga(db, org):
    e = _empresa(db, owner_id=BIA)
    e.tags = [_etiqueta(db, org)]
    db.commit()
    destino = orgs.membro_do_usuario(db, CAIO).org_id
    levar_empresas(db, ANA, org, destino)
    db.commit()
    assert (e.org_id, e.owner_id, e.tags) == (destino, ANA, [])


# ── Etiquetas ────────────────────────────────────────────────────────────────
def test_etiqueta_na_ficha_e_sem_sobra_ao_excluir(db, org, como):
    e, t = _empresa(db), _etiqueta(db, org)
    de_fora = _etiqueta(db, orgs.membro_do_usuario(db, CAIO).org_id, "Alheia")
    for _ in range(2):
        r = como(BIA).put(f"{URL}/{e.id}/tags/{t.id}")
        assert [x["name"] for x in r.json()["tags"]] == ["Quente"]
    assert como(BIA).put(f"{URL}/{e.id}/tags/{de_fora.id}").status_code == 404
    assert como(CAIO).put(f"{URL}/{e.id}/tags/{de_fora.id}").status_code == 404
    assert como(ANA).get(f"/api/leads/{e.id}/ficha").json()["tags"][0]["id"] == t.id
    assert como(ANA).get(f"{URL}/options").json()["tags"] == [
        {"id": t.id, "name": "Quente", "color": "red", "count": 1}]
    assert como(ANA).delete(f"{URL}/{e.id}/tags/{t.id}").json()["tags"] == []

    for carregar in (False, True):
        como(BIA).put(f"{URL}/{e.id}/tags/{t.id}")
        db.expire_all()
        if carregar:
            assert e.tags
        db.delete(e)
        db.commit()
        assert db.query(lead_tags).count() == 0
        e = _empresa(db)
    como(BIA).put(f"{URL}/{e.id}/tags/{t.id}")
    excluir_etiqueta(db, db.get(Tag, t.id))
    db.commit()
    assert db.query(lead_tags).count() == 0


# ── Cadastro e edição ────────────────────────────────────────────────────────
def test_cria_a_mao_com_tudo_ou_so_com_o_nome(db, org, como):
    campo = _campo(db, org, "link", "Loja")
    r = como(BIA).post(URL, json={
        "name": " Café  Bom ", "site": "https://www.cafebom.com.br/loja", "cnpj": "11.222.333/0001-81",
        "phone": "(11) 3333-4444", "city": "Curitiba, PR", "sector": "Alimentação",
        "custom": {str(campo.id): "loja.cafebom.com.br"}})
    assert r.status_code == 201, r.text
    e = db.get(Lead, r.json()["id"])
    assert (e.company_name, e.domain, e.website) == (
        "Café Bom", "cafebom.com.br", "https://cafebom.com.br")
    assert (e.user_id, e.owner_id, e.org_id, e.location, e.sector) == (
        BIA, BIA, org, "Curitiba, PR", "Alimentação")
    assert e.custom == {str(campo.id): "https://loja.cafebom.com.br"}
    ficha = como(ANA).get(f"/api/leads/{e.id}/ficha").json()
    assert ficha["company"]["cnpj"] == cartoes.formatar(CNPJ)
    assert ficha["company"]["cnpj_origin"] == "vinculo"
    assert "3333 4444" in ficha["company"]["phone"]
    assert ficha["custom_fields"][0]["value"] == "https://loja.cafebom.com.br"
    assert como(BIA).post(URL, json={"name": "Só Nome"}).status_code == 201


@pytest.mark.parametrize("dados, campo", [
    ({"name": " "}, "name"), ({}, "name"), ({"name": "X", "cnpj": "11222333000180"}, "cnpj"),
    ({"name": "X", "site": "não é site"}, "site"), ({"name": "X", "phone": "123"}, "phone"),
    ({"name": "X" * 201}, "name"), ({"name": "X", "city": "a\0b"}, "city")])
def test_dado_errado_e_recusado_no_campo_certo(db, org, como, dados, campo):
    r = como(ANA).post(URL, json=dados)
    assert r.status_code == 422 and r.json()["detail"][0]["loc"][-1] == campo
    assert db.query(Lead).count() == 0


@pytest.mark.parametrize("dados, motivo", [
    ({"name": "Outra", "cnpj": CNPJ}, "mesmo CNPJ"),
    ({"name": "Outra", "site": "www.SOL.com.br"}, "mesmo site"),
    ({"name": "PADARIA SÓL Ltda."}, "mesmo nome"),
    ({"name": "Padaria Sol Centro"}, "nome parecido"),
    ({"name": "Padaria Soll"}, "nome parecido")])
def test_avisa_repetida_antes_de_criar(db, org, como, dados, motivo):
    e = _empresa(db, "Padaria Sol S/A", dominio="sol.com.br")
    _empresa(db, "Mercado Lua")
    _empresa(db, "Outra", CAIO)
    cartoes.ligar(db, e, CNPJ)
    achadas = como(BIA).get(f"{URL}/duplicates", params=dados).json()["duplicates"]
    assert [(d["id"], d["reason"]) for d in achadas] == [(e.id, motivo)]
    r = como(BIA).post(URL, json=dados)
    assert r.status_code == 409 and r.json()["detail"]["duplicates"][0]["id"] == e.id
    assert como(BIA).post(URL, json={**dados, "allow_duplicate": True}).status_code == 201


def test_nomes_diferentes_nao_sao_repetidos(db, org, como):
    _empresa(db, "Padaria Sol")
    for nome in ("Padaria Lua", "Padaria", "Sol", "Sola", "Farmácia Sol"):
        assert como(ANA).get(f"{URL}/duplicates", params={"name": nome}).json()["duplicates"] == []
    assert chave_do_nome("Sol & Cia. Ltda. ME") == "sol"
    assert chave_do_nome("Ltda") == "ltda"


def test_editar_muda_so_o_que_veio(db, org, como):
    e = _empresa(db, dominio="velho.com.br", mx_provider="Google", dns_report={"a": 1}, tier=2,
                 phone="ramal 12", sector="Comércio")
    outra = _empresa(db, "Outra", dominio="outra.com.br")
    campo = _campo(db, org, "multi", options=["A", "B"])
    r = como(BIA).patch(f"{URL}/{e.id}", json={"city": "Recife", "custom": {str(campo.id): ["B"]}})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert (e.location, e.phone, e.sector, e.mx_provider) == (
        "Recife", "ramal 12", "Comércio", "Google")
    assert e.custom == {str(campo.id): ["B"]}

    # Site de outra empresa avisa; nome parecido, ao editar, não.
    r = como(BIA).patch(f"{URL}/{e.id}", json={"site": "outra.com.br"})
    assert r.status_code == 409 and r.json()["detail"]["duplicates"][0]["id"] == outra.id
    assert como(BIA).patch(f"{URL}/{e.id}", json={"name": "Outra"}).status_code == 200

    r = como(BIA).patch(f"{URL}/{e.id}", json={"site": "novo.com.br", "cnpj": CNPJ, "sector": ""})
    assert r.status_code == 200
    db.expire_all()
    assert (e.domain, e.mx_provider, e.dns_report, e.tier, e.status, e.sector) == (
        "novo.com.br", None, None, None, "imported", None)
    assert cartoes.cnpj_da_ficha(db, e) == (CNPJ, "vinculo")
    como(BIA).patch(f"{URL}/{e.id}", json={"cnpj": ""})
    assert cartoes.cnpj_da_ficha(db, e) == (None, None)
    assert como(CAIO).patch(f"{URL}/{e.id}", json={"name": "Roubada"}).status_code == 404


# ── Papéis ───────────────────────────────────────────────────────────────────
def test_papel_limita_o_que_a_pessoa_ve_e_muda(db, org, como):
    e = _empresa(db, "Da Ana", dominio="ana.com.br")
    papel = Role(org_id=org, name="Restrito", permissions={
        "companies.view": "mine", "companies.edit": "mine", "companies.export": False,
        "companies.create": True})
    db.add(papel)
    db.flush()
    db.query(Member).filter(Member.user_id == BIA).update({"role_id": papel.id})
    db.commit()
    bia = como(BIA)
    assert _nomes(bia) == []
    for r in (bia.patch(f"{URL}/{e.id}", json={"name": "X"}), bia.put(f"{URL}/{e.id}/tags/1"),
              bia.get(f"/api/leads/{e.id}/ficha")):
        assert r.status_code == 404
    assert bia.post(f"{URL}/export", json={}).status_code == 403
    # A repetida que ela não pode ver é barrada sem contar de quem é nem o nome.
    r = bia.post(URL, json={"name": "Nova", "site": "ana.com.br"})
    assert r.status_code == 409 and "Da Ana" not in r.text
    dados = bia.get(f"{URL}/duplicates", params={"site": "ana.com.br"}).json()
    assert dados == {"duplicates": [], "hidden": True}

    papel.permissions = {**papel.permissions, "companies.view": "all"}
    db.commit()
    assert _nomes(bia) == ["Da Ana"]
    assert bia.get(URL).json()["companies"][0]["can_edit"] is False
    assert bia.patch(f"{URL}/{e.id}", json={"name": "X"}).status_code == 403
    r = bia.post(f"{URL}/bulk", json={"ids": [e.id], "action": "set_owner", "owner_id": BIA})
    assert r.json() == {"done": 0, "skipped": 1}


def _com_papel(db, org, quem=BIA, **permissoes):
    # A tela de papéis grava sempre o conjunto completo.
    papel = Role(org_id=org, name=f"P{len(permissoes)}{quem}", permissions=arrumar(
        {k.replace("_", "."): v for k, v in permissoes.items()}))
    db.add(papel)
    db.flush()
    db.query(Member).filter(Member.user_id == quem).update({"role_id": papel.id})
    db.commit()


def test_papel_vale_na_condicao_central_mas_repetida_e_da_organizacao(db, org, como):
    da_ana, da_bia = _empresa(db, "Da Ana", dominio="ana.com.br"), _empresa(db, "Da Bia", BIA)
    _empresa(db, "Fora", CAIO, dominio="fora.com.br")

    def ve(condicao):
        return {i for (i,) in db.query(Lead.id).filter(condicao(BIA))}
    assert ve(empresas.visiveis) == {da_ana.id, da_bia.id}
    _com_papel(db, org, companies_view="mine")
    assert ve(empresas.visiveis) == {da_bia.id}
    assert ve(empresas.da_organizacao) == {da_ana.id, da_bia.id}
    assert empresas.empresa_visivel(db, BIA, da_ana.id) is None
    assert empresas.empresa_parecida(db, BIA, "x", "ana.com.br").id == da_ana.id
    assert empresas.empresa_parecida(db, BIA, "x", "fora.com.br") is None
    assert empresas.quantas_visiveis(db, BIA) == 2
    # Passada para ela, aparece, mesmo cadastrada por outra pessoa.
    da_ana.owner_id = BIA
    db.commit()
    assert ve(empresas.visiveis) == {da_ana.id, da_bia.id}
    for ninguem in (None, "", DUDA):
        assert not db.query(Lead).filter(empresas.visiveis(ninguem)).count()


def test_cnpj_da_empresa_que_o_papel_esconde_conta_como_repetido(db, org):
    e = _empresa(db, "Da Ana")
    cartoes.ligar(db, e, CNPJ)
    db.commit()
    _com_papel(db, org, companies_view="mine")
    cartao = {"cnpj": CNPJ, "razao_social": "Outro nome", "nome_fantasia": None}
    assert rota_cnpj._ja_cadastrada(db, db.get(Member, BIA), cartao) == e.id
    assert rota_cnpj._ja_cadastrada(db, db.get(Member, CAIO), cartao) is None


def test_excluir_segue_o_responsavel_e_o_papel(db, org):
    e = _empresa(db, "Da Ana")
    ana, bia = db.get(Member, ANA), db.get(Member, BIA)
    assert (empresas.pode_excluir(ana, e), empresas.pode_excluir(bia, e)) == (True, False)
    e.owner_id = BIA
    db.commit()
    assert empresas.pode_excluir(bia, e)
    _com_papel(db, org, companies_delete="none")
    db.refresh(bia)
    assert not empresas.pode_excluir(bia, e)


def test_negocio_e_pessoa_que_o_papel_esconde_nao_aparecem_na_empresa(db, org, como):
    e = _empresa(db)
    escondido, meu = _negocio(db, org, e), _negocio(db, org, e, BIA)
    db.add_all([
        Contact(org_id=org, lead_id=e.id, owner_id=ANA, name="Da Ana"),
        Contact(org_id=org, lead_id=e.id, owner_id=BIA, name="Da Bia"),
        Activity(deal_id=escondido.id, user_id=ANA, type="note", notes="segredo"),
        Activity(deal_id=escondido.id, user_id=ANA, type="task", due_at=utcnow()),
        Activity(deal_id=meu.id, user_id=BIA, type="note", notes="minha")])
    db.commit()
    url = f"/api/leads/{e.id}/ficha"
    assert len(como(BIA).get(url).json()["deals"]) == 2
    _com_papel(db, org, deals_view="mine", contacts_view="mine", email_send=False)
    f = como(BIA).get(url).json()
    assert [n["id"] for n in f["deals"]] == [meu.id]
    assert [p["name"] for p in f["contacts"]] == ["Da Bia"]
    assert ([a["notes"] for a in f["history"]], f["tasks"], f["can_email"]) == (["minha"], [], False)
    linha = como(BIA).get(URL).json()["companies"][0]
    assert (linha["deals"], linha["open_deals"], linha["open_deal_id"]) == (1, 1, meu.id)

    db.delete(meu)
    db.query(Activity).filter(Activity.user_id == BIA).delete()
    db.commit()
    filtro = json.dumps(_definicao("open_deal", "eq", True))
    assert _nomes(como(BIA), open_deal=True) == _nomes(como(BIA), filter=filtro) == []
    assert _nomes(como(ANA), open_deal=True) == _nomes(como(ANA), filter=filtro) == ["Padaria Sol"]


def test_quem_configura_o_crm_muda_os_campos(db, org, como):
    novo = {"entity": "company", "label": "Rota", "kind": "text"}
    assert como(BIA).post("/api/custom-fields", json=novo).status_code == 403
    _com_papel(db, org, crm_manage=True)
    assert como(BIA).post("/api/custom-fields", json=novo).status_code == 201
    r = como(BIA).get("/api/custom-fields", params={"entity": "company", "all": True})
    assert r.status_code == 200 and r.json()["can_manage"] is True


# ── União ────────────────────────────────────────────────────────────────────
def _cheia(db, org, nome, **campos):
    """Uma empresa com um registro de cada tipo ligado a ela."""
    e = _empresa(db, nome, **campos)
    negocio = _negocio(db, org, e)
    conversa = Conversation(user_id=ANA, lead_id=e.id, phone_e164="+5511999990000")
    db.add_all([
        conversa, Contact(org_id=org, lead_id=e.id, owner_id=ANA, name="Rui"),
        DecisionMaker(lead_id=e.id, name="Rui", is_primary=True),
        Activity(lead_id=e.id, user_id=ANA, type="note", notes="oi"),
        Job(user_id=ANA, kind="refresh", status="queued", payload={"lead_id": e.id}, lead_id=e.id),
        Notification(org_id=org, user_id=ANA, kind="lead_new", title="x", link=f"lead-{e.id}")])
    db.flush()
    db.add_all([CreditEntry(org_id=org, user_id=ANA, operation="phone", credits=5,
                            key=f"k{e.id}", lead_id=e.id),
                EmailMessage(org_id=org, user_id=ANA, lead_id=e.id, direction="out",
                             message_id=f"m{e.id}", from_address="ana@exemplo.com.br",
                             to_address="rui@exemplo.com.br"),
                AuditLog(user_id=ANA, lead_id=e.id, conversation_id=conversa.id, acao="pausar"),
                Quote(org_id=org, deal_id=negocio.id, number=e.id, public_token=nome)])
    db.commit()
    return e


def test_unir_move_tudo_e_nao_perde_nada(db, org, como):
    fica = _cheia(db, org, "Sol", cadence="contato", cadence_attempt=1)
    sai = _cheia(db, org, "Sol Ltda", dominio="sol.com.br", mx_provider="Google",
                 dns_report={"a": 1}, sector="Pães", tier=1, cadence="contato",
                 relationship=RELATIONSHIP_DO_NOT_CONTACT, stage="contatado")
    comum, so_dela = _etiqueta(db, org, "Comum"), _etiqueta(db, org, "Dela")
    fica.tags, sai.tags = [comum], [comum, so_dela]
    fica.custom, sai.custom = {"1": "fica"}, {"1": "sai", "2": "só dela"}
    aberta = Activity(lead_id=sai.id, user_id=ANA, type="call", step="lig_1", due_at=utcnow())
    db.add(aberta)
    db.commit()
    cartoes.ligar(db, sai, CNPJ)
    fica_id, sai_id = fica.id, sai.id

    previa = como(ANA).get(f"{URL}/{fica_id}/merge/{sai_id}").json()
    contagens = {m["key"]: m["count"] for m in previa["moves"]}
    assert contagens == {"deals": 1, "contacts": 1, "decision_makers": 1, "activities": 2,
                         "conversations": 1, "quotes": 1, "others": 3, "email_messages": 1}
    assert (previa["keep"]["name"], previa["remove"]["name"]) == ("Sol", "Sol Ltda")
    assert db.query(Lead).count() == 2

    r = como(ANA).post(f"{URL}/{fica_id}/merge", json={"source_id": sai_id})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert [e.id for e in db.query(Lead)] == [fica_id]
    for coluna in unir_empresas._colunas_ligadas():
        assert not db.query(coluna).filter(coluna == sai_id).count(), coluna
    assert db.query(Deal).filter(Deal.lead_id == fica_id).count() == 2
    for modelo in (EmailMessage, CreditEntry, AuditLog, Job):
        assert db.query(modelo).filter(modelo.lead_id == fica_id).count() == 2
    assert db.query(Quote).count() == 2 and db.query(Contact).count() == 2
    assert db.query(Conversation).filter(Conversation.lead_id == fica_id).count() == 2
    assert db.query(DecisionMaker).filter(DecisionMaker.is_primary.is_(True)).count() == 1
    assert {j.payload["lead_id"] for j in db.query(Job)} == {fica_id}
    assert {n.link for n in db.query(Notification)} == {f"lead-{fica_id}"}

    e = db.get(Lead, fica_id)
    assert (e.company_name, e.domain, e.mx_provider, e.sector, e.tier, e.stage) == (
        "Sol", "sol.com.br", "Google", "Pães", 1, "contatado")
    assert e.relationship == RELATIONSHIP_DO_NOT_CONTACT
    assert e.custom == {"1": "fica", "2": "só dela"}
    assert [t.name for t in e.tags] == ["Comum", "Dela"] and db.query(lead_tags).count() == 2
    assert cartoes.cnpj_da_ficha(db, e) == (CNPJ, "vinculo") and db.query(Company).count() == 1
    # Dois roteiros ao mesmo tempo dariam duas ligações para a mesma empresa.
    assert db.get(Activity, aberta.id).completed_at is not None
    assert any("Sol Ltda foi unida" in (a.notes or "") for a in db.query(Activity))


def test_unir_avisa_cnpj_e_site_diferentes_e_guarda_o_de_quem_fica(db, org, como):
    a, b = _empresa(db, "A", dominio="a.com.br"), _empresa(db, "B", dominio="b.com.br")
    cartoes.ligar(db, a, CNPJ)
    cartoes.ligar(db, b, OUTRO_CNPJ)
    avisos = como(ANA).get(f"{URL}/{a.id}/merge/{b.id}").json()["warnings"]
    assert len(avisos) == 2 and cartoes.formatar(OUTRO_CNPJ) in avisos[0]
    assert como(ANA).post(f"{URL}/{a.id}/merge", json={"source_id": b.id}).status_code == 200
    db.expire_all()
    assert cartoes.cnpj_da_ficha(db, a)[0] == CNPJ and a.domain == "a.com.br"
    assert db.query(Company).count() == 1


def test_unir_so_administrador_e_so_da_mesma_equipe(db, org, como):
    a, b, fora = _empresa(db, "A"), _empresa(db, "B"), _empresa(db, "Fora", CAIO)
    casos = [(BIA, a, b, 403), (ANA, a, fora, 404), (ANA, fora, a, 404), (ANA, a, a, 422)]
    for quem, fica, sai, status in casos:
        assert como(quem).get(f"{URL}/{fica.id}/merge/{sai.id}").status_code == status
        r = como(quem).post(f"{URL}/{fica.id}/merge", json={"source_id": sai.id})
        assert r.status_code == status
    assert db.query(Lead).count() == 3


def test_falha_no_meio_da_uniao_nao_muda_nada(db, org, como, monkeypatch):
    a, b = _empresa(db, "A"), _cheia(db, org, "B")
    a_id, b_id = a.id, b.id

    def quebra(*_):
        raise RuntimeError("caiu")
    monkeypatch.setattr(unir_empresas, "_um_principal", quebra)
    with pytest.raises(RuntimeError):
        como(ANA).post(f"{URL}/{a_id}/merge", json={"source_id": b_id})
    db.rollback()
    assert db.query(Lead).count() == 2
    assert db.query(Deal).filter(Deal.lead_id == b_id).count() == 1


def test_desfazer_a_importacao_nao_apaga_a_empresa_que_recebeu_outra(db, org, como):
    a, b = _empresa(db, "A"), _empresa(db, "B")
    lote = ImportBatch(id="lote-1", user_id=ANA, status="committed", columns=[])
    db.add(lote)
    a.import_batch_id = b.import_batch_id = lote.id
    db.flush()
    historico.guardar_criados(lote, db.get(Member, ANA), "company", {"company": [a, b]})
    db.commit()
    a_id, b_id = a.id, b.id
    assert historico.analisar(db, lote)["remove"]["company"] == [a_id, b_id]
    assert como(ANA).post(f"{URL}/{a_id}/merge", json={"source_id": b_id}).status_code == 200
    analise = historico.analisar(db, db.get(ImportBatch, "lote-1"))
    assert (analise["remove"]["company"], analise["missing"]) == ([], 1)


def test_toda_tabela_que_aponta_para_empresa_entra_na_uniao():
    tabelas = {c.table.name for c in unir_empresas._colunas_ligadas()}
    assert {"deals", "contacts", "activities", "conversations", "decision_makers", "audit_logs",
            "jobs", "credit_entries", EmailMessage.__tablename__} <= tabelas


# ── Filtros salvos e avançados ───────────────────────────────────────────────
def _definicao(campo, op, valor=None):
    return {"groups": [{"conditions": [{"field": campo, "op": op, "value": valor}]}]}


def test_filtro_avancado_de_empresa(db, org, como):
    t = _etiqueta(db, org)
    multi = _campo(db, org, "multi", options=["Café", "Pão"])
    a = _empresa(db, "Sol", sector="Padaria", owner_id=BIA, custom={str(multi.id): ["Café", "Pão"]},
                 employee_count={"exact": 30}, phone="+55 11 3333-4444", tier=1)
    b = _empresa(db, "Lua", sector="Mercado", custom={str(multi.id): ["Pão"]},
                 employee_count={"min": 100})
    a.tags = [t]
    _negocio(db, org, b)
    _empresa(db, "Fora", CAIO, sector="Padaria")
    chave = f"custom:{multi.id}"
    for campo, op, valor, espera in (
            ("name", "contains", "sól", ["Sol"]), ("sector", "eq", "padaria", ["Sol"]),
            ("owner", "eq", BIA, ["Sol"]), ("owner", "eq", "me", ["Lua"]),
            ("tag", "eq", t.id, ["Sol"]), ("tag", "empty", None, ["Lua"]),
            ("tier", "eq", "1", ["Sol"]), ("tier", "empty", None, ["Lua"]),
            ("employees", "gt", 50, ["Lua"]), ("open_deal", "eq", True, ["Lua"]),
            ("phone", "contains", "1133334444", ["Sol"]), ("stage", "eq", "novo", ["Lua", "Sol"]),
            (chave, "eq", "Café", ["Sol"]), (chave, "neq", "Café", ["Lua"]),
            (chave, "eq", "Pão", ["Lua", "Sol"])):
        r = como(ANA).post("/api/filters", json={
            "entity": "company", "name": f"{campo} {op} {valor}",
            "definition": _definicao(campo, op, valor)})
        assert r.status_code == 201, (campo, op, r.text)
        assert _nomes(como(ANA), filter_id=r.json()["id"]) == espera, (campo, op, valor)
        como(ANA).delete(f"/api/filters/{r.json()['id']}")
    campos = como(ANA).get("/api/filters/fields", params={"entity": "company"}).json()["fields"]
    do_multi = next(c for c in campos if c["key"] == chave)
    assert do_multi["type"] == "choice" and do_multi["operators"][0]["label"] == "tem marcada"

    multi.active = False
    db.commit()
    r = como(ANA).get(URL, params={"filter": json.dumps(_definicao(chave, "eq", "Café"))}).json()
    assert r["total"] == 0 and r["filter_warnings"]
    assert como(ANA).get(URL, params={"filter": "{"}).status_code == 422


def test_filtro_salvo_de_uma_entidade_nao_serve_em_outra(db, org, como):
    r = como(ANA).post("/api/filters", json={"entity": "company", "name": "X",
                                             "definition": _definicao("name", "eq", "Sol")})
    assert como(ANA).get("/api/contacts", params={"filter_id": r.json()["id"]}).status_code == 404
    assert como(CAIO).get(URL, params={"filter_id": r.json()["id"]}).status_code == 404


def test_busca_da_base_salva_como_objeto_simples(db, org, como):
    busca = {"uf": ["PR", "SC"], "cnae": "1091102", "com_telefone": True, "capital_min": 1000,
             "porte": None}
    r = como(ANA).post("/api/filters", json={"entity": "search", "name": "Padarias do Sul",
                                             "definition": busca, "shared": True})
    assert r.status_code == 201, r.text
    salvo = r.json()
    assert salvo["definition"] == busca and salvo["warnings"] == []
    lista = como(BIA).get("/api/filters", params={"entity": "search"}).json()["filters"]
    assert [f["name"] for f in lista] == ["Padarias do Sul"]
    r = como(ANA).patch(f"/api/filters/{salvo['id']}", json={"definition": {"uf": ["SP"]}})
    assert r.json()["definition"] == {"uf": ["SP"]}
    assert como(BIA).patch(f"/api/filters/{salvo['id']}", json={"name": "Y"}).status_code == 403
    assert como(ANA).get(URL, params={"filter_id": salvo["id"]}).status_code == 404
    assert como(ANA).get("/api/filters/fields", params={"entity": "search"}).status_code == 422


@pytest.mark.parametrize("ruim", [
    None, {}, [], "uf=PR", {"a": {"b": 1}}, {"a": [[1]]}, {"a": [None]}, {"a b": 1}, {"": 1},
    {"a": "x\0"}, {"a": "x" * 5000}, {f"k{i}": 1 for i in range(41)}, {"a": [1] * 201}])
def test_busca_grande_ou_complicada_e_recusada(db, org, como, ruim):
    r = como(ANA).post("/api/filters", json={"entity": "search", "name": "X", "definition": ruim})
    assert r.status_code == 422, r.text
    assert db.query(SavedFilter).count() == 0


# ── Planilha e consultas ─────────────────────────────────────────────────────
def test_exporta_responsavel_etiquetas_e_campos(db, org, como):
    texto, multi = _campo(db, org, "longtext", "Resumo"), _campo(
        db, org, "multi", "Canais", options=["Loja", "Site"])
    e = _empresa(db, owner_id=BIA, custom={str(texto.id): "=1+1\n\x01fim",
                                           str(multi.id): ["Loja", "Site"]})
    e.tags = [_etiqueta(db, org, "A"), _etiqueta(db, org, "B")]
    db.commit()
    r = como(ANA).post(f"{URL}/export", json={"ids": [e.id]})
    folha = load_workbook(io.BytesIO(r.content)).active
    titulos, linha = ([c.value for c in x] for x in folha.iter_rows(max_row=2))
    assert titulos[0] == "Empresa" and titulos[-4:] == [
        "Responsável", "Etiquetas", "Resumo", "Canais"]
    assert linha[-4:] == ["Bia", "A, B", "'=1+1\nfim", "Loja; Site"]


def test_consultas_nao_crescem_com_as_empresas(db, org, como):
    etiqueta = _etiqueta(db, org)
    _campo(db, org, "text")

    def cria(n):
        for i in range(n):
            nova = _empresa(db, f"E{i}-{n}")
            nova.tags = [etiqueta]
        db.commit()

    def conta(fazer):
        consultas = []

        def anota(conn, cursor, sql, *resto):
            consultas.append(sql)
        db.expunge_all()
        event.listen(db.get_bind(), "before_cursor_execute", anota)
        try:
            assert fazer().status_code == 200
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", anota)
        return len(consultas)

    def em_massa():
        ids = [i for (i,) in db.query(Lead.id)]
        return como(ANA).post(f"{URL}/bulk", json={"ids": ids, "action": "add_tags",
                                                   "tag_ids": [etiqueta_id]})
    etiqueta_id = etiqueta.id
    rotas = [lambda: como(ANA).get(URL), lambda: como(ANA).get(f"{URL}/options"),
             lambda: como(ANA).post(f"{URL}/export", json={}), em_massa,
             lambda: como(ANA).get(f"{URL}/duplicates", params={"name": "E1"})]
    cria(2)
    como(ANA).get(URL)
    antes = [conta(f) for f in rotas]
    etiqueta = db.get(Tag, etiqueta_id)
    cria(12)
    assert [conta(f) for f in rotas] == antes
