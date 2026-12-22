"""Filtros avançados: cada operador, E/OU, isolamento, itens excluídos e filtros salvos."""
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import joinedload, sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    Activity, Base, CatalogItem, Contact, CustomField, Deal, Lead, Member, Org, Pipeline,
    SavedFilter, Stage, Tag, get_db,
)
from routers import filters
from services import filtros
from services.filtros import FiltroInvalido, aplicar_filtro, conferir, filtro_pedido

ANA, BIA, CAIO, ZED = "ana-111", "bia-222", "caio-333", "zed-999"
#: 22/12/2026, 01:00 em UTC: em Brasília ainda é dia 21.
AGORA = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture(autouse=True)
def relogio(monkeypatch):
    monkeypatch.setattr(filtros, "utcnow", lambda: AGORA)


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


def _gravar(db, *itens):
    db.add_all(itens)
    db.flush()
    return itens[0] if len(itens) == 1 else itens


@pytest.fixture
def base(db):
    """Duas organizações. Na primeira, três negócios e três pessoas bem diferentes."""
    _gravar(db, Org(id="org-a", name="A"), Org(id="org-b", name="B"))
    _gravar(db, Member(user_id=ANA, org_id="org-a", role="admin", name="Ana"),
            Member(user_id=BIA, org_id="org-a", role="seller", email="bia@a.com"),
            Member(user_id=CAIO, org_id="org-a", role="seller", name="Caio", active=False),
            Member(user_id=ZED, org_id="org-b", role="admin", name="Zed"))
    vendas, outro, alheio = _gravar(db, Pipeline(org_id="org-a", name="Vendas"),
                                    Pipeline(org_id="org-a", name="Parcerias"),
                                    Pipeline(org_id="org-b", name="Vendas"))
    s1, s2, s3, sb = _gravar(
        db, Stage(pipeline_id=vendas.id, name="Contato", position=0),
        Stage(pipeline_id=vendas.id, name="Proposta", position=1),
        Stage(pipeline_id=outro.id, name="Contato", position=0),
        Stage(pipeline_id=alheio.id, name="Contato", position=0))
    quente, vip, tb = _gravar(db, Tag(org_id="org-a", name="Quente", key="quente"),
                              Tag(org_id="org-a", name="VIP", key="vip"),
                              Tag(org_id="org-b", name="Quente", key="quente"))
    acme, semnome = _gravar(
        db, Lead(user_id=ANA, raw_input_domain="acme.com", domain="acme.com",
                 company_name="Ótica São João"),
        Lead(user_id=ANA, raw_input_domain="semnome.com", domain="semnome.com", company_name=""))
    tipos = ("text", "number", "money", "date", "time", "phone", "boolean", "choice")
    cd = {k: CustomField(org_id="org-a", entity="deal", label=f"C {k}", kind=k,
                         options=["Ouro", "Prata"] if k == "choice" else []) for k in tipos}
    cp = CustomField(org_id="org-a", entity="contact", label="Time", kind="text")
    _gravar(db, *cd.values(), cp)
    _gravar(db, CatalogItem(org_id="org-a", kind="lost_reason", name="Preço"),
            CatalogItem(org_id="org-a", kind="source", name="Feira"))
    p1, p2, p3, pb = _gravar(
        db, Contact(org_id="org-a", owner_id=ANA, name="José Conceição", email="jose@acme.com",
                    phone_e164="+5543999990000", job_title="Diretor", source="feira",
                    lead_id=acme.id, tags=[quente, vip], custom={str(cp.id): "Corinthians"},
                    created_at=datetime(2026, 12, 21, 12, tzinfo=UTC)),
        Contact(org_id="org-a", owner_id=BIA, name="Maria", job_title="", source="manual",
                opted_out_at=AGORA, tags=[vip], created_at=datetime(2026, 12, 1, tzinfo=UTC)),
        Contact(org_id="org-a", owner_id=CAIO, name="100% puro", lead_id=semnome.id,
                created_at=datetime(2025, 1, 1, tzinfo=UTC)),
        Contact(org_id="org-b", owner_id=ZED, name="José de fora", source="feira"))
    completo = {"text": "Ação já", "number": 12.5, "money": 250000, "date": "2026-12-21",
                "time": "14:30", "phone": "(43) 98888-7777", "boolean": True, "choice": "Ouro"}
    d1, d2, d3, _ = _gravar(
        db, Deal(org_id="org-a", owner_id=ANA, stage_id=s1.id, title="Plano Anual",
                 value_cents=100000, lead_id=acme.id, contact_id=p1.id, tags=[quente, vip],
                 custom={str(cd[k].id): v for k, v in completo.items()},
                 # 23:30 do dia 20 em Brasília, já dia 21 em UTC.
                 created_at=datetime(2026, 12, 21, 2, 30, tzinfo=UTC)),
        Deal(org_id="org-a", owner_id=BIA, stage_id=s2.id, title="Serviço", value_cents=250000,
             status="lost", lost_reason="Preço alto", closed_at=AGORA, tags=[vip],
             custom={str(cd["number"].id): 3, str(cd["boolean"].id): False,
                     str(cd["text"].id): "", str(cd["date"].id): None},
             created_at=datetime(2026, 12, 21, 3, 0, tzinfo=UTC)),
        Deal(org_id="org-a", owner_id=CAIO, stage_id=s3.id, title="100% digital", value_cents=0,
             custom={str(cd["number"].id): "lixo", str(cd["date"].id): "lixo"},
             created_at=datetime(2026, 11, 1, tzinfo=UTC)),
        Deal(org_id="org-b", owner_id=ZED, stage_id=sb.id, title="Plano de fora",
             value_cents=100000, contact_id=pb.id, tags=[tb], created_at=AGORA))
    _gravar(db, Activity(deal_id=d1.id, user_id=ANA, type="task", due_at=AGORA, created_at=AGORA),
            Activity(deal_id=d1.id, user_id=ANA, type="call", due_at=AGORA, created_at=AGORA),
            Activity(deal_id=d2.id, user_id=ANA, type="note", created_at=AGORA - timedelta(days=30)),
            Activity(deal_id=d2.id, user_id=ANA, type="task", due_at=AGORA,
                     created_at=AGORA - timedelta(days=40), completed_at=AGORA - timedelta(days=2)))
    db.commit()
    return {"cd": {k: f"custom:{f.id}" for k, f in cd.items()}, "cp": f"custom:{cp.id}",
            "vendas": vendas.id, "outro": outro.id, "s1": s1.id, "s2": s2.id, "sb": sb.id,
            "quente": quente.id, "vip": vip.id, "tb": tb.id, "d1": d1.id}


