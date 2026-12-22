"""A empresa já é de alguém? Base, carteira, HubSpot e Pipedrive, sem rede."""
from datetime import UTC, datetime, timedelta

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    Base, Contact, CRMConnection, Deal, ImportBatch, Lead, Member, Pipeline, get_db,
)
from services import consulta_crm
from services.crm import leitura
from services.orgs import membro_do_usuario

ANA, BIA, CAIO = "ana-111", "bia-222", "caio-333"
CHAVE = "pat-na1-0123456789abcdef"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    org = membro_do_usuario(sessao, ANA).org_id
    sessao.add(Member(user_id=BIA, org_id=org, role="seller", name="Bia Souza"))
    sessao.commit()
    membro_do_usuario(sessao, CAIO)          # outra organização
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


class Rede:
    """Substitui a rede: cada caminho devolve o que o teste colocar."""

    def __init__(self):
        self.pedidos, self.respostas, self.status, self.erro = [], {}, 200, None

    def __call__(self, metodo, url, **kwargs):
        self.pedidos.append((metodo, url, kwargs))
        if self.erro:
            raise self.erro
        corpo = next((v for k, v in self.respostas.items() if url.endswith(k)), {})
        status = self.status

        class Resposta:
            status_code = status

            def json(self):
                return corpo

        return Resposta()


@pytest.fixture(autouse=True)
def rede(monkeypatch):
    falsa = Rede()
    monkeypatch.setattr(leitura.requests, "request", falsa)
    return falsa


def _lead(db, dono=ANA, nome="Acme Indústria Ltda", dominio="acme.com.br", **campos):
    lead = Lead(user_id=dono, org_id=db.get(Member, dono).org_id, company_name=nome,
                domain=dominio, raw_input_domain=dominio or nome, status="enriched", **campos)
    db.add(lead)
    db.commit()
    return lead


def _negocio(db, lead, dono, status="won"):
    org = db.get(Member, dono).org_id
    etapa = db.query(Pipeline).filter(Pipeline.org_id == org).first().stages[0]
    negocio = Deal(org_id=org, stage_id=etapa.id, lead_id=lead.id, owner_id=dono,
                   title="Plano", status=status,
                   lost_reason="x" if status == "lost" else None)
    db.add(negocio)
    db.commit()
    return negocio


def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json()


def _ver(c, lead):
    return _ok(c.get(f"/api/crm-match/leads/{lead.id}"))


def _hubspot(rede, **propriedades):
    propriedades = {"name": "ACME", "domain": "acme.com.br", "hubspot_owner_id": "7",
                    "lifecyclestage": "customer", **propriedades}
    rede.respostas.update({
        "/companies/search": {"results": [{"id": "55", "properties": propriedades}]},
        "/owners/7": {"firstName": "Carla", "lastName": "Lima"},
        "/account-info/v3/details": {"portalId": 123, "uiDomain": "app.hubspot.com"},
    })


def _conectar(c, provedor="hubspot", **corpo):
    return _ok(c.put(f"/api/crm-match/connections/{provedor}", json={"chave": CHAVE, **corpo}))


# ── Comparação ───────────────────────────────────────────────────────────────
def test_site_e_cnpj_sao_certeza_e_nome_nunca():
    alvo = {"dominio": "acme.com.br", "cnpj": "11222333000181", "nome": "Acme Ltda"}
    ver = consulta_crm.comparar
    assert ver(alvo, ["https://www.acme.com.br/x"], None, "Outra") == ("site", "certeza")
    assert ver(alvo, [], "11.222.333/0001-81", "Outra") == ("cnpj", "certeza")
    assert ver(alvo, [], "11.222.333/0002-62", "Outra") == ("cnpj", "possivel")
    assert ver(alvo, ["outra.com"], None, "ACME S/A") == ("nome", "possivel")
    assert ver(alvo, ["outra.com"], None, "Zeta") is None
    assert consulta_crm.dominio_de("fulano.wixsite.com") == ""
    assert consulta_crm.dominio_de("https://instagram.com/acme") == ""


