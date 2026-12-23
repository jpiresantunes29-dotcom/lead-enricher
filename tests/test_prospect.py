"""Encontrar clientes: busca na base de empresas, ficha, salvar no CRM, planilha e listas."""
import hashlib
import io
import re
import shutil
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import (
    Base, Company, CompanyListItem, Deal, Lead, Member, Pipeline, Role, Stage,
    get_db,
)
from routers import prospect
from services import base_empresas as base
from services.people import optout

duckdb = pytest.importorskip("duckdb")

ANA, BIA = "ana-111", "bia-222"
API = "/api/prospect"
RAIZ = Path(__file__).resolve().parent.parent
SEGREDOS = {"BASE_EMPRESAS_CONTA": "contafalsa", "BASE_EMPRESAS_CHAVE": "CHAVEFALSA",
            "BASE_EMPRESAS_SEGREDO": "segredo+falso/123"}


def _dv(doze: str) -> str:
    def digito(parte):
        pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2][-len(parte):]
        resto = sum(int(c) * p for c, p in zip(parte, pesos)) % 11
        return "0" if resto < 2 else str(11 - resto)
    um = digito(doze)
    return doze + um + digito(doze + um)


ACME = _dv("112223330001")
ACME_FILIAL = _dv("112223330002")
MEI_ANTIGO = _dv("223334440001")
MEI_NOVO = _dv("334445550001")
CONTADOR = _dv("445556660001")
SOLAR = _dv("555666770001")
FORA = _dv("998887770001")

COLUNAS = ("cnpj raiz matriz razao fantasia abertura porte natureza capital simples mei cnae "
           "cnaes_secundarios logradouro numero complemento bairro cep uf cidade telefone telefone2 "
           "email").split()


def _empresa(cnpj, razao, **mais):
    linha = dict(cnpj=cnpj, raiz=cnpj[:8], matriz=cnpj[8:12] == "0001", razao=razao, fantasia=None,
                 abertura=date(2015, 5, 1), porte="01", natureza="2062", capital=1000.0,
                 simples=True, mei=False, cnae="6201501", cnaes_secundarios=None,
                 logradouro="RUA DAS FLORES", numero="10", complemento=None, bairro="CENTRO",
                 cep="80000000", uf="PR", cidade="CURITIBA", telefone=None, telefone2=None,
                 email=None)
    return [{**linha, **mais}[c] for c in COLUNAS]


EMPRESAS = [
    _empresa(ACME, "ACME TECNOLOGIA LTDA", fantasia="ACME", porte="05", capital=500000.5,
             cnaes_secundarios="6202300,4721102", telefone="4132654000",
             email="contato@acme.com.br"),
    _empresa(ACME_FILIAL, "ACME TECNOLOGIA LTDA", cidade="SAO JOSE DOS PINHAIS", capital=500000.5,
             email="filial@acme.com.br", porte="05", abertura=date(2020, 1, 2)),
    _empresa(MEI_ANTIGO, "JOAO DA SILVA 52998224725", mei=True, cnae="4721102", bairro="Água Verde",
             telefone="4188887777", email="52998224725@gmail.com", abertura=date(2024, 3, 4),
             natureza="2135"),
    _empresa(MEI_NOVO, "33.444.555 MARIA SOUZA", mei=True, simples=False, cnae="4721102",
             email="maria@contabilbraga.com.br", porte="01", capital=None, natureza="2135"),
    _empresa(CONTADOR, "PADARIA PAO QUENTE LTDA", fantasia="=PAO QUENTE", cnae="4721102",
             porte="03", capital=20000.0, email="fiscal@contabilbraga.com.br", simples=False),
]
SOCIOS = [
    (ACME[:8], "2", "PEDRO ALVES", "Sócio", date(2016, 1, 1)),
    (ACME[:8], "2", "CARLA LIMA 52998224725", "Sócio-Administrador", date(2015, 5, 1)),
    (ACME[:8], "1", "ALFA PARTICIPACOES LTDA", "Sócio", None),
]


def _gravar(con, caminho, tipos, linhas):
    con.execute(f"CREATE OR REPLACE TABLE t ({tipos})")
    con.executemany(f"INSERT INTO t VALUES ({','.join('?' * len(linhas[0]))})", linhas)
    con.execute(f"COPY t TO '{caminho.as_posix()}' (FORMAT parquet)")


@pytest.fixture(scope="module")
def pasta(tmp_path_factory):
    raiz = tmp_path_factory.mktemp("base") / "2026-12"
    raiz.mkdir()
    con = duckdb.connect()
    tipo = {"matriz": "BOOLEAN", "simples": "BOOLEAN", "mei": "BOOLEAN", "abertura": "DATE",
            "capital": "DOUBLE"}
    tipos = ", ".join(f"{c} {tipo.get(c, 'VARCHAR')}" for c in COLUNAS)
    for uf in base.ESTADOS:
        linhas = EMPRESAS if uf == "PR" else [_empresa(
            SOLAR if uf == "SC" else FORA, "SOLAR LTDA", uf=uf, cidade="JOINVILLE")]
        _gravar(con, raiz / f"empresas-{uf}.parquet", tipos, linhas)
        _gravar(con, raiz / f"socios-{uf}.parquet",
                "raiz VARCHAR, tipo VARCHAR, nome VARCHAR, qualificacao VARCHAR, entrada DATE", SOCIOS)
    _gravar(con, raiz / "cnaes.parquet", "codigo VARCHAR, nome VARCHAR, empresas BIGINT", [
        ("4721102", "Padaria e confeitaria com predominância de revenda", 9),
        ("6201500", "Desenvolvimento de programas de computador sob encomenda", 1),
        ("6201501", "Desenvolvimento de programas de computador sob encomenda", 9),
        ("6202300", "Desenvolvimento e licenciamento de programas customizáveis", 9),
        ("6203100", "Atividade extinta", 0)])
    _gravar(con, raiz / "naturezas.parquet", "codigo VARCHAR, nome VARCHAR",
            [("2062", "Sociedade Empresária Limitada"), ("2135", "Empresário (Individual)")])
    con.close()
    return raiz