def _c(campo, op, valor=None):
    return {"field": campo, "op": op, "value": valor}


def _f(*condicoes, match="and"):
    return {"match": "and", "groups": [{"match": match, "conditions": list(condicoes)}]}


def _ids(db, definicao, entidade="deal", quem=ANA):
    """Números 1, 2, 3 na ordem de criação; confere também que nada veio repetido."""
    modelo = filtros.MODELOS[entidade]
    membro = db.get(Member, quem)
    consulta = db.query(modelo).filter(modelo.org_id == membro.org_id)
    achados = [x.id for x in aplicar_filtro(consulta, entidade, definicao, membro, db).all()]
    assert len(achados) == len(set(achados))
    primeiro = min(i for i, in db.query(modelo.id).filter(modelo.org_id == membro.org_id))
    return sorted(i - primeiro + 1 for i in achados)


# ── Operadores ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("campo,op,valor,esperado", [
    ("title", "contains", "SERVICO", [2]), ("title", "contains", "0% d", [3]),
    ("title", "contains", "_", []), ("title", "not_contains", "plano", [2, 3]),
    ("title", "eq", "plano  anual", [1]), ("title", "eq", "plano", []),
    ("title", "neq", "servico", [1, 3]),
    ("company", "contains", "otica sao", [1]), ("company", "empty", None, [2, 3]),
    ("company", "filled", None, [1]), ("company", "neq", "ótica são joão", [2, 3]),
    ("person", "contains", "conceicao", [1]), ("person", "not_contains", "maria", [1, 2, 3]),
    ("person", "empty", None, [2, 3]), ("person_source", "eq", "Feira", [1]),
    ("status", "eq", "lost", [2]), ("status", "neq", "lost", [1, 3]),
    ("value", "gt", 100000, [2]), ("value", "lt", 100000, [3]), ("value", "eq", 0, [3]),
    ("value", "between", [100000, 250000], [1, 2]), ("value", "neq", 0, [1, 2]),
    ("lost_reason", "contains", "preco", [2]), ("lost_reason", "not_contains", "preço", [1, 3]),
    ("lost_reason", "neq", "outro", [1, 2, 3]), ("lost_reason", "empty", None, [1, 3]),
    ("owner", "eq", "me", [1]), ("owner", "neq", "me", [2, 3]), ("owner", "eq", CAIO, [3]),
    ("tag", "empty", None, [3]), ("tag", "filled", None, [1, 2]),
    ("created_at", "eq", "2026-12-20", [1]), ("created_at", "neq", "2026-12-20", [2, 3]),
    ("created_at", "after", "2026-12-20", [2]), ("created_at", "before", "2026-12-21", [1, 3]),
    ("created_at", "between", ["2026-11-01", "2026-12-20"], [1]),
    ("created_at", "between", ["2026-10-31", "2026-10-31"], [3]),
    ("created_at", "last_days", 1, [2]), ("created_at", "last_days", 2, [1, 2]),
    ("closed_at", "empty", None, [1, 3]), ("closed_at", "neq", "2026-12-21", [1, 3]),
    ("closed_at", "next_days", 1, [2]),
    ("last_activity", "empty", None, [1, 3]), ("last_activity", "last_days", 3, [2]),
    ("last_activity", "last_days", 2, []), ("last_activity", "before", "2026-12-19", []),
    ("open_task", "eq", True, [1]), ("open_task", "eq", False, [2, 3]),
])
def test_operadores_de_negocio(db, base, campo, op, valor, esperado):
    assert _ids(db, _f(_c(campo, op, valor))) == esperado


