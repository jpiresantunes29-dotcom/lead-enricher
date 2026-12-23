"""Encontrar pessoas: filtros, custo da busca, caminho grátis e a tela."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from models.database import Company, CreditEntry, Lead, Member, Profile
from routers import people_search
from services import cnpj as cartoes, creditos
from services.providers import lusha_prospecting
from tests.test_creditos import (  # noqa: F401
    ANA, BIA, CAIO, LI, _bloquear, _contato, _pago, _revelar, como, db, equipe, fora, limpo,
)

pytest.importorskip("duckdb")
from tests.test_prospect import pasta  # noqa: E402,F401

RAIZ = Path(__file__).resolve().parents[1]


def _buscar(cliente, **campos):
    return cliente.post("/api/people-search", json=campos)


# ── Busca paga ───────────────────────────────────────────────────────────────
def test_filtros_viram_os_da_lusha(como, equipe, fora):
    r = _buscar(como(ANA), titles=["CTO"], seniority=[9], departments=["Sales"], uf="PR",
                city="Curitiba", company="sol.com.br", industries=["7", "Bakeries"],
                sizes=["11-50", "10001-"], page=2)
    assert r.status_code == 200, r.text
    pessoas, empresas, pagina, tamanho = fora.buscas[0]
    assert pessoas == {"locations": [{"country": "Brazil", "state": "Paraná", "city": "Curitiba"}],
                       "jobTitles": ["CTO"], "seniorityIds": [9], "departments": ["Sales"]}
    assert empresas == {"domains": ["sol.com.br"], "mainIndustriesIds": [7],
                        "industriesLabels": ["Bakeries"],
                        "sizes": [{"min": 11, "max": 50}, {"min": 10001}]}
    assert (pagina, tamanho) == (1, 25)
    _buscar(como(ANA), company="Padaria Sol")
    assert fora.buscas[1][1] == {"names": ["Padaria Sol"]}


def test_lugar_usa_o_nome_da_lista_da_lusha(como, equipe, fora, monkeypatch):
    lugares = [{"city": "Curitiba", "state": "X", "country": "Spain"},
               {"city": "Curitiba", "state": "State of Parana", "country": "Brazil", "extra": 1}]
    monkeypatch.setattr(lusha_prospecting, "filter_values", lambda *a, **k: lugares)
    _buscar(como(ANA), uf="PR", city="curitiba")
    assert fora.buscas[0][0]["locations"] == [
        {"city": "Curitiba", "state": "State of Parana", "country": "Brazil"}]


def test_busca_entra_no_extrato_e_repetir_logo_nao_cobra(db, como, equipe, fora):  # noqa: F811
    primeira = _buscar(como(ANA), titles=["CTO"]).json()
    assert primeira["credits"] == 1 and primeira["people"][0]["costs"] == {"emails": 1, "phones": 5}
    assert _buscar(como(ANA), titles=["CTO"]).json()["credits"] == 0
    linha = db.query(CreditEntry).one()
    assert (linha.operation, linha.status, linha.credits) == ("search", "done", 1)
    assert "CTO" in linha.description and len(fora.buscas) == 1
    assert _buscar(como(BIA), titles=["CTO"]).json()["credits"] == 1


def test_busca_sem_resultado_nao_cobra(db, como, equipe, fora):  # noqa: F811
    fora.achados, fora.total = [], 0
    r = _buscar(como(ANA), titles=["CTO"]).json()
    assert r["people"] == [] and r["credits"] == 0 and not r["has_more"]
    assert db.query(CreditEntry).one().credits == 0


def test_busca_respeita_o_limite(db, como, equipe, fora):  # noqa: F811
    db.get(Member, BIA).credit_limit = 0
    db.commit()
    assert _buscar(como(BIA), titles=["CTO"]).status_code == 409 and not fora.buscas


def test_busca_recusada_mostra_o_motivo_e_nao_cobra(db, como, equipe, fora):  # noqa: F811
    fora.erro = (429,)
    r = _buscar(como(ANA), titles=["CTO"])
    assert r.status_code == 502 and "chave-" not in r.text
    assert db.query(CreditEntry).one().status == "failed"


@pytest.mark.parametrize("corpo", [
    {}, {"titles": [" "]}, {"seniority": [99]}, {"departments": ["Vendas"]}, {"sizes": ["1-2"]},
    {"uf": "XX"}, {"titles": ["CTO"], "page": 0}, {"titles": ["CTO"], "page": 99999},
])
def test_pedido_invalido_nao_gasta(como, equipe, fora, corpo):
    assert _buscar(como(ANA), **corpo).status_code == 422 and not fora.buscas


def test_quem_pediu_remocao_some_da_busca(db, como, equipe, fora):  # noqa: F811
    fora.achados = [_contato("l1", linkedin_url="https://linkedin.com/in/some"), _contato("l2")]
    _bloquear(db, "linkedin", "some")
    assert [p["id"] for p in _buscar(como(ANA), titles=["CTO"]).json()["people"]] == ["l2"]


def test_custo_vem_do_que_a_lusha_mostrou(como, equipe, fora):
    fora.achados = [_contato("l1", can_reveal=[{"field": "phones", "credits": 10}])]
    assert _buscar(como(ANA), titles=["CTO"]).json()["people"][0]["costs"] == {"phones": 10}
    assert _revelar(como(ANA), confirm_credits=6).status_code == 409
    fora.credits = 10
    assert _revelar(como(ANA), confirm_credits=10).json()["credits"] == 10
    assert fora.enrich[0][2] == ["phones"]


# ── Sem chave e opções ───────────────────────────────────────────────────────
def _sem_chave(db):  # noqa: F811
    db.get(Profile, ANA).lusha_api_key = None
    db.commit()


def test_sem_chave_o_caminho_gratis_continua(db, como, equipe, fora):  # noqa: F811
    _sem_chave(db)
    o = como(ANA).get("/api/people-search/options").json()
    assert o["connected"] is False and o["industries"] == []
    assert _buscar(como(ANA), titles=["CTO"]).status_code == 422
    assert _revelar(como(ANA)).status_code == 422
    assert _buscar(como(ANA), source="receita").status_code == 200
    assert not db.query(CreditEntry).count() and not fora.buscas


@pytest.mark.parametrize("valores, setores", [
    (["Retail", "Finance"], [("Finance", "Finance"), ("Retail", "Retail")]),
    ([{"main_industry": "Retail", "main_industry_id": 4, "sub_industries": []}], [("4", "Retail")]),
    ([None, 3, {}], []),
])
def test_setores_em_qualquer_formato(como, equipe, fora, monkeypatch, valores, setores):
    monkeypatch.setattr(lusha_prospecting, "filter_values", lambda *a, **k: valores)
    o = como(ANA).get("/api/people-search/options").json()
    assert [(i["value"], i["label"]) for i in o["industries"]] == setores
    assert o["search_cost"] == 1 and len(o["states"]) == 27


# ── Sócios da Receita ────────────────────────────────────────────────────────
@pytest.fixture
def socios(db, equipe):  # noqa: F811
    def empresa(dono, nome, dominio):
        lead = Lead(user_id=dono, raw_input_domain=dominio, domain=dominio, company_name=nome,
                    status="imported")
        db.add(lead)
        db.commit()
        return lead
    empresa(ANA, "Sol", "sol.com.br")
    lua = empresa(BIA, "Lua", "lua.com.br")
    empresa(CAIO, "Mar", "mar.com.br")
    qsa = lambda nome: {"qsa": [{"nome": nome, "qualificacao": "Sócio-Administrador",  # noqa: E731
                                 "pessoa_fisica": True}], "municipio": "CURITIBA", "uf": "PR"}
    db.add_all([Company(domain="sol.com.br", cnpj_data=qsa("ANA LIMA")),
                Company(domain="mar.com.br", cnpj_data=qsa("CAIO DIAS")),
                Company(domain=f"11222333000181{cartoes.SUFIXO}", cnpj="11222333000181", cnpj_data={
                    "endereco": {"municipio": "SANTOS", "uf": "SP"},
                    "socios": [{"nome": "BIA REIS", "qualificacao": "Diretor"}]})])
    db.commit()
    cartoes.ligar(db, lua, "11222333000181")
    db.commit()


def test_socios_das_empresas_da_equipe(como, socios, fora):
    r = _buscar(como(ANA), source="receita").json()
    assert {(p["name"], p["company_name"]) for p in r["people"]} == {
        ("Ana Lima", "Sol"), ("Bia Reis", "Lua")}
    assert r["scope"] == "equipe" and r["credits"] == 0 and r["total"] == 2
    nomes = lambda **f: [p["name"] for p in  # noqa: E731
                         _buscar(como(ANA), source="receita", **f).json()["people"]]
    assert nomes(uf="SP") == ["Bia Reis"] and nomes(city="curitiba") == ["Ana Lima"]
    assert nomes(titles=["diretor"]) == ["Bia Reis"] and nomes(company="sol") == ["Ana Lima"]


@pytest.fixture
def base(monkeypatch):
    """A base da Receita de mentira, com a mesma interface de services/base_empresas."""
    from services import base_empresas
    linha = dict.fromkeys(("fantasia", "cnae", "bairro", "porte", "abertura", "capital", "mei",
                           "simples", "telefone", "telefone2", "email"))
    empresas = [{**linha, "cnpj": c, "raiz": c[:8], "razao": n, "cidade": "SANTOS", "uf": "SP"}
                for c, n in (("11222333000181", "ZOE LTDA"), ("11222333000262", "ZOE LTDA"),
                             ("11444777000161", "RUI LTDA"))]
    socio = lambda nome, cargo, tipo="2": {  # noqa: E731
        "nome": nome, "qualificacao": cargo, "tipo": tipo, "entrada": None}
    pedidos = []
    monkeypatch.setattr(base_empresas, "situacao", lambda: {"available": True})
    monkeypatch.setattr(base_empresas, "buscar", lambda *a: pedidos.append(a) or empresas)
    monkeypatch.setattr(base_empresas, "socios", lambda uf, raizes: {
        "11222333": [socio("ZOE REIS", "Sócio-Administrador"), socio("ALFA LTDA", "Sócio", "1")],
        "11444777": [socio("RUI DIAS", "Diretor")]})
    return pedidos


def test_com_estado_procura_no_brasil_inteiro(como, equipe, fora, base):
    r = _buscar(como(ANA), source="receita", uf="SP", city="Santos", page=2).json()
    assert [(p["name"], p["company_name"], p["location"]) for p in r["people"]] == [
        ("Zoe Reis", "ZOE LTDA", "Santos, SP"), ("Rui Dias", "RUI LTDA", "Santos, SP")]
    assert r["scope"] == "brasil" and not r["has_more"] and r["credits"] == 0
    assert base[0] == ("SP", {"city": "Santos", "q": None}, "name", 51, 50)
    so = _buscar(como(ANA), source="receita", uf="SP", titles=["diretor"]).json()["people"]
    assert [p["name"] for p in so] == ["Rui Dias"]
    assert _buscar(como(ANA), source="receita").json()["scope"] == "equipe" and len(base) == 2


def test_le_os_arquivos_de_verdade_da_base(como, equipe, fora, pasta, monkeypatch):  # noqa: F811
    monkeypatch.setenv("BASE_EMPRESAS_URL", str(pasta))
    r = _buscar(como(ANA), source="receita", uf="PR", company="acme")
    assert r.status_code == 200, r.text
    pessoas = r.json()["people"]
    assert [p["name"] for p in pessoas] == ["Carla Lima", "Pedro Alves"]   # sem CPF nem empresa sócia
    assert {p["company_name"] for p in pessoas} == {"ACME"}


def test_base_lenta_vira_aviso(como, equipe, fora, base, monkeypatch):
    from services import base_empresas

    def demora(*a):
        raise base_empresas.BaseDemorou("A busca demorou.")
    monkeypatch.setattr(base_empresas, "buscar", demora)
    r = _buscar(como(ANA), source="receita", uf="SP")
    assert r.status_code == 504 and r.json()["detail"] == "A busca demorou."


def test_socio_salvo_liga_o_cnpj_sem_repetir_a_empresa(db, como, equipe, fora):  # noqa: F811
    def salvar(nome, cnpj):
        return como(ANA).post("/api/people-search/save", json={"person": {
            "name": nome, "company_name": "ZOE LTDA", "cnpj": cnpj}}).json()["lead_id"]
    um = salvar("Zoe Reis", "11222333000181")
    assert cartoes.cnpj_da_ficha(db, db.get(Lead, um))[0] == "11222333000181"
    assert salvar("Rui Dias", "11222333000181") == um
    assert salvar("Ivo Melo", "11444777000161") != um and db.query(Lead).count() == 2


# ── Tela ─────────────────────────────────────────────────────────────────────
TELA = r"""
const vm=require('vm'),fs=require('fs'),assert=require('assert');
const no=()=>({innerHTML:'',isConnected:true,dataset:{},setAttribute(){},removeAttribute(){},focus(){},
  querySelector(){return null;},querySelectorAll(){return [];}});
