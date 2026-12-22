"""Tarefas automáticas por etapa: configuração, criação, repetição, prazo e acesso."""
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Activity, Base, Deal, Member, Stage, StageTask, get_db
from services import tarefas_de_etapa as servico

ANA = "ana-111"
BIA = "bia-222"
#: Quarta-feira, 10h em Brasília.
QUARTA = datetime(2026, 12, 16, 13, tzinfo=UTC)


@pytest.fixture(params=[True, False], ids=["com-fk", "sem-fk"])
def db(request):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    # Sem as chaves estrangeiras é como roda o SQLite da instalação local.
    if request.param:
        event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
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


@pytest.fixture(autouse=True)
def quarta(monkeypatch):
    monkeypatch.setattr(servico, "utcnow", lambda: QUARTA)


def _ok(resposta, status=200):
    assert resposta.status_code == status, resposta.text
    return resposta.json() if status != 204 else None


def _funil(c):
    return _ok(c.get("/api/pipelines"))[0]


def _etapas(c):
    return [s["id"] for s in _funil(c)["stages"]]


def _tarefa(c, etapa, texto="Ligar", tipo="call", dias=0):
    return _ok(c.post(f"/api/stage-tasks/stages/{etapa}",
                      json={"type": tipo, "notes": texto, "due_days": dias}), 201)


def _negocio(c, **campos):
    return _ok(c.post("/api/deals", json={"title": "Plano anual", "allow_duplicate": True,
                                          **campos}), 201)["id"]


def _mover(c, negocio, de, para):
    return _ok(c.patch(f"/api/deals/{negocio}/stage",
                       json={"from_stage_id": de, "to_stage_id": para}))


def _atividades(db, negocio):
    return db.query(Activity).filter(Activity.deal_id == negocio).order_by(Activity.id).all()


def _textos(db, negocio):
    return [a.notes for a in _atividades(db, negocio)]