@pytest.mark.parametrize("tipo,op,valor,esperado", [
    ("text", "contains", "acao", [1]), ("text", "not_contains", "acao", [2, 3]),
    ("text", "empty", None, [2, 3]), ("text", "eq", "AÇÃO JÁ", [1]),
    ("number", "gt", 3, [1]), ("number", "eq", 12.5, [1]), ("number", "between", [3, 13], [1, 2]),
    ("number", "neq", 3, [1, 3]), ("number", "lt", 100, [1, 2]), ("number", "filled", None, [1, 2]),
    ("money", "eq", 250000, [1]), ("money", "empty", None, [2, 3]),
    ("date", "eq", "2026-12-21", [1]), ("date", "neq", "2026-12-21", [2, 3]),
    ("date", "last_days", 1, [1]), ("date", "next_days", 1, [1]), ("date", "before", "2026-12-21", []),
    ("date", "after", "2026-12-20", [1]), ("date", "empty", None, [2, 3]),
    ("time", "after", "14:00", [1]), ("time", "between", ["14:30", "15:00"], [1]),
    ("time", "neq", "14:30", [2, 3]),
    ("phone", "contains", "98888-7", [1]), ("phone", "eq", "43988887777", [1]),
    ("phone", "not_contains", "98888", [2, 3]),
    ("boolean", "eq", True, [1]), ("boolean", "eq", False, [2]), ("boolean", "empty", None, [3]),
    ("choice", "eq", "Ouro", [1]), ("choice", "neq", "Ouro", [2, 3]), ("choice", "eq", "Prata", []),
])
def test_operadores_de_campo_personalizado(db, base, tipo, op, valor, esperado):
    assert _ids(db, _f(_c(base["cd"][tipo], op, valor))) == esperado