@pytest.fixture
def ligada(pasta, monkeypatch):
    monkeypatch.setenv("BASE_EMPRESAS_URL", str(pasta))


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
    app.state.limiter = limiter
    app.include_router(prospect.router)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id=ANA):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente
    return _como


def _buscar(c, **filtros):
    r = c.get(f"{API}/companies", params={"uf": "PR", "per_page": 25, **filtros})
    assert r.status_code == 200, r.text
    return r.json()


def _cnpjs(resposta):
    return {e["cnpj"] for e in resposta["items"]}


def _chave(*cnpjs, uf="PR"):
    return {"companies": [{"uf": uf, "cnpj": c} for c in cnpjs]}


# ── Sem base ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("valor", ["", "http://exemplo.com/base", "/pasta/que/nao/existe"])
def test_sem_base_responde_claro(como, monkeypatch, valor):
    monkeypatch.setenv("BASE_EMPRESAS_URL", valor)
    c = como()
    r = c.get(f"{API}/status")
    motivo = r.json().pop("reason")
    assert r.status_code == 200 and r.json()["available"] is False and "BASE_EMPRESAS_URL" in motivo
    for resposta in (c.get(f"{API}/companies?uf=PR"), c.get(f"{API}/options?uf=PR"),
                     c.get(f"{API}/activities?q=pad"), c.get(f"{API}/companies/PR/{ACME}"),
                     c.post(f"{API}/save", json=_chave(ACME)), c.post(f"{API}/export?uf=PR")):
        assert resposta.status_code == 503
        assert resposta.json()["available"] is False and resposta.json()["detail"]


def test_arquivo_sumido_nao_vira_500(como, monkeypatch, tmp_path):
    monkeypatch.setenv("BASE_EMPRESAS_URL", str(tmp_path))
    assert como().get(f"{API}/status").json()["available"] is False
    r = como().get(f"{API}/companies?uf=PR")
    assert r.status_code == 503 and str(tmp_path) not in r.text


def test_consulta_demorada_e_interrompida(como, ligada, monkeypatch):
    monkeypatch.setattr(base, "PRAZO", 0.2)
    with pytest.raises(base.BaseDemorou):
        base._consultar(base.endereco(), "SELECT count(*) FROM range(10000000000) a, range(1000) b")
    monkeypatch.setattr(base, "contar", lambda *_: (_ for _ in ()).throw(base.BaseDemorou("lenta")))
    assert como().get(f"{API}/companies?uf=PR").status_code == 504


def test_base_remota_prepara_o_httpfs(monkeypatch):
    comandos = []

    class Falsa:
        def execute(self, sql):
            comandos.append(sql)

    vistos = {}
    monkeypatch.setattr(duckdb, "connect", lambda config: vistos.update(config) or Falsa())
    for nome, valor in SEGREDOS.items():
        monkeypatch.setenv(nome, valor)
    base._abrir("r2")
    assert comandos[:2] == ["INSTALL httpfs", "LOAD httpfs"]
    assert comandos[-2:] == [
        "CREATE SECRET base_empresas (TYPE r2, KEY_ID 'CHAVEFALSA', SECRET 'segredo+falso/123', "
        "ACCOUNT_ID 'contafalsa')", "SET lock_configuration = true"]
    assert vistos["threads"] == 2 and vistos["extension_directory"].endswith("/extensoes")
    assert vistos["allow_persistent_secrets"] is False
    for endereco in ("s3://meu-balde/base/2026-12/", "r2://meu-balde/base/2026-12"):
        monkeypatch.setenv("BASE_EMPRESAS_URL", endereco)
        assert base._arquivo(base.endereco(), "PR") == "r2://meu-balde/base/2026-12/empresas-PR.parquet"


def test_endereco_aberto_so_fora_de_producao(como, db, monkeypatch):
    monkeypatch.setenv("BASE_EMPRESAS_URL", "https://base.exemplo.com/2026-12/")
    assert base.endereco() == "https://base.exemplo.com/2026-12"
    monkeypatch.setenv("APP_ENV", "production")
    c = como()
    motivo = c.get(f"{API}/status").json()["reason"]
    assert "aberto na internet" in motivo and "exemplo" not in motivo
    db.get(Member, ANA).role = "seller"
    db.commit()
    assert c.get(f"{API}/status").json() == {"available": False, "reference": None, "total": 0}
    assert "exemplo" not in c.get(f"{API}/companies?uf=PR").text


@pytest.mark.parametrize("nome,valor", [
    ("BASE_EMPRESAS_SEGREDO", ""), ("BASE_EMPRESAS_CHAVE", "x'); DROP"), ("BASE_EMPRESAS_CONTA", "a b")])
def test_credencial_ruim_diz_so_o_nome(como, monkeypatch, nome, valor):
    monkeypatch.setenv("BASE_EMPRESAS_URL", "s3://meu-balde/base")
    for campo, certo in SEGREDOS.items():
        monkeypatch.setenv(campo, certo)
    monkeypatch.setenv(nome, valor)
    motivo = como().get(f"{API}/status").json()["reason"]
    assert nome in motivo and not (valor and valor in motivo) and "falso" not in motivo


