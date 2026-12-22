"""Campos e cadastros nas telas de verdade: negócio, pessoa, planilha e perda."""
import json

from models.database import Contact, Deal
from tests.test_campos import ANA, BIA, _campo, _ok, como, db  # noqa: F401  (fixtures)

PLANILHA = "Nome;Segmento;Origem\nRui;Saúde;Site\nLia;Outro;Site\nTeo;Saúde;Rádio\n".encode()


def _importar(cliente, passo, **form):
    return _ok(cliente.post(f"/api/contacts/import/{passo}",
                            files={"file": ("c.csv", PLANILHA, "text/csv")}, data=form))


def test_negocio_grava_edita_e_mostra_no_historico(como, db):
    ana = como(ANA)
    campo = _campo(ana, "Prazo", "number", "deal", required=True)
    chave = str(campo["id"])
    falta = ana.post("/api/deals", json={"title": "Site", "custom": {}})
    assert falta.status_code == 422 and "Prazo" in falta.text
    # Criação rápida não trata de campos personalizados.
    assert ana.post("/api/deals", json={"title": "Rápido"}).status_code in (200, 201)

    criado = ana.post("/api/deals", json={"title": "Site", "custom": {chave: 10}}).json()
    url = f"/api/deals/{criado['id']}"
    _ok(ana.patch(url, json={"custom": {chave: 20}}))
    _ok(ana.patch(url, json={"title": "Site novo"}))
    assert db.get(Deal, criado["id"]).custom == {chave: 20}
    ficha = _ok(ana.get(url))
    assert [f["label"] for f in ficha["custom_fields"]] == ["Prazo"]
    assert any((e["detail"] or {}).get("custom") == ["Prazo"] for e in ficha["events"])


def test_pessoa_nao_aceita_campo_de_outra_organizacao(como, db):
    alheio = _campo(como(BIA), "Segredo")
    ana = como(ANA)
    campo = _campo(ana)
    recusa = ana.post("/api/contacts", json={"name": "Rui", "custom": {str(alheio["id"]): "x"}})
    assert recusa.status_code == 422 and "Segredo" not in recusa.text
    rui = ana.post("/api/contacts", json={"name": "Rui", "custom": {str(campo["id"]): "Saúde"}})
    assert db.get(Contact, rui.json()["id"]).custom == {str(campo["id"]): "Saúde"}


def test_planilha_importa_e_exporta_campo_e_origem(como, db):
    ana = como(ANA)
    campo = _campo(ana, kind="choice", options=["Saúde", "Varejo"])
    _ok(ana.post("/api/catalog/source/customize"))
    mapa = _importar(ana, "preview")["mapping"]
    assert mapa[f"custom.{campo['id']}"] == 1
    feito = _importar(ana, "commit", mapping=json.dumps(mapa), duplicates="skip",
                      legal_basis="legitimate_interest")
    assert feito["created"] == 1 and [e["row"] for e in feito["errors"]] == [3, 4]
    assert db.query(Contact).one().custom == {str(campo["id"]): "Saúde"}
    linhas = ana.get("/api/contacts/export.csv").text.splitlines()
    assert "Segmento" in linhas[0] and "Saúde" in linhas[1]


def test_exportacao_neutraliza_formula_em_campo(como):
    ana = como(ANA)
    campo = _campo(ana, "Nota")
    ana.post("/api/contacts", json={"name": "Rui", "custom": {str(campo["id"]): "=1+1"}})
    assert ";'=1+1" in ana.get("/api/contacts/export.csv").text


def test_perder_so_aceita_motivo_da_lista_personalizada(como, db):
    ana = como(ANA)
    n = ana.post("/api/deals", json={"title": "Site"}).json()
    _ok(ana.post("/api/catalog/lost_reason/customize"))
    url = f"/api/deals/{n['id']}/close"
    assert ana.post(url, json={"status": "lost", "reason": "Inventado"}).status_code == 422
    _ok(ana.post(url, json={"status": "lost", "reason": "preco"}))
    assert db.get(Deal, n["id"]).lost_reason == "Preço"
