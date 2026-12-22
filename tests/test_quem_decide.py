"""Quem decide na empresa, WhatsApp só em celular da pessoa e contato pago por conta."""
from types import SimpleNamespace

import pytest

from models.database import Company, Contact, DecisionMaker, Lead, Person, Reveal
from services import quem_decide
from services.cadence import acao_de
from services.people import optout
from services.whatsapp_decisor import marcar_telefone_geral
from tests.test_api import _Session, clean_db, client  # noqa: F401
from tests.test_extension import ext_client  # noqa: F401

CELULAR, GERAL = "+55 41 98888-7777", "+55 41 3333-4444"


@pytest.fixture
def db(client):  # noqa: F811
    with _Session() as sessao:
        yield sessao


def _empresa(db, *decisores, socios=None):
    lead = Lead(user_id="user-a", raw_input_domain="sol.com.br", domain="sol.com.br",
                company_name="Sol", phone=GERAL)
    db.add(lead)
    lead.decision_makers = list(decisores)
    if socios:
        db.add(Company(domain="sol.com.br", cnpj_data={"qsa": socios}))
    db.commit()
    return lead


def _pessoa(nome, cargo, **campos):
    return DecisionMaker(name=nome, title_found=cargo, **campos)


@pytest.mark.parametrize("maior, menor", [
    ("CEO", "Sócio"), ("Diretor-Presidente", "Diretor Comercial"),
    ("Sócio-Administrador", "Gerente de TI"), ("Diretora Financeira", "Assistente do CEO"),
    ("CEO", "Vice-presidente"), ("Fundadora", "Diretor de Vendas"),
])
def test_ordem_dos_cargos(maior, menor):
    assert quem_decide.nivel(maior) < quem_decide.nivel(menor)


def test_ficha_destaca_o_ceo_e_respeita_a_escolha_da_equipe(db):
    lead = _empresa(db, _pessoa("Gil", "Gerente", phone=CELULAR), _pessoa("Ana", "CEO"))
    assert quem_decide.da_ficha(db, lead)["pessoa"]["name"] == "Ana"
    lead.decision_makers[0].is_primary = True
    db.commit()
    assert quem_decide.da_ficha(db, lead)["pessoa"]["name"] == "Gil"


def test_sem_chefe_conhecido_usa_o_socio_da_receita(db):
    lead = _empresa(db, _pessoa("Gil", "Analista"), socios=[
        {"nome": "MARIA SOUZA", "qualificacao": "Sócio-Administrador", "pessoa_fisica": True}])
    saida = quem_decide.da_ficha(db, lead)
    assert saida["pessoa"] is None and saida["socio"]["name"] == "Maria Souza"


@pytest.mark.parametrize("telefone, resposta, tem_botao", [
    (CELULAR, None, True), (CELULAR, True, True), (CELULAR, False, False),
    (GERAL, None, False), ("+55 41 3555-1000", None, False), (None, None, False),
])
def test_agenda_so_oferece_whatsapp_em_celular_da_pessoa(db, telefone, resposta, tem_botao):
    pessoa = _pessoa("Ana", "CEO", phone=telefone, whatsapp=resposta)
    lead = _empresa(db, pessoa)
    marcar_telefone_geral(db, lead, [pessoa])
    acao = acao_de(SimpleNamespace(step="aquec_whatsapp", notes=None), lead, pessoa)
    assert bool(acao["whatsapp_url"]) is tem_botao


def test_trocar_o_telefone_do_contato_apaga_a_resposta():
    contato = Contact(name="Ana", phone_e164="+5541988887777", whatsapp=False)
    contato.phone_e164 = "+5541977776666"
    assert contato.whatsapp is None


def _pago(quem):
    with _Session() as db:
        pessoa = Person(full_name="Ana Sol", dedupe_key="ana", company_domain="sol.com.br")
        db.add(pessoa)
        db.flush()
        db.add(Reveal(user_id=quem, person_id=pessoa.id, provider_chain=["lusha"], contacts={
            "emails": [{"email": "ana@sol.com.br", "status": "valid", "confidence": 95}],
            "phones": [{"e164": "+5541988887777", "formatted": CELULAR, "type": "mobile",
                        "confidence": 95}]}))
        db.commit()
        return pessoa.id


def _salvo(ext_client, pessoa_id):  # noqa: F811
    resposta = ext_client.post("/api/extension/save", json={"person_id": pessoa_id})
    assert resposta.status_code == 200, resposta.text
    with _Session() as db:
        d = db.get(DecisionMaker, resposta.json()["decision_maker_id"])
        return d.phone, d.probable_emails


def test_extensao_nao_entrega_contato_pago_por_outra_conta(ext_client):  # noqa: F811
    assert _salvo(ext_client, _pago("outra-conta")) == (None, [])


def test_extensao_salva_o_contato_que_a_propria_pessoa_pagou(ext_client):  # noqa: F811
    telefone, emails = _salvo(ext_client, _pago(_quem_sou(ext_client)))
    assert telefone == CELULAR and emails[0]["email"] == "ana@sol.com.br"


def _quem_sou(ext_client):  # noqa: F811
    pessoa = ext_client.post("/api/extension/resolve", json={
        "linkedin_slug": "teste-eu", "full_name": "Teste Eu", "company_domain": "acme.com"}).json()
    ext_client.post("/api/extension/save", json={"person_id": pessoa["person_id"]})
    with _Session() as db:
        return db.query(Lead.user_id).first()[0]


def test_remocao_lgpd_apaga_o_contato_pago(db):
    _pago("user-a")
    assert optout.purge(db, "email", "ana@sol.com.br") >= 1
    db.commit()
    assert db.query(Reveal).one().contacts is None