# ── Base da equipe ───────────────────────────────────────────────────────────
def test_cliente_de_um_colega_na_base(db, como):
    da_bia = _lead(db, BIA)
    negocio = _negocio(db, da_bia, BIA)
    r = _ver(como(ANA), _lead(db))
    p = r["principal"]
    assert (p["situacao"], p["responsavel"], p["combinou"], p["confianca"]) == \
        ("cliente", "Bia Souza", "site", "certeza")
    assert p["link"] == f"#negocio-{negocio.id}" and not r["crm_conectado"]


def test_propria_ficha_sem_nada_nao_conta_e_pessoa_pelo_email_conta(db, como):
    lead = _lead(db)
    assert _ver(como(ANA), lead)["encontrado"] is False
    db.add(Contact(org_id=db.get(Member, ANA).org_id, owner_id=BIA, name="João",
                   email="joao@acme.com.br"))
    db.commit()
    p = _ver(como(ANA), lead)["principal"]
    assert (p["situacao"], p["responsavel"]) == ("cadastrado", "Bia Souza")


def test_outra_organizacao_nao_ve_nada(db, como, rede):
    _hubspot(rede)
    lead = _lead(db)
    _negocio(db, lead, ANA)
    _conectar(como(ANA))
    como(ANA).post("/api/crm-match/portfolio",
                   files={"file": ("c.csv", b"Nome;Site\nAcme;acme.com.br\n", "text/csv")})
    como(CAIO)
    assert como(CAIO).get(f"/api/crm-match/leads/{lead.id}").status_code == 404
    assert como(CAIO).post(f"/api/crm-match/leads/{lead.id}").status_code == 404
    rede.pedidos.clear()
    r = _ver(como(CAIO), _lead(db, CAIO))
    assert r["encontrado"] is False and not r["crm_conectado"] and not rede.pedidos
    painel = _ok(como(CAIO).get("/api/crm-match/connections"))
    assert painel["equipe"] == [] and painel["carteiras"] == []


# ── HubSpot ──────────────────────────────────────────────────────────────────
def test_conexao_serve_a_equipe_guarda_e_consulta_de_novo(db, como, rede):
    _hubspot(rede)
    _conectar(como(ANA))
    assert CHAVE not in como(ANA).get("/api/crm-match/connections").text
    lead = _lead(db, BIA)
    rede.pedidos.clear()
    r = _ver(como(BIA), lead)
    externo = [x for x in [r["principal"], *r["outros"]] if x["origem"] == "hubspot"][0]
    assert externo["responsavel"] == "Carla Lima" and externo["situacao"] == "cliente"
    assert externo["link"] == "https://app.hubspot.com/contacts/123/record/0-2/55"
    for _, url, kwargs in rede.pedidos:
        assert url.startswith("https://api.hubapi.com/") and CHAVE not in url
        assert kwargs["allow_redirects"] is False and kwargs["timeout"] <= 10
    n = len(rede.pedidos)
    assert _ver(como(BIA), lead)["principal"]["origem"] == "hubspot" and len(rede.pedidos) == n
    _ok(como(BIA).post(f"/api/crm-match/leads/{lead.id}"))
    assert len(rede.pedidos) > n
    n = len(rede.pedidos)
    db.query(Lead).update({Lead.crm_checked_at: datetime.now(UTC) - timedelta(days=4)})
    db.commit()
    _ver(como(BIA), lead)
    assert len(rede.pedidos) > n


@pytest.mark.parametrize("props,situacao", [
    ({"type": "RESELLER"}, "revenda"),
    ({"lifecyclestage": "lead", "hs_num_open_deals": "2"}, "em_negociacao"),
    ({"lifecyclestage": "lead"}, "cadastrado"),
])
def test_situacoes_do_hubspot(db, como, rede, props, situacao):
    _hubspot(rede, **props)
    _conectar(como(ANA))
    assert _ver(como(ANA), _lead(db))["principal"]["situacao"] == situacao


