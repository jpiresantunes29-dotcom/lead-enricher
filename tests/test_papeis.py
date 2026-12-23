"""Papéis e grupos: catálogo, alcance, telas, atribuição e convite com papel."""
import re

import pytest
from sqlalchemy import event

from main import app
from models.database import Contact, Invite, Lead, Member, Org, Role, TeamMember
from routers import roles
from services import convites
from services import permissoes as p
from tests.test_equipe import (  # noqa: F401
    ANA, BIA, CAIO, DUDA, _aceitar, _contato, _entrar, _negocio, _ok, _recusa, como, db,
    enviados,
)

# Enquanto main.py não ligar as rotas, o teste liga.
if "/api/roles" not in {getattr(r, "path", "") for r in app.routes}:
    app.include_router(roles.router)

LEITURA = next(x for x in p.papeis_prontos() if x["name"] == "Só leitura")["permissions"]


def _papel(c, nome="Consulta", **mudancas):
    corpo = {"name": nome, "permissions": {k.replace("__", "."): v for k, v in mudancas.items()}}
    return _ok(c.post("/api/roles", json=corpo), 201)["id"]


def _dar(como, user_id, papel):
    return _ok(como(ANA).patch(f"/api/team/members/{user_id}",
                               json={"role": "seller", "role_id": papel}))


def _grupo(c, nome, *pessoas, lider=None):
    return _ok(c.post("/api/teams", json={"name": nome, "members": [
        {"user_id": u, "leader": u == lider} for u in pessoas]}), 201)


def _nomes(c, rota="/api/contacts", chave="contacts"):
    return {x["name"] for x in _ok(c.get(rota))[chave]}


# ── Catálogo ─────────────────────────────────────────────────────────────────
def test_padrao_e_o_comportamento_de_sempre_e_o_catalogo_nao_tem_gestao_de_pessoas():
    assert {k: v for k, v in p.PADRAO.items() if v not in (True, "all")} == {
        "companies.delete": "mine", "contacts.edit": "mine", "contacts.delete": "mine",
        "deals.edit": "mine", "deals.delete": "mine", "reports.team": "mine",
        "products.manage": False, "crm.manage": False}
    assert not [k for k in p.CATALOGO if k.split(".")[0] in ("team", "roles", "members", "billing")]
    for pronto in p.papeis_prontos():
        assert pronto["permissions"] == p.arrumar(pronto["permissions"])
    assert not any(v in (True,) for v in LEITURA.values())


def test_arrumar_ignora_o_desconhecido_nega_o_estranho_e_limita_a_edicao(caplog):
    p.FALTAS.clear()
    feito = p.arrumar({"team.manage": True, "deals.view": "mine", "deals.edit": "all",
                       "contacts.view": "tudo", "products.manage": 1, "credits.spend": "sim"})
    assert "team.manage" not in feito and "team.manage" in p.FALTAS
    assert "team.manage" in caplog.text
    assert feito["deals.edit"] == "mine"
    assert feito["contacts.view"] == "mine"
    assert feito["products.manage"] is False and feito["credits.spend"] is False


def test_permissao_desconhecida_e_negada_ate_o_administrador_tem_tudo_do_catalogo():
    p.FALTAS.clear()
    admin = Member(user_id=ANA, org_id="o", role="admin", role_id=9)
    vendedor = Member(user_id=BIA, org_id="o", role="seller")
    assert all(p.pode(admin, c) for c in p.CATALOGO)
    assert not p.pode(vendedor, "nao.existe") and "nao.existe" in p.FALTAS


def test_papel_sumido_ou_de_outra_organizacao_nega(como, db):
    _entrar(como, BIA)
    alheio = _papel(como(DUDA), "De fora", products__manage=True)
    db.get(Member, BIA).role_id = alheio
    db.commit()
    bia = db.get(Member, BIA)
    assert not p.pode(bia, "products.manage") and not p.pode(bia, "deals.edit")
    assert p.alcance(db, bia, "deals") == {BIA}


