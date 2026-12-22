"""Cartão CNPJ: dígito verificador, consulta guardada, vínculo e criação da empresa."""
from datetime import timedelta

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import Base, Company, Lead, Member, get_db, utcnow
from services import cnpj as cartoes
from services.people import repository as repo
from services.providers import cnpj_receita as receita

ANA = "ana-111"
BIA = "bia-222"
NUM = "11222333000181"
OUTRO = "11444777000161"
ALFA = "12ABC34501DE35"  # exemplo publicado pela Receita/Serpro

BRUTO = {
    "razao_social": "JOAO DA SILVA 12345678901", "nome_fantasia": "ACME",
    "descricao_situacao_cadastral": "ATIVA", "data_situacao_cadastral": "2005-11-03",
    "data_inicio_atividade": "2001-02-03", "natureza_juridica": "Sociedade Limitada",
    "porte": "DEMAIS", "capital_social": 1000, "cnae_fiscal": 6201501,
    "cnae_fiscal_descricao": "Desenvolvimento de software",
    "cnaes_secundarios": [{"codigo": 6202300, "descricao": "Consultoria"},
                          {"codigo": 0, "descricao": ""}],
    "descricao_tipo_de_logradouro": "RUA", "logradouro": "DAS FLORES", "numero": "10",
    "municipio": "CURITIBA", "uf": "PR", "ddd_telefone_1": "4132654000",
    "email": "Contato@Acme.com.br",
    "qsa": [{"nome_socio": "MARIA SOUZA", "qualificacao_socio": "49-Sócio-Administrador",
             "data_entrada_sociedade": "2001-02-03", "cnpj_cpf_do_socio": "12345678901"}],
}


class Resposta:
    def __init__(self, status=200, dados=None):
        self.status_code, self._dados = status, dados

    def json(self):
        return self._dados


@pytest.fixture
def rede(monkeypatch):
    estado = {"status": 200, "dados": BRUTO, "chamadas": 0, "erro": None}

    def get(url, **_):
        estado["chamadas"] += 1
        if estado["erro"]:
            raise estado["erro"]
        return Resposta(estado["status"], estado["dados"])

    monkeypatch.setattr(receita.requests, "get", get)
    return estado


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

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _ficha(db, c, user_id=ANA, **campos):
    c.get("/api/cnpj/lead/999999")  # cria o membro e a organização
    lead = Lead(user_id=user_id, org_id=db.get(Member, user_id).org_id, company_name="Ficha",
                raw_input_domain="ficha.com.br", domain="ficha.com.br", **campos)
    db.add(lead)
    db.commit()
    return lead.id


@pytest.mark.parametrize("entrada,esperado", [
    (NUM, NUM), ("11.222.333/0001-81", NUM), (" 11 222 333 0001 81 ", NUM),
    (ALFA, ALFA), ("12.abc.345/01de-35", ALFA),
    ("11.222.333/0001-80", None), ("12ABC34501DE36", None), ("12ABC34501DEA5", None),
    ("11111111111111", None), ("123", None), ("11222333000181x", None), ("", None),
    ("11.222.333/0001-81" + " " * 20, None),
])
def test_digito_verificador(entrada, esperado):
    assert cartoes.validar(entrada) == esperado


def test_extrai_cnpj_com_letras_so_pontuado():
    assert receita.extract_cnpj("CNPJ 12.ABC.345/01DE-35.") == ALFA
    assert receita.extract_cnpj("codigo 12ABC34501DE35") is None


def test_cartao_organizado_guardado_e_sem_cpf(como, db, rede):
    r = como(ANA).get("/api/cnpj/11.222.333/0001-81")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["razao_social"] == "JOAO DA SILVA ***.456.789-**"
    assert d["socios"] == [{"nome": "MARIA SOUZA", "qualificacao": "Sócio-Administrador",
                            "entrada": "2001-02-03", "documento": "***.456.789-**"}]
    assert d["atividades_secundarias"] == [{"codigo": "6202300", "descricao": "Consultoria"}]
    assert d["telefones"] == ["(41) 3265-4000"]
    assert d["endereco"]["logradouro"] == "RUA DAS FLORES"
    assert d["email"] == "contato@acme.com.br"
    assert "12345678901" not in r.text
    linha = db.query(Company).filter(Company.cnpj == NUM).one()
    assert linha.name is None and "12345678901" not in str(linha.cnpj_data)

    assert como(BIA).get(f"/api/cnpj/{NUM}").json() == d
    assert rede["chamadas"] == 1

    linha.enriched_at = utcnow() - timedelta(days=31)
    db.commit()
    como(ANA).get(f"/api/cnpj/{NUM}")
    assert rede["chamadas"] == 2

    linha.enriched_at = utcnow() - timedelta(days=31)
    db.commit()
    rede["erro"] = requests.ConnectionError()
    assert como(ANA).get(f"/api/cnpj/{NUM}").json()["desatualizado"] is True