def test_credencial_nao_vaza_em_erro_nem_em_log(como, monkeypatch, caplog):
    monkeypatch.setenv("BASE_EMPRESAS_URL", "s3://meu-balde/base")
    for campo, certo in SEGREDOS.items():
        monkeypatch.setenv(campo, certo)

    def falha(_):
        raise duckdb.IOException("erro em SECRET 'segredo+falso/123' KEY_ID 'CHAVEFALSA' contafalsa")
    monkeypatch.setattr(base, "_cursor", falha)
    c = como()
    textos = c.get(f"{API}/status").text + c.get(f"{API}/companies?uf=PR").text + caplog.text
    assert "Base de empresas falhou" in caplog.text
    assert not any(valor in textos for valor in SEGREDOS.values())


# ── Busca ────────────────────────────────────────────────────────────────────
def test_status_e_opcoes(como, ligada):
    c = como()
    assert c.get(f"{API}/status").json() == {
        "available": True, "reference": "12/2026", "total": len(EMPRESAS) + 26}
    o = c.get(f"{API}/options").json()
    assert len(o["states"]) == 27 and o["cities"] == [] == o["districts"]
    o = c.get(f"{API}/options", params={"uf": "pr", "city": "Curitiba"}).json()
    assert o["cities"] == ["CURITIBA", "SAO JOSE DOS PINHAIS"]
    assert o["districts"] == ["AGUA VERDE", "CENTRO"]


def test_atividades_sem_acento_e_por_codigo(como, ligada):
    def codigos(q):
        return [a["code"] for a in como().get(f"{API}/activities", params={"q": q}).json()]
    assert codigos("predominancia PADARIA") == ["4721102"]
    assert codigos("62.0") == ["6201501", "6202300"]
    assert codigos("nada disso") == []


@pytest.mark.parametrize("filtros,esperadas", [
    ({}, {ACME, ACME_FILIAL, MEI_ANTIGO, MEI_NOVO, CONTADOR}),
    ({"city": "São José dos Pinhais"}, {ACME_FILIAL}),
    ({"city": "CURITIBA", "district": "agua verde"}, {MEI_ANTIGO}),
    ({"activity": "62"}, {ACME, ACME_FILIAL}),
    ({"activity": "4721-1/02"}, {MEI_ANTIGO, MEI_NOVO, CONTADOR}),
    ({"activity": "4721102", "secondary": "true"}, {ACME, MEI_ANTIGO, MEI_NOVO, CONTADOR}),
    ({"activity": "4721102,6201501", "mei": "no"}, {ACME, ACME_FILIAL, CONTADOR}),
    ({"size": "03"}, {CONTADOR}),
    ({"size": "03,05"}, {CONTADOR, ACME, ACME_FILIAL}),
    ({"opened_from": "2020-01-02", "opened_to": "2020-12-31"}, {ACME_FILIAL}),
    ({"capital_min": "20000", "capital_max": "500000.49"}, {CONTADOR}),
    ({"mei": "yes"}, {MEI_ANTIGO, MEI_NOVO}),
    ({"simples": "no"}, {MEI_NOVO, CONTADOR}),
    ({"only_headquarters": "true", "activity": "62"}, {ACME}),
    ({"with_phone": "true"}, {ACME, MEI_ANTIGO}),
    ({"with_email": "true", "size": "05"}, {ACME, ACME_FILIAL}),
    ({"q": "pão quente"}, {CONTADOR}),
    ({"q": ACME}, {ACME}),
    ({"q": "11.222.333"}, {ACME, ACME_FILIAL}),
    ({"q": "52998224725"}, set()),
    ({"q": "joao 529"}, set()),
    ({"q": "' OR 1=1 --"}, set()),
])
def test_filtros(como, ligada, filtros, esperadas):
    r = _buscar(como(), **filtros)
    assert _cnpjs(r) == esperadas and r["total"] == len(esperadas)


def test_formato_ordem_e_paginas(como, ligada):
    c = como()
    r = _buscar(c, sort="name")
    assert [e["trade_name"] or e["name"] for e in r["items"]] == [
        "ACME", "ACME TECNOLOGIA LTDA", "JOAO DA SILVA", "MARIA SOUZA", "=PAO QUENTE"]
    assert r["items"][0] == {
        "cnpj": ACME, "name": "ACME TECNOLOGIA LTDA", "trade_name": "ACME", "uf": "PR",
        "activity": {"code": "6201501",
                     "name": "Desenvolvimento de programas de computador sob encomenda"},
        "city": "CURITIBA", "district": "CENTRO", "size": "05", "opened": "2015-05-01",
        "capital": 500000.5, "mei": False, "simples": True, "phone": "4132654000", "phone2": None,
        "email": "contato@acme.com.br", "in_crm": None}
    assert _buscar(c, sort="opened")["items"][0]["cnpj"] == MEI_ANTIGO
    r = _buscar(c, sort="capital")
    assert r["items"][0]["capital"] == 500000.5 and r["items"][-1]["capital"] is None
    assert (r["page"], r["pages"]) == (1, 1)
    assert _buscar(c, page=2)["items"] == []


@pytest.mark.parametrize("parametros", [
    {}, {"uf": "XX"}, {"uf": "PR", "per_page": 30}, {"uf": "PR", "activity": "abc"},
    {"uf": "PR", "size": "09"}, {"uf": "PR", "sort": "cnpj; drop"}, {"uf": "PR", "capital_min": "nan"},
    {"uf": "PR", "opened_from": "2021-01-01", "opened_to": "2020-01-01"},
    {"uf": "PR", "page": 101, "per_page": 100},
])
def test_pedido_invalido(como, ligada, parametros):
    assert como().get(f"{API}/companies", params=parametros).status_code == 422


def test_cpf_nunca_aparece(como, ligada):
    c = como()
    respostas = [c.get(f"{API}/companies?uf=PR").text]
    respostas += [c.get(f"{API}/companies/PR/{n}").text for n in (MEI_ANTIGO, ACME)]
    for texto in respostas:
        assert "52998224725" not in texto and "982247" not in texto