@pytest.mark.parametrize("campo,op,valor,esperado", [
    ("name", "contains", "JOSE", [1]), ("name", "contains", "%", [3]),
    ("email", "contains", "ACME", [1]), ("email", "empty", None, [2, 3]),
    ("email", "not_contains", "acme", [2, 3]),
    ("phone", "contains", "(43) 9", [1]), ("phone", "eq", "(43) 99999-0000", [1]),
    ("phone", "neq", "43999990000", [2, 3]), ("phone", "empty", None, [2, 3]),
    ("job_title", "eq", "diretor", [1]), ("job_title", "empty", None, [2, 3]),
    ("company", "contains", "semnome", [3]), ("source", "eq", "FEIRA", [1]),
    ("contact_status", "eq", "opted_out", [2]), ("contact_status", "neq", "opted_out", [1, 3]),
    ("owner", "eq", BIA, [2]), ("created_at", "last_days", 30, [1, 2]),
])
def test_operadores_de_pessoa(db, base, campo, op, valor, esperado):
    assert _ids(db, _f(_c(campo, op, valor)), "contact") == esperado


def test_etapa_funil_etiqueta_e_campo_de_pessoa(db, base):
    assert _ids(db, _f(_c("stage", "eq", base["s2"]))) == [2]
    assert _ids(db, _f(_c("stage", "neq", base["s2"]))) == [1, 3]
    assert _ids(db, _f(_c("pipeline", "eq", base["vendas"]))) == [1, 2]
    assert _ids(db, _f(_c("pipeline", "neq", base["vendas"]))) == [3]
    assert _ids(db, _f(_c("tag", "eq", base["vip"]))) == [1, 2]
    assert _ids(db, _f(_c("tag", "eq", base["vip"]), _c("tag", "neq", base["quente"]))) == [2]
    assert _ids(db, _f(_c("tag", "neq", base["quente"])), "contact") == [2, 3]
    assert _ids(db, _f(_c("tag", "filled")), "contact") == [1, 2]
    assert _ids(db, _f(_c(base["cp"], "contains", "corin")), "contact") == [1]


# ── Grupos ───────────────────────────────────────────────────────────────────
def test_e_ou_dentro_e_entre_grupos(db, base):
    perdido, caro, digital = (_c("status", "eq", "lost"), _c("value", "gt", 50000),
                              _c("title", "contains", "digital"))
    assert _ids(db, _f(perdido, caro)) == [2]
    assert _ids(db, _f(perdido, digital, match="or")) == [2, 3]
    grupos = [{"match": "or", "conditions": [perdido, digital]},
              {"match": "and", "conditions": [caro]}]
    assert _ids(db, {"match": "and", "groups": grupos}) == [2]
    assert _ids(db, {"match": "or", "groups": grupos}) == [1, 2, 3]


def test_ou_nunca_sai_da_organizacao(db, base):
    tudo = _f(_c("value", "gt", 0), _c("title", "not_contains", "zzz"), match="or")
    assert _ids(db, tudo) == [1, 2, 3]
    assert _ids(db, tudo, quem=ZED) == [1]
    # Mesmo que quem chama esqueça de restringir, o filtro restringe.
    ana = db.get(Member, ANA)
    assert aplicar_filtro(db.query(Deal), "deal", tudo, ana, db).count() == 3
    # Etapa e etiqueta de fora contam como inexistentes.
    for campo, valor in (("stage", base["sb"]), ("tag", base["tb"]), ("owner", ZED)):
        assert _ids(db, _f(_c(campo, "eq", valor))) == []
        assert conferir("deal", _f(_c(campo, "eq", valor)), ana, db)
    assert conferir("deal", _f(_c("custom:%s" % base["cp"][7:], "filled")), ana, db)