# ── Alcance ──────────────────────────────────────────────────────────────────
def test_alcance_por_nivel_custa_no_maximo_uma_consulta(como, db):
    _entrar(como, BIA), _entrar(como, CAIO)
    _dar(como, BIA, _papel(como(ANA), deals__view="team", deals__edit="mine"))
    _grupo(como(ANA), "Sul", BIA, CAIO)
    bia = db.get(Member, BIA)
    p.pode(bia, "deals.view")
    feitas = []
    contar = lambda *a: feitas.append(a[2])  # noqa: E731
    event.listen(db.get_bind(), "before_cursor_execute", contar)
    try:
        for _ in range(20):
            assert p.alcance(db, bia, "deals") == {BIA, CAIO}
            assert p.alcance(db, bia, "deals", "edit") == {BIA}
            assert p.pode_mexer(db, bia, "deals.view", CAIO)
            assert not p.pode_mexer(db, bia, "deals.view", ANA)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", contar)
    assert len(feitas) == 1
    assert p.alcance(db, db.get(Member, ANA), "deals") is None
    assert p.alcance(db, db.get(Member, CAIO), "deals") is None


def test_grupo_mudado_vale_na_hora(como, db):
    _entrar(como, BIA), _entrar(como, CAIO)
    _contato(como(CAIO), "Do Caio"), _contato(como(BIA), "Da Bia"), _contato(como(ANA), "Da Ana")
    assert len(_nomes(como(BIA))) == 3
    _dar(como, BIA, _papel(como(ANA), contacts__view="team"))
    assert _nomes(como(BIA)) == {"Da Bia"}
    grupo = _grupo(como(ANA), "Sul", BIA, CAIO)
    assert _nomes(como(BIA)) == {"Da Bia", "Do Caio"}
    _ok(como(ANA).put(f"/api/teams/{grupo['id']}", json={
        "name": "Sul", "members": [{"user_id": BIA}, {"user_id": ANA}]}))
    assert _nomes(como(BIA)) == {"Da Bia", "Da Ana"}
    _ok(como(ANA).delete(f"/api/teams/{grupo['id']}"), 204)
    assert _nomes(como(BIA)) == {"Da Bia"}


def test_empresas_so_com_o_codigo_da_pessoa(como, db):
    _entrar(como, BIA), _entrar(como, CAIO)
    org = db.get(Member, ANA).org_id
    for dono, site in ((ANA, "a.com.br"), (BIA, "b.com.br"), (CAIO, "c.com.br")):
        db.add(Lead(user_id=ANA, owner_id=dono, org_id=org, raw_input_domain=site, domain=site))
    db.commit()

    def ve(user_id):
        sites = {d for (d,) in db.query(Lead.domain).filter(p.empresas_do_papel(user_id))}
        membro = db.get(Member, user_id)
        assert sites == {d for (d,) in db.query(Lead.domain).filter(p.condicao_de_empresas(membro))}
        return "".join(sorted(s[0] for s in sites))

    papel = _papel(como(ANA), companies__view="mine")
    assert ve(ANA) == ve(BIA) == "abc"
    _dar(como, BIA, papel)
    assert ve(BIA) == "b"
    _ok(como(ANA).put(f"/api/roles/{papel}", json={
        "name": "Consulta", "permissions": {"companies.view": "team"}}))
    assert ve(BIA) == "b"
    _grupo(como(ANA), "Sul", BIA, CAIO)
    assert ve(BIA) == "bc" and ve(ANA) == "abc"

    _ok(como(ANA).put(f"/api/roles/{papel}", json={
        "name": "Consulta", "permissions": {"companies.edit": "mine", "companies.delete": "none"}}))
    da_ana, da_bia = (db.query(Lead).filter(Lead.owner_id == u).one() for u in (ANA, BIA))
    p.conferir_empresa(db, BIA, da_bia)
    for empresa, acao in ((da_ana, "edit"), (da_bia, "delete")):
        with pytest.raises(p.HTTPException) as erro:
            p.conferir_empresa(db, BIA, empresa, acao)
        assert erro.value.status_code == 403


