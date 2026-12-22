"""Motivos de perda e origens: padrão, lista própria, nomes trocados, isolamento e recusas."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Base, CatalogItem, Contact, Deal, DealEvent, Member, get_db
from services.cadastros import PADROES, conferidor, opcoes, validar_opcao
from services.campos import ErroDeCampo

ANA = "ana-111"
BIA = "bia-222"
CAIO = "caio-333"
MOTIVOS = "/api/catalog/lost_reason"
ORIGENS = "/api/catalog/source"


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


def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json()


def _org(db, user_id=ANA):
    return db.get(Member, user_id).org_id


def _itens(c, url=MOTIVOS):
    return {i["name"]: i for i in _ok(c.get(url + "/items"))["items"]}


def _pessoas(db, *origens, user_id=ANA):
    db.add_all(Contact(org_id=_org(db, user_id), owner_id=user_id, name="Rui", source=o)
               for o in origens)
    db.commit()


def _perdido(c, motivo):
    n = _ok(c.post("/api/deals", json={"title": "Site", "value_cents": 100,
                                       "allow_duplicate": True}), 201)["id"]
    _ok(c.post(f"/api/deals/{n}/close", json={"status": "lost", "reason": motivo}))
    return n


# ── Padrão ───────────────────────────────────────────────────────────────────
def test_sem_personalizar_segue_como_hoje(como, db):
    ana = como(ANA)
    dados = _ok(ana.get(MOTIVOS))
    assert dados["options"] == list(PADROES["lost_reason"]) and dados["free_text"] is True
    org = _org(db)
    assert validar_opcao(db, org, "lost_reason", "Qualquer texto livre") == "Qualquer texto livre"
    assert validar_opcao(db, org, "source", "Evento X") == "Evento X"
    lista = _ok(ana.get(ORIGENS + "/items"))
    assert lista["customized"] is False and {i["id"] for i in lista["items"]} == {None}
    assert db.query(CatalogItem).count() == 0
    assert ana.get("/api/catalog/outro").status_code == 422


def test_personalizar_junta_o_que_a_equipe_ja_repete(como, db):
    ana = como(ANA)
    _ok(ana.get(ORIGENS))
    _pessoas(db, "LinkedIn", "LinkedIn", "linkedin", "linkedin", "uma vez só", "manual", "manual",
             "Importação", "Importação", "site", "site")
    dados = _ok(ana.post(ORIGENS + "/customize"))
    assert [i["name"] for i in dados["items"]] == ["Indicação", "Site", "Feira", "LinkedIn"]
    assert {i["name"]: i["used_by"] for i in dados["items"]}["LinkedIn"] == 4
    # Repetir o clique não duplica nem desfaz mudanças.
    assert _ok(ana.post(ORIGENS + "/customize")) == dados
    assert _ok(ana.get(ORIGENS))["free_text"] is False
    # Uma lista não mexe na outra.
    assert _ok(ana.get(MOTIVOS))["free_text"] is True


# ── Lista própria ────────────────────────────────────────────────────────────
def test_criar_ja_parte_da_lista_padrao(como, db):
    ana = como(ANA)
    novo = _ok(ana.post(MOTIVOS, json={"name": "  Prazo   longo "}), 201)
    assert (novo["name"], novo["active"], novo["used_by"]) == ("Prazo longo", True, 0)
    assert opcoes(db, _org(db), "lost_reason") == [*PADROES["lost_reason"], "Prazo longo"]
    for nome in ("prazo LONGO", "preco"):
        assert ana.post(MOTIVOS, json={"name": nome}).status_code == 409
    for nome in ("", " ", "x" * 61, "a\u0000"):
        assert ana.post(MOTIVOS, json={"name": nome}).status_code == 422
    for nome in ("manual", "importacao"):
        assert ana.post(ORIGENS, json={"name": nome}).status_code == 409


def test_limite_de_opcoes(como, db):
    ana = como(ANA)
    _ok(ana.post(MOTIVOS + "/customize"))
    db.add_all(CatalogItem(org_id=_org(db), kind="lost_reason", name=f"m{i}", position=10 + i,
                           active=True) for i in range(45))
    db.commit()
    assert ana.post(MOTIVOS, json={"name": "a mais"}).status_code == 409


def test_lista_propria_e_fechada(como, db):
    ana = como(ANA)
    _ok(ana.post(ORIGENS + "/customize"))
    org = _org(db)
    assert validar_opcao(db, org, "source", "INDICACAO") == "Indicação"
    assert validar_opcao(db, org, "source", "manual") == "manual"
    assert validar_opcao(db, org, "source", "Importação") == "Importação"
    with pytest.raises(ErroDeCampo) as erro:
        validar_opcao(db, org, "source", "Evento X")
    assert erro.value.detail[0]["loc"] == ["body", "source"]
    # O valor que o registro já tinha não trava a edição dele.
    assert validar_opcao(db, org, "source", "Evento X", atual="Evento X") == "Evento X"
    # A importação confere muitas linhas com uma leitura só.
    conferir = conferidor(db, org, "source")
    assert [conferir(v) for v in ("site", "FEIRA")] == ["Site", "Feira"]
    with pytest.raises(ErroDeCampo):
        conferir("x")


def test_ordenar_e_desativar(como, db):
    ana = como(ANA)
    ids = [i["id"] for i in _ok(ana.post(ORIGENS + "/customize"))["items"]]
    _ok(ana.put(ORIGENS + "/order", json={"ids": ids[::-1]}))
    assert _ok(ana.get(ORIGENS))["options"] == ["Feira", "Site", "Indicação"]
    for errado in (ids[:2], ids + [999], [ids[0]] * 3):
        assert ana.put(ORIGENS + "/order", json={"ids": errado}).status_code == 409
    assert _ok(ana.patch(f"{ORIGENS}/{ids[0]}", json={"active": False}))["active"] is False
    assert "Indicação" not in _ok(ana.get(ORIGENS))["options"]
    with pytest.raises(ErroDeCampo):
        validar_opcao(db, _org(db), "source", "Indicação")
    _ok(ana.patch(f"{ORIGENS}/{ids[1]}", json={"active": False}))
    # Sem nenhuma opção ativa ninguém conseguiria preencher o campo.
    assert ana.patch(f"{ORIGENS}/{ids[2]}", json={"active": False}).status_code == 409
    assert ana.delete(f"{ORIGENS}/{ids[2]}").status_code == 409
    _ok(ana.patch(f"{ORIGENS}/{ids[0]}", json={"active": True}))
    assert _ok(ana.delete(f"{ORIGENS}/{ids[2]}")) == {"deleted": True}


def test_excluir_em_uso_so_desativa(como, db):
    ana = como(ANA)
    n = _perdido(ana, "preço")
    _ok(ana.post(MOTIVOS + "/customize"))
    preco = _itens(ana)["Preço"]
    assert preco["used_by"] == 1
    assert _ok(ana.delete(f"{MOTIVOS}/{preco['id']}")) == {"deleted": False}
    assert _itens(ana)["Preço"]["active"] is False
    assert db.get(Deal, n).lost_reason == "preço"


# ── Renomear ─────────────────────────────────────────────────────────────────
def test_renomear_leva_os_registros_e_o_relatorio_junto(como, db):
    ana = como(ANA)
    a, b, c = _perdido(ana, "Preço"), _perdido(ana, "preco"), _perdido(ana, "Sem orçamento")
    ontem = datetime.now(UTC).replace(tzinfo=None, microsecond=0) - timedelta(days=1)
    db.query(Deal).update({Deal.updated_at: ontem})
    db.commit()
    _ok(ana.post(MOTIVOS + "/customize"))
    item = _itens(ana)["Preço"]["id"]
    trocado = _ok(ana.patch(f"{MOTIVOS}/{item}", json={"name": "Valor acima do esperado"}))
    assert trocado["used_by"] == 2
    db.expire_all()
    assert [db.get(Deal, n).lost_reason for n in (a, b, c)] == [
        "Valor acima do esperado", "Valor acima do esperado", "Sem orçamento"]
    # Renomear não faz o negócio parecer recém-mexido nem reescreve o histórico.
    assert db.get(Deal, a).updated_at.replace(tzinfo=None) == ontem
    evento = db.query(DealEvent).filter(DealEvent.deal_id == a, DealEvent.kind == "lost").one()
    assert evento.detail == {"reason": "Preço"}
    inicio = (datetime.now(UTC) - timedelta(days=5)).date()
    fim = (datetime.now(UTC) + timedelta(days=1)).date()
    motivos = _ok(ana.get(f"/api/reports/sales?start={inicio}&end={fim}"))["loss_reasons"]
    assert {m["reason"]: m["count"] for m in motivos} == {
        "Valor acima do esperado": 2, "Sem orçamento": 1}


def test_renomear_corrige_so_a_grafia_e_recusa_repetido(como, db):
    ana = como(ANA)
    _ok(ana.get(ORIGENS))
    _pessoas(db, "Feira", "feira")
    _ok(ana.post(ORIGENS + "/customize"))
    itens = _itens(ana, ORIGENS)
    url = f"{ORIGENS}/{itens['Feira']['id']}"
    assert _ok(ana.patch(url, json={"name": "FEIRA"}))["used_by"] == 2
    assert {c.source for c in db.query(Contact)} == {"FEIRA"}
    assert ana.patch(url, json={"name": "site"}).status_code == 409
    assert ana.patch(url, json={"name": "manual"}).status_code == 409
    assert _ok(ana.patch(url, json={"name": None}))["name"] == "FEIRA"


# ── Acesso ───────────────────────────────────────────────────────────────────
def test_vendedor_so_le(como, db):
    item = _ok(como(ANA).post(MOTIVOS + "/customize"))["items"][0]["id"]
    db.add(Member(user_id=BIA, org_id=_org(db), role="seller"))
    db.commit()
    bia = como(BIA)
    assert _ok(bia.get(MOTIVOS))["can_manage"] is False
    assert [r.status_code for r in (
        bia.get(MOTIVOS + "/items"), bia.post(MOTIVOS + "/customize"),
        bia.post(MOTIVOS, json={"name": "x"}), bia.patch(f"{MOTIVOS}/{item}", json={"name": "x"}),
        bia.put(MOTIVOS + "/order", json={"ids": [item]}), bia.delete(f"{MOTIVOS}/{item}"),
    )] == [403] * 6


def test_outra_organizacao(como, db):
    ana = como(ANA)
    item = _ok(ana.post(ORIGENS + "/customize"))["items"][0]["id"]
    _pessoas(db, "Indicação")
    caio = como(CAIO)
    assert _ok(caio.get(ORIGENS))["free_text"] is True
    assert caio.patch(f"{ORIGENS}/{item}", json={"name": "x"}).status_code == 404
    assert caio.delete(f"{ORIGENS}/{item}").status_code == 404
    # O item certo na lista errada também não existe.
    assert como(ANA).patch(f"{MOTIVOS}/{item}", json={"name": "x"}).status_code == 404
    # Renomear numa organização não toca nos registros da outra.
    como(CAIO)
    _pessoas(db, "Indicação", user_id=CAIO)
    como(ANA)
    _ok(ana.patch(f"{ORIGENS}/{item}", json={"name": "Amigo indicou"}))
    db.expire_all()
    assert [c.source for c in db.query(Contact).order_by(Contact.id)] == ["Amigo indicou", "Indicação"]
