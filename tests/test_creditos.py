"""Créditos: a trava contra cobrança dupla, o limite do mês, o extrato e quem vê o dado pago."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import (
    Base, Contact, CreditEntry, DecisionMaker, Lead, Member, Person, Profile, Reveal, Role, get_db,
    utcnow,
)
from routers import credits, enrichment, extension, people_search
from services import creditos, orgs
from services.creditos import Compra, Recusa
from services.people import optout, pagos
from services.permissoes import arrumar
from services.providers import lusha, lusha_prospecting

ANA, BIA, CAIO = "ana-111", "bia-222", "caio-333"
LI = "https://www.linkedin.com/in/pessoa-teste"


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
    app = FastAPI()
    app.state.limiter = limiter
    for r in (credits, people_search, enrichment):
        app.include_router(r.router, prefix="/api" if not r.router.prefix.startswith("/api") else "")
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente
    return _como


@pytest.fixture(autouse=True)
def limpo(monkeypatch):
    limiter.reset()
    for memoria in (people_search._buscas.itens, people_search._valores.itens, creditos._saldos):
        memoria.clear()

    def _proibido(*a, **k):
        raise AssertionError("teste tentou falar com a internet")
    monkeypatch.setattr("requests.sessions.Session.request", _proibido)


@pytest.fixture
def equipe(db):
    ana = orgs.membro_do_usuario(db, ANA)
    ana.name, org = "Ana", ana.org_id
    db.add(Member(user_id=BIA, org_id=org, role="seller", name="Bia"))
    db.commit()
    orgs.membro_do_usuario(db, CAIO)
    for u in (ANA, BIA, CAIO):
        perfil = db.get(Profile, u) or Profile(id=u)
        perfil.lusha_api_key = f"chave-{u}"
        db.add(perfil)
    db.commit()
    return org


def _contato(i="l1", **campos):
    return {"lusha_contact_id": i, "name": f"Pessoa {i}", "title": "Diretora", "linkedin_url": None,
            "location": "Curitiba", "department": "Sales", "seniority": "director",
            "company_name": "Sol", "company_domain": "sol.com.br", "company_industries": [],
            "can_reveal": [{"field": "emails", "credits": 1}, {"field": "phones", "credits": 5}],
            "data_points": [], "emails": [], "phones": [], "error": None, **campos}


def _pago(i="l1", **campos):
    return _contato(i, emails=[{"email": f"{i}@sol.com.br", "status": "valid", "confidence": 92}],
                    phones=[{"e164": f"+554198888{sum(map(ord, i)):04d}", "type": "mobile",
                             "confidence": 92, "do_not_call": False}], **campos)


@pytest.fixture
def fora(monkeypatch):
    """A Lusha de mentira. `respostas` troca o que ela devolve por pessoa."""
    f = SimpleNamespace(enrich=[], buscas=[], respostas={}, erro=None, antes=None, credits=None,
                        achados=[_contato()], total=1)

    def enrich(chave, ids, *, reveal, waterfall_enabled, erro_out):
        if f.antes:
            f.antes(ids)
        f.enrich.append((chave, list(ids), list(reveal)))
        assert waterfall_enabled is False
        if f.erro:
            lusha_prospecting._registrar(erro_out, f.erro[0])
            return None
        saida = []
        for i in ids:
            c = f.respostas.get(i, _pago(i))
            if c:
                saida.append({**c, **{k: [] for k in ("emails", "phones") if k not in reveal}})
        return {"contacts": saida, "limites": {}, "credits": f.credits}

    def search(chave, *, contacts, companies, page, page_size, erro_out):
        f.buscas.append((contacts, companies, page, page_size))
        if f.erro:
            lusha_prospecting._registrar(erro_out, f.erro[0])
            return None
        return {"contacts": list(f.achados), "total": f.total, "page": page, "page_size": page_size,
                "credits": f.credits}

    monkeypatch.setattr(lusha_prospecting, "enrich_contacts", enrich)
    monkeypatch.setattr(lusha_prospecting, "search_people", search)
    monkeypatch.setattr(lusha_prospecting, "filter_values", lambda *a, **k: [])
    monkeypatch.setattr(lusha_prospecting, "get_account_usage",
                        lambda chave: {"creditos_restantes": 100})
    return f


def _linhas(db, user_id=ANA):
    db.expire_all()
    return {e.operation: (e.status, e.credits) for e in
            db.query(CreditEntry).filter(CreditEntry.user_id == user_id)}


def _revelar(cliente, ids=("l1",), **campos):
    return cliente.post("/api/people-search/reveal", json={"ids": list(ids), **campos})


# ── Trava e extrato ──────────────────────────────────────────────────────────
def test_grava_pendente_antes_de_chamar_e_fecha_depois(db, como, equipe, fora):
    vistos = []
    fora.antes = lambda ids: vistos.append((_linhas(db), db.in_transaction() and bool(db.new)))
    r = _revelar(como(ANA))
    assert r.status_code == 200, r.text
    assert vistos[0][0] == {"email": ("pending", 1), "phone": ("pending", 5)}
    assert _linhas(db) == {"email": ("done", 1), "phone": ("done", 5)}
    assert r.json()["credits"] == 6
    assert r.json()["people"]["l1"]["emails"] == ["l1@sol.com.br"]


def test_segundo_clique_devolve_o_que_ja_foi_pago(db, como, equipe, fora):
    primeiro = _revelar(como(ANA)).json()
    segundo = _revelar(como(ANA)).json()
    assert len(fora.enrich) == 1
    assert segundo["credits"] == 0 and segundo["people"] == primeiro["people"]


def test_clique_no_meio_do_pedido_nao_chama_de_novo(db, como, equipe, fora):
    respostas = []

    def durante(ids):
        fora.antes = None
        respostas.append(_revelar(como(ANA)))
    fora.antes = durante
    assert _revelar(como(ANA)).status_code == 200
    assert respostas[0].status_code == 409 and "andamento" in respostas[0].json()["detail"]
    assert len(fora.enrich) == 1


def test_campo_que_falta_e_comprado_sozinho(db, como, equipe, fora):
    assert _revelar(como(ANA), fields=["emails"]).json()["credits"] == 1
    r = _revelar(como(ANA)).json()
    assert r["credits"] == 5 and fora.enrich[1][2] == ["phones"]
    assert r["people"]["l1"]["emails"] and r["people"]["l1"]["phones"]


def test_recusa_da_lusha_nao_cobra_e_libera_nova_tentativa(db, como, equipe, fora):
    fora.erro = (402,)
    r = _revelar(como(ANA))
    assert r.status_code == 502 and "crédito" in r.json()["detail"]
    assert set(_linhas(db).values()) == {("failed", 0)}
    fora.erro = None
    assert _revelar(como(ANA)).json()["credits"] == 6


def test_sem_resposta_segura_a_linha_e_conta_no_limite(db, como, equipe, fora):
    fora.erro = (None,)
    assert _revelar(como(ANA)).status_code == 502
    assert _linhas(db) == {"email": ("pending", 1), "phone": ("pending", 5)}
    fora.erro = None
    assert _revelar(como(ANA)).status_code == 409
    ana = db.get(Member, ANA)
    assert creditos.usado_no_mes(db, ana) == 6
    db.query(CreditEntry).update({CreditEntry.created_at: utcnow() - timedelta(minutes=5)})
    db.commit()
    assert _revelar(como(ANA)).status_code == 200
    assert creditos.usado_no_mes(db, ana) == 6 and db.query(CreditEntry).count() == 2


def test_pessoa_nao_encontrada_nao_cobra(db, como, equipe, fora):
    fora.respostas = {"l2": None}
    r = _revelar(como(ANA), ["l1", "l2"], confirm_credits=12).json()
    assert r["credits"] == 6 and r["not_found"] == ["l2"] and set(r["people"]) == {"l1"}
    assert creditos.usado_no_mes(db, db.get(Member, ANA)) == 6


def test_campo_vazio_nao_cobra_nem_pergunta_de_novo(db, como, equipe, fora):
    fora.respostas = {"l1": {**_pago("l1"), "phones": []}}
    assert _revelar(como(ANA)).json()["credits"] == 1
    r = _revelar(como(ANA)).json()
    assert len(fora.enrich) == 1 and r["people"]["l1"]["fields"] == ["emails", "phones"]


def test_extrato_fecha_com_o_que_a_lusha_cobrou(db, como, equipe, fora):
    fora.credits = 11
    assert _revelar(como(ANA)).json()["credits"] == 11
    assert creditos.usado_no_mes(db, db.get(Member, ANA)) == 11


def test_lote_exige_o_total_confirmado(db, como, equipe, fora):
    r = _revelar(como(ANA), ["l1", "l2"])
    assert r.status_code == 409 and r.json()["detail"]["credits"] == 12
    assert _revelar(como(ANA), ["l1", "l2"], confirm_credits=11).status_code == 409
    assert not fora.enrich and not db.query(CreditEntry).count()
    assert _revelar(como(ANA), ["l1", "l2"], confirm_credits=12).json()["credits"] == 12


# ── Limite ───────────────────────────────────────────────────────────────────
def test_limite_do_mes_barra_antes_de_chamar(db, como, equipe, fora):
    assert como(ANA).patch(f"/api/credits/limits/{BIA}", json={"limit": 7}).status_code == 200
    assert _revelar(como(BIA)).status_code == 200
    r = _revelar(como(BIA), ["l2"])
    assert r.status_code == 409 and "limite" in r.json()["detail"]["message"]
    assert len(fora.enrich) == 1 and creditos.usado_no_mes(db, db.get(Member, BIA)) == 6
    # O que já foi pago continua à vista com o limite gasto.
    assert _revelar(como(BIA)).status_code == 200


def test_reserva_em_aberto_ja_conta_para_o_proximo_clique(db, equipe):
    bia = db.get(Member, BIA)
    bia.credit_limit = 9
    db.commit()
    creditos.reservar(db, bia, [Compra("a", "phone", 5)])
    with pytest.raises(Recusa) as recusa:
        creditos.reservar(db, bia, [Compra("b", "phone", 5)])
    assert recusa.value.status == 409 and db.query(CreditEntry).count() == 1


def test_reserva_trava_a_linha_do_membro(db, equipe, monkeypatch):
    from sqlalchemy.dialects import postgresql
    sql = []
    original = db.query

    def espiar(*a, **k):
        consulta = original(*a, **k)
        travar = consulta.__class__.with_for_update

        def _travar(self, *x, **y):
            nova = travar(self, *x, **y)
            sql.append(str(nova.statement.compile(dialect=postgresql.dialect())))
            return nova
        monkeypatch.setattr(consulta.__class__, "with_for_update", _travar, raising=False)
        monkeypatch.setattr(db, "query", original)
        return consulta
    monkeypatch.setattr(db, "query", espiar)
    creditos.reservar(db, db.get(Member, BIA), [Compra("a", "email", 1)])
    assert "FROM members" in sql[0] and "FOR NO KEY UPDATE" in sql[0]


def test_mes_vira_em_brasilia(db, equipe):
    ana = db.get(Member, ANA)
    inicio = creditos.inicio_do_mes()
    assert inicio.astimezone(creditos.FUSO).day == 1 and inicio.hour == 3
    for n, quando in enumerate((inicio, inicio - timedelta(seconds=1))):
        db.add(CreditEntry(org_id=equipe, user_id=ANA, operation="email", credits=1 + n * 10,
                           status="done", key=f"k{n}", created_at=quando))
    db.commit()
    assert creditos.usado_no_mes(db, ana) == 1


def test_so_admin_muda_limite_e_so_da_propria_equipe(db, como, equipe):
    assert como(BIA).patch(f"/api/credits/limits/{BIA}", json={"limit": None}).status_code == 403
    assert como(ANA).patch(f"/api/credits/limits/{CAIO}", json={"limit": 1}).status_code == 404
    for ruim in ({}, {"limit": -1}, {"limit": "x"}):
        assert como(ANA).patch(f"/api/credits/limits/{BIA}", json=ruim).status_code == 422
    assert como(ANA).patch(f"/api/credits/limits/{BIA}", json={"limit": 0}).json()["limit"] == 0
    assert como(ANA).patch(f"/api/credits/limits/{BIA}", json={"limit": None}).json()["limit"] is None


# ── Resumo e extrato ─────────────────────────────────────────────────────────
def test_resumo_mostra_a_equipe_so_para_admin(db, como, equipe, fora):
    _revelar(como(BIA))
    r = como(ANA).get("/api/credits/summary").json()
    assert r["connected"] and r["balance"] == 100 and r["used_month"] == 0 and r["limit"] is None
    assert {m["user_id"]: m["used_month"] for m in r["team"]} == {ANA: 0, BIA: 6}
    bia = como(BIA).get("/api/credits/summary")
    assert bia.json()["used_month"] == 6 and "team" not in bia.json()
    assert "chave-" not in bia.text


def test_saldo_nulo_quando_a_lusha_nao_responde_ou_sem_chave(db, como, equipe, fora, monkeypatch):
    chamadas = []
    monkeypatch.setattr(lusha_prospecting, "get_account_usage", lambda c: chamadas.append(c))
    for _ in range(3):
        assert como(ANA).get("/api/credits/summary").json()["balance"] is None
    assert len(chamadas) == 1
    db.get(Profile, ANA).lusha_api_key = None
    db.commit()
    r = como(ANA).get("/api/credits/summary").json()
    assert r["connected"] is False and r["balance"] is None


def test_extrato_admin_ve_a_equipe_e_vendedor_so_o_seu(db, como, equipe, fora):
    for quem in (ANA, BIA, CAIO):
        assert _revelar(como(quem)).status_code == 200
    todos = como(ANA).get("/api/credits/entries").json()
    assert todos["total"] == 4 and todos["credits"] == 12
    assert {e["user"]["name"] for e in todos["entries"]} == {"Ana", "Bia"}
    assert como(ANA).get(f"/api/credits/entries?user_id={BIA}").json()["total"] == 2
    da_bia = como(BIA).get(f"/api/credits/entries?user_id={ANA}").json()
    assert {e["user"]["id"] for e in da_bia["entries"]} == {BIA}
    assert "sol.com.br" not in str(todos) and "+5541" not in str(todos)


def test_extrato_filtra_periodo_e_pagina(db, como, equipe):
    from datetime import UTC, datetime
    # 01h UTC do dia 10 ainda é dia 9 em Brasília.
    for n, quando in enumerate((datetime(2026, 11, 10, 1, tzinfo=UTC),
                                datetime(2026, 11, 10, 12, tzinfo=UTC))):
        db.add(CreditEntry(org_id=equipe, user_id=ANA, operation="email", credits=1,
                           status="done", key=f"k{n}", created_at=quando))
    db.commit()
    ver = lambda q: como(ANA).get("/api/credits/entries?" + q)  # noqa: E731
    assert ver("from=2026-11-10").json()["total"] == 1
    assert ver("to=2026-11-09").json()["total"] == 1
    assert ver("from=2026-11-09&to=2026-11-10").json()["total"] == 2
    p2 = ver("per_page=1&page=2").json()
    assert p2["total"] == 2 and len(p2["entries"]) == 1
    assert ver("from=ontem").status_code == 422 and ver("from=0001-01-01").status_code == 422


# ── Quem vê o dado pago ──────────────────────────────────────────────────────
def test_dado_pago_nao_entra_na_base_comum_nem_aparece_para_colega(db, como, equipe, fora):
    _revelar(como(ANA))
    pessoa = db.query(Person).one()
    assert (pessoa.full_name, pessoa.company_domain, pessoa.linkedin_slug) == (None, None, None)
    assert db.query(Reveal).one().user_id == ANA
    como(BIA).post("/api/people-search", json={"titles": ["Diretora"]})
    r = como(BIA).post("/api/people-search", json={"titles": ["Diretora"]}).json()
    assert r["people"][0]["paid"] is None
    assert _revelar(como(BIA)).json()["credits"] == 6


def _ficha(db, **campos):
    empresa = Lead(user_id=ANA, raw_input_domain="sol.com.br", domain="sol.com.br",
                   company_name="Sol")
    dm = DecisionMaker(name="Pessoa l1", **{"source": "lusha", "lusha_contact_id": "l1",
                                            "can_reveal": _contato()["can_reveal"], **campos})
    empresa.decision_makers = [dm]
    db.add(empresa)
    db.commit()
    return dm.id


def test_ficha_e_busca_sao_a_mesma_compra(db, como, equipe, fora):
    dm_id = _ficha(db)
    rota = f"/api/decision-makers/{dm_id}/reveal"
    antes = como(ANA).get(rota).json()
    assert antes["credits"] == 6 and antes["contact"] is None and not antes["lookup"]
    _revelar(como(ANA))
    r = como(ANA).post(rota, json={}).json()
    assert r["ja_revelado"] and r["creditos_gastos"] == 0 and len(fora.enrich) == 1
    assert como(ANA).get(rota).json()["contact"]["phone"] == r["contato"]["phone"]
    da_bia = como(BIA).get(rota).json()
    assert da_bia["contact"] is None and da_bia["credits"] == 6
    db.expire_all()
    assert db.get(DecisionMaker, dm_id).phone is None
    assert como(CAIO).get(rota).status_code == 404 and como(CAIO).post(rota).status_code == 404


def test_procurar_pelo_nome_so_com_pedido_expresso(db, como, equipe, fora, monkeypatch):
    chamadas = []

    def achar(**k):
        chamadas.append(k)
        return {"provider": "lusha", "credits": 6, "title": "CEO",
                "emails": [{"email": "p@sol.com.br", "status": "valid", "confidence": 92}],
                "phones": [{"e164": "+5541988887777", "type": "mobile", "confidence": 92}]}
    monkeypatch.setattr(lusha, "find_contacts", achar)
    dm_id = _ficha(db, source="free", lusha_contact_id=None, can_reveal=None)
    rota = f"/api/decision-makers/{dm_id}/reveal"
    assert como(ANA).get(rota).json()["lookup"] is True
    assert como(ANA).post(rota, json={}).status_code == 422 and not chamadas
    r = como(ANA).post(rota, json={"lookup": True}).json()
    assert r["creditos_gastos"] == 6 and r["contato"]["phone"] == "+5541988887777"
    assert como(ANA).post(rota, json={"lookup": True}).json()["ja_revelado"] and len(chamadas) == 1
    assert _linhas(db) == {"email": ("done", 1), "phone": ("done", 5)}


def test_quem_nao_pode_gastar_nao_gasta(db, como, equipe, fora, monkeypatch):
    monkeypatch.setattr(creditos, "pode", lambda membro, chave: False)
    assert _revelar(como(BIA)).status_code == 403 and not fora.enrich


# ── Pedido de remoção ────────────────────────────────────────────────────────
def _bloquear(db, tipo, valor):
    db.add(optout.OptOut(kind=tipo, value_hash=optout.hash_value(tipo, valor),
                         status=optout.STATUS_CONFIRMED, confirmed_at=utcnow()))
    optout.purge(db, tipo, valor)
    db.commit()


def test_remocao_apaga_o_pago_e_nao_compra_de_novo(db, como, equipe, fora):
    fora.respostas = {"l1": _pago("l1", linkedin_url=LI)}
    _revelar(como(ANA))
    _bloquear(db, "linkedin", "pessoa-teste")
    db.expire_all()
    assert db.query(Reveal).one().contacts is None
    r = _revelar(como(ANA)).json()
    assert r["people"] == {} and r["credits"] == 0 and len(fora.enrich) == 1


def test_email_bloqueado_nao_e_guardado_nem_mostrado(db, como, equipe, fora):
    _bloquear(db, "email", "l1@sol.com.br")
    r = _revelar(como(ANA))
    assert "l1@sol.com.br" not in r.text and r.json()["people"]["l1"]["phones"]
    assert "l1@sol.com.br" not in str(db.query(Reveal).one().contacts)


# ── Salvar no CRM ────────────────────────────────────────────────────────────
def test_salvar_vira_contato_da_equipe_e_abre_a_ficha(db, como, equipe, fora):
    dm_id = _ficha(db)
    salvar = lambda quem, **c: como(quem).post("/api/people-search/save", json=c)  # noqa: E731
    assert salvar(ANA, id="l1").status_code == 404
    _revelar(como(ANA))
    assert salvar(BIA, id="l1").status_code == 404
    r = salvar(ANA, dm_id=dm_id)
    assert r.status_code == 201 and r.json()["created"], r.text
    contato = db.query(Contact).one()
    assert (contato.org_id, contato.owner_id, contato.email, contato.source) == (
        equipe, ANA, "l1@sol.com.br", "Lusha")
    assert contato.lead_id == db.query(Lead).one().id
    assert {e.contact_id for e in db.query(CreditEntry)} == {contato.id}
    da_bia = como(BIA).get(f"/api/decision-makers/{dm_id}/reveal").json()
    assert da_bia["saved"] and da_bia["contact"]["phone"] == contato.phone_e164
    assert como(BIA).post(f"/api/decision-makers/{dm_id}/reveal").json()["ja_revelado"]
    assert salvar(ANA, id="l1").json() == {**r.json(), "created": False}
    assert db.query(Contact).count() == 1 and len(fora.enrich) == 1


def test_salvar_cria_a_empresa_que_falta(db, como, equipe, fora):
    _revelar(como(ANA))
    r = como(ANA).post("/api/people-search/save", json={"id": "l1"}).json()
    empresa = db.get(Lead, r["lead_id"])
    assert (empresa.company_name, empresa.domain, empresa.org_id) == ("Sol", "sol.com.br", equipe)


def test_salvar_avisa_nome_repetido(db, como, equipe):
    corpo = {"person": {"name": "Maria Souza", "title": "Sócia", "company_name": "Sol"}}
    assert como(ANA).post("/api/people-search/save", json=corpo).status_code == 201
    r = como(ANA).post("/api/people-search/save", json=corpo)
    assert r.status_code == 409 and r.json()["detail"]["duplicate"]["name"] == "Maria Souza"
    r = como(ANA).post("/api/people-search/save", json={**corpo, "allow_duplicate": True})
    assert r.status_code == 201 and db.query(Lead).count() == 1
    assert {c.source for c in db.query(Contact)} == {"Receita Federal"}


def test_salvar_em_empresa_de_outra_equipe(db, como, equipe):
    alheia = Lead(user_id=CAIO, raw_input_domain="lua.com.br", company_name="Lua")
    db.add(alheia)
    db.commit()
    r = como(ANA).post("/api/people-search/save",
                       json={"person": {"name": "Maria"}, "lead_id": alheia.id})
    assert r.status_code == 422 and not db.query(Contact).count()


# ── Extensão ─────────────────────────────────────────────────────────────────
def test_pago_na_busca_vale_na_extensao(db, como, equipe, fora):
    fora.respostas = {"l1": _pago("l1", linkedin_url=LI)}
    _revelar(como(ANA))
    assert pagos.por_linkedin(db, ANA, "pessoa-teste")["emails"][0]["email"] == "l1@sol.com.br"
    assert pagos.por_linkedin(db, BIA, "pessoa-teste") is None


def test_conectar_a_chave_nao_gasta_credito(monkeypatch):
    urls = []

    def get(url, **k):
        urls.append(url)
        return SimpleNamespace(status_code=200)
    monkeypatch.setattr(lusha.requests, "get", get)
    assert lusha.credencial_valida("chave-de-teste-123") and urls == [lusha._USO_URL]


@pytest.fixture
def papel(db, equipe):
    """Tira permissões da Bia, como um papel criado pela equipe."""
    def _papel(**negadas):
        p = Role(org_id=equipe, name="Restrito",
                 permissions=arrumar({k.replace("__", "."): v for k, v in negadas.items()}))
        db.add(p)
        db.flush()
        db.get(Member, BIA).role_id = p.id
        db.commit()
    return _papel


@pytest.fixture
def na_extensao(db, como, monkeypatch):
    chamadas = []

    def achar(**k):
        chamadas.append(k)
        return {"provider": "lusha", "credits": 6, "title": "CEO",
                "emails": [{"email": "p@sol.com.br", "status": "valid", "confidence": 92}],
                "phones": [{"e164": "+5541988887777", "type": "mobile", "confidence": 92}]}
    monkeypatch.setattr(lusha, "find_contacts", achar)
    pessoa = Person(dedupe_key="li:pessoa-teste", linkedin_slug="pessoa-teste",
                    full_name="Pessoa Teste", company_name_raw="Sol")
    db.add(pessoa)
    db.commit()

    def pedir(user_id, rota, **corpo):
        cliente = como(user_id)
        cliente.app.include_router(extension.router)
        cliente.app.dependency_overrides[extension.get_ext_user] = lambda: {"sub": user_id}
        return cliente.post(f"/api/extension/{rota}", json={"person_id": pessoa.id, **corpo})
    return SimpleNamespace(pedir=pedir, chamadas=chamadas)


def test_extensao_entra_no_extrato_e_nao_cobra_duas_vezes(db, equipe, na_extensao):
    for _ in range(2):
        r = na_extensao.pedir(ANA, "reveal", kind="both")
        assert r.status_code == 200 and "+5541988887777" in r.text, r.text
    assert len(na_extensao.chamadas) == 1
    assert _linhas(db) == {"email": ("done", 1), "phone": ("done", 5)}


def test_extensao_respeita_o_limite_e_o_papel(db, equipe, na_extensao, papel):
    db.get(Member, ANA).credit_limit = 5
    db.commit()
    papel(credits__spend=False)
    for quem in (ANA, BIA):
        assert na_extensao.pedir(quem, "reveal", kind="both").status_code == 200
    assert not na_extensao.chamadas and not db.query(CreditEntry).count()


def test_papel_sem_credito_nao_gasta_em_nenhum_caminho(db, como, equipe, fora, papel):
    dm_id = _ficha(db)
    papel(credits__spend=False)
    assert _revelar(como(BIA)).status_code == 403
    assert como(BIA).post(f"/api/decision-makers/{dm_id}/reveal").status_code == 403
    assert como(BIA).post("/api/people-search", json={"titles": ["CTO"]}).status_code == 403
    assert como(BIA).get("/api/credits/summary").json()["can_spend"] is False
    assert not fora.enrich and not fora.buscas and not db.query(CreditEntry).count()


def test_buscar_decisores_nunca_chama_a_lusha(db, como, equipe, na_extensao, monkeypatch):
    dm_id = _ficha(db)
    monkeypatch.setattr(enrichment, "find_decision_makers", lambda **k: [{"name": "Rui Dias"}])
    lead_id = db.get(DecisionMaker, dm_id).lead_id
    r = como(ANA).post("/api/decisores", json={"lead_id": lead_id, "roles": ["CEO"]})
    assert r.status_code == 200 and not na_extensao.chamadas and not db.query(CreditEntry).count()


def test_criar_empresa_exige_permissao(db, como, equipe, na_extensao, papel):
    papel(companies__create=False)
    assert como(BIA).post("/api/enrich", json={"domain": "sol.com.br"}).status_code == 403
    assert na_extensao.pedir(BIA, "save").status_code == 403
    assert not db.query(Lead).count()
    assert na_extensao.pedir(ANA, "save").status_code == 200


# ── A mesma pessoa pela ficha e pela busca ───────────────────────────────────
@pytest.fixture
def na_ficha(db, equipe, monkeypatch):
    chamadas = []

    def achar(**pedido):
        chamadas.append(pedido)
        return {"emails": [{"email": "l1@sol.com.br", "status": "valid", "confidence": 90}],
                "phones": [{"e164": "+5541988881234", "type": "mobile", "confidence": 90}],
                "title": "Diretora", "credits": 6}

    monkeypatch.setattr(lusha, "find_contacts", achar)
    empresa = Lead(user_id=ANA, org_id=equipe, raw_input_domain="sol.com.br", domain="sol.com.br",
                   company_name="Sol", status="imported")
    db.add(empresa)
    db.flush()
    dm = DecisionMaker(lead_id=empresa.id, name="Pessoa l1", linkedin_url=LI, source="free",
                       revealed=False)
    db.add(dm)
    db.commit()
    return SimpleNamespace(rota=f"/api/decision-makers/{dm.id}/reveal", chamadas=chamadas)


def test_comprado_na_ficha_pode_ser_salvo_pela_busca(db, como, na_ficha, fora):
    assert como(ANA).post(na_ficha.rota, json={"lookup": True}).status_code == 200
    fora.achados = [_contato("l1", linkedin_url=LI)]
    busca = {"titles": ["CTO"]}
    pessoa = como(ANA).post("/api/people-search", json=busca).json()["people"][0]
    assert pessoa["paid"] and pessoa["contact_id"] is None
    r = como(ANA).post("/api/people-search/save", json={"id": "l1", "seal": pessoa["seal"]})
    assert r.status_code == 201
    contato = db.query(Contact).one()
    depois = como(ANA).post("/api/people-search", json=busca).json()["people"][0]
    assert depois["contact_id"] == contato.id
    compras = db.query(CreditEntry).filter(CreditEntry.key.like("reveal:%"))
    assert {e.contact_id for e in compras} == {contato.id}


def test_ficha_cobra_so_o_que_a_busca_nao_comprou(db, como, na_ficha, fora):
    fora.respostas = {"l1": _pago("l1", linkedin_url=LI)}
    assert _revelar(como(ANA), fields=["emails"]).json()["credits"] == 1
    preco = como(ANA).get(na_ficha.rota).json()
    assert preco["fields"] == ["phones"] and preco["credits"] > 0
    r = como(ANA).post(na_ficha.rota, json={"lookup": True, "reveal": ["phones"]}).json()
    assert r["contato"]["phone"] and not na_ficha.chamadas
    assert como(ANA).get(na_ficha.rota).json()["credits"] == 0