# ── Pessoas (contatos) ───────────────────────────────────────────────────────
def test_contato_fora_do_alcance_some_de_tudo(como, db):
    _entrar(como, BIA)
    da_ana = _ok(como(ANA).post("/api/contacts", json={
        "name": "Rui Ana", "email": "rui@cliente.com.br"}), 201)["id"]
    meu = _contato(como(BIA), "Rui Bia")
    _dar(como, BIA, _papel(como(ANA), contacts__view="mine"))
    bia = como(BIA)
    assert _ok(bia.get("/api/contacts"))["total"] == 1
    assert "Rui Ana" not in bia.get("/api/contacts/export.csv").text
    assert [x["id"] for x in _ok(bia.get("/api/search?q=Rui"))["contacts"]] == [meu]
    for metodo, rota in (("GET", ""), ("DELETE", ""), ("POST", "/opt-out")):
        assert bia.request(metodo, f"/api/contacts/{da_ana}{rota}").status_code == 404
    assert _ok(bia.post("/api/contacts/bulk", json={
        "ids": [da_ana, meu], "action": "opt_out"})) == {"done": 1, "skipped": 1}
    igual = bia.post("/api/contacts", json={"name": "Outro", "email": "rui@cliente.com.br"})
    _recusa(igual, 409, "outro responsável")
    assert "Rui Ana" not in igual.text and db.get(Contact, da_ana).opted_out_at is None


def test_editar_do_grupo_e_nunca_excluir(como):
    _entrar(como, BIA), _entrar(como, CAIO)
    do_caio, da_ana = _contato(como(CAIO), "Do Caio"), _contato(como(ANA), "Da Ana")
    _grupo(como(ANA), "Sul", BIA, CAIO)
    _dar(como, BIA, _papel(como(ANA), contacts__edit="team", contacts__delete="none"))
    bia = como(BIA)
    _ok(bia.patch(f"/api/contacts/{do_caio}", json={"job_title": "Compras"}))
    _recusa(bia.patch(f"/api/contacts/{da_ana}", json={"job_title": "x"}), 403, "responsável")
    ficha = _ok(bia.get(f"/api/contacts/{do_caio}"))
    assert ficha["can_edit"] and not ficha["can_delete"]
    _recusa(bia.delete(f"/api/contacts/{do_caio}"), 403, "excluir pessoas")
    assert _ok(bia.post("/api/contacts/bulk", json={
        "ids": [do_caio], "action": "delete"})) == {"done": 0, "skipped": 1}


def test_so_leitura_nao_muda_nada(como):
    _entrar(como, BIA)
    pessoa, negocio = _contato(como(BIA)), _negocio(como(BIA))
    _ok(como(BIA).post("/api/quotes", json={"deal_id": negocio}), 201)
    papel = _ok(como(ANA).post("/api/roles", json={"name": "Consulta", "permissions": LEITURA}), 201)
    _dar(como, BIA, papel["id"])
    bia = como(BIA)
    for rota in ("/api/contacts", f"/api/contacts/{pessoa}", "/api/products", "/api/quotes",
                 "/api/reports/sales", "/api/home", "/api/dashboard/metrics"):
        _ok(bia.get(rota))
    arquivo = {"file": ("a.csv", b"nome\nx", "text/csv")}
    for resposta in (
        bia.post("/api/contacts", json={"name": "x"}),
        bia.patch(f"/api/contacts/{pessoa}", json={"name": "x"}),
        bia.delete(f"/api/contacts/{pessoa}"),
        bia.post("/api/contacts/import/preview", files=arquivo),
        bia.get("/api/contacts/export.csv"),
        bia.get("/api/products/export.csv"),
        bia.get("/api/reports/team.csv"), bia.get("/api/reports/sales.csv"),
        bia.get("/api/reports/activities.csv"), bia.get("/api/reports/quotes.csv"),
        bia.post("/api/quotes", json={"deal_id": negocio}),
        bia.post("/api/products", json={"name": "x"}),
    ):
        assert resposta.status_code == 403, resposta.text
    lista = _ok(bia.get("/api/quotes"))["quotes"]
    assert [q["can_edit"] for q in lista] == [False]
    assert _ok(bia.get("/api/quotes/deals")) == []