const partes={lista:no()},raiz={...no(),querySelector:s=>s.includes('lista')?partes.lista:null};
const chamadas=[],avisos=[];let dialogo=null,resposta=null;
const ctx={console,URLSearchParams,_linkedinHref:u=>u||'',_dealErro:m=>'ERRO '+m,contactPhone:t=>t,_campoInvalido:(c,m)=>new Error(m),
  esc:s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';'),
  dealNotice:t=>avisos.push(t),dealFail:e=>avisos.push(e.message),dealDialog:d=>{dialogo=d;},
  funnelApi:async(u,m,b)=>{chamadas.push([u,b]);const r=resposta(u,b);if(r instanceof Error)throw r;return r;}};
ctx.window=ctx;vm.createContext(ctx);
for(const f of ['creditos','encontrar-pessoas'])vm.runInContext(fs.readFileSync(`static/js/${f}.js`,'utf8'),ctx);
const js=c=>vm.runInContext(c,ctx);
const opcoes={connected:true,can_spend:true,can_save:true,seniority:[],departments:[],states:[],sizes:[],industries:[],
  page_size:25,search_cost:1,free_scope:'equipe'};
const pessoa=(id,extra)=>({id,name:'<b>'+id,title:'',company_name:'Sol',costs:{emails:1,phones:5},paid:null,contact_id:null,...extra});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node não instalado")
@pytest.mark.parametrize("caso", [
    # Sem chave: convite e caminho grátis.
    """resposta=()=>({...opcoes,connected:false});await ctx.loadEncontrarPessoas(raiz);
    assert(raiz.innerHTML.includes('Conecte seu Lusha'));assert(!raiz.innerHTML.includes('Buscar ·'));
    assert.equal(js('_enpFonte'),'receita');""",
    # O custo aparece antes do clique, sem filtro não busca, e voltar de página não chama de novo.
    """resposta=(u,b)=>u.endsWith('/options')?opcoes:u.endsWith('summary')?{connected:false}
      :{people:[pessoa('p'+b.page)],total:60,page:b.page,credits:1,has_more:true};
    await ctx.loadEncontrarPessoas(raiz);assert(raiz.innerHTML.includes('Buscar · 1 crédito'));
    ctx.enpBuscar();assert(partes.lista.innerHTML.includes('pelo menos um filtro'));assert.equal(chamadas.length,1);
    js("_enpFiltro.titles='CTO, CIO'");ctx.enpBuscar();await new Promise(setImmediate);
    assert.deepEqual([...chamadas[1][1].titles],['CTO','CIO']);
    assert(partes.lista.innerHTML.includes('6 créditos'));assert(!partes.lista.innerHTML.includes('<b>p1'));
    assert(partes.lista.innerHTML.includes('Próxima · 1 crédito'));
    ctx.enpPagina(2);await new Promise(setImmediate);const antes=chamadas.length;
    ctx.enpPagina(1);await new Promise(setImmediate);assert.equal(chamadas.length,antes);""",
    # O lote só gasta depois de confirmar o total.
    """resposta=(u,b)=>u.endsWith('/options')?opcoes:u.endsWith('summary')?{connected:false}
      :u.endsWith('/reveal')?{people:{a:{emails:['a@x.com'],phones:[],fields:['emails']}},credits:2,warning:null,not_found:['b']}
      :{people:[pessoa('a'),pessoa('b'),pessoa('c',{paid:{emails:[],phones:[],fields:['emails','phones']}})],total:3,page:1,credits:1,has_more:false};
    await ctx.loadEncontrarPessoas(raiz);js("_enpFiltro.titles='CTO'");ctx.enpBuscar();await new Promise(setImmediate);
    ctx.enpMarcar('*',true);assert.equal(js('_enpSel.size'),2);const antes=chamadas.length;ctx.enpLote();
    assert(dialogo.campos.includes('12 créditos')&&dialogo.campos.includes('2 créditos'));assert.equal(chamadas.length,antes);
    await dialogo.enviar({elements:{fields:{value:'emails'}}});
    const c=chamadas.find(x=>x[0].endsWith('/reveal'))[1];assert.equal(c.confirm_credits,2);assert.deepEqual([...c.ids],['a','b']);
    assert(partes.lista.innerHTML.includes('a@x.com')&&partes.lista.innerHTML.includes('Salvar no CRM'));
    assert(avisos.at(-1).includes('1 pessoa não foi encontrada'));""",
    # Nome repetido pergunta antes de salvar outra vez.
    """let feito=null;resposta=(u,b)=>b.allow_duplicate?{contact_id:9}:Object.assign(new Error('repetido'),{status:409,duplicates:[{id:3,name:'Ana'}]});
    await ctx.salvarPessoaNoCrm({id:'a'},r=>{feito=r;});assert.equal(feito,null);
    await dialogo.enviar();assert.equal(feito.contact_id,9);""",
])
def test_tela(caso):
    script = f"{TELA}\n(async()=>{{{caso}}})().catch(e=>{{console.error(e);process.exit(1);}});"
    r = subprocess.run(["node", "-e", script], cwd=RAIZ, capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]


