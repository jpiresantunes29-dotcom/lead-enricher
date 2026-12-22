"""Filtro avançado nas listagens de verdade: quadro, contatos e planilha."""
import json

from tests.test_campos import ANA, BIA, _ok, como, db  # noqa: F401  (fixtures)


def _ou(campo, *valores):
    return {"match": "or", "groups": [{"match": "or", "conditions": [
        {"field": campo, "op": "contains", "value": v} for v in valores]}]}


def _titulos(quadro):
    return sorted(n["title"] for n in quadro["deals"])


def test_quadro_filtra_sem_alcancar_outra_organizacao(como):
    como(BIA).post("/api/deals", json={"title": "Site da Bia"})
    ana = como(ANA)
    for titulo in ("Site novo", "Plano anual", "Consultoria"):
        ana.post("/api/deals", json={"title": titulo})
    filtro = _ou("title", "site", "PLANO")
    assert _titulos(_ok(ana.get("/api/deals", params={"filter": json.dumps(filtro)}))) == [
        "Plano anual", "Site novo"]

    salvo = _ok(ana.post("/api/filters", json={
        "entity": "deal", "name": "Meus", "definition": filtro, "shared": True}), 201)
    assert _titulos(_ok(ana.get("/api/deals", params={"filter_id": salvo["id"]}))) == [
        "Plano anual", "Site novo"]
    assert como(BIA).get("/api/deals", params={"filter_id": salvo["id"]}).status_code == 404


def test_contatos_e_planilha_respeitam_o_filtro(como):
    ana = como(ANA)
    for nome in ("José", "Rui", "Lia"):
        ana.post("/api/contacts", json={"name": nome})
    filtro = {"filter": json.dumps(_ou("name", "jose", "lia"))}
    planilha = ana.get("/api/contacts/export.csv", params=filtro).text
    assert "José" in planilha and "Lia" in planilha and "Rui" not in planilha
    assert _ok(ana.get("/api/contacts", params=filtro))["total"] == 2
    assert ana.get("/api/contacts", params={"filter": "{ruim"}).status_code == 422