def test_campo_escolhido_pela_pessoa(db, como, rede):
    _hubspot(rede, lifecyclestage="lead", perfil="Parceiro")
    _conectar(como(ANA), mapa={"campo_revenda": "perfil", "valores_revenda": [" parceiro "]})
    assert _ver(como(ANA), _lead(db))["principal"]["situacao"] == "revenda"


@pytest.mark.parametrize("status,erro", [
    (500, None), (401, None), (302, None), (200, requests.Timeout()),
])
def test_crm_fora_do_ar_avisa_e_nao_nega(db, como, rede, status, erro):
    _hubspot(rede)
    _conectar(como(ANA))
    rede.status, rede.erro = status, erro
    r = _ver(como(ANA), _lead(db))
    assert r["encontrado"] is False and r["falhas"][0]["origem"] == "hubspot"
    assert CHAVE not in str(r)


def test_chave_ruim_nao_e_salva_e_validacao(db, como, rede):
    rede.status = 401
    r = como(ANA).put("/api/crm-match/connections/hubspot", json={"chave": CHAVE})
    assert r.status_code == 422 and db.query(CRMConnection).count() == 0
    c = como(ANA)
    assert c.put("/api/crm-match/connections/hubspot", json={"chave": "a b\nc" * 5}).status_code == 422
    assert c.put("/api/crm-match/connections/salesforce", json={"chave": CHAVE}).status_code == 422
    assert c.put("/api/crm-match/connections/hubspot",
                 json={"chave": CHAVE, "mapa": {"campo_cnpj": "../x"}}).status_code == 422
    assert c.delete("/api/crm-match/connections/hubspot").status_code == 404


def test_cada_um_so_remove_a_propria_conexao(db, como, rede):
    _conectar(como(ANA))
    assert como(BIA).delete("/api/crm-match/connections/hubspot").status_code == 404
    painel = _ok(como(BIA).get("/api/crm-match/connections"))
    assert painel["equipe"][0]["provedor"] == "HubSpot"
    _ok(como(ANA).delete("/api/crm-match/connections/hubspot"))


def test_conexao_de_quem_saiu_nao_e_usada(db, como, rede):
    _hubspot(rede)
    _conectar(como(BIA))
    db.get(Member, BIA).active = False
    db.commit()
    rede.pedidos.clear()
    assert _ver(como(ANA), _lead(db))["crm_conectado"] is False and not rede.pedidos


# ── Pipedrive ────────────────────────────────────────────────────────────────
def test_pipedrive_pelo_site(db, como, rede):
    rede.respostas.update({
        "/v1/users/me": {"data": {"company_domain": "minhaempresa"}},
        "/organizations/search": {"data": {"items": [{"item": {"id": 9}}]}},
        "/organizations/9": {"data": {"name": "Acme Holding", "website": "www.acme.com.br",
                                      "owner_id": 4, "won_deals_count": 1}},
        "/v1/users/4": {"data": {"name": "Davi"}},
    })
    _conectar(como(ANA), "pipedrive")
    p = _ver(como(ANA), _lead(db))["principal"]
    assert (p["situacao"], p["responsavel"], p["confianca"]) == ("cliente", "Davi", "certeza")
    assert p["link"] == "https://minhaempresa.pipedrive.com/organization/9"
    assert all(u.startswith("https://api.pipedrive.com/") and k["headers"] == {"x-api-token": CHAVE}
               for _, u, k in rede.pedidos)


# ── Carteira ─────────────────────────────────────────────────────────────────
def _enviar(c, texto, nome="carteira.csv", **dados):
    return c.post("/api/crm-match/portfolio", data=dados,
                  files={"file": (nome, texto.encode(), "text/csv")})


