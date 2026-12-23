"""Etiquetas e responsável: cadastro, aplicação, lote, filtros, papéis e isolamento."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Activity, Base, Member, Tag, contact_tags, deal_tags, get_db
from routers import tags
from services.etiquetas import LIMITE_DE_ETIQUETAS, chave_da_etiqueta

# Enquanto main.py não ligar as rotas, o teste liga.
if tags.router.prefix not in {getattr(r, "path", "") for r in app.routes}:
    app.include_router(tags.router)

ANA, BIA, CAIO, FORA = "ana-111", "bia-222", "caio-333", "fora-999"
TIPOS = ("deals", "contacts")


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine, autoflush=False)()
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


@pytest.fixture
def equipe(como, db):
    """Ana é administradora; Bia e Caio vendem; Davi saiu da equipe."""
    como(ANA).get("/api/deals")
    ana = db.get(Member, ANA)
    ana.name = "Ana"
    db.add_all([
        Member(user_id=BIA, org_id=ana.org_id, role="seller", name="Bia"),
        Member(user_id=CAIO, org_id=ana.org_id, role="seller", email="caio@acme.com.br"),
        Member(user_id="davi-444", org_id=ana.org_id, role="seller", name="Davi", active=False),
    ])
    db.commit()
    return como


def _tag(cliente, nome="Quente", cor="red"):
    resp = cliente.post("/api/tags", json={"name": nome, "color": cor})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _criar(cliente, tipo, nome="Registro"):
    campo = "title" if tipo == "deals" else "name"
    resp = cliente.post(f"/api/{tipo}", json={campo: nome, "allow_duplicate": True})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _ids(cliente, tipo, filtro=""):
    return {r["id"] for r in cliente.get(f"/api/{tipo}?{filtro}").json()[tipo]}


def _nomes(registro):
    return [t["name"] for t in registro["tags"]]


# ── Cadastro ─────────────────────────────────────────────────────────────────
def test_cria_edita_conta_e_exclui(equipe):
    ana = equipe(ANA)
    quente = _tag(ana, " Muito  Quente ")
    fria = _tag(ana, "Água fria", "blue")
    negocio, pessoa = _criar(ana, "deals"), _criar(ana, "contacts")
    ana.put(f"/api/deals/{negocio}/tags/{quente}")
    ana.put(f"/api/contacts/{pessoa}/tags/{quente}")
    assert ana.get("/api/tags").json() == {"can_manage": True, "tags": [
        {"id": fria, "name": "Água fria", "color": "blue", "deals": 0, "companies": 0, "contacts": 0},
        {"id": quente, "name": "Muito Quente", "color": "red", "deals": 1, "companies": 0, "contacts": 1}]}

    mudada = ana.patch(f"/api/tags/{quente}", json={"name": "muito quente", "color": "amber"})
    assert mudada.json() == {"id": quente, "name": "muito quente", "color": "amber"}
    assert _nomes(ana.get(f"/api/deals/{negocio}").json()) == ["muito quente"]

    recusa = ana.delete(f"/api/tags/{quente}")
    assert recusa.status_code == 409 and "1 negócio e 1 pessoa" in recusa.json()["detail"]
    assert ana.delete(f"/api/tags/{quente}?confirm=true").status_code == 204
    assert ana.delete(f"/api/tags/{fria}").status_code == 204
    assert ana.get(f"/api/deals/{negocio}").json()["tags"] == []
    assert ana.get("/api/tags").json()["tags"] == []


def test_nome_repetido_responde_409(equipe):
    ana = equipe(ANA)
    _tag(ana, "Indicação")
    outra = _tag(ana, "Feira")
    assert ana.post("/api/tags", json={"name": "INDICACAO"}).status_code == 409
    assert ana.patch(f"/api/tags/{outra}", json={"name": "indicação"}).status_code == 409
    assert [t["name"] for t in ana.get("/api/tags").json()["tags"]] == ["Feira", "Indicação"]
    _tag(equipe(FORA), "Indicação")


@pytest.mark.parametrize("corpo", [
    {}, {"name": "  "}, {"name": "x" * 41}, {"name": "a\0b"}, {"name": "x", "color": "pink"},
    {"name": "ﬃ" * 40}, {"name": "\u0301"},
])
def test_cadastro_invalido(equipe, db, corpo):
    assert equipe(ANA).post("/api/tags", json=corpo).status_code == 422
    assert db.query(Tag).count() == 0


def test_limite_por_organizacao(equipe, db):
    org = db.get(Member, ANA).org_id
    db.add_all([Tag(org_id=org, name=f"t{i}", key=f"t{i}") for i in range(LIMITE_DE_ETIQUETAS)])
    db.commit()
    assert equipe(ANA).post("/api/tags", json={"name": "Outra"}).status_code == 409


def test_chave_sem_acento_e_em_minusculas():
    assert chave_da_etiqueta("  Ação  RÁPIDA ") == "acao rapida"


def test_vendedor_lista_e_aplica_mas_nao_muda_o_cadastro(equipe):
    tag = _tag(equipe(ANA))
    bia = equipe(BIA)
    assert bia.get("/api/tags").json()["can_manage"] is False
    assert bia.post("/api/tags", json={"name": "Nova"}).status_code == 403
    assert bia.patch(f"/api/tags/{tag}", json={"name": "Nova"}).status_code == 403
    assert bia.delete(f"/api/tags/{tag}").status_code == 403
    for tipo in TIPOS:
        assert _nomes(bia.put(f"/api/{tipo}/{_criar(bia, tipo)}/tags/{tag}").json()) == ["Quente"]


def test_outra_organizacao_nao_alcanca(equipe):
    tag = _tag(equipe(ANA))
    fora = equipe(FORA)
    alheia = _tag(fora, "De fora")
    assert fora.patch(f"/api/tags/{tag}", json={"name": "x"}).status_code == 404
    assert fora.delete(f"/api/tags/{tag}?confirm=true").status_code == 404
    for tipo in TIPOS:
        meu = _criar(equipe(ANA), tipo)
        for metodo in ("PUT", "DELETE"):
            assert equipe(FORA).request(
                metodo, f"/api/{tipo}/{meu}/tags/{alheia}").status_code == 404
            assert equipe(ANA).request(
                metodo, f"/api/{tipo}/{meu}/tags/{alheia}").status_code == 404
        assert equipe(FORA).patch(f"/api/{tipo}/{meu}/owner",
                                  json={"owner_id": FORA}).status_code == 404
        assert equipe(ANA).post(f"/api/{tipo}/bulk", json={
            "ids": [meu], "action": "add_tags", "tag_ids": [alheia]}).status_code == 404


# ── No negócio e na pessoa ───────────────────────────────────────────────────
@pytest.mark.parametrize("tipo", TIPOS)
def test_por_e_tirar_pela_ficha(equipe, tipo):
    ana = equipe(ANA)
    a, b = _tag(ana, "B"), _tag(ana, "A")
    url = f"/api/{tipo}/{_criar(ana, tipo)}"
    ana.put(f"{url}/tags/{a}")
    assert _nomes(ana.put(f"{url}/tags/{a}").json()) == ["B"]
    assert _nomes(ana.put(f"{url}/tags/{b}").json()) == ["A", "B"]
    assert _nomes(ana.get(url).json()) == ["A", "B"]
    assert _nomes(ana.delete(f"{url}/tags/{a}").json()) == ["A"]
    assert ana.delete(f"{url}/tags/{a}").status_code == 200
    assert equipe(BIA).put(f"{url}/tags/{a}").status_code == 403
    assert equipe(BIA).delete(f"{url}/tags/{b}").status_code == 403


@pytest.mark.parametrize("tipo", TIPOS)
def test_excluir_o_registro_nao_deixa_etiqueta_para_o_proximo(equipe, db, tipo):
    ana = equipe(ANA)
    tag = _tag(ana)
    um, dois = _criar(ana, tipo), _criar(ana, tipo)
    for i in (um, dois):
        ana.put(f"/api/{tipo}/{i}/tags/{tag}")
    assert ana.delete(f"/api/{tipo}/{um}").status_code == 204
    ana.post(f"/api/{tipo}/bulk", json={"ids": [dois], "action": "delete"})
    assert db.query(deal_tags).count() == db.query(contact_tags).count() == 0


@pytest.mark.parametrize("tipo", TIPOS)
def test_filtros_por_etiqueta_e_responsavel(equipe, tipo):
    ana = equipe(ANA)
    tag, outra = _tag(ana), _tag(ana, "Outra")
    da_ana, livre = _criar(ana, tipo), _criar(ana, tipo)
    da_bia = _criar(equipe(BIA), tipo)
    ana = equipe(ANA)
    for i in (da_ana, da_bia):
        ana.put(f"/api/{tipo}/{i}/tags/{tag}")
    ana.put(f"/api/{tipo}/{da_ana}/tags/{outra}")
    assert _ids(ana, tipo, f"tag_id={tag}") == {da_ana, da_bia}
    assert _ids(ana, tipo, "tag_id=9999") == set()
    assert _ids(ana, tipo, "owner_id=me") == {da_ana, livre}
    assert _ids(ana, tipo, f"owner_id={BIA}&tag_id={tag}") == {da_bia}
    assert _ids(equipe(BIA), tipo, "owner_id=me") == {da_bia}
    assert ana.get(f"/api/{tipo}?tag_id=x").status_code == 422
    if tipo == "deals":
        quadro = ana.get(f"/api/deals?tag_id={tag}").json()
        assert quadro["totals"]["open"]["count"] == 2


@pytest.mark.parametrize("tipo", TIPOS)
def test_lista_nao_consulta_o_banco_por_linha(equipe, db, tipo):
    ana = equipe(ANA)
    marcas = [_tag(ana, f"T{i}") for i in range(3)]

    def consultas():
        feitas = []

        def anotar(conn, cursor, sql, *_):
            feitas.append(sql)

        db.expire_all()
        event.listen(db.get_bind(), "before_cursor_execute", anotar)
        assert ana.get(f"/api/{tipo}").status_code == 200
        event.remove(db.get_bind(), "before_cursor_execute", anotar)
        return len(feitas)

    def povoar(quantos):
        ids = [_criar(ana, tipo) for _ in range(quantos)]
        ana.post(f"/api/{tipo}/bulk", json={"ids": ids, "action": "add_tags", "tag_ids": marcas})

    povoar(1)
    com_um = consultas()
    povoar(9)
    db.expunge_all()
    assert consultas() <= com_um + 1


# ── Responsável ──────────────────────────────────────────────────────────────
def test_membros_ativos_da_organizacao(equipe):
    esperado = {ANA: "Ana", BIA: "Bia", CAIO: "caio"}
    lista = equipe(BIA).get("/api/members").json()
    assert {m["id"]: m["name"] for m in lista} == esperado
    assert [m["id"] for m in lista if m["me"]] == [BIA]
    assert [m["id"] for m in equipe(FORA).get("/api/members").json()] == [FORA]


@pytest.mark.parametrize("tipo", TIPOS)
def test_troca_de_responsavel_segue_o_papel(equipe, tipo):
    da_bia = f"/api/{tipo}/{_criar(equipe(BIA), tipo)}"
    assert equipe(CAIO).patch(f"{da_bia}/owner", json={"owner_id": CAIO}).status_code == 403
    passou = equipe(BIA).patch(f"{da_bia}/owner", json={"owner_id": CAIO})
    assert passou.json()["owner"] == {"id": CAIO, "name": "caio"}
    assert equipe(BIA).get(da_bia).json()["can_edit"] is False
    assert equipe(BIA).patch(f"{da_bia}/owner", json={"owner_id": BIA}).status_code == 403
    assert equipe(ANA).patch(f"{da_bia}/owner", json={"owner_id": BIA}).status_code == 200


@pytest.mark.parametrize("tipo", TIPOS)
@pytest.mark.parametrize("novo,codigo", [
    (FORA, 404), ("ninguem", 404), ("davi-444", 422), ("", 422), ("x" * 37, 422)])
def test_novo_responsavel_precisa_ser_ativo_da_equipe(equipe, tipo, novo, codigo):
    equipe(FORA).get("/api/deals")
    ana = equipe(ANA)
    registro = _criar(ana, tipo)
    assert ana.patch(f"/api/{tipo}/{registro}/owner",
                     json={"owner_id": novo}).status_code == codigo
    assert ana.post(f"/api/{tipo}/bulk", json={
        "ids": [registro], "action": "set_owner", "owner_id": novo}).status_code == codigo
    assert ana.get(f"/api/{tipo}/{registro}").json()["owner"]["id"] == ANA


def test_troca_entra_no_historico_e_leva_as_tarefas_abertas(equipe, db):
    ana = equipe(ANA)
    url = f"/api/deals/{_criar(ana, 'deals')}"
    aberta, feita = (ana.post(f"{url}/activities", json={
        "type": "task", "due_at": "2026-01-01T10:00:00Z"}).json()["id"] for _ in range(2))
    nota = ana.post(f"{url}/activities", json={"type": "note", "notes": "oi"}).json()["id"]
    ana.patch(f"/api/activities/{feita}", json={"completed": True})
    ana.patch(f"{url}/owner", json={"owner_id": BIA})
    ana.patch(f"{url}/owner", json={"owner_id": BIA})
    eventos = [e["detail"] for e in ana.get(url).json()["events"] if e["kind"] == "edited"]
    assert eventos == [{"owner": ["Ana", "Bia"]}]
    db.expire_all()
    assert [db.get(Activity, i).user_id for i in (aberta, feita, nota)] == [BIA, ANA, ANA]


def test_responsavel_que_saiu_continua_com_nome(equipe, db):
    negocio = _criar(equipe(BIA), "deals")
    db.get(Member, BIA).active = False
    db.commit()
    ana = equipe(ANA)
    ana.post(f"/api/deals/{negocio}/close", json={"status": "won"})
    assert ana.get(f"/api/deals/{negocio}").json()["owner"] == {"id": BIA, "name": "Bia"}
    assert ana.patch(f"/api/deals/{negocio}/owner", json={"owner_id": ANA}).status_code == 200


# ── Lote ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("tipo", TIPOS)
def test_lote_de_etiquetas_e_responsavel(equipe, tipo):
    ana = equipe(ANA)
    a, b = _tag(ana, "A"), _tag(ana, "B")
    da_ana = _criar(ana, tipo)
    ana.put(f"/api/{tipo}/{da_ana}/tags/{a}")
    da_bia, alheio = _criar(equipe(BIA), tipo), _criar(equipe(FORA), tipo)
    ids = [da_ana, da_bia, alheio]

    def lote(quem, action, **corpo):
        return equipe(quem).post(f"/api/{tipo}/bulk", json={"ids": ids, "action": action, **corpo})

    assert lote(BIA, "add_tags", tag_ids=[a, b]).json() == {"done": 1, "skipped": 2}
    assert lote(ANA, "add_tags", tag_ids=[a, b, a]).json() == {"done": 2, "skipped": 1}
    assert [_nomes(equipe(ANA).get(f"/api/{tipo}/{i}").json()) for i in ids[:2]] == [["A", "B"]] * 2
    assert lote(ANA, "remove_tags", tag_ids=[a]).json() == {"done": 2, "skipped": 1}
    assert _ids(equipe(ANA), tipo, f"tag_id={a}") == set()

    assert lote(BIA, "set_owner", owner_id=CAIO).json() == {"done": 1, "skipped": 2}
    assert lote(ANA, "set_owner", owner_id=BIA).json() == {"done": 2, "skipped": 1}
    assert _ids(equipe(BIA), tipo, "owner_id=me") == {da_ana, da_bia}
    assert equipe(FORA).get(f"/api/{tipo}/{alheio}").json()["owner"]["id"] == FORA

    for acao in ("add_tags", "remove_tags", "set_owner"):
        assert lote(ANA, acao).status_code == 422
    assert lote(ANA, "add_tags", tag_ids=[a] * 21).status_code == 422
    assert lote(ANA, "add_tags", tag_ids=[a, 9999]).status_code == 404


def test_lote_registra_a_troca_em_cada_negocio(equipe):
    ana = equipe(ANA)
    ids = [_criar(ana, "deals") for _ in range(2)]
    ana.post(f"/api/deals/{ids[1]}/close", json={"status": "won"})
    assert ana.post("/api/deals/bulk", json={
        "ids": ids, "action": "set_owner", "owner_id": BIA}).json()["done"] == 2
    for i in ids:
        assert ana.get(f"/api/deals/{i}").json()["events"][0]["detail"] == {"owner": ["Ana", "Bia"]}