def test_erros(como, rede):
    c = como(ANA)
    assert c.get("/api/cnpj/123").status_code == 422
    assert rede["chamadas"] == 0
    rede["status"] = 404
    assert c.get(f"/api/cnpj/{NUM}").status_code == 404
    rede["status"] = 500
    assert c.get(f"/api/cnpj/{NUM}").status_code == 503
    rede["erro"] = requests.Timeout()
    assert c.get(f"/api/cnpj/{NUM}").status_code == 503


def test_limite_por_pessoa(como, rede, monkeypatch):
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    c = como(ANA)
    codigos = [c.get(f"/api/cnpj/{NUM}").status_code for _ in range(21)]
    limiter.reset()
    assert codigos[:20] == [200] * 20 and codigos[20] == 429


def test_vinculo_fica_na_ficha_e_nao_contamina_o_dominio(como, db, rede):
    c = como(ANA)
    lead = _ficha(db, c)
    assert c.get(f"/api/cnpj/lead/{lead}").json() == {"cnpj": None, "origem": None}
    repo.upsert_company(db, "ficha.com.br", name="Ficha")
    db.commit()
    assert c.put(f"/api/cnpj/lead/{lead}", json={"cnpj": "1"}).status_code == 422
    assert c.put(f"/api/cnpj/lead/{lead}", json={"cnpj": NUM}).status_code == 200
    assert c.get(f"/api/cnpj/lead/{lead}").json() == {"cnpj": NUM, "origem": "vinculo"}
    assert repo.get_company(db, "ficha.com.br").cnpj is None
    assert c.put(f"/api/cnpj/lead/{lead}", json={"cnpj": OUTRO}).status_code == 200
    assert c.get(f"/api/cnpj/lead/{lead}").json()["cnpj"] == OUTRO


def test_cnpj_da_analise_e_do_dominio(como, db, rede):
    c = como(ANA)
    lead = _ficha(db, c, dns_report={"registration": {"owner_cnpj": "11.444.777/0001-61"}})
    assert c.get(f"/api/cnpj/lead/{lead}").json() == {"cnpj": OUTRO, "origem": "dominio"}
    repo.upsert_company(db, "ficha.com.br", cnpj=NUM)
    db.commit()
    assert c.get(f"/api/cnpj/lead/{lead}").json() == {"cnpj": NUM, "origem": "analise"}


def test_ficha_de_outra_organizacao_responde_404(como, db, rede):
    lead = _ficha(db, como(ANA))
    outra = como(BIA)
    assert outra.get(f"/api/cnpj/lead/{lead}").status_code == 404
    assert outra.put(f"/api/cnpj/lead/{lead}", json={"cnpj": NUM}).status_code == 404
    assert rede["chamadas"] == 0


def test_cria_a_empresa_uma_vez_por_organizacao(como, db, rede):
    c = como(ANA)
    r = c.post("/api/cnpj/11.222.333/0001-81/company")
    assert r.status_code == 201, r.text
    lead = db.get(Lead, r.json()["id"])
    assert (lead.company_name, lead.location) == ("ACME", "Curitiba, PR")
    assert lead.org_id == db.get(Member, ANA).org_id
    assert c.get(f"/api/cnpj/lead/{lead.id}").json()["cnpj"] == NUM

    de_novo = c.post(f"/api/cnpj/{NUM}/company")
    assert de_novo.status_code == 200
    assert de_novo.json() == {"id": lead.id, "created": False}

    outra = como(BIA).post(f"/api/cnpj/{NUM}/company")
    assert outra.status_code == 201 and outra.json()["id"] != lead.id


def test_colega_da_equipe_ve_e_desativado_nao(como, db, rede):
    ana = como(ANA)
    ana.get("/api/cnpj/lead/999999")
    db.add(Member(user_id=BIA, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()
    criada = ana.post(f"/api/cnpj/{NUM}/company").json()["id"]

    bia = como(BIA)
    assert bia.get(f"/api/cnpj/lead/{criada}").json()["cnpj"] == NUM
    assert bia.post(f"/api/cnpj/{NUM}/company").json() == {"id": criada, "created": False}

    db.get(Member, BIA).active = False
    db.commit()
    assert bia.get(f"/api/cnpj/{NUM}").status_code == 403
    assert bia.get(f"/api/cnpj/lead/{criada}").status_code == 403
