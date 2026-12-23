"""Contatos: o caminho inteiro, as recusas, o duplicado e o isolamento entre contas."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Base, Contact, Lead, Member, get_db
from services.people import optout
from services.contatos import validar_cpf, validar_email, validar_telefone

ANA = "ana-111"
BIA = "bia-222"
CPF = "529.982.247-25"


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
    """Cliente HTTP que troca de usuário a cada chamada: como(ANA).get(...)."""
    antes = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _lead(db, user_id):
    lead = Lead(user_id=user_id, raw_input_domain="acme.com.br", domain="acme.com.br",
                company_name="Acme", status="enriched")
    db.add(lead)
    db.commit()
    return lead.id


def _criar(cliente, **campos):
    resp = cliente.post("/api/contacts", json={"name": "Carla Souza", **campos})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _nomes(cliente, filtro=""):
    return [c["name"] for c in cliente.get(f"/api/contacts?{filtro}").json()["contacts"]]


def _colega(db, user_id=BIA):
    db.add(Member(user_id=user_id, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()


# ── Validação ────────────────────────────────────────────────────────────────
def test_cpf_email_e_telefone_validos_sao_normalizados():
    assert validar_cpf(CPF) == "52998224725"
    assert validar_email(" Carla.Souza@Acme.COM.BR ") == "carla.souza@acme.com.br"
    assert validar_telefone("(11) 98888-7777") == "+5511988887777"
    assert validar_telefone("+1 415 555 2671") == "+14155552671"


@pytest.mark.parametrize("validar,valor", [
    (validar_cpf, "529.982.247-24"), (validar_cpf, "529.982.247-35"),
    (validar_cpf, "111.111.111-11"), (validar_cpf, "1234567890"),
    (validar_cpf, "a52998224725"),
    (validar_email, "carla"), (validar_email, "carla@acme"), (validar_email, "a..b@acme.com"),
    (validar_email, "carla @acme.com"), (validar_email, "carla@-acme.com"),
    (validar_telefone, "abc"), (validar_telefone, "98888-7777"), (validar_telefone, "123"),
])
def test_valores_recusados(validar, valor):
    with pytest.raises(ValueError):
        validar(valor)


@pytest.mark.parametrize("corpo", [
    {}, {"name": "   "}, {"name": "x" * 201}, {"name": "x", "email": "sem-arroba"},
    {"name": "x", "phone": "123"}, {"name": "x", "cpf": "123.456.789-00"},
    {"name": "x", "legal_basis": "outra"}, {"name": "x", "source": " "},
    {"name": "x", "job_title": "y" * 121}, {"name": "x", "lead_id": 9999},
])
def test_entrada_invalida(como, db, corpo):
    assert como(ANA).post("/api/contacts", json=corpo).status_code == 422
    assert db.query(Contact).count() == 0


# ── Caminho inteiro ──────────────────────────────────────────────────────────
def test_cadastra_edita_descadastra_e_apaga(como, db):
    ana = como(ANA)
    lead = _lead(db, ANA)
    pessoa = _criar(ana, email="Carla@Acme.com.br", phone="11 98888-7777", cpf=CPF,
                    job_title=" Diretora  comercial ", lead_id=lead)
    assert (pessoa["email"], pessoa["phone"], pessoa["cpf"], pessoa["job_title"]) == (
        "carla@acme.com.br", "+5511988887777", "52998224725", "Diretora comercial")
    assert (pessoa["source"], pessoa["legal_basis"], pessoa["opted_out_at"]) == (
        "manual", "legitimate_interest", None)
    assert pessoa["lead"] == {"id": lead, "name": "Acme", "domain": "acme.com.br"}

    url = f"/api/contacts/{pessoa['id']}"
    assert ana.get(url).json()["can_edit"] is True
    mudada = ana.patch(url, json={"name": "Carla S.", "phone": "", "cpf": None,
                                  "source": None, "legal_basis": "consent"}).json()
    assert (mudada["name"], mudada["phone"], mudada["cpf"]) == ("Carla S.", None, None)
    assert (mudada["email"], mudada["source"], mudada["legal_basis"]) == (
        "carla@acme.com.br", "manual", "consent")
    assert ana.patch(url, json={"email": "errado"}).status_code == 422
    assert ana.patch(url, json={"lead_id": 9999}).status_code == 422
    assert ana.patch(url, json={"lead_id": None}).json()["lead"] is None

    saiu = ana.post(f"{url}/opt-out").json()["opted_out_at"]
    assert saiu and ana.post(f"{url}/opt-out").json()["opted_out_at"] == saiu
    assert _nomes(ana, "opted_out=true") == ["Carla S."]
    assert _nomes(ana, "opted_out=false") == []
    assert ana.delete(f"{url}/opt-out").json()["opted_out_at"] is None

    assert ana.delete(url).status_code == 204
    assert ana.get(url).status_code == 404
    assert db.query(Contact).count() == 0


def test_busca_filtros_e_paginas(como, db):
    ana = como(ANA)
    lead = _lead(db, ANA)
    _criar(ana, name="bruno", phone="21 97777-6666", cpf=CPF)
    _criar(ana, name="Alice", email="alice@acme.com.br", lead_id=lead)
    _criar(ana, name="Carla 100%", job_title="Compras")
    assert _nomes(ana) == ["Alice", "bruno", "Carla 100%"]
    assert _nomes(ana, "q=ACME") == ["Alice"]
    assert _nomes(ana, "q=compras") == ["Carla 100%"]
    assert _nomes(ana, "q=97777-6666") == ["bruno"]
    assert _nomes(ana, "q=529.982") == ["bruno"]
    assert _nomes(ana, "q=%25") == ["Carla 100%"]
    assert _nomes(ana, f"lead_id={lead}") == ["Alice"]
    pagina = ana.get("/api/contacts?per_page=2&page=2").json()
    assert (pagina["total"], pagina["page"], pagina["per_page"]) == (3, 2, 2)
    assert [c["name"] for c in pagina["contacts"]] == ["Carla 100%"]
    assert ana.get("/api/contacts?per_page=101").status_code == 422
    assert ana.get("/api/contacts?page=0").status_code == 422


# ── Duplicado ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("igual", [
    {"name": "JOSE  da silva"}, {"name": "x", "email": "JOSE@acme.com.br"},
    {"name": "x", "phone": "+55 (11) 98888-7777"}, {"name": "x", "cpf": "52998224725"},
])
def test_avisa_duplicado_e_deixa_confirmar(como, igual):
    ana = como(ANA)
    primeiro = _criar(ana, name="José da Silva", email="jose@acme.com.br",
                      phone="11988887777", cpf=CPF)
    aviso = ana.post("/api/contacts", json=igual)
    assert aviso.status_code == 409, aviso.text
    detalhe = aviso.json()["detail"]
    assert detalhe["message"]
    assert detalhe["duplicate"] == {"id": primeiro["id"], "name": "José da Silva"}
    assert ana.post("/api/contacts",
                    json={**igual, "allow_duplicate": True}).status_code == 201


def test_pessoas_diferentes_nao_avisam(como):
    ana = como(ANA)
    _criar(ana, email="a@acme.com.br")
    _criar(ana, name="Outra Pessoa", email="b@acme.com.br")
    _criar(como(BIA), email="a@acme.com.br")


# ── Contas e papéis ──────────────────────────────────────────────────────────
def test_uma_conta_nao_alcanca_a_pessoa_da_outra(como, db):
    lead_ana = _lead(db, ANA)
    url = f"/api/contacts/{_criar(como(ANA))['id']}"

    bia = como(BIA)
    assert _nomes(bia) == []
    assert bia.get(url).status_code == 404
    assert bia.patch(url, json={"name": "x"}).status_code == 404
    assert bia.delete(url).status_code == 404
    assert bia.post(f"{url}/opt-out").status_code == 404
    assert bia.delete(f"{url}/opt-out").status_code == 404
    assert bia.post("/api/contacts", json={"name": "x", "lead_id": lead_ana}).status_code == 422
    assert como(ANA).get(url).json()["name"] == "Carla Souza"


def test_vendedor_ve_mas_nao_altera_pessoa_do_colega(como, db):
    da_ana = f"/api/contacts/{_criar(como(ANA))['id']}"
    _colega(db)
    bia = como(BIA)
    assert bia.get(da_ana).json()["can_edit"] is False
    assert bia.patch(da_ana, json={"name": "x"}).status_code == 403
    assert bia.delete(da_ana).status_code == 403
    assert bia.post(f"{da_ana}/opt-out").status_code == 200
    assert bia.delete(f"{da_ana}/opt-out").status_code == 403

    da_bia = f"/api/contacts/{_criar(bia, name='Da Bia')['id']}"
    assert como(ANA).patch(da_bia, json={"name": "Revisada"}).status_code == 200
    assert como(BIA).delete(da_bia).status_code == 204


# ── Pessoa no negócio ────────────────────────────────────────────────────────
def test_pessoa_no_negocio(como, db):
    ana = como(ANA)
    pessoa = _criar(ana, email="carla@acme.com.br", phone="11988887777")
    resumo = {"id": pessoa["id"], "name": "Carla Souza", "email": "carla@acme.com.br",
              "phone": "+5511988887777", "whatsapp": None, "hidden": False}
    negocio = ana.post("/api/deals", json={"title": "Site", "contact_id": pessoa["id"]}).json()
    assert negocio["contact"] == resumo
    url = f"/api/deals/{negocio['id']}"
    assert ana.get("/api/deals").json()["deals"][0]["contact"] == resumo

    assert ana.patch(url, json={"title": "Site 2"}).json()["contact"] == resumo
    assert ana.patch(url, json={"contact_id": None}).json()["contact"] is None
    assert ana.patch(url, json={"contact_id": pessoa["id"]}).json()["contact"] == resumo
    evento = ana.get(url).json()["events"][0]
    assert evento["detail"] == {"contact_id": [None, pessoa["id"]]}

    assert ana.delete(f"/api/contacts/{pessoa['id']}").status_code == 204
    assert ana.get(url).json()["contact"] is None


def test_negocio_recusa_pessoa_de_outra_conta_ou_inexistente(como):
    alheia = _criar(como(BIA))["id"]
    ana = como(ANA)
    url = f"/api/deals/{ana.post('/api/deals', json={'title': 'Site'}).json()['id']}"
    for contact_id in (alheia, 9999):
        corpo = {"title": "Outro", "contact_id": contact_id}
        assert ana.post("/api/deals", json=corpo).status_code == 422
        assert ana.patch(url, json={"contact_id": contact_id}).status_code == 422
    assert ana.get(url).json()["contact"] is None


# ── LGPD ─────────────────────────────────────────────────────────────────────
def test_pedido_de_remocao_confirmado_alcanca_o_cadastro(como, db):
    ana = como(ANA)
    url = f"/api/contacts/{_criar(ana, email='carla@acme.com.br', phone='11988887777')['id']}"
    optout.confirm_request(db, optout.create_request(
        db, "phone", "+5511988887777", "estranho@x.com"))
    db.commit()
    assert ana.get(url).json()["phone"] == "+5511988887777"

    token = optout.create_request(db, "email", "carla@acme.com.br", "carla@acme.com.br")
    optout.confirm_request(db, token)
    db.commit()
    pessoa = ana.get(url).json()
    assert pessoa["email"] is None and pessoa["opted_out_at"]
    assert ana.post("/api/contacts", json={
        "name": "Outra", "email": "Carla@acme.com.br"}).status_code == 422
    assert ana.patch(url, json={"email": "carla@acme.com.br"}).status_code == 422


def test_ficha_lista_os_negocios(como):
    ana = como(ANA)
    pessoa = _criar(ana)["id"]
    negocio = ana.post("/api/deals", json={"title": "Site", "contact_id": pessoa}).json()
    assert [n["id"] for n in ana.get(f"/api/contacts/{pessoa}").json()["deals"]] == [negocio["id"]]
