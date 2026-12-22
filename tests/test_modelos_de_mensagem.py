"""Modelos de mensagem: cadastro, variáveis, preenchimento, permissão e isolamento."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Base, Contact, Lead, Member, MessageTemplate, get_db, utcnow
from services import modelos_de_mensagem as modelos

ANA = "ana-111"
BIA = "bia-222"
CAIO = "caio-333"
URL = "/api/message-templates"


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
    return resposta.json() if status != 204 else None


def _email(c, **campos):
    return _ok(c.post(URL, json={"channel": "email", "name": "Primeiro contato",
                                 "subject": "Oi, {{primeiro_nome}}",
                                 "body": "Olá {{ nome }}, da {{empresa}}.", **campos}), 201)


def _zap(c, **campos):
    return _ok(c.post(URL, json={"channel": "whatsapp", "name": "Retorno",
                                 "body": "Oi {{primeiro_nome}}", **campos}), 201)


def _colega(db, user_id=BIA):
    db.add(Member(user_id=user_id, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()


def _contato(db, **campos):
    org = db.get(Member, ANA).org_id
    contato = Contact(org_id=org, owner_id=ANA, **{"name": "Maria da Silva", **campos})
    db.add(contato)
    db.commit()
    return contato


def _negocio(c, **campos):
    return _ok(c.post("/api/deals", json={"title": "Plano anual", "value_cents": 250090,
                                          "allow_duplicate": True, **campos}), 201)["id"]


def test_criar_listar_buscar_editar_e_excluir(como):
    c = como(ANA)
    modelo = _email(c)
    _zap(c)
    lista = _ok(c.get(URL))
    assert lista["total"] == 2 and lista["blocked"] is False
    assert [m["name"] for m in _ok(c.get(URL + "?channel=whatsapp"))["templates"]] == ["Retorno"]
    assert _ok(c.get(URL + "?q=primeiro cont"))["total"] == 1
    assert _ok(c.get(URL + "?q=nada disso"))["templates"] == []

    editado = _ok(c.patch(f"{URL}/{modelo['id']}", json={"name": "Apresentação"}))
    assert editado["name"] == "Apresentação" and editado["subject"] == modelo["subject"]
    virou = _ok(c.patch(f"{URL}/{modelo['id']}", json={"channel": "whatsapp"}))
    assert virou["subject"] is None
    _ok(c.delete(f"{URL}/{modelo['id']}"), 204)
    assert _ok(c.get(URL))["total"] == 1
    assert c.delete(f"{URL}/{modelo['id']}").status_code == 404


@pytest.mark.parametrize("campos,trecho", [
    ({"name": "   "}, "branco"),
    ({"name": "x" * 81}, "80"),
    ({"body": " \n "}, "branco"),
    ({"body": "a\0b"}, "inválido"),
    ({"body": "x" * 10001}, "10000"),
    ({"subject": "x" * 201}, "200"),
    ({"subject": ""}, "assunto"),
    ({"body": "Oi {{apelido}}"}, "{{apelido}}"),
    ({"subject": "{{senha}}"}, "{{senha}}"),
    ({"body": "Oi {{ nome.__class__ }}"}, "desconhecida"),
    ({"body": "Oi {{nome"}, "incompleta"),
    ({"channel": "sms"}, "whatsapp"),
])
def test_recusas(como, campos, trecho):
    r = como(ANA).post(URL, json={"channel": "email", "name": "M", "subject": "S",
                                  "body": "Oi", **campos})
    assert r.status_code == 422 and trecho in str(r.json()["detail"]), r.text


def test_whatsapp_sem_assunto_e_com_limite_proprio(como):
    c = como(ANA)
    base = {"channel": "whatsapp", "name": "Z", "body": "Oi"}
    assert c.post(URL, json={**base, "subject": "Assunto"}).status_code == 422
    assert c.post(URL, json={**base, "body": "x" * 4097}).status_code == 422
    longo = _email(c, body="x" * 5000)
    assert c.patch(f"{URL}/{longo['id']}", json={"channel": "whatsapp"}).status_code == 422


def test_nome_repetido_no_canal_responde_409(como):
    c = como(ANA)
    _email(c, name="Olá")
    r = c.post(URL, json={"channel": "email", "name": "  OLÁ ", "subject": "S", "body": "B"})
    assert r.status_code == 409 and "nome" in r.json()["detail"]
    _zap(c, name="Olá")  # outro canal pode
    outro = _email(c, name="Outro")
    assert c.patch(f"{URL}/{outro['id']}", json={"name": "olá"}).status_code == 409
    _ok(c.patch(f"{URL}/{outro['id']}", json={"name": "OUTRO"}))


def test_duplicar_nao_repete_nome_nem_estoura(como):
    c = como(ANA)
    modelo = _email(c, name="n" * 80)
    um = _ok(c.post(f"{URL}/{modelo['id']}/duplicate"), 201)
    dois = _ok(c.post(f"{URL}/{modelo['id']}/duplicate"), 201)
    assert um["name"].endswith(" (cópia)") and dois["name"].endswith(" (cópia 2)")
    assert len(um["name"]) <= 80 and um["body"] == modelo["body"]


def test_limite_de_modelos(como, monkeypatch):
    monkeypatch.setattr(modelos, "LIMITE_DE_MODELOS", 1)
    c = como(ANA)
    modelo = _email(c)
    r = c.post(URL, json={"channel": "whatsapp", "name": "Z", "body": "Oi"})
    assert r.status_code == 409
    assert c.post(f"{URL}/{modelo['id']}/duplicate").status_code == 409


def test_vendedor_usa_mas_nao_muda_o_modelo_alheio(como, db):
    da_ana = _email(como(ANA))
    _colega(db)
    c = como(BIA)
    assert _ok(c.get(URL))["templates"][0]["can_edit"] is False
    assert c.patch(f"{URL}/{da_ana['id']}", json={"name": "Meu"}).status_code == 403
    assert c.delete(f"{URL}/{da_ana['id']}").status_code == 403
    _ok(c.post(f"{URL}/{da_ana['id']}/render", json={}))
    assert _ok(c.post(f"{URL}/{da_ana['id']}/duplicate"), 201)["can_edit"] is True
    da_bia = _zap(c)
    # O administrador muda o de qualquer um.
    _ok(como(ANA).patch(f"{URL}/{da_bia['id']}", json={"name": "Ajustado"}))


def test_outra_organizacao_nao_enxerga(como, db):
    c = como(ANA)
    modelo = _email(c)
    contato = _contato(db)
    negocio = _negocio(c)
    outro = como(CAIO)
    assert _ok(outro.get(URL))["total"] == 0
    for r in (outro.patch(f"{URL}/{modelo['id']}", json={"name": "x"}),
              outro.delete(f"{URL}/{modelo['id']}"),
              outro.post(f"{URL}/{modelo['id']}/duplicate"),
              outro.post(f"{URL}/{modelo['id']}/render", json={}),
              outro.get(f"{URL}?contact_id={contato.id}")):
        assert r.status_code == 404, r.text
    meu = _zap(outro)
    for corpo in ({"contact_id": contato.id}, {"deal_id": negocio}):
        assert outro.post(f"{URL}/{meu['id']}/render", json=corpo).status_code == 404


def test_render_preenche_e_lista_o_que_ficou_vazio(como, db):
    c = como(ANA)
    db_membro = _ok(c.get(URL))  # cria a organização
    assert db_membro["total"] == 0
    db.get(Member, ANA).name = "Ana Souza"
    lead = Lead(org_id=db.get(Member, ANA).org_id, user_id=ANA, raw_input_domain="acme.com",
                domain="acme.com", company_name="ACME")
    db.add(lead)
    db.commit()
    contato = _contato(db, lead_id=lead.id)
    negocio = _negocio(c, contact_id=contato.id)
    modelo = _email(c, body="{{primeiro_nome}} | {{empresa}} | {{cargo}} | {{negocio}} | "
                            "{{valor}} | {{meu_nome}} | {{cargo}}")
    r = _ok(c.post(f"{URL}/{modelo['id']}/render", json={"deal_id": negocio}))
    assert r["subject"] == "Oi, Maria"
    assert r["body"] == "Maria | ACME |  | Plano anual | R$ 2.500,90 | Ana Souza | "
    assert r["missing"] == ["cargo"] and r["blocked"] is False


def test_valor_do_cadastro_nao_e_reinterpretado(como, db):
    c = como(ANA)
    modelo = _zap(c, body="Oi {{nome}}")
    contato = _contato(db, name="{{meu_nome}} {{ 7*7 }}")
    r = _ok(c.post(f"{URL}/{modelo['id']}/render", json={"contact_id": contato.id}))
    assert r["body"] == "Oi {{meu_nome}} {{ 7*7 }}" and r["subject"] is None


def test_quem_pediu_para_sair_aparece_bloqueado(como, db):
    c = como(ANA)
    modelo = _zap(c)
    contato = _contato(db, opted_out_at=utcnow())
    negocio = _negocio(c, contact_id=contato.id)
    for corpo in ({"contact_id": contato.id}, {"deal_id": negocio}):
        r = _ok(c.post(f"{URL}/{modelo['id']}/render", json=corpo))
        assert r["blocked"] is True and r["body"] == "" and "não receber" in r["message"]
    assert _ok(c.get(f"{URL}?deal_id={negocio}"))["blocked"] is True


def test_nome_repetido_na_corrida_vira_409(como, db, monkeypatch):
    """Se a conferência não enxergar o outro, a restrição do banco segura."""
    from routers import message_templates
    c = como(ANA)
    _zap(c)
    monkeypatch.setattr(message_templates, "_nomes_usados", lambda *a, **k: set())
    r = c.post(URL, json={"channel": "whatsapp", "name": "Retorno", "body": "Oi"})
    assert r.status_code == 409
    assert db.query(MessageTemplate).count() == 1