def _colega(db, user_id=BIA):
    db.add(Member(user_id=user_id, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()


# ── Configuração ─────────────────────────────────────────────────────────────
def test_cria_edita_reordena_e_exclui(como):
    ana = como(ANA)
    etapa = _etapas(ana)[0]
    a = _tarefa(ana, etapa, "  Ligar   já ")
    b = _tarefa(ana, etapa, "Mandar proposta", "email", 2)
    assert a["notes"] == "Ligar já"
    _ok(ana.put(f"/api/stage-tasks/stages/{etapa}/order", json={"ids": [b["id"], a["id"]]}), 204)
    _ok(ana.put(f"/api/stage-tasks/{a['id']}",
                json={"type": "meeting", "notes": "Visitar", "due_days": 5}))
    tela = _ok(ana.get("/api/stage-tasks"))
    assert tela["can_manage"] and tela["limit"] == 10
    assert [t["notes"] for t in tela["stages"][0]["tasks"]] == ["Mandar proposta", "Visitar"]
    _ok(ana.delete(f"/api/stage-tasks/{b['id']}"), 204)
    assert len(_ok(ana.get("/api/stage-tasks"))["stages"][0]["tasks"]) == 1


def test_recusas_e_limite(como):
    ana = como(ANA)
    etapa = _etapas(ana)[0]
    url = f"/api/stage-tasks/stages/{etapa}"
    bom = {"type": "call", "notes": "Ligar", "due_days": 1}
    for ruim in ({"type": "note"}, {"notes": "   "}, {"notes": "x" * 501}, {"notes": "a\0"},
                 {"due_days": -1}, {"due_days": 366}, {"due_days": 1.5}, {"due_days": True}):
        assert ana.post(url, json={**bom, **ruim}).status_code == 422, ruim
    ids = [_tarefa(ana, etapa, f"T{i}")["id"] for i in range(10)]
    assert ana.post(url, json=bom).status_code == 409
    assert ana.put(f"{url}/order", json={"ids": ids[:-1]}).status_code == 409
    assert ana.put(f"{url}/order", json={"ids": ids[:-1] + ids[:1]}).status_code == 409


def test_vendedor_ve_e_nao_altera(como, db):
    ana = como(ANA)
    etapa = _etapas(ana)[0]
    t = _tarefa(ana, etapa)
    _colega(db)
    bia = como(BIA)
    tela = _ok(bia.get("/api/stage-tasks"))
    assert not tela["can_manage"] and tela["stages"][0]["tasks"]
    corpo = {"type": "call", "notes": "x", "due_days": 0}
    for resposta in (bia.post(f"/api/stage-tasks/stages/{etapa}", json=corpo),
                     bia.put(f"/api/stage-tasks/{t['id']}", json=corpo),
                     bia.put(f"/api/stage-tasks/stages/{etapa}/order", json={"ids": [t["id"]]}),
                     bia.delete(f"/api/stage-tasks/{t['id']}")):
        assert resposta.status_code == 403


def test_outra_organizacao_nao_alcanca(como, db):
    ana = como(ANA)
    funil, etapa = _funil(ana)["id"], _etapas(ana)[0]
    t = _tarefa(ana, etapa)
    outro = como("caio-333")
    corpo = {"type": "call", "notes": "x", "due_days": 0}
    for resposta in (outro.get(f"/api/stage-tasks?pipeline_id={funil}"),
                     outro.post(f"/api/stage-tasks/stages/{etapa}", json=corpo),
                     outro.put(f"/api/stage-tasks/stages/{etapa}/order", json={"ids": [t["id"]]}),
                     outro.put(f"/api/stage-tasks/{t['id']}", json=corpo),
                     outro.delete(f"/api/stage-tasks/{t['id']}")):
        assert resposta.status_code == 404
    assert not any(s["tasks"] for s in _ok(outro.get("/api/stage-tasks"))["stages"])


# ── Criação no negócio ───────────────────────────────────────────────────────
def test_criar_e_mover_criam_tarefas_para_o_responsavel(como, db):
    ana = como(ANA)
    e1, e2 = _etapas(ana)[:2]
    _tarefa(ana, e1, "Ligar")
    _tarefa(ana, e2, "Enviar proposta", "email", 3)
    _colega(db)
    negocio = _negocio(como(BIA), stage_id=e1)
    [a] = _atividades(db, negocio)
    assert (a.type, a.notes, a.user_id, a.completed_at, a.lead_id) == (
        "call", "Ligar", BIA, None, None)
    assert a.due_at.replace(tzinfo=UTC) == datetime(2026, 12, 16, 21, tzinfo=UTC)
    # Quem move é a administradora; a tarefa continua com quem cuida do negócio.
    _mover(como(ANA), negocio, e1, e2)
    proposta = _atividades(db, negocio)[-1]
    assert (proposta.notes, proposta.user_id) == ("Enviar proposta", BIA)
    assert proposta.due_at.replace(tzinfo=UTC) == datetime(2026, 12, 21, 21, tzinfo=UTC)


def test_voltar_nao_duplica_tarefa_aberta_mas_recria_concluida(como, db):
    ana = como(ANA)
    e1, e2 = _etapas(ana)[:2]
    _tarefa(ana, e1, "Ligar")
    _tarefa(ana, e1, "Confirmar dados", "task")
    negocio = _negocio(ana, stage_id=e1)
    _mover(ana, negocio, e1, e2)
    _mover(ana, negocio, e2, e1)
    assert _textos(db, negocio) == ["Ligar", "Confirmar dados"]
    _atividades(db, negocio)[0].completed_at = QUARTA
    db.commit()
    _mover(ana, negocio, e1, e2)
    _mover(ana, negocio, e2, e1)
    assert _textos(db, negocio) == ["Ligar", "Confirmar dados", "Ligar"]


def test_negocio_encerrado_nao_ganha_tarefa(como, db):
    ana = como(ANA)
    e1, e2 = _etapas(ana)[:2]
    negocio = _negocio(ana, stage_id=e1)
    _tarefa(ana, e2)
    _ok(ana.post(f"/api/deals/{negocio}/close", json={"status": "won"}))
    registro = db.get(Deal, negocio)
    registro.stage = db.get(Stage, e2)
    servico.ao_entrar_na_etapa(db, registro)
    db.commit()
    assert _textos(db, negocio) == []


def test_negocio_ainda_nao_gravado(como, db):
    ana = como(ANA)
    etapa = _etapas(ana)[0]
    _tarefa(ana, etapa)
    negocio = Deal(org_id=db.get(Member, ANA).org_id, owner_id=ANA, stage_id=etapa, title="Site")
    db.add(negocio)
    servico.ao_entrar_na_etapa(db, negocio)
    db.commit()
    assert _textos(db, negocio.id) == ["Ligar"]


# ── Lote ─────────────────────────────────────────────────────────────────────
def _consultas(db, tabela):
    vistas = []

    def anotar(conn, cursor, sql, *_):
        if sql.lstrip().startswith("SELECT") and f"FROM {tabela}" in sql:
            vistas.append(sql)

    event.listen(db.get_bind(), "before_cursor_execute", anotar)
    return vistas


def test_mover_em_lote(como, db):
    ana = como(ANA)
    e1, e2 = _etapas(ana)[:2]
    _tarefa(ana, e2, "Retornar")
    ids = [_negocio(ana, stage_id=e1) for _ in range(5)]
    vistas = _consultas(db, "stage_tasks")
    _ok(ana.post("/api/deals/bulk", json={"ids": ids, "action": "move", "to_stage_id": e2}))
    assert len(vistas) == 1
    assert [_textos(db, i) for i in ids] == [["Retornar"]] * 5


def test_preparar_lote_le_as_abertas_de_uma_vez(como, db):
    ana = como(ANA)
    e1, e2 = _etapas(ana)[:2]
    _tarefa(ana, e2, "Retornar")
    ids = [_negocio(ana, stage_id=e1) for _ in range(5)]
    db.add(Activity(deal_id=ids[0], user_id=ANA, type="call", notes="Retornar", due_at=QUARTA))
    db.commit()
    negocios = db.query(Deal).filter(Deal.id.in_(ids)).all()
    etapa = db.get(Stage, e2)
    atividades, tarefas = _consultas(db, "activities"), _consultas(db, "stage_tasks")
    servico.preparar_lote(db, negocios, etapa)
    for negocio in negocios:
        negocio.stage = etapa
        servico.ao_entrar_na_etapa(db, negocio)
    db.commit()
    assert (len(atividades), len(tarefas)) == (1, 1)
    assert [_textos(db, i) for i in ids] == [["Retornar"]] * 5


# ── Prazo ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("agora,dias,dia", [
    ((16, 13), 0, 16), ((16, 13), 1, 17), ((18, 13), 1, 21), ((18, 13), 6, 28),
    ((19, 13), 0, 21), ((20, 13), 1, 22), ((19, 13), 2, 23),
    # 22h de sexta em Brasília já é sábado em UTC: continua sendo sexta.
    ((19, 1), 0, 18),
])
def test_prazo_as_18h_de_brasilia_so_em_dia_util(agora, dias, dia):
    quando = datetime(2026, 12, *agora, tzinfo=UTC)
    assert servico.prazo(dias, quando) == datetime(2026, 12, dia, 21, tzinfo=UTC)