# ── Produtos, negócios e relatórios ──────────────────────────────────────────
def test_papel_libera_produtos_e_precos_sem_dar_a_equipe(como):
    _entrar(como, BIA)
    _recusa(como(BIA).post("/api/products", json={"name": "Licença"}), 403)
    _dar(como, BIA, _papel(como(ANA), products__manage=True))
    bia = como(BIA)
    _ok(bia.post("/api/products", json={"name": "Licença"}), 201)
    assert _ok(bia.get("/api/products"))["can_manage"]
    _ok(bia.post("/api/price-tables", json={"name": "Atacado"}), 201)
    assert _ok(bia.get("/api/price-tables"))["can_manage"]
    for metodo, rota, corpo in (
        ("PATCH", f"/api/team/members/{BIA}", {"role": "admin"}),
        ("POST", "/api/team/invites", {"email": "x@acme.com.br"}),
        ("GET", "/api/roles", None),
        ("POST", "/api/roles", {"name": "Meu", "permissions": {}}),
        ("POST", "/api/roles/preview", {"permissions": {}}),
        ("POST", "/api/teams", {"name": "Meu"}),
    ):
        _recusa(bia.request(metodo, rota, json=corpo), 403, "administrador")


def test_orcamento_segue_o_negocio(como, db):
    _entrar(como, BIA), _entrar(como, CAIO)
    do_caio, da_ana = _negocio(como(CAIO), "Do Caio"), _negocio(como(ANA), "Da Ana")
    q_caio = _ok(como(CAIO).post("/api/quotes", json={"deal_id": do_caio}), 201)["id"]
    q_ana = _ok(como(ANA).post("/api/quotes", json={"deal_id": da_ana}), 201)["id"]
    _grupo(como(ANA), "Sul", BIA, CAIO)
    _dar(como, BIA, _papel(como(ANA), deals__view="team", deals__edit="team"))
    bia = como(BIA)
    assert [(q["id"], q["can_edit"]) for q in _ok(bia.get("/api/quotes"))["quotes"]] == [(q_caio, True)]
    assert [n["id"] for n in _ok(bia.get("/api/quotes/deals"))] == [do_caio]
    _ok(bia.put(f"/api/quotes/{q_caio}", json={"items": [
        {"description": "Plano", "quantity": 1, "unit_cents": 100}]}))
    assert _ok(bia.post(f"/api/quotes/{q_caio}/link"))["link_path"]
    for metodo, rota in (("GET", ""), ("DELETE", ""), ("POST", "/link"), ("POST", "/duplicate")):
        assert bia.request(metodo, f"/api/quotes/{q_ana}{rota}").status_code == 404
    assert bia.post("/api/quotes", json={"deal_id": da_ana}).status_code == 404


def test_relatorios_seguem_o_alcance(como):
    _entrar(como, BIA), _entrar(como, CAIO)
    for quem, nome in ((ANA, "Da Ana"), (BIA, "Da Bia"), (CAIO, "Do Caio")):
        negocio = _negocio(como(quem), nome)
        _ok(como(quem).post("/api/quotes", json={"deal_id": negocio}), 201)
        _ok(como(quem).post(f"/api/deals/{negocio}/close", json={"status": "won"}))
    _grupo(como(ANA), "Sul", BIA, CAIO)

    def numeros():
        bia = como(BIA)
        return (_ok(bia.get("/api/reports/sales"))["summary"]["won"]["count"],
                _ok(bia.get("/api/reports/quotes"))["total"]["count"],
                _ok(bia.get("/api/home"))["won_month"]["count"],
                {x["name"] for x in _ok(bia.get("/api/reports/team"))["people"]})

    assert numeros() == (3, 3, 3, {"Bia"})
    _dar(como, BIA, _papel(como(ANA), "Próprios", deals__view="mine"))
    assert numeros() == (1, 1, 1, {"Bia"})
    _dar(como, BIA, _papel(como(ANA), "Gestor", deals__view="mine", reports__team="team"))
    assert numeros() == (2, 2, 1, {"Bia", "Caio"})
    planilha = como(BIA).get("/api/reports/sales.csv").text
    assert "Da Bia" in planilha and "Do Caio" not in planilha and "Da Ana" not in planilha