def test_ficha(como, ligada):
    d = como().get(f"{API}/companies/pr/{ACME}").json()
    assert [(s["name"], s["role"], s["since"]) for s in d["partners"]] == [
        ("CARLA LIMA", "Sócio-Administrador", "2015-05-01"), ("PEDRO ALVES", "Sócio", "2016-01-01"),
        ("ALFA PARTICIPACOES LTDA", "Sócio", None)]
    assert d["address"] == {"street": "RUA DAS FLORES", "number": "10", "complement": None,
                            "zip": "80000000"}
    assert [a["code"] for a in d["secondary_activities"]] == ["6202300", "4721102"]
    assert d["legal_nature"] == "Sociedade Empresária Limitada" and d["headquarters"] is True
    assert como().get(f"{API}/companies/PR/{ACME}?city=Curitiba").json() == d
    assert como().get(f"{API}/companies/PR/{ACME}?city=Londrina").json() == d
    assert como().get(f"{API}/companies/PR/{FORA}").status_code == 404
    assert como().get(f"{API}/companies/PR/123").status_code == 422


def test_pedido_de_remocao_esconde_o_contato(como, ligada, db):
    optout.register(db, "email", "contato@acme.com.br")
    optout.register(db, "phone", "+5541988887777")     # a base tem o número sem o nono dígito
    db.commit()
    c = como()
    por_cnpj = {e["cnpj"]: e for e in _buscar(c)["items"]}
    assert por_cnpj[ACME]["email"] is None and por_cnpj[ACME]["phone"] == "4132654000"
    assert por_cnpj[MEI_ANTIGO]["phone"] is None
    c.post(f"{API}/save", json=_chave(ACME, MEI_ANTIGO))
    assert {(e.corporate_email, e.phone) for e in db.query(Lead)} == {
        (None, "(41) 3265-4000"), (None, None)}


# ── Salvar ───────────────────────────────────────────────────────────────────
def test_salvar_cria_da_equipe_e_nao_repete(como, ligada, db):
    c = como()
    r = c.post(f"{API}/save", json=_chave(ACME, MEI_NOVO, CONTADOR, FORA)).json()
    assert [x["cnpj"] for x in r["created"]] == [ACME, MEI_NOVO, CONTADOR]
    assert r["existing"] == [] and r["missing"] == [FORA]
    lead = db.get(Lead, r["created"][0]["lead_id"])
    assert lead.org_id == db.get(Member, ANA).org_id
    assert (lead.company_name, lead.domain, lead.location, lead.phone) == (
        "ACME", "acme.com.br", "Curitiba, PR", "(41) 3265-4000")
    assert [(d.name, d.title_found) for d in lead.decision_makers] == [
        ("Carla Lima", "Sócio-Administrador"), ("Pedro Alves", "Sócio")]
    # O e-mail do contador, comum às duas, não vira site nem junta as empresas.
    assert {e.domain for e in db.query(Lead).filter(Lead.id != lead.id)} == {None}

    r = c.post(f"{API}/save", json=_chave(ACME, MEI_NOVO)).json()
    assert r["created"] == [] and {x["cnpj"] for x in r["existing"]} == {ACME, MEI_NOVO}
    assert db.query(Lead).count() == 3
    assert c.get(f"{API}/companies/PR/{ACME}").json()["in_crm"] == {"lead_id": lead.id, "deal": None}


def test_salvar_reconhece_pelo_site_e_pelo_titular(como, ligada, db):
    c = como()
    c.get(f"{API}/lists")
    org = db.get(Member, ANA).org_id
    db.add_all([
        Lead(user_id=ANA, org_id=org, raw_input_domain="acme.com.br", domain="acme.com.br"),
        Lead(user_id=ANA, org_id=org, raw_input_domain="paoquente.com.br", domain="paoquente.com.br",
             dns_report={"registration": {"owner_cnpj": CONTADOR}})])
    db.commit()
    r = c.post(f"{API}/save", json=_chave(ACME_FILIAL, CONTADOR)).json()
    assert r["created"] == [] and len(r["existing"]) == 2


def test_matriz_e_filial_juntas_viram_uma(como, ligada, db):
    r = como().post(f"{API}/save", json=_chave(ACME, ACME_FILIAL)).json()
    assert len(r["created"]) == 1 and r["existing"] == [
        {"cnpj": ACME_FILIAL, "lead_id": r["created"][0]["lead_id"]}]


def test_no_crm_e_so_da_propria_equipe(como, ligada, db):
    c = como()
    lead_id = c.post(f"{API}/save", json=_chave(ACME)).json()["created"][0]["lead_id"]
    org = db.get(Member, ANA).org_id
    # Toda organização nasce com um funil.
    etapa = (db.query(Stage).join(Pipeline, Pipeline.id == Stage.pipeline_id)
             .filter(Pipeline.org_id == org).order_by(Stage.position).first())
    negocio = Deal(org_id=org, stage_id=etapa.id, title="Projeto",
                   owner_id=ANA, lead_id=lead_id)
    db.add(negocio)
    db.commit()
    achada = next(e for e in _buscar(c)["items"] if e["cnpj"] == ACME)
    assert achada["in_crm"] == {"lead_id": lead_id, "deal": {"id": negocio.id, "title": "Projeto"}}
    assert all(e["in_crm"] is None for e in _buscar(como(BIA))["items"])
    assert len(como(BIA).post(f"{API}/save", json=_chave(ACME)).json()["created"]) == 1


