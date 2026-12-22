"""Campos personalizados: gestão, validação por tipo, planilha, isolamento e recusas."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import Base, Contact, CustomField, Deal, Member, Org, get_db
from services.campos import (
    ErroDeCampo, campos_da_organizacao, campos_para_tela, nomes_alterados,
    sugerir_colunas_dos_campos, texto_do_valor, validar_campos, valores_da_linha,
)

ANA = "ana-111"
BIA = "bia-222"
CAIO = "caio-333"
URL = "/api/custom-fields"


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


def _campo(c, label="Segmento", kind="text", entity="contact", **campos):
    return _ok(c.post(URL, json={"entity": entity, "label": label, "kind": kind, **campos}), 201)


def _org(db, user_id=ANA):
    return db.get(Member, user_id).org_id


def _pessoa(db, custom=None, user_id=ANA):
    p = Contact(org_id=_org(db, user_id), owner_id=user_id, name="Rui", custom=custom or {})
    db.add(p)
    db.commit()
    return p


def _recusa(db, valores, atuais=None, entidade="contact"):
    with pytest.raises(ErroDeCampo) as erro:
        validar_campos(db, _org(db), entidade, valores, atuais)
    return erro.value


# ── Gestão ───────────────────────────────────────────────────────────────────
def test_cria_lista_edita_e_ordena(como, db):
    ana = como(ANA)
    a = _campo(ana, "  Segmento   principal ", required=True)
    b = _campo(ana, "Porte", "choice", options=["Pequeno", "Grande"])
    _campo(ana, "Porte", "text", entity="deal")
    assert (a["label"], a["required"], a["options"]) == ("Segmento principal", True, [])
    _ok(ana.put(f"{URL}/order", json={"entity": "contact", "ids": [b["id"], a["id"]]}))
    _ok(ana.patch(f"{URL}/{a['id']}", json={"active": False, "label": None}))
    ativos = _ok(ana.get(f"{URL}?entity=contact"))
    assert [c["label"] for c in ativos["fields"]] == ["Porte"]
    todos = _ok(ana.get(f"{URL}?entity=contact&all=true"))["fields"]
    assert [(c["id"], c["used_by"]) for c in todos] == [(b["id"], 0), (a["id"], 0)]


@pytest.mark.parametrize("corpo", [
    {"label": " "}, {"label": "x" * 81}, {"label": "a\u0000"}, {"kind": "outro"},
    {"entity": "lead"}, {"kind": "choice"}, {"kind": "choice", "options": []},
    {"kind": "choice", "options": ["Sim", "sim"]}, {"kind": "choice", "options": [" "]},
    {"kind": "choice", "options": [str(i) for i in range(101)]},
])
def test_campo_invalido(como, corpo):
    base = {"entity": "contact", "label": "Campo", "kind": "text"}
    assert como(ANA).post(URL, json={**base, **corpo}).status_code == 422


def test_nome_repetido_e_limite(como, db):
    ana = como(ANA)
    a = _campo(ana, "Região")
    b = _campo(ana, "Outro")
    assert ana.post(URL, json={"entity": "contact", "label": "regiao", "kind": "text"}).status_code == 409
    assert ana.patch(f"{URL}/{b['id']}", json={"label": "REGIÃO"}).status_code == 409
    _ok(ana.patch(f"{URL}/{a['id']}", json={"label": "REGIÃO"}))
    db.add_all(CustomField(org_id=_org(db), entity="contact", label=f"c{i}", kind="text",
                           options=[], position=i, active=False) for i in range(48))
    db.commit()
    assert ana.post(URL, json={"entity": "contact", "label": "51", "kind": "text"}).status_code == 409
    _campo(ana, "51", entity="deal")


def test_ordem_exige_todos_os_campos(como):
    ana = como(ANA)
    a, b = _campo(ana, "A")["id"], _campo(ana, "B")["id"]
    for ids in ([a], [a, a], [a, b, 999]):
        assert ana.put(f"{URL}/order", json={"entity": "contact", "ids": ids}).status_code == 409


def test_tipo_nao_muda_com_valor_preenchido(como, db):
    ana = como(ANA)
    usado, livre = _campo(ana, "A"), _campo(ana, "B")
    _pessoa(db, {str(usado["id"]): "x"})
    assert ana.patch(f"{URL}/{usado['id']}", json={"kind": "number"}).status_code == 409
    _ok(ana.patch(f"{URL}/{usado['id']}", json={"kind": "text", "label": "A2"}))
    assert _ok(ana.patch(f"{URL}/{livre['id']}", json={"kind": "number"}))["kind"] == "number"
    assert ana.patch(f"{URL}/{livre['id']}", json={"kind": "choice"}).status_code == 422
    escolha = _ok(ana.patch(f"{URL}/{livre['id']}", json={"kind": "choice", "options": ["X"]}))
    assert escolha["options"] == ["X"]
    assert _ok(ana.patch(f"{URL}/{livre['id']}", json={"kind": "date"}))["options"] == []


@pytest.mark.parametrize("valor", ["x", False, 0])
def test_excluir_em_uso_so_desativa(como, db, valor):
    ana = como(ANA)
    usado, livre = _campo(ana, "A", "text"), _campo(ana, "B")
    pessoa = _pessoa(db, {str(usado["id"]): valor})
    assert _ok(ana.delete(f"{URL}/{usado['id']}")) == {"deleted": False}
    assert _ok(ana.delete(f"{URL}/{livre['id']}")) == {"deleted": True}
    assert ana.delete(f"{URL}/{livre['id']}").status_code == 404
    db.refresh(pessoa)
    assert pessoa.custom == {str(usado["id"]): valor}
    todos = _ok(ana.get(f"{URL}?entity=contact&all=true"))["fields"]
    assert [(c["active"], c["used_by"]) for c in todos] == [(False, 1)]


def test_vendedor_le_mas_nao_gerencia(como, db):
    campo = _campo(como(ANA))["id"]
    db.add(Member(user_id=BIA, org_id=_org(db), role="seller"))
    db.commit()
    bia = como(BIA)
    lista = _ok(bia.get(f"{URL}?entity=contact"))
    assert len(lista["fields"]) == 1 and lista["can_manage"] is False
    assert [r.status_code for r in (
        bia.get(f"{URL}?entity=contact&all=true"),
        bia.post(URL, json={"entity": "contact", "label": "x", "kind": "text"}),
        bia.patch(f"{URL}/{campo}", json={"label": "x"}), bia.delete(f"{URL}/{campo}"),
        bia.put(f"{URL}/order", json={"entity": "contact", "ids": [campo]}),
    )] == [403] * 5


def test_outra_organizacao_nao_ve_nem_usa(como, db):
    campo = _campo(como(ANA))["id"]
    caio = como(CAIO)
    assert _ok(caio.get(f"{URL}?entity=contact&all=true"))["fields"] == []
    assert caio.patch(f"{URL}/{campo}", json={"label": "x"}).status_code == 404
    assert caio.delete(f"{URL}/{campo}").status_code == 404
    with pytest.raises(ErroDeCampo):
        validar_campos(db, _org(db, CAIO), "contact", {str(campo): "x"})
    # O uso de uma organização não segura o campo de outra.
    _pessoa(db, {str(campo): "x"}, CAIO)
    como(ANA)
    assert _ok(caio.delete(f"{URL}/{campo}")) == {"deleted": True}


# ── Valores ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("kind,entrada,saida", [
    ("text", "  a   b ", "a b"), ("number", 2.0, 2), ("number", -1.5, -1.5), ("number", 0, 0),
    ("number", 0.123456, 0.1235), ("money", 250000, 250000), ("money", 0, 0),
    ("date", "2026-02-28", "2026-02-28"), ("time", "09:05", "09:05"), ("time", "23:59:10", "23:59"),
    ("phone", "(11) 98888-7777", "+5511988887777"), ("boolean", False, False),
    ("choice", "MEDIO", "Médio"),
])
def test_valor_aceito(como, db, kind, entrada, saida):
    campo = _campo(como(ANA), kind=kind, options=["Médio"] if kind == "choice" else [])
    gravado = validar_campos(db, _org(db), "contact", {str(campo["id"]): entrada})
    assert gravado == {str(campo["id"]): saida}
    assert type(gravado[str(campo["id"])]) is type(saida)


@pytest.mark.parametrize("kind,entrada", [
    ("text", 5), ("text", "x" * 501), ("text", "a\u0000"), ("number", "5"), ("number", True),
    ("number", float("nan")), ("number", float("inf")), ("number", 10 ** 400), ("money", 10.5),
    ("money", -1), ("money", True), ("money", 10 ** 14), ("date", "2026-02-30"),
    ("date", "28/02/2026"), ("date", "0001-01-01"), ("date", 5), ("time", "24:00"), ("time", 9),
    ("phone", "123"), ("phone", 11988887777), ("boolean", "sim"), ("boolean", 1),
    ("choice", "Outro"), ("choice", 1),
])
def test_valor_recusado_diz_o_nome_do_campo(como, db, kind, entrada):
    campo = _campo(como(ANA), "Meu campo", kind, options=["Médio"] if kind == "choice" else [])
    erro = _recusa(db, {str(campo["id"]): entrada})
    assert erro.status_code == 422 and erro.mensagem.startswith("Meu campo: ")
    assert erro.detail[0]["loc"] == ["body", "custom", str(campo["id"])]
    assert erro.detail[0]["msg"].startswith("Value error, Meu campo: ")


def test_obrigatorio(como, db):
    campo = str(_campo(como(ANA), required=True)["id"])
    org = _org(db)
    # Formulário completo de registro novo exige; criação rápida não manda `custom`.
    assert "preencha" in _recusa(db, {}).mensagem
    assert len(_recusa(db, {campo: " "}).detail) == 1
    assert validar_campos(db, org, "contact", None) == {}
    # Registro antigo sem o valor continua editável.
    assert validar_campos(db, org, "contact", {campo: ""}, {}) == {}
    assert validar_campos(db, org, "contact", {}, {}) == {}
    # Preenchido não volta a ficar vazio.
    assert "preencha" in _recusa(db, {campo: None}, {campo: "x"}).mensagem
    como(ANA).patch(f"{URL}/{campo}", json={"required": False})
    assert validar_campos(db, org, "contact", {campo: None}, {campo: "x"}) == {}


def test_edicao_so_confere_o_que_mudou(como, db):
    ana = como(ANA)
    porte = str(_campo(ana, "Porte", "choice", options=["P", "G"])["id"])
    nota = str(_campo(ana, "Nota")["id"])
    org, atuais = _org(db), {porte: "P", nota: "velha", "999": "órfão"}
    _pessoa(db, atuais)
    _ok(ana.patch(f"{URL}/{porte}", json={"options": ["G"]}))
    _ok(ana.patch(f"{URL}/{nota}", json={"active": False}))
    # Opção retirada, campo desativado e chave sem campo ficam como estavam.
    novo = validar_campos(db, org, "contact", {porte: "P", nota: "velha"}, atuais)
    assert novo == atuais and novo is not atuais
    assert validar_campos(db, org, "contact", {porte: "G"}, atuais) == {**atuais, porte: "G"}
    assert "Porte" in _recusa(db, {porte: "P"}, {porte: "G"}).mensagem
    assert "desativado" in _recusa(db, {nota: "nova"}, atuais).mensagem
    # Desativado e vazio não segura o formulário que já estava aberto.
    assert validar_campos(db, org, "contact", {nota: ""}, {}) == {}
    assert atuais == {porte: "P", nota: "velha", "999": "órfão"}


def test_chave_desconhecida(como, db):
    negocio = str(_campo(como(ANA), entity="deal")["id"])
    for chave in (negocio, "999", "abc", "custom"):
        assert _recusa(db, {chave: "x"}).status_code == 422
    assert validar_campos(db, _org(db), "contact", {"999": ""}) == {}


def test_varios_erros_vem_juntos(como, db):
    ana = como(ANA)
    a, b = _campo(ana, "A", "number")["id"], _campo(ana, "B", required=True)["id"]
    assert [e["loc"][-1] for e in _recusa(db, {str(a): "x"}).detail] == [str(a), str(b)]


def test_ficha_e_historico(como, db):
    ana = como(ANA)
    a, b, c = (_campo(ana, n)["id"] for n in "ABC")
    _ok(ana.patch(f"{URL}/{c}", json={"active": False}))
    org = _org(db)
    tela = campos_para_tela(db, org, "contact", {str(a): "x", str(c): "guardado"})
    assert [(f["label"], f["value"]) for f in tela] == [("A", "x"), ("B", None)]
    assert campos_para_tela(db, org, "contact", None)[0]["value"] is None
    assert nomes_alterados(db, org, "contact", {str(a): 1}, {str(a): True, str(b): "y"}) == ["A", "B"]


# ── Planilha ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("kind,celula,valor,saida", [
    ("number", "1.234,5", 1234.5, "1234,5"), ("number", "1234.5", 1234.5, "1234,5"),
    ("number", "-3", -3, "-3"), ("number", "0,0001", 0.0001, "0,0001"),
    ("money", "R$ 2.500,90", 250090, "2500,90"), ("money", "2.500", 250000, "2500,00"),
    ("date", "5/3/2026", "2026-03-05", "05/03/2026"),
    ("date", "2026-03-05 10:00:00", "2026-03-05", "05/03/2026"),
    ("time", "9:30", "09:30", "09:30"), ("boolean", "Não", False, "Não"),
    ("boolean", "True", True, "Sim"), ("phone", "11988887777", "+5511988887777", "(11) 98888-7777"),
    ("choice", "medio", "Médio", "Médio"), ("text", "a", "a", "a"), ("text", " ", None, ""),
])
def test_importa_e_exporta(como, db, kind, celula, valor, saida):
    _campo(como(ANA), kind=kind, options=["Médio"] if kind == "choice" else [])
    campos = campos_da_organizacao(db, _org(db), "contact")
    chave = str(campos[0].id)
    lidos = valores_da_linha(campos, {chave: celula})
    assert lidos.get(chave) == valor
    texto = texto_do_valor(campos[0], lidos.get(chave))
    assert texto == saida
    # O que sai na exportação volta igual na importação.
    assert valores_da_linha(campos, {chave: texto}) == lidos


@pytest.mark.parametrize("kind,celula", [
    ("number", "abc"), ("number", "1,2,3"), ("number", "9" * 5000), ("money", "1,999"),
    ("money", "-5"), ("date", "31/02/2026"), ("boolean", "talvez"), ("choice", "Outro"),
])
def test_celula_invalida(como, db, kind, celula):
    _campo(como(ANA), "Meu campo", kind, options=["Médio"] if kind == "choice" else [])
    campos = campos_da_organizacao(db, _org(db), "contact")
    with pytest.raises(ErroDeCampo) as erro:
        valores_da_linha(campos, {str(campos[0].id): celula})
    assert erro.value.mensagem.startswith("Meu campo: ")


def test_importacao_nao_exige_obrigatorio_e_sugere_coluna(como, db):
    ana = como(ANA)
    a = _campo(ana, "Região", required=True)["id"]
    _campo(ana, "Porte", required=True)
    campos = campos_da_organizacao(db, _org(db), "contact")
    assert valores_da_linha(campos, {str(a): ""}) == {}
    assert sugerir_colunas_dos_campos(campos, ["Nome", "REGIAO", "porte"], {2}) == {f"custom.{a}": 1}


def test_grava_no_negocio(como, db):
    campo = str(_campo(como(ANA), kind="boolean", entity="deal")["id"])
    deal = _ok(como(ANA).post("/api/deals", json={"title": "Site"}), 201)["id"]
    negocio = db.get(Deal, deal)
    negocio.custom = validar_campos(db, negocio.org_id, "deal", {campo: False}, negocio.custom or {})
    db.commit()
    db.expire_all()
    assert db.get(Deal, deal).custom == {campo: False}
    assert _ok(como(ANA).get(f"{URL}?entity=deal&all=true"))["fields"][0]["used_by"] == 1
    assert db.query(Org).count() == 1