# ── Papéis ───────────────────────────────────────────────────────────────────
def test_cria_edita_e_lista(como, db):
    ana = como(ANA)
    feito = _ok(ana.post("/api/roles", json={
        "name": "  Pré   vendas ", "permissions": {"deals.view": "mine", "team.manage": True}}), 201)
    assert feito["name"] == "Pré vendas" and feito["ignored"] == ["team.manage"]
    assert feito["permissions"]["deals.view"] == "mine"
    assert "team.manage" not in db.get(Role, feito["id"]).permissions
    editado = _ok(ana.put(f"/api/roles/{feito['id']}", json={
        "name": "PRÉ VENDAS", "permissions": {"deals.view": "all"}}))
    assert editado["permissions"]["deals.view"] == "all"
    tela = _ok(ana.get("/api/roles"))
    assert [r["name"] for r in tela["roles"]] == ["PRÉ VENDAS"]
    assert [t["name"] for t in tela["templates"]] == ["Pré-vendas", "Vendas", "Gestor", "Só leitura"]
    assert {x["key"] for g in tela["catalog"] for x in g["permissions"]} == set(p.CATALOGO)
    assert all(x["label"] and x["help"] for g in tela["catalog"] for x in g["permissions"])


@pytest.mark.parametrize("corpo,status", [
    ({"name": "", "permissions": {}}, 422), ({"name": "x" * 61, "permissions": {}}, 422),
    ({"name": "a\u0000", "permissions": {}}, 422), ({"name": "x"}, 422),
    ({"name": "x", "permissions": {"deals.view": "none"}}, 422),
    ({"name": "x", "permissions": {"deals.export": "all"}}, 422),
    ({"name": "x", "permissions": {"deals.export": 1}}, 422),
    ({"name": "x", "permissions": {f"a{i}": True for i in range(101)}}, 422),
    ({"name": "Administrador", "permissions": {}}, 409), ({"name": "vendedor", "permissions": {}}, 409),
    ({"name": "consulta", "permissions": {}}, 409),
])
def test_papel_invalido_ou_repetido(como, corpo, status):
    _papel(como(ANA))
    assert como(ANA).post("/api/roles", json=corpo).status_code == status


def test_outra_organizacao_responde_404(como):
    papel, grupo = _papel(como(DUDA)), _grupo(como(DUDA), "Norte", DUDA)["id"]
    ana = como(ANA)
    corpo = {"name": "x", "permissions": {}}
    for resposta in (
        ana.put(f"/api/roles/{papel}", json=corpo), ana.delete(f"/api/roles/{papel}"),
        ana.put(f"/api/teams/{grupo}", json={"name": "x"}), ana.delete(f"/api/teams/{grupo}"),
        ana.post("/api/teams", json={"name": "x", "members": [{"user_id": DUDA}]}),
        ana.post("/api/roles/preview", json={"permissions": {}, "user_id": DUDA}),
        ana.patch(f"/api/team/members/{ANA}", json={"role": "seller", "role_id": papel}),
        ana.post("/api/team/invites", json={"email": "x@acme.com.br", "role_id": papel}),
        ana.post("/api/team/invites", json={"email": "x@acme.com.br", "team_id": grupo}),
    ):
        assert resposta.status_code == 404, resposta.text


def test_papel_em_uso_so_sai_com_substituto(como, db):
    _entrar(como, BIA)
    ana = como(ANA)
    velho, novo = _papel(ana, "Velho"), _papel(ana, "Novo", deals__view="mine")
    _dar(como, BIA, velho)
    _ok(como(ANA).post("/api/team/invites", json={"email": "caio@acme.com.br", "role_id": velho}), 201)
    _recusa(como(ANA).delete(f"/api/roles/{velho}"), 409, "1 pessoa e 1 convite em aberto")
    assert como(ANA).delete(f"/api/roles/{velho}?move_to={velho}").status_code == 422
    assert como(ANA).delete(f"/api/roles/{velho}?move_to=999").status_code == 404
    assert como(ANA).delete(f"/api/roles/{velho}?move_to=admin").status_code == 422
    _ok(como(ANA).delete(f"/api/roles/{velho}?move_to={novo}"), 204)
    assert db.get(Member, BIA).role_id == novo
    tela = _ok(como(ANA).get("/api/team"))
    assert [i["role_name"] for i in tela["invites"]] == ["Novo"]
    assert db.get(Role, velho) is None