def test_in_crm_nao_consulta_por_linha(como, ligada, db):
    c = como()
    c.post(f"{API}/save", json=_chave(ACME, MEI_ANTIGO, MEI_NOVO, CONTADOR))
    contagem = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda *a: contagem.append(a[2]))
    _buscar(c, activity="6201501")
    uma = len(contagem)
    contagem.clear()
    _buscar(c)
    assert len(contagem) <= uma + 1


def test_papel_sem_permissao(como, ligada, db):
    c = como()
    c.get(f"{API}/lists")
    ana = db.get(Member, ANA)
    papel = Role(org_id=ana.org_id, name="Leitura",
                 permissions={"companies.create": False, "companies.export": False})
    db.add(papel)
    db.flush()
    ana.role, ana.role_id = "seller", papel.id
    db.commit()
    assert c.post(f"{API}/save", json=_chave(ACME)).status_code == 403
    assert c.post(f"{API}/export?uf=PR").status_code == 403
    assert db.query(Lead).count() == 0 and db.query(Company).count() == 0


@pytest.mark.parametrize("corpo", [
    {"companies": []}, {"companies": [{"uf": "PR", "cnpj": "123"}]},
    {"companies": [{"uf": "", "cnpj": ACME}]}, {"companies": [{"uf": "PR", "cnpj": ACME}] * 101}])
def test_salvar_invalido(como, ligada, corpo):
    assert como().post(f"{API}/save", json=corpo).status_code == 422


# ── Planilha ─────────────────────────────────────────────────────────────────
def _linhas(resposta):
    assert resposta.status_code == 200, resposta.text
    aba = load_workbook(io.BytesIO(resposta.content)).active
    return aba.title, list(aba.iter_rows(min_row=2, values_only=True))


def test_exportar_por_filtro_e_marcadas(como, ligada, monkeypatch):
    c = como()
    titulo, linhas = _linhas(c.post(f"{API}/export?uf=PR&size=03&sort=name"))
    assert titulo == "Empresas" and len(linhas) == 1
    assert linhas[0][2] == "'=PAO QUENTE" and linhas[0][7] == "Pequena empresa"
    _, linhas = _linhas(c.post(f"{API}/export", json={"companies": [
        {"uf": "SC", "cnpj": SOLAR}, {"uf": "PR", "cnpj": ACME}]}))
    assert [l[1] for l in linhas] == ["SOLAR LTDA", "ACME TECNOLOGIA LTDA"]
    assert c.post(f"{API}/export").status_code == 422
    assert c.post(f"{API}/export?uf=PR&q=inexistente").status_code == 404
    monkeypatch.setattr(prospect, "MAX_NA_PLANILHA", 2)
    titulo, linhas = _linhas(c.post(f"{API}/export?uf=PR"))
    assert titulo == "2 de 5 empresas" and len(linhas) == 2


# ── Listas ───────────────────────────────────────────────────────────────────
def test_listas(como, ligada, db, monkeypatch):
    c = como()
    lista = c.post(f"{API}/lists", json={"name": " Padarias  boas "}).json()
    assert lista["name"] == "Padarias boas" and lista["count"] == 0
    url = f"{API}/lists/{lista['id']}"
    assert c.post(f"{url}/items", json=_chave(ACME, CONTADOR)).json() == {"added": 2, "count": 2}
    assert c.post(f"{url}/items", json=_chave(ACME)).json() == {"added": 0, "count": 2}
    assert [(l["id"], l["count"]) for l in c.get(f"{API}/lists").json()] == [(lista["id"], 2)]
    c.post(f"{API}/save", json=_chave(ACME))

    monkeypatch.setenv("BASE_EMPRESAS_URL", "")     # a lista abre sem a base
    aberta = c.get(url).json()
    assert aberta["name"] == "Padarias boas" and aberta["items"][0]["in_crm"]["lead_id"]

    assert c.delete(f"{url}/items/{CONTADOR}").status_code == 204
    assert c.delete(f"{url}/items/{CONTADOR}").status_code == 404
    for metodo, caminho in (("get", url), ("delete", url), ("delete", f"{url}/items/{ACME}")):
        assert getattr(como(BIA), metodo)(caminho).status_code == 404
    assert como(BIA).post(f"{url}/items", json=_chave(ACME)).status_code == 404
    assert como(BIA).get(f"{API}/lists").json() == []
    assert como().delete(url).status_code == 204
    assert db.query(CompanyListItem).count() == 0


def test_lista_de_colega_so_admin_exclui(como, ligada, db):
    c = como()
    lista = c.post(f"{API}/lists", json={"name": "Da Ana"}).json()
    como(BIA).get(f"{API}/lists")
    bia = db.get(Member, BIA)
    bia.org_id, bia.role = db.get(Member, ANA).org_id, "seller"
    db.commit()
    assert como(BIA).get(f"{API}/lists").json()[0]["can_delete"] is False
    assert como(BIA).delete(f"{API}/lists/{lista['id']}").status_code == 403