def test_combina_com_as_consultas_das_listagens(db, base):
    ana = db.get(Member, ANA)
    filtro = _f(_c("company", "contains", "otica"), _c("tag", "filled"), _c("person", "filled"),
                _c("pipeline", "eq", base["vendas"]))
    quadro = (db.query(Deal).join(Stage, Stage.id == Deal.stage_id)
              .outerjoin(Lead, Lead.id == Deal.lead_id).filter(Deal.org_id == ana.org_id))
    quadro = aplicar_filtro(quadro, "deal", filtro, ana, db)
    assert quadro.count() == 1
    assert quadro.with_entities(filtros.func.sum(Deal.value_cents)).scalar() == 100000
    assert len(quadro.options(joinedload(Deal.lead), joinedload(Deal.contact)).limit(5).all()) == 1
    pessoas = aplicar_filtro(db.query(Contact), "contact", _f(_c("company", "filled")), ana, db)
    assert len(pessoas.options(joinedload(Contact.lead)).order_by(Contact.name).limit(5).all()) == 2


def test_tamanho_maximo_roda(db, base):
    grupo = {"match": "or", "conditions": [_c("company", "contains", "otica")] * 10}
    cheio = {"match": "and", "groups": [grupo] * 5}
    assert _ids(db, cheio) == [1]
    with pytest.raises(FiltroInvalido):
        _ids(db, {"match": "and", "groups": [grupo] * 6})
    with pytest.raises(FiltroInvalido):
        _ids(db, _f(*[_c("title", "contains", "a")] * 11))


# ── Recusas ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("condicao", [
    _c("password", "eq", "x"), _c("org_id", "eq", "org-b"), _c("title; drop table", "eq", "x"),
    _c("title", "gt", "x"), _c("title", "empty"), _c("title", "contains", ""),
    _c("title", "contains", "   "), _c("title", "contains", 5), _c("title", "contains", "a\0"),
    _c("title", "contains", "\ud800"), _c("title", "contains", "a" * 201),
    _c("value", "gt", "100"), _c("value", "gt", -1), _c("value", "gt", True),
    _c("value", "gt", 10 ** 30), _c("value", "between", [5, 1]), _c("value", "between", 5),
    _c("value", "between", [1, 2, 3]), _c("created_at", "eq", "21/12/2026"),
    _c("created_at", "eq", "0001-01-01"), _c("created_at", "eq", None),
    _c("created_at", "last_days", 0), _c("created_at", "last_days", 99999),
    _c("open_task", "eq", "sim"), _c("stage", "eq", [1]), _c("stage", "eq", None),
    _c("company", "empty", "sobra"),
])
def test_condicao_invalida_e_recusada(db, base, condicao):
    with pytest.raises(FiltroInvalido):
        _ids(db, _f(condicao))


@pytest.mark.parametrize("definicao", [
    {}, {"groups": []}, {"match": "xor", "groups": [{"conditions": [_c("title", "eq", "a")]}]},
    {"groups": [{"conditions": []}]}, [], "texto", '{"groups":', "\ud800",
])
def test_definicao_malformada_e_recusada(db, base, definicao):
    with pytest.raises(FiltroInvalido):
        _ids(db, definicao)


def test_numero_infinito_e_recusado(db, base):
    for ruim in (float("nan"), float("inf")):
        with pytest.raises(FiltroInvalido):
            _ids(db, _f(_c(base["cd"]["number"], "gt", ruim)))


# ── Itens excluídos ──────────────────────────────────────────────────────────
def test_item_excluido_nao_quebra_e_avisa(db, base):
    ana = db.get(Member, ANA)
    ouro, campo = base["cd"]["choice"], base["cd"]["text"]
    definicoes = {c["field"]: _f(c) for c in (
        _c("tag", "eq", base["quente"]), _c(ouro, "eq", "Ouro"), _c(campo, "filled"))}
    assert all(conferir("deal", d, ana, db) == [] for d in definicoes.values())
    db.query(Tag).filter(Tag.id == base["quente"]).delete()
    db.get(CustomField, int(ouro[7:])).options = ["Prata"]
    db.get(CustomField, int(campo[7:])).active = False
    db.commit()
    for definicao in definicoes.values():
        assert _ids(db, definicao) == []
        assert len(conferir("deal", definicao, ana, db)) == 1
    # "Diferente" do que não existe: todos são diferentes.
    assert _ids(db, _f(_c("tag", "neq", base["quente"]))) == [1, 2, 3]
    # Em OU, o resto do filtro continua valendo.
    assert _ids(db, _f(_c(campo, "filled"), _c("status", "eq", "lost"), match="or")) == [2]
    assert _ids(db, _f(_c("stage", "eq", 10 ** 30))) == []