def test_atribuir_papel(como, db):
    _entrar(como, BIA)
    papel = _papel(como(ANA), deals__view="mine")
    assert _dar(como, BIA, papel)["role_name"] == "Consulta"
    meu = _ok(como(BIA).get("/api/roles/me"))
    assert (meu["role"], meu["role_name"], meu["permissions"]["deals.view"]) == (
        "seller", "Consulta", "mine")
    # Sem dizer o papel, continua o que tinha: não vira o acesso padrão calado.
    assert _ok(como(ANA).patch(f"/api/team/members/{BIA}", json={"role": "seller"}))["role_id"] == papel
    assert como(ANA).patch(f"/api/team/members/{BIA}",
                           json={"role": "admin", "role_id": papel}).status_code == 422
    assert _ok(como(ANA).patch(f"/api/team/members/{BIA}", json={"role": "admin"}))["role_id"] is None
    assert _ok(como(BIA).get("/api/roles/me"))["permissions"]["crm.manage"] is True
    # Com outra administradora, a Ana pode sair do posto, mas não voltar sozinha.
    _ok(como(ANA).patch(f"/api/team/members/{ANA}", json={"role": "seller", "role_id": papel}))
    _recusa(como(ANA).patch(f"/api/team/members/{ANA}", json={"role": "seller", "role_id": None}), 403)
    _recusa(como(BIA).patch(f"/api/team/members/{BIA}", json={"role": "seller"}), 409,
            "administrador ativo")


# ── Prévia ───────────────────────────────────────────────────────────────────
def test_previa_conta_o_que_a_pessoa_alcancaria_sem_gravar(como, db):
    _entrar(como, BIA), _entrar(como, CAIO)
    org = db.get(Member, ANA).org_id
    _contato(como(BIA)), _contato(como(CAIO), "Do Caio"), _negocio(como(ANA))
    db.add_all([
        Lead(user_id=ANA, org_id=org, raw_input_domain="a.com.br", domain="a.com.br", status="done"),
        Lead(user_id=ANA, owner_id=BIA, org_id=org, raw_input_domain="b.com.br",
             domain="b.com.br", status="done")])
    db.commit()
    corpo = {"user_id": BIA, "permissions": {
        "companies.view": "mine", "contacts.view": "team", "contacts.edit": "mine",
        "deals.view": "team", "deals.delete": "none"}}
    feito = _ok(como(ANA).post("/api/roles/preview", json=corpo))
    assert feito["counts"] == {
        "companies": {"total": 2, "view": 1, "edit": 1, "delete": 1},
        "contacts": {"total": 2, "view": 1, "edit": 1, "delete": 1},
        "deals": {"total": 1, "view": 0, "edit": 0, "delete": 0}}
    assert feito["in_team"] is False
    _grupo(como(ANA), "Sul", BIA, CAIO)
    feito = _ok(como(ANA).post("/api/roles/preview", json=corpo))
    assert feito["counts"]["contacts"]["view"] == 2 and feito["in_team"]
    sem = _ok(como(ANA).post("/api/roles/preview", json={"permissions": {}}))
    assert sem["counts"] is None and sem["permissions"] == p.PADRAO
    db.expire_all()
    assert db.query(Role).count() == 0 and db.get(Member, BIA).role_id is None


# ── Grupos ───────────────────────────────────────────────────────────────────
def test_grupos(como):
    _entrar(como, BIA)
    ana = como(ANA)
    sul = _grupo(ana, " Sul ", BIA, ANA, lider=BIA)
    assert sul["name"] == "Sul"
    assert [(m["user_id"], m["leader"]) for m in sul["members"]] == [(BIA, True), (ANA, False)]
    assert {m["user_id"]: m["teams"] for m in _ok(ana.get("/api/team"))["members"]}[BIA] == [
        {"id": sul["id"], "name": "Sul", "leader": True}]
    _recusa(ana.post("/api/teams", json={"name": "SUL"}), 409, "Já existe")
    assert ana.post("/api/teams", json={"name": "Norte", "members": [
        {"user_id": BIA}, {"user_id": BIA}]}).status_code == 422
    vazio = _ok(ana.put(f"/api/teams/{sul['id']}", json={"name": "Sul e Sudeste"}))
    assert vazio == {"id": sul["id"], "name": "Sul e Sudeste", "members": []}
    _recusa(como(BIA).delete(f"/api/teams/{sul['id']}"), 403)