# ── Montagem da base ─────────────────────────────────────────────────────────
def test_raiz_repetida_na_receita_nao_repete_a_empresa(tmp_path, monkeypatch):
    base_cnpj = pytest.importorskip("scripts.base_cnpj")
    monkeypatch.setattr(base_cnpj, "PASTA", tmp_path)
    monkeypatch.setenv("BASE_MEMORIA", "500MB")
    partes = tmp_path / "2026-12" / "partes"
    partes.mkdir(parents=True)
    for nome in base_cnpj.ARQUIVOS:
        (partes / f"{nome}.ok").write_text("0 0")
    con = duckdb.connect()
    _gravar(con, partes / "Estabelecimentos0-000.parquet",
            "raiz VARCHAR, cnpj VARCHAR, matriz BOOLEAN, fantasia VARCHAR, abertura DATE, cnae VARCHAR, "
            "cnaes_secundarios VARCHAR, logradouro VARCHAR, numero VARCHAR, complemento VARCHAR, "
            "bairro VARCHAR, cep VARCHAR, uf VARCHAR, municipio VARCHAR, telefone VARCHAR, "
            "telefone2 VARCHAR, email VARCHAR",
            [(c[:8], c, True, None, date(2020, 1, 1), "4721102", None, None, None, None, None, None,
              uf, "1", None, None, None)
             for c, uf in ((ACME, "PR"), (ACME_FILIAL, "PR"), (SOLAR, "SC"))])
    _gravar(con, partes / "Empresas0-000.parquet",
            "raiz VARCHAR, razao VARCHAR, natureza VARCHAR, porte VARCHAR, capital DOUBLE",
            [(ACME[:8], None, "0000", None, 0.0), (ACME[:8], "ACME LTDA", "2062", "05", 10.0)])
    _gravar(con, partes / "Simples-000.parquet", "raiz VARCHAR, simples BOOLEAN, mei BOOLEAN",
            [(ACME[:8], True, False), (ACME[:8], True, False)])
    _gravar(con, partes / "Socios0-000.parquet", "raiz VARCHAR, tipo VARCHAR, nome VARCHAR, "
            "qualificacao VARCHAR, entrada DATE", [(ACME[:8], "2", "PEDRO ALVES", "49", None)])
    for nome in base_cnpj.PEQUENAS:
        _gravar(con, partes / f"{nome}-000.parquet", "codigo VARCHAR, nome VARCHAR", [("1", "X")])
    con.close()

    base_cnpj.etapa_montar("2026-12")
    final = tmp_path / "2026-12" / "final"
    linhas = duckdb.sql(f"SELECT cnpj, razao, simples FROM '{final.as_posix()}/empresas-PR.parquet' "
                        "ORDER BY cnpj").fetchall()
    assert linhas == [(ACME, "ACME LTDA", True), (ACME_FILIAL, "ACME LTDA", True)]
    assert duckdb.sql(f"SELECT * FROM '{final.as_posix()}/resumo.parquet'").fetchall() == [("2026-12", 3)]


# ── Envio ao R2 ──────────────────────────────────────────────────────────────
def test_assinatura_confere_com_os_exemplos_da_aws():
    """Chaves e assinaturas de exemplo publicadas na documentação do S3."""
    from scripts.base_cnpj import assinar
    comum = dict(corpo=b"", chave="AKIAIOSFODNN7EXAMPLE", regiao="us-east-1",
                 segredo="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", agora=datetime(2013, 5, 24, tzinfo=UTC))
    host = "examplebucket.s3.amazonaws.com"
    _, c = assinar("GET", host, "/test.txt", {}, {"Range": "bytes=0-9"}, **comum)
    assert c["authorization"].endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")
    url, c = assinar("GET", host, "/", {"prefix": "J", "max-keys": 2}, {}, **comum)
    assert url == f"https://{host}/?max-keys=2&prefix=J" and c["authorization"].endswith(
        "Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7")


class R2Falso:
    """Guarda o que chega, como o R2: recibo de parte que não é o md5 e partes por número."""

    def __init__(self):
        self.objetos, self.envios, self.pedidos, self.cair_em = {}, {}, [], None

    def __call__(self, metodo, url, data=b"", headers=None, **_):
        partes = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(partes.query, keep_blank_values=True).items()}
        nome = partes.path
        assert partes.netloc == "contafalsa.r2.cloudflarestorage.com"
        assert headers["x-amz-content-sha256"] == hashlib.sha256(data).hexdigest()
        self.pedidos.append((metodo, nome.rsplit("/", 1)[1], q.get("partNumber")))
        if self.cair_em and self.cair_em == (metodo, q.get("partNumber")):
            return self._r(403, "<Error><Code>AccessDenied</Code></Error>")
        sha = headers.get("x-amz-meta-sha256", "")
        if metodo == "HEAD":
            if nome not in self.objetos:
                return self._r(404)
            corpo, sha = self.objetos[nome]
            return self._r(200, cab={"Content-Length": str(len(corpo)), "x-amz-meta-sha256": sha})
        if "uploads" in q:
            self.envios["env1"] = (sha, {})
            return self._r(200, "<X><UploadId>env1</UploadId></X>")
        if metodo == "PUT" and "partNumber" in q:
            recibo = f"recibo-{len(self.pedidos)}"
            self.envios[q["uploadId"]][1][int(q["partNumber"])] = (recibo, data)
            return self._r(200, cab={"ETag": f'"{recibo}"'})
        if metodo == "PUT":
            self.objetos[nome] = (data, sha)
            return self._r(200, cab={"ETag": '"x"'})
        if q.get("uploadId") not in self.envios:
            return self._r(404, "<Error><Code>NoSuchUpload</Code></Error>")
        sha, guardadas = self.envios[q["uploadId"]]
        if metodo == "GET":
            return self._r(200, "".join(
                f"<Part><PartNumber>{n}</PartNumber><ETag>&quot;{r}&quot;</ETag></Part>"
                for n, (r, _) in guardadas.items()))
        pedidas = re.findall(r"<PartNumber>(\d+)</PartNumber><ETag>&quot;(.*?)&quot;", data.decode())
        assert [r for _, r in pedidas] == [guardadas[int(n)][0] for n, _ in pedidas]
        self.objetos[nome] = (b"".join(guardadas[int(n)][1] for n, _ in pedidas), sha)
        return self._r(200, "<Ok/>")

    @staticmethod
    def _r(status, texto="", cab=None):
        return type("R", (), {"status_code": status, "text": texto, "headers": cab or {}})()


