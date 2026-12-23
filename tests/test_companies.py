"""
Tela Empresas: a lista vem do servidor com busca, filtros combinados, ordem e
página; cada linha traz quem decide e os negócios sem uma consulta por empresa.
"""
import io
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import which

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from middleware.auth import get_current_user
from models.database import (
    Activity, Base, Company, Deal, DecisionMaker, Lead, Member, Pipeline, Stage, get_db, utcnow,
)
from routers import companies
from services import cnpj as cartoes, orgs

ANA, BIA, CAIO, DUDA = "ana-111", "bia-222", "caio-333", "duda-444"
CNPJ = "11222333000181"
OUTRO_CNPJ = "11444777000161"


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
    app.include_router(companies.router)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente
    return _como


@pytest.fixture
def equipe(db):
    ana = orgs.membro_do_usuario(db, ANA)
    ana.name, org = "Ana", ana.org_id
    db.add_all([Member(user_id=BIA, org_id=org, role="seller", name="Bia"),
                Member(user_id=DUDA, org_id=org, role="seller", name="Duda", active=False)])
    db.commit()
    orgs.membro_do_usuario(db, CAIO)
    return org


def _empresa(db, nome="Padaria Sol", dono=ANA, dominio=None, **campos):
    dados = {"status": "enriched", "stage": "novo", **campos}
    e = Lead(user_id=dono, company_name=nome, domain=dominio,
             raw_input_domain=dominio or nome or "x", **dados)
    db.add(e)
    db.commit()
    return e


def _negocio(db, org, empresa, status="open", dono=ANA):
    etapa = (db.query(Stage).join(Pipeline).filter(Pipeline.org_id == org)
             .order_by(Stage.position).first())
    n = Deal(org_id=org, stage_id=etapa.id, lead_id=empresa.id, owner_id=dono, title="Plano",
             status=status, lost_reason="Preço" if status == "lost" else None)
    db.add(n)
    db.commit()
    return n