# ── Excluir etapa e funil ────────────────────────────────────────────────────
def test_salvar_funil_remove_etapa_e_mantem_as_outras(como, db):
    ana = como(ANA)
    funil = _funil(ana)
    etapas = funil["stages"]
    for s in etapas:
        _tarefa(ana, s["id"], s["name"])
    # A última sai (o SQLite reusaria o id) e as demais trocam de ordem.
    ficam = list(reversed(etapas[:-1]))
    _ok(ana.put(f"/api/pipelines/{funil['id']}", json={"name": funil["name"], "stages": ficam}))
    assert db.query(StageTask).count() == len(ficam)
    _ok(ana.put(f"/api/pipelines/{funil['id']}",
                json={"name": funil["name"], "stages": ficam + [{"name": "Nova"}]}))
    tela = _ok(ana.get("/api/stage-tasks"))
    assert [[t["notes"] for t in s["tasks"]] for s in tela["stages"]] == (
        [[s["name"]] for s in ficam] + [[]])


def test_excluir_funil_com_tarefas(como, db):
    ana = como(ANA)
    novo = _ok(ana.post("/api/pipelines", json={"name": "Parcerias"}), 201)
    _tarefa(ana, novo["stages"][0]["id"])
    _ok(ana.delete(f"/api/pipelines/{novo['id']}"), 204)
    assert db.query(StageTask).count() == 0