@pytest.fixture
def envio(pasta, tmp_path, monkeypatch):
    base_cnpj = pytest.importorskip("scripts.base_cnpj")
    final = tmp_path / "2026-12" / "final"
    shutil.copytree(pasta, final)
    (final / "resumo.parquet").write_bytes(b"resumo")
    (final / "empresas-SP.parquet").write_bytes(bytes(range(256)) * 10)
    r2 = R2Falso()
    monkeypatch.setattr(base_cnpj, "PASTA", tmp_path)
    monkeypatch.setattr(base_cnpj, "PARTE", 1000)
    monkeypatch.setattr(base_cnpj.requests, "request", r2)
    monkeypatch.setattr(base_cnpj.time, "sleep", lambda _: None)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_: None)
    monkeypatch.setenv("BASE_EMPRESAS_URL", "s3://meu-balde/base/2026-12")
    for nome, valor in SEGREDOS.items():
        monkeypatch.setenv(nome, valor)
    # Só o arquivo de SP passa de uma parte.
    for outro in final.glob("*.parquet"):
        if outro.name != "empresas-SP.parquet":
            outro.write_bytes(outro.name.encode())
    return base_cnpj, r2, final


def test_envia_confere_e_nao_repete(envio, capsys):
    base_cnpj, r2, final = envio
    base_cnpj.etapa_enviar("2026-12")
    assert len(r2.objetos) == 57
    for arquivo in final.glob("*.parquet"):
        assert r2.objetos[f"/meu-balde/base/2026-12/{arquivo.name}"][0] == arquivo.read_bytes()
    assert [p for p in r2.pedidos if p[0] == "PUT"][-1][1] == "resumo.parquet"
    r2.pedidos.clear()
    base_cnpj.etapa_enviar("2026-12")
    assert {p[0] for p in r2.pedidos} == {"HEAD"}
    (final / "empresas-AC.parquet").write_bytes(b"empresas-XX.parquet")     # mesmo tamanho
    base_cnpj.etapa_enviar("2026-12")
    assert [p[1] for p in r2.pedidos if p[0] == "PUT"] == ["empresas-AC.parquet"]
    assert not any(valor in capsys.readouterr().out for valor in SEGREDOS.values())


def test_envio_interrompido_continua_da_parte_que_faltou(envio):
    base_cnpj, r2, final = envio
    r2.cair_em = ("PUT", "3")
    with pytest.raises(SystemExit) as parada:
        base_cnpj.etapa_enviar("2026-12")
    assert "AccessDenied" in str(parada.value) and "falso" not in str(parada.value)
    r2.cair_em = None
    r2.pedidos.clear()
    base_cnpj.etapa_enviar("2026-12")
    assert [p[2] for p in r2.pedidos if p[2]] == ["3"]
    assert r2.objetos["/meu-balde/base/2026-12/empresas-SP.parquet"][0] == bytes(range(256)) * 10


def test_envio_recusa_base_incompleta_e_mes_trocado(envio, monkeypatch):
    base_cnpj, r2, final = envio
    with pytest.raises(SystemExit, match="aponta para 2026-12"):
        base_cnpj.etapa_enviar("2026-11")
    (final / "tmp_empresas-SP.parquet").write_bytes(b"")
    with pytest.raises(SystemExit, match="não está completa"):
        base_cnpj.etapa_enviar("2026-12")
    (final / "tmp_empresas-SP.parquet").unlink()
    (final / "resumo.parquet").unlink()
    with pytest.raises(SystemExit, match="não está completa"):
        base_cnpj.etapa_enviar("2026-12")
    monkeypatch.setenv("BASE_EMPRESAS_SEGREDO", "")
    with pytest.raises(SystemExit, match="Preencha"):
        base_cnpj.etapa_enviar("2026-12")
    assert r2.pedidos == []