def test_carteira_importa_substitui_e_protege(db, como):
    csv = ("Empresa;Site;CNPJ;Responsável;Situação\n"
           "Acme;www.acme.com.br;;Elisa;Revenda\nBeta;beta.com;;Elisa;Inativo\n")
    assert _ok(_enviar(como(BIA), csv), 201)["linhas"] == 2
    _ok(_enviar(como(BIA), csv), 201)
    assert db.query(ImportBatch).count() == 1
    p = _ver(como(ANA), _lead(db))["principal"]
    assert (p["origem"], p["situacao"], p["responsavel"]) == ("planilha", "revenda", "Elisa")
    beta = _ver(como(ANA), _lead(db, nome="Beta", dominio="beta.com"))["principal"]
    assert beta["situacao"] == "cadastrado"
    lote = db.query(ImportBatch).one().id
    assert como(CAIO).delete(f"/api/crm-match/portfolio/{lote}").status_code == 404
    _ok(_enviar(como(ANA), csv), 201)
    da_ana = db.query(ImportBatch).filter(ImportBatch.user_id == ANA).one().id
    assert como(BIA).delete(f"/api/crm-match/portfolio/{da_ana}").status_code == 403
    _ok(como(ANA).delete(f"/api/crm-match/portfolio/{lote}"))     # admin remove a do colega


def test_carteira_recusa_arquivo_sem_coluna_ou_grande(db, como):
    assert _enviar(como(ANA), "a;b\n1;2\n").status_code == 422
    assert _enviar(como(ANA), "Nome\nx\n", nome="c.pdf").status_code == 422
    assert _enviar(como(ANA), "Nome\n" + "x" * (4 * 1024 * 1024)).status_code == 413
    assert _enviar(como(ANA), "Nome\n" + "x\n" * 5001).status_code == 422
    assert _enviar(como(ANA), "Nome\nx\n", situacao_padrao="outro").status_code == 422


# ── Dynamics 365 ─────────────────────────────────────────────────────────────
AMBIENTE = "https://minhaempresa.crm2.dynamics.com"
LOCATARIO = "11111111-1111-1111-1111-111111111111"
APLICATIVO = "22222222-2222-2222-2222-222222222222"
CONTA = "33333333-3333-3333-3333-333333333333"
DADOS_DYNAMICS = {"ambiente": AMBIENTE, "locatario": LOCATARIO, "aplicativo": APLICATIVO}
NOME = "@OData.Community.Display.V1.FormattedValue"


@pytest.fixture(autouse=True)
def sem_token_guardado():
    leitura._TOKENS.clear()


def _dynamics(rede, conta=None, oportunidades=(), **extra):
    rede.respostas.update({
        "/oauth2/v2.0/token": {"access_token": "tok", "expires_in": 3600},
        "/accounts": {"value": [{"accountid": CONTA, "name": "Acme", "customertypecode": 8,
                                 "websiteurl": "https://acme.com.br",
                                 "_ownerid_value" + NOME: "Eva Rocha", **(conta or {})}]},
        "/contacts": {"value": []}, "/leads": {"value": []},
        "/opportunities": {"value": [{"statecode": s, "_parentaccountid_value": CONTA}
                                     for s in oportunidades]},
        **extra,
    })


@pytest.mark.parametrize("conta,oportunidades,situacao", [
    ({"customertypecode": 3}, (), "cliente"),
    ({"customertypecode": 9}, (1,), "revenda"),
    ({}, (1,), "cliente"),
    ({}, (0,), "em_negociacao"),
    ({}, (2,), "cadastrado"),
])
def test_dynamics_situacao_responsavel_e_so_enderecos_oficiais(db, como, rede, conta,
                                                               oportunidades, situacao):
    _dynamics(rede, conta, oportunidades)
    _conectar(como(ANA), "dynamics", **DADOS_DYNAMICS)
    p = _ver(como(ANA), _lead(db))["principal"]
    assert (p["situacao"], p["responsavel"], p["confianca"]) == (situacao, "Eva Rocha", "certeza")
    assert p["link"].startswith(AMBIENTE + "/main.aspx?etn=account")
    for metodo, url, kwargs in rede.pedidos:
        assert kwargs["allow_redirects"] is False and kwargs["timeout"] <= 10
        if "login" in url:
            assert url == f"https://login.microsoftonline.com/{LOCATARIO}/oauth2/v2.0/token"
        else:
            assert metodo == "GET" and url.startswith(AMBIENTE + "/api/data/v9.2/")
            assert kwargs["params"]["$select"]
    assert sum("login" in u for _, u, _ in rede.pedidos) == 1      # token reaproveitado