# ── Convite com papel e grupo ────────────────────────────────────────────────
def _convite_com_papel(como, **mudancas):
    papel = _papel(como(ANA), "Pré-vendas", deals__view="mine")
    grupo = _grupo(como(ANA), "Sul", ANA)["id"]
    feito = _ok(como(ANA).post("/api/team/invites", json={
        "email": "bia@acme.com.br", "role_id": papel, "team_id": grupo, **mudancas}), 201)
    return papel, grupo, feito


def test_convite_leva_papel_e_grupo(como, db, enviados, monkeypatch):
    papel, grupo, feito = _convite_com_papel(como)
    assert (feito["invite"]["role_name"], feito["invite"]["team_name"]) == ("Pré-vendas", "Sul")
    codigo = feito["link"].split("#convite-")[1]
    assert re.fullmatch(r"[\w-]+", codigo)
    ficha = _ok(como(BIA).post("/api/team/invite/preview", json={"code": codigo}))
    assert (ficha["role_name"], ficha["team_name"]) == ("Pré-vendas", "Sul")
    # Um grupo e um papel da organização antiga não vêm junto.
    _grupo(como(BIA), "Antigo", BIA)
    _ok(_aceitar(como(BIA), codigo))
    bia = db.get(Member, BIA)
    assert (bia.role, bia.role_id) == ("seller", papel)
    assert [t.team_id for t in db.query(TeamMember).filter(TeamMember.user_id == BIA)] == [grupo]
    # Papel excluído depois não leva junto o registro do convite aceito.
    _ok(como(ANA).delete(f"/api/roles/{papel}?move_to=seller"), 204)
    assert db.query(Invite).one().accepted_at


def test_reenvio_mantem_o_papel_e_o_email_diz_qual_e(como, db, enviados, monkeypatch):
    papel, _, feito = _convite_com_papel(como)
    monkeypatch.setattr(convites, "ESPERA_PARA_REENVIAR", convites.timedelta(0))
    monkeypatch.setenv("RESEND_API_KEY", "chave-de-teste")
    novo = _ok(como(ANA).post(f"/api/team/invites/{feito['invite']['id']}/resend"))
    assert novo["email_sent"] and novo["invite"]["role_name"] == "Pré-vendas"
    texto = enviados[-1][2]
    assert "como Pré-vendas, no grupo Sul." in texto
    codigo = texto.split("#convite-")[1].split()[0]
    _recusa(_aceitar(como(BIA), feito["link"].split("#convite-")[1]), 404)
    _ok(_aceitar(como(BIA), codigo))
    assert db.get(Member, BIA).role_id == papel


def test_papel_que_nao_e_da_equipe_recusa_em_vez_de_dar_o_acesso_padrao(como, db):
    _, _, feito = _convite_com_papel(como)
    db.query(Invite).one().role_id = _papel(como(DUDA), "De fora")
    db.commit()
    codigo = feito["link"].split("#convite-")[1]
    _recusa(_aceitar(como(BIA), codigo), 404, "não vale mais")
    assert db.query(Invite).one().accepted_at is None


def test_convite_nao_usa_os_ajustes_da_organizacao_e_pode_ser_cancelado(como, db):
    _, _, feito = _convite_com_papel(como)
    assert not db.get(Org, db.get(Member, ANA).org_id).settings
    aberto = _ok(como(ANA).get("/api/team"))["invites"][0]
    assert (aberto["role_name"], aberto["team_name"]) == ("Pré-vendas", "Sul")
    _ok(como(ANA).delete(f"/api/team/invites/{feito['invite']['id']}"), 204)
    assert db.query(Invite).count() == 0


def test_convite_de_administrador_nao_leva_papel(como):
    papel = _papel(como(ANA))
    assert como(ANA).post("/api/team/invites", json={
        "email": "x@acme.com.br", "role": "admin", "role_id": papel}).status_code == 422


def test_grupo_excluido_nao_impede_o_convite(como, db):
    papel, grupo, feito = _convite_com_papel(como)
    _ok(como(ANA).delete(f"/api/teams/{grupo}"), 204)
    _ok(_aceitar(como(BIA), feito["link"].split("#convite-")[1]))
    assert db.get(Member, BIA).role_id == papel and db.query(TeamMember).count() == 0