# ── Tela ─────────────────────────────────────────────────────────────────────
TELA = r"""
const vm=require('vm'),fs=require('fs'),assert=require('assert');
const no=()=>({innerHTML:'',hidden:false,dataset:{},classList:{toggle(){},contains(){return false;}},setAttribute(){},
  removeAttribute(){},getAttribute(){return null;},focus(){},append(){},remove(){},click(){},querySelector(){return null;},querySelectorAll(){return [];}});
const lista=no(),corpo=no(),el={...no(),querySelector:s=>s.includes('lista')?lista:s.includes('corpo')?corpo:null};
const chamadas=[],avisos=[],aviso={...no(),filhos:[],append(...x){this.filhos.push(...x);}};let resposta;
const ctx={console,URLSearchParams,setTimeout,clearTimeout,URL:{createObjectURL:()=>'blob:',revokeObjectURL(){}},
  addEventListener(){},localStorage:{getItem:()=>null,setItem(){}},
  document:{addEventListener(){},querySelector:()=>aviso,createElement:no,body:no()},
  esc:s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';'),
  _dealErro:(m,a)=>`ERRO ${m} [${a}]`,dealNotice:t=>avisos.push(t),dealMoney:v=>'R$ '+v,parseMoney:v=>Number(v)*100,
  _campoInvalido:(c,m)=>new Error(m),openDealForm:d=>avisos.push('negocio '+d.lead.id),
  funnelApi:async(u,m,b)=>{chamadas.push([u,b]);const r=resposta(u,b);if(r instanceof Error)throw r;return r;},
  authFetch:async(u,o)=>{chamadas.push([u,o.body&&JSON.parse(o.body)]);return resposta(u);}};
ctx.window=ctx;vm.createContext(ctx);
vm.runInContext(fs.readFileSync('static/js/encontrar.js','utf8'),ctx);
const js=c=>vm.runInContext(c,ctx);
ctx.EL=el;js('_encEl=EL');
const linha=(cnpj,x)=>({cnpj,uf:'PR',city:'CURITIBA',name:'<b>'+cnpj,in_crm:null,...x});
const planilha=(total)=>({ok:true,headers:{get:h=>h==='x-total-count'?String(total):null},blob:async()=>({})});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node não instalado")
@pytest.mark.parametrize("caso", [
    # Sem cidade não pede ordem; com cidade, por nome; a escolha da pessoa vale nos dois.
    """js("_encFiltro={...ENC_VAZIO,uf:'PR'}");assert.equal(js("encParametros().has('sort')"),false);
    js("_encFiltro.city='CURITIBA'");assert.equal(js("encParametros().get('sort')"),'name');
    js("_encOrdem='capital';_encFiltro.city=''");assert.equal(js("encParametros().get('sort')"),'capital');""",
    # Marcadas e lista vão no corpo, sem os filtros da busca.
    """js("_encFiltro={...ENC_VAZIO,uf:'PR'}");ctx.A=linha('1');js("_encSel.set('1',A);_encDados={items:[A,{...A,cnpj:'2'}],total:2,pages:1}");
    resposta=()=>planilha(1);await js("ENC_ACAO['exportar-marcadas']()");
    assert.equal(chamadas[0][0],'/api/prospect/export');assert.deepEqual(chamadas[0][1],{companies:[{uf:'PR',cnpj:'1'}]});
    await js("ENC_ACAO['exportar-lista']()");assert.equal(chamadas[1][1].companies.length,2);
    assert(avisos.at(-1).includes('As outras não estão mais'));
    js("_encLista={id:1,name:'<i>'}");ctx.encDesenharLista();
    assert(lista.innerHTML.includes('Exportar lista')&&lista.innerHTML.includes('exportar-marcadas')&&!lista.innerHTML.includes('<i>'));""",
    # Mais de 5.000: avisa que a planilha foi cortada.
    """js("_encFiltro={...ENC_VAZIO,uf:'PR'}");resposta=()=>planilha(8000);await js("ENC_ACAO.exportar()");
    assert(chamadas[0][0].endsWith('/export?uf=PR'));assert(avisos.at(-1).includes('primeiras 5.000 de 8.000 empresas'));""",
    # A ficha leva a cidade.
    """ctx.A=linha('1',{city:'SAO JOSE DOS PINHAIS'});js("_encDados={items:[A],total:1,pages:1}");resposta=()=>new Error('parou');
    const painel={...no(),open:true};el.querySelector=s=>s==='.enc-painel'?painel:null;await ctx.encAbrirFicha('1');
    assert.equal(chamadas[0][0],'/api/prospect/companies/PR/1?city=SAO%20JOSE%20DOS%20PINHAIS');
    assert(painel.innerHTML.includes('Tentar de novo'));""",
    # Busca que falha mostra o texto do servidor e o botão; ação que falha também oferece repetir.
    """js("_encFiltro={...ENC_VAZIO,uf:'PR'}");resposta=()=>Object.assign(new Error('A busca ficou grande demais.'),{status:504});
    await ctx.encBuscar();assert(lista.innerHTML.includes('ERRO A busca ficou grande demais. [encBuscar()]'));
    resposta=()=>({ok:false,status:503,json:async()=>({available:false,detail:'Fora do ar.'})});
    await ctx.encExecutar(no(),{enc:'exportar'});assert.equal(avisos.at(-1),'Fora do ar.');
    assert.equal(aviso.filhos.at(-1).textContent,'Tentar de novo');
    resposta=()=>planilha(1);await aviso.filhos.at(-1).onclick();await new Promise(r=>setTimeout(r,20));assert.equal(avisos.at(-1),'Planilha baixada.');
    aviso.filhos.length=0;resposta=()=>({ok:false,status:422,json:async()=>({detail:'Escolha um estado.'})});
    await ctx.encExecutar(no(),{enc:'exportar'});assert.equal(aviso.filhos.length,0);""",
    # Base desligada: o administrador lê o motivo.
    """resposta=()=>({available:false,reason:'Falta <chave>.'});await ctx.encAbrirAba('empresas');
    assert(corpo.innerHTML.includes('Falta <chave>.')&&corpo.innerHTML.includes("encAbrirAba('empresas')"));""",
    # Criar negócio usa o número que o salvar devolve, sem ler a base outra vez.
    """ctx.A=linha('1');resposta=u=>u.endsWith('/save')?{created:[],existing:[{cnpj:'1',lead_id:7}],missing:[]}:{items:[],total:0,pages:0};
    await js('encCriarNegocio(A)');assert(avisos.includes('negocio 7'));assert(!chamadas.some(c=>c[0].includes('/companies/')));""",
])
def test_tela(caso):
    script = f"{TELA}\n(async()=>{{{caso}}})().catch(e=>{{console.error(e);process.exit(1);}});"
    r = subprocess.run(["node", "-e", script], cwd=RAIZ, capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]


# ── Sujeira da Receita ───────────────────────────────────────────────────────
def test_telefone_digitado_so_para_preencher_nao_aparece():
    from services.base_empresas import _telefone
    assert _telefone("41988887777") and _telefone("4133334444")
    for ruim in ("000000000000", "4199999999", "41999999999", "4133333333", "00", "", None):
        assert _telefone(ruim) is None, ruim


def test_nome_que_e_so_um_sinal_da_lugar_a_razao_social():
    from collections import defaultdict
    from services.base_empresas import item
    linha = defaultdict(lambda: None, cnpj="1", razao="KYRA LTDA", fantasia="'")
    assert item(linha)["trade_name"] is None and item(linha)["name"] == "KYRA LTDA"


def test_atividade_popular_e_sem_codigo_extinto(ligada):
    achadas = [a["code"] for a in base.atividades("softwares")]
    assert achadas == ["6201501", "6202300"]
    assert base.atividades("extinta") == []