# ── Listagens: filter e filter_id ────────────────────────────────────────────
def test_filtro_pedido(db, base):
    ana, bia, zed = (db.get(Member, u) for u in (ANA, BIA, ZED))
    definicao = _f(_c("status", "eq", "lost"))
    salvo = _gravar(db, SavedFilter(org_id="org-a", user_id=ANA, entity="deal", name="P",
                                    definition=definicao, shared=False))
    assert filtro_pedido("deal", None, None, ana, db) == (None, [])
    consulta = db.query(Deal).filter(Deal.org_id == "org-a")
    assert aplicar_filtro(consulta, "deal", None, ana, db) is consulta
    for pedido in ((json.dumps(definicao), None), (None, salvo.id)):
        lido, avisos = filtro_pedido("deal", *pedido, ana, db)
        assert avisos == [] and _ids(db, lido) == [2]
    for args, codigo in (
        (("deal", None, salvo.id, bia), 404), (("deal", None, salvo.id, zed), 404),
        (("contact", None, salvo.id, ana), 404), (("deal", None, 987, ana), 404),
        (("deal", "{}", None, ana), 422), (("deal", "nada", None, ana), 422),
        (("deal", "{}", salvo.id, ana), 422),
        (("deal", json.dumps(_f(_c("senha", "eq", "a"))), None, ana), 422),
    ):
        with pytest.raises(HTTPException) as erro:
            filtro_pedido(*args, db)
        assert erro.value.status_code == codigo
    salvo.shared = True
    db.flush()
    assert filtro_pedido("deal", None, salvo.id, bia, db)[0] is not None
    with pytest.raises(HTTPException):
        filtro_pedido("deal", None, salvo.id, zed, db)


# ── Rotas ────────────────────────────────────────────────────────────────────
def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json() if status != 204 else None


def _criar(c, nome="Perdidos", **campos):
    return c.post("/api/filters", json={"entity": "deal", "name": nome,
                                        "definition": _f(_c("status", "eq", "lost")), **campos})


def _lista(c, entity="deal"):
    return _ok(c.get("/api/filters", params={"entity": entity}))["filters"]


def test_campos_trazem_so_o_que_e_da_organizacao(como, db, base):
    dados = _ok(como(BIA).get("/api/filters/fields?entity=deal"))
    campos = {f["key"]: f for f in dados["fields"]}
    assert dados["limits"] == {"groups": 5, "conditions": 10, "days": 3650}
    assert [o["value"] for o in campos["tag"]["options"]] == [base["quente"], base["vip"]]
    assert {o["group"] for o in campos["stage"]["options"]} == {"Vendas", "Parcerias"}
    assert [o["label"] for o in campos["owner"]["options"]] == [
        "Eu (quem está usando)", "Ana", "bia", "Caio (desativado)"]
    assert campos["lost_reason"]["suggestions"] == ["Preço"]
    assert "empty" not in [o["key"] for o in campos["title"]["operators"]]
    assert campos[base["cd"]["choice"]]["custom"] is True
    assert base["cp"] not in campos
    pessoa = _ok(como(BIA).get("/api/filters/fields?entity=contact"))["fields"]
    assert {"name", "phone", "contact_status", base["cp"]} <= {f["key"] for f in pessoa}
    assert como(BIA).get("/api/filters/fields?entity=lead").status_code == 422
    assert como(CAIO).get("/api/filters/fields?entity=deal").status_code == 403