def test_dynamics_segredo_cifrado_nunca_volta_e_token_renova(db, como, rede, monkeypatch):
    _dynamics(rede)
    _conectar(como(ANA), "dynamics", **DADOS_DYNAMICS)
    painel = como(ANA).get("/api/crm-match/connections").text
    assert CHAVE not in painel and APLICATIVO in painel
    assert CHAVE not in db.query(CRMConnection).one().account_id
    antes = leitura.time.monotonic()
    monkeypatch.setattr(leitura.time, "monotonic", lambda: antes + 4000)
    rede.pedidos.clear()
    _ver(como(ANA), _lead(db))
    assert sum("login" in u for _, u, _ in rede.pedidos) == 1


def test_dynamics_apostrofo_no_nome_e_escapado(db, como, rede):
    _dynamics(rede)
    _conectar(como(ANA), "dynamics", **DADOS_DYNAMICS)
    rede.pedidos.clear()
    r = _ver(como(ANA), _lead(db, nome="Sant'Anna", dominio="sant'anna.com"))
    filtros = [k["params"]["$filter"] for _, u, k in rede.pedidos if "/api/data/" in u]
    assert not r["falhas"] and "contains(websiteurl,'sant''anna.com')" in filtros[0]
    assert "contains(name,'Sant')" in " ".join(filtros)
    assert all(f.count("'") % 2 == 0 for f in filtros)
    assert leitura._aspas("d'Ávila' or 1 eq 1") == "'d''Ávila'' or 1 eq 1'"


@pytest.mark.parametrize("endereco", [
    "http://a.crm.dynamics.com", "https://a.crm.dynamics.com.evil.com", "https://evil.com",
    "https://a.crm.dynamics.com:8443", "https://a.crm.dynamics.com/x",
    "https://u:s@a.crm.dynamics.com", "https://a.crm.dynamics.com@evil.com",
    "https://evil.com#.crm.dynamics.com", "https://127.0.0.1", "https://a.b.crm.dynamics.com",
])
def test_dynamics_recusa_endereco_fora_do_padrao(db, como, rede, endereco):
    r = como(ANA).put("/api/crm-match/connections/dynamics",
                      json={"chave": CHAVE, **DADOS_DYNAMICS, "ambiente": endereco})
    assert r.status_code == 422 and not rede.pedidos


def test_dynamics_endereco_gravado_por_outra_rota_nao_e_usado(db, como, rede):
    como(ANA)
    db.add(CRMConnection(user_id=ANA, provider="dynamics", access_token=CHAVE, is_active=True,
                         account_id='{"conta":{"ambiente":"https://evil.com"}}'))
    db.commit()
    r = _ver(como(ANA), _lead(db))
    assert r["falhas"] and not rede.pedidos


@pytest.mark.parametrize("status,erro,trecho", [
    (401, None, "recusou o acesso"), (403, None, "recusou o acesso"),
    (200, requests.ConnectionError(), "não respondeu"),
])
def test_dynamics_chave_errada_ou_fora_do_ar(db, como, rede, status, erro, trecho):
    _dynamics(rede)
    rede.status, rede.erro = status, erro
    r = como(ANA).put("/api/crm-match/connections/dynamics",
                      json={"chave": CHAVE, **DADOS_DYNAMICS})
    assert r.status_code == 422 and trecho in r.json()["detail"] and CHAVE not in r.text
    assert db.query(CRMConnection).count() == 0


def test_dynamics_sem_permissao_vira_aviso(db, como, rede, monkeypatch):
    _dynamics(rede)
    _conectar(como(ANA), "dynamics", **DADOS_DYNAMICS)

    def negar(metodo, url, **kwargs):
        resposta = rede(metodo, url, **kwargs)
        if "/api/data/" in url:
            resposta.status_code = 403
        return resposta

    monkeypatch.setattr(leitura.requests, "request", negar)
    r = _ver(como(ANA), _lead(db))
    assert not r["encontrado"] and "usuário de aplicativo" in r["falhas"][0]["mensagem"]