def test_preco_da_busca_e_por_25_resultados():
    assert [creditos.custo_da_busca(n) for n in (0, 1, 25, 26)] == [0, 1, 1, 2]
    assert json.dumps(lusha_prospecting.PRICING["contactSearch"]) == '{"credits": 1, "per": 25}'


# ── Compra e cadastro sem engano ─────────────────────────────────────────────
def test_preco_vale_em_outro_servidor(como, equipe, fora, monkeypatch):
    monkeypatch.setenv("SECRETS_KEY", "chave-de-teste-com-mais-de-32-caracteres")
    fora.achados = [_contato("l1", can_reveal=[{"field": "emails", "credits": 1}]), _contato("l2")]
    pessoas = _buscar(como(ANA), titles=["CTO"]).json()["people"]
    selos = {p["id"]: p["seal"] for p in pessoas}
    people_search._buscas.itens.clear()
    sem = _revelar(como(ANA), ("l1", "l2"), confirm_credits=7)
    assert sem.status_code == 409 and sem.json()["detail"]["credits"] == 12
    # O selo de uma pessoa não serve para outra, nem para outro usuário.
    trocado = {"l1": selos["l1"], "l2": selos["l1"]}
    assert _revelar(como(BIA), ("l1", "l2"), confirm_credits=7, seals=selos).status_code == 409
    assert _revelar(como(ANA), ("l2",), confirm_credits=1, seals=trocado).status_code == 409
    assert _revelar(como(ANA), ("l1", "l2"), confirm_credits=7, seals=selos).status_code == 200