def _lista(cliente, **params):
    r = cliente.get("/api/companies", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _nomes(cliente, **params):
    return [e["name"] for e in _lista(cliente, **params)["companies"]]


# ── Quem vê e página ─────────────────────────────────────────────────────────
def test_lista_so_as_empresas_da_equipe_e_esconde_analise_que_falhou(db, equipe, como):
    _empresa(db, "Da Ana")
    _empresa(db, "Da Bia", BIA)
    _empresa(db, "De fora", CAIO)
    _empresa(db, "Falhou", status="failed")
    dados = _lista(como(BIA), sort="name", dir="asc")
    assert [e["name"] for e in dados["companies"]] == ["Da Ana", "Da Bia"]
    assert [e["owner"]["name"] for e in dados["companies"]] == ["Ana", "Bia"]
    assert [e["can_delete"] for e in dados["companies"]] == [False, True]
    assert _nomes(como(CAIO)) == ["De fora"]
    for rota in ("", "/options"):
        assert como(DUDA).get("/api/companies" + rota).status_code == 403


def test_passa_de_cem_com_total_e_paginas(db, equipe, como):
    db.add_all([Lead(user_id=ANA, company_name=f"E{i:03}", raw_input_domain="x", stage="novo",
                     status="enriched") for i in range(130)])
    db.commit()
    p1, p3 = (_lista(como(ANA), sort="name", dir="asc", page=p) for p in (1, 3))
    assert p1["total"] == 130 and len(p1["companies"]) == 50
    assert [e["name"] for e in p3["companies"]][:1] == ["E100"] and len(p3["companies"]) == 30


def test_numero_de_consultas_nao_cresce_com_as_linhas(db, equipe, como):
    def consultas():
        vistas = []

        def anotar(*args):
            vistas.append(args[2])
        event.listen(db.get_bind(), "before_cursor_execute", anotar)
        _lista(como(ANA))
        event.remove(db.get_bind(), "before_cursor_execute", anotar)
        return len(vistas)

    def criar(i):
        e = _empresa(db, f"E{i}", dominio=f"e{i}.com.br")
        db.add(DecisionMaker(lead_id=e.id, name="Rita", title_found="CEO"))
        db.commit()
        _negocio(db, equipe, e)
        db.expire_all()

    criar(0)
    uma = consultas()
    for i in range(1, 12):
        criar(i)
    assert consultas() == uma


# ── Busca ────────────────────────────────────────────────────────────────────
def test_busca_por_nome_sem_acento_e_por_site(db, equipe, como):
    _empresa(db, "Construção Lar", dominio="lar.com.br")
    _empresa(db, "100% Pão", dominio="cem.com.br")
    assert _nomes(como(ANA), q="CONSTRUCAO") == ["Construção Lar"]
    assert _nomes(como(ANA), q="cem.com") == ["100% Pão"]
    assert _nomes(como(ANA), q="%") == ["100% Pão"]


def _tres_cnpjs(db):
    ligada = _empresa(db, "Ligada")
    cartoes.ligar(db, ligada, CNPJ)
    _empresa(db, "Pelo site", dominio="site.com.br")
    db.add(Company(domain="site.com.br", cnpj=CNPJ))
    _empresa(db, "Pelo titular", dns_report={"registration": {"owner_cnpj": "11.222.333/0001-81"}})
    _empresa(db, "Sem CNPJ", dns_report={"registration": None})
    db.commit()


@pytest.mark.parametrize("termo", ["11.222.333/0001-81", CNPJ, "11222333"])
def test_busca_por_cnpj_nas_tres_origens(db, equipe, como, termo):
    _tres_cnpjs(db)
    dados = _lista(como(ANA), q=termo, sort="name", dir="asc")["companies"]
    assert [e["name"] for e in dados] == ["Ligada", "Pelo site", "Pelo titular"]
    assert {e["cnpj"] for e in dados} == {"11.222.333/0001-81"}


def test_cnpj_trocado_a_mao_nao_e_achado_pelo_antigo(db, equipe, como):
    e = _empresa(db, "Trocada", dominio="site.com.br")
    db.add(Company(domain="site.com.br", cnpj=CNPJ))
    cartoes.ligar(db, e, OUTRO_CNPJ)
    assert _nomes(como(ANA), q=CNPJ) == []
    assert _nomes(como(ANA), q=OUTRO_CNPJ) == ["Trocada"]


def test_filtro_de_cnpj(db, equipe, como):
    _tres_cnpjs(db)
    assert len(_nomes(como(ANA), has_cnpj=True)) == 3
    assert _nomes(como(ANA), has_cnpj=False) == ["Sem CNPJ"]


# ── Filtros ──────────────────────────────────────────────────────────────────
def test_filtros_combinados(db, equipe, como):
    _empresa(db, "A", tier=1, mx_provider="Locaweb", hosting_provider="AWS")
    _empresa(db, "B", BIA, tier=1, mx_provider="Locaweb")
    _empresa(db, "C", tier=2, mx_provider="Google", stage="contatado", cadence="principal")
    ana = como(ANA)
    assert _nomes(ana, tier="1", email_provider="Locaweb", owner_id="me") == ["A"]
    assert _nomes(ana, owner_id=BIA) == ["B"]
    assert sorted(_nomes(ana, hosting="none")) == ["B", "C"]
    assert _nomes(ana, stage="contatado") == ["C"]
    assert sorted(_nomes(ana, no_contact=True)) == ["A", "B"]


def test_situacoes_antigas_continuam_filtraveis(db, equipe, como):
    for s in ("novo", "oportunidade", "ganho", "perdido"):
        _empresa(db, s, stage=s)
    assert _nomes(como(ANA), stage="ganho") == ["ganho"]
    assert sorted(_nomes(como(ANA), stage="antigas")) == ["ganho", "oportunidade", "perdido"]
    assert como(ANA).get("/api/companies?stage=xyz").status_code == 422


def test_tier_a_revisar(db, equipe, como):
    _empresa(db, "Suposto", tier=2, tier_details={"needs_review": True})
    _empresa(db, "Certo", tier=2, tier_details={"needs_review": False})
    _empresa(db, "Escolhido", tier=1, tier_manual=1, tier_details={"needs_review": True})
    _empresa(db, "Sem tier")
    dados = _lista(como(ANA), tier="review", sort="name", dir="asc")["companies"]
    assert [e["name"] for e in dados] == ["Sem tier", "Suposto"]
    assert all(e["tier_needs_review"] for e in dados)
    assert _nomes(como(ANA), tier="none") == ["Sem tier"]


def test_negocio_aberto(db, equipe, como):
    aberto, fechado = _empresa(db, "Aberto"), _empresa(db, "Fechado")
    _empresa(db, "Nenhum")
    n = _negocio(db, equipe, aberto)
    _negocio(db, equipe, aberto, "won")
    _negocio(db, equipe, fechado, "lost")
    linha, = _lista(como(ANA), open_deal=True)["companies"]
    assert (linha["name"], linha["deals"], linha["open_deals"], linha["open_deal_id"]) == (
        "Aberto", 2, 1, n.id)
    assert sorted(_nomes(como(ANA), open_deal=False)) == ["Fechado", "Nenhum"]


def test_data_de_cadastro_usa_o_dia_do_brasil(db, equipe, como):
    # 01h UTC do dia 11 ainda é dia 10 no Brasil.
    _empresa(db, "Dez", created_at=datetime(2026, 3, 11, 1, tzinfo=timezone.utc))
    ana = como(ANA)
    assert _nomes(ana, created_from="2026-03-10", created_to="2026-03-10") == ["Dez"]
    assert _nomes(ana, created_from="2026-03-11") == []
    assert ana.get("/api/companies?created_from=2026-03-11&created_to=2026-03-10").status_code == 422


# ── Ordem e linhas ───────────────────────────────────────────────────────────
def test_ordem_deixa_o_vazio_por_ultimo(db, equipe, como):
    _empresa(db, "Grande", tier=3, employee_count={"exact": 900})
    _empresa(db, "Faixa", tier=1, employee_count={"exact": None, "min": 51, "max": 200})
    _empresa(db, "Vazia")
    ana = como(ANA)
    assert _nomes(ana, sort="employees", dir="desc") == ["Grande", "Faixa", "Vazia"]
    assert _nomes(ana, sort="employees", dir="asc") == ["Faixa", "Grande", "Vazia"]
    assert _nomes(ana, sort="tier", dir="asc") == ["Faixa", "Grande", "Vazia"]


def test_ultima_atividade_junta_empresa_e_negocio_e_ignora_tarefa_a_fazer(db, equipe, como):
    a, b, c = (_empresa(db, n) for n in "ABC")
    n = _negocio(db, equipe, b)
    agora = utcnow()
    db.add_all([
        Activity(lead_id=a.id, user_id=ANA, type="call", outcome="talked",
                 created_at=agora - timedelta(days=3)),
        Activity(deal_id=n.id, user_id=BIA, type="note", created_at=agora - timedelta(days=1)),
        Activity(lead_id=c.id, user_id=ANA, type="task", due_at=agora, created_at=agora)])
    db.commit()
    dados = _lista(como(ANA), sort="activity", dir="desc")["companies"]
    assert [e["name"] for e in dados] == ["B", "A", "C"]
    assert dados[0]["last_activity_at"].endswith("+00:00") and dados[2]["last_activity_at"] is None


def test_quem_decide_igual_ao_da_ficha(db, equipe, como):
    from services import quem_decide
    socio = {"qsa": [{"nome": "MARIA LIMA", "qualificacao": "Sócio-Administrador"}]}
    db.add(Company(domain="receita.com.br", cnpj_data=socio))
    com_ceo = _empresa(db, "Com CEO", dominio="ceo.com.br")
    so_analista = _empresa(db, "Analista", dominio="receita.com.br")
    ninguem = _empresa(db, "Ninguém")
    db.add_all([
        DecisionMaker(lead_id=com_ceo.id, name="Leo", title_found="Analista"),
        DecisionMaker(lead_id=com_ceo.id, name="Rita", title_found="CEO"),
        DecisionMaker(lead_id=so_analista.id, name="Davi", title_found="Analista")])
    db.commit()
    por_id = {e["id"]: e["decision_maker"] for e in _lista(como(ANA))["companies"]}
    assert por_id[com_ceo.id] == {"name": "Rita", "title": "CEO"}
    assert por_id[ninguem.id] is None
    for e in (com_ceo, so_analista):
        ficha = quem_decide.da_ficha(db, e)
        assert por_id[e.id]["name"] == (ficha["pessoa"] or ficha["socio"])["name"]


def test_opcoes_dos_filtros(db, equipe, como):
    _empresa(db, "A", mx_provider="Google", tier=1, tier_manual=1)
    _empresa(db, "B", BIA, mx_provider="Google", stage="ganho")
    _empresa(db, "C", CAIO, mx_provider="Zoho")
    o = como(ANA).get("/api/companies/options").json()
    assert o["total"] == 2 and o["stages"] == {"novo": 1, "ganho": 1}
    assert o["tiers"] == {"1": 1, "none": 1} and o["review"] == 1 and o["no_contact"] == 2
    assert o["email_providers"] == [{"value": "Google", "count": 2}]
    assert o["hostings"] == [{"value": "none", "count": 2}]
    assert {(d["name"], d["me"]) for d in o["owners"]} == {("Ana", True), ("Bia", False)}


# ── Exportação ───────────────────────────────────────────────────────────────
def _planilha(resposta):
    assert resposta.status_code == 200, resposta.text
    folha = load_workbook(io.BytesIO(resposta.content)).active
    return sorted(linha[0] for linha in folha.iter_rows(min_row=2, values_only=True))


def test_exporta_as_marcadas_ou_as_do_filtro(db, equipe, como):
    a, b = _empresa(db, "A", tier=1), _empresa(db, "B")
    alheia = _empresa(db, "Alheia", CAIO)
    ana = como(ANA)
    assert _planilha(ana.post("/api/companies/export", json={"ids": [b.id, alheia.id]})) == ["B"]
    assert _planilha(ana.post("/api/companies/export?tier=1", json={})) == ["A"]
    assert ana.post("/api/companies/export", json={"ids": [alheia.id]}).status_code == 404
    assert ana.post("/api/companies/export", json={"ids": []}).status_code == 422
    assert a.id != b.id


# ── Postgres ─────────────────────────────────────────────────────────────────
def test_consultas_compilam_para_o_postgres(db, equipe):
    membro = db.get(Member, ANA)
    filtros = companies.filtros_de_empresas(
        q=CNPJ, owner_id="me", stage="antigas", tier="review", email_provider="none", hosting="AWS",
        open_deal=False, has_cnpj=False, no_contact=True, created_from=None, created_to=None)
    for campo in ("created", "name", "domain", "tier", "stage", "employees", "activity"):
        consulta = companies._ordenar(
            companies.consulta_de_empresas(db, membro, filtros), membro, campo, True)
        assert "NULLS LAST" in str(consulta.statement.compile(dialect=postgresql.dialect()))


# ── Tela ─────────────────────────────────────────────────────────────────────
@pytest.mark.skipif(which("node") is None, reason="precisa do Node")
def test_linha_da_tela_escapa_o_que_vem_de_fora():
    mau = '<img src=x onerror=alert(1)>'
    empresa = {
        "id": 7, "name": mau, "domain": mau, "cnpj": None, "owner": {"id": "a", "name": mau},
        "created_by": mau, "tags": [{"id": 1, "name": mau, "color": mau}],
        "stage": mau, "status": "imported", "tier": 1, "tier_reason": mau, "email_provider": mau,
        "hosting": mau, "employee_count": {"band": mau}, "decision_maker": {"name": mau, "title": mau},
        "deals": 0, "open_deals": 0, "open_deal_id": None, "last_activity_at": None,
        "created_at": "2026-03-10T12:00:00+00:00", "can_delete": True}
    roteiro = """
const fs=require('fs'),vm=require('vm');
const ctx={console,URLSearchParams,Date,document:{addEventListener(){}},localStorage:{getItem(){return null}},
  STAGE_LABELS:{novo:'Novo'},STAGE_ORDER:['novo'],
  esc:s=>s==null?'':String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';'),
  logoHtml:()=>'',tierBadgeHtml:()=>'',_empTxt:l=>l.employee_count.band};
vm.createContext(ctx);
for(const f of ['tags','companies'])vm.runInContext(fs.readFileSync('static/js/'+f+'.js','utf8'),ctx);
process.stdout.write(vm.runInContext('companyRow('+process.argv[1]+')',ctx));
"""
    r = subprocess.run(["node", "-e", roteiro, json.dumps(empresa)], capture_output=True,
                       text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert "<img" not in r.stdout and "&#60;img" in r.stdout


def test_nomes_da_tela_nao_apagam_funcoes_de_outros_arquivos():
    """Os arquivos dividem o mesmo escopo: um nome repetido troca a função do outro."""
    def nomes(arquivo):
        return set(re.findall(r"^(?:async )?(?:function|const|let) ([\w$]+)",
                              arquivo.read_text(encoding="utf-8"), re.M))
    tela = Path("static/js/companies.js")
    outros = {f.name: nomes(f) & nomes(tela) for f in tela.parent.glob("*.js") if f != tela}
    assert not {arquivo: iguais for arquivo, iguais in outros.items() if iguais}