def test_caminho_do_filtro_salvo(como, base):
    c = como(BIA)
    f = _ok(_criar(c, "  Meus   perdidos "), 201)
    assert (f["name"], f["mine"], f["can_edit"], f["shared"], f["author"], f["warnings"]) == (
        "Meus perdidos", True, True, False, "bia", [])
    novo = _f(_c("status", "eq", "won"))
    f = _ok(c.patch(f"/api/filters/{f['id']}", json={"name": "Ganhos", "definition": novo}))
    assert (f["name"], f["definition"]) == ("Ganhos", novo)
    assert [x["name"] for x in _lista(c)] == ["Ganhos"] and _lista(c, "contact") == []
    _ok(c.delete(f"/api/filters/{f['id']}"), 204)
    assert c.delete(f"/api/filters/{f['id']}").status_code == 404
    assert _lista(c) == []


def test_particular_compartilhado_e_quem_pode_mudar(como, base):
    da_bia = _ok(_criar(como(BIA), "Da Bia"), 201)["id"]
    da_ana = _ok(_criar(como(ANA), "Da Ana", shared=True), 201)["id"]
    # Particular não aparece nem para o administrador.
    assert [f["name"] for f in _lista(como(ANA))] == ["Da Ana"]
    assert como(ANA).patch(f"/api/filters/{da_bia}", json={"name": "x"}).status_code == 404
    # Vendedor usa o compartilhado, mas não muda.
    visto = {f["name"]: f for f in _lista(como(BIA))}
    assert set(visto) == {"Da Ana", "Da Bia"} and visto["Da Ana"]["can_edit"] is False
    assert como(BIA).patch(f"/api/filters/{da_ana}", json={"name": "x"}).status_code == 403
    assert como(BIA).delete(f"/api/filters/{da_ana}").status_code == 403
    # Compartilhado pela Bia, o administrador pode mudar e excluir.
    _ok(como(BIA).patch(f"/api/filters/{da_bia}", json={"shared": True}))
    assert _ok(como(ANA).patch(f"/api/filters/{da_bia}", json={"name": "Revisto"}))["mine"] is False
    # Outra organização não enxerga nada.
    assert _lista(como(ZED)) == []
    assert como(ZED).patch(f"/api/filters/{da_ana}", json={"name": "x"}).status_code == 404
    assert como(ZED).delete(f"/api/filters/{da_ana}").status_code == 404
    _ok(como(ANA).delete(f"/api/filters/{da_bia}"), 204)


def test_recusas_ao_salvar(como, base, monkeypatch):
    c = como(BIA)
    for ruim in ({"nome": " "}, {"nome": "a" * 81}, {"entity": "lead"}, {"definition": {}},
                 {"definition": _f(_c("senha", "eq", "x"))},
                 {"definition": _f(_c("stage", "eq", base["sb"]))},
                 {"definition": _f(_c("custom:99999", "filled"))}):
        assert _criar(c, **ruim).status_code == 422, ruim
    f = _ok(_criar(c), 201)
    assert _criar(c, "PERDIDOS").status_code == 409
    # Mesmo nome em outra entidade ou de outra pessoa pode.
    _ok(_criar(c, entity="contact", definition=_f(_c("email", "filled"))), 201)
    _ok(_criar(como(ANA)), 201)
    c = como(BIA)
    assert c.patch(f"/api/filters/{f['id']}", json={"definition": _f(_c("tag", "eq", 0))}
                   ).status_code == 422
    assert _ok(c.patch(f"/api/filters/{f['id']}", json={"name": "Perdidos"}))["name"] == "Perdidos"
    assert c.delete("/api/filters/99999999999999").status_code == 422
    monkeypatch.setattr(filters, "LIMITE_POR_PESSOA", 2)
    assert _criar(c, "Mais um").status_code == 409


def test_salvo_com_item_excluido_aparece_com_aviso_e_pode_ser_renomeado(como, db, base):
    c = como(ANA)
    f = _ok(_criar(c, definition=_f(_c("tag", "eq", base["quente"]))), 201)
    db.query(Tag).filter(Tag.id == base["quente"]).delete()
    _gravar(db, SavedFilter(org_id="org-a", user_id=ANA, entity="deal", name="Velho",
                            definition={"formato": "antigo"}))
    db.commit()
    assert [len(x["warnings"]) for x in _lista(c)] == [1, 1]
    assert _ok(c.patch(f"/api/filters/{f['id']}", json={"name": "Outro"}))["warnings"]