@pytest.mark.parametrize("busca_primeiro", [True, False])
def test_mesmo_linkedin_na_busca_e_na_ficha_paga_uma_vez(db, como, equipe, fora, monkeypatch,  # noqa: F811
                                                        busca_primeiro):
    from services.people import pagos
    fora.respostas["l1"] = _pago("l1", linkedin_url=LI)
    fora.achados = [_contato("l1", linkedin_url=LI)]
    _buscar(como(ANA), titles=["CTO"])
    da_ficha = pagos.Pedido(pagos.identidade_do_nome("Pessoa l1", "sol.com.br", "Sol", LI), LI)
    if busca_primeiro:
        assert _revelar(como(ANA)).status_code == 200
        assert pagos.ja_pagos(db, ANA, [da_ficha])[da_ficha.id]["emails"]
        assert not pagos.ja_pagos(db, BIA, [da_ficha])
    else:
        pagos.guardar(db, ANA, da_ficha.id, {"linkedin_url": LI, "emails": [
            {"email": "l1@sol.com.br"}], "phones": []}, pagos.CAMPOS)
        db.commit()
        assert _revelar(como(ANA)).json()["credits"] == 0 and not fora.enrich


def test_telefone_da_empresa_nao_junta_duas_pessoas(db, como, equipe, fora):  # noqa: F811
    from models.database import Contact, Org
    db.get(Org, equipe).settings = {"privacy": {"default_legal_basis": "consent"}}
    db.commit()
    geral = [{"e164": "+554133334444", "type": "work", "confidence": 90, "do_not_call": False}]
    fora.respostas = {"l1": {**_pago("l1"), "emails": [], "phones": geral},
                      "l2": {**_pago("l2"), "phones": geral}}
    _revelar(como(ANA), ("l1", "l2"), confirm_credits=12)
    c = como(ANA)
    assert c.post("/api/people-search/save", json={"id": "l1"}).status_code == 201
    parecido = c.post("/api/people-search/save", json={"id": "l2"})
    assert parecido.status_code == 409 and parecido.json()["detail"]["duplicate"]["id"]
    assert c.post("/api/people-search/save", json={"id": "l2", "allow_duplicate": True}
                  ).json()["created"] is True
    db.expire_all()
    assert [(p.name, p.email, p.legal_basis) for p in db.query(Contact).order_by(Contact.id)] == [
        ("Pessoa l1", None, "consent"), ("Pessoa l2", "l2@sol.com.br", "consent")]
    assert c.post("/api/people-search/save", json={"id": "l2"}).json()["created"] is False
