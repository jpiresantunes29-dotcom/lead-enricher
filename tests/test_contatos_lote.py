"""Contatos: filtros novos, lote, exportação e importação."""
import csv
import io
import json

import pytest
from openpyxl import Workbook

from models.database import Contact, Deal
from services import importar_contatos
from services.people import optout
from tests.test_contatos import (  # noqa: F401  (como e db são fixtures)
    ANA, BIA, CPF, _colega, _criar, _lead, _nomes, como, db,
)


def _lote(cliente, ids, action, **extra):
    return cliente.post("/api/contacts/bulk", json={"ids": ids, "action": action, **extra})


# ── Filtros ──────────────────────────────────────────────────────────────────
def test_filtros_novos_e_ordem(como, db):
    ana = como(ANA)
    lead = _lead(db, ANA)
    _criar(ana, name="Alice", email="alice@acme.com.br", lead_id=lead, source="Feira SP")
    _criar(ana, name="Bruno", phone="21977776666", legal_basis="consent")
    assert _nomes(ana, "no_company=true") == ["Bruno"]
    assert _nomes(ana, "has_email=true") == ["Alice"]
    assert _nomes(ana, "has_email=false") == ["Bruno"]
    assert _nomes(ana, "has_phone=true") == ["Bruno"]
    assert _nomes(ana, "has_phone=false") == ["Alice"]
    assert _nomes(ana, "legal_basis=consent") == ["Bruno"]
    assert _nomes(ana, "source=feira") == ["Alice"]
    assert _nomes(ana, "sort=recent") == ["Bruno", "Alice"]
    assert ana.get("/api/contacts?sort=x").status_code == 422


# ── Lote ─────────────────────────────────────────────────────────────────────
def test_lote_respeita_conta_e_responsavel(como, db):
    ana = como(ANA)
    da_ana = _criar(ana, name="Da Ana")["id"]
    _colega(db)
    da_bia = _criar(como(BIA), name="Da Bia")["id"]
    bia = como(BIA)
    assert _lote(bia, [da_ana, da_bia, 9999], "set_source", source="x").json() == {
        "done": 1, "skipped": 2}
    assert db.get(Contact, da_ana).source == "manual"
    assert _lote(bia, [da_ana], "delete").json() == {"done": 0, "skipped": 1}
    assert _lote(bia, [da_ana], "opt_out").json() == {"done": 1, "skipped": 0}
    db.expire_all()
    assert db.get(Contact, da_ana).opted_out_at
    assert _lote(como(ANA), [da_ana, da_bia], "set_source", source="Feira").json()["done"] == 2


def test_lote_nao_alcanca_outra_conta(como, db):
    alheio = _criar(como(BIA))["id"]
    lead_bia = _lead(db, BIA)
    ana = como(ANA)
    for acao in ("delete", "opt_out", "clear_company"):
        assert _lote(ana, [alheio], acao).json() == {"done": 0, "skipped": 1}
    meu = _criar(ana)["id"]
    assert _lote(ana, [meu], "set_company", lead_id=lead_bia).status_code == 422
    db.expire_all()
    assert db.get(Contact, alheio).opted_out_at is None


def test_lote_empresa_exclusao_e_limites(como, db):
    ana = como(ANA)
    lead = _lead(db, ANA)
    ids = [_criar(ana, name=f"P{i}")["id"] for i in range(3)]
    assert _lote(ana, ids, "set_company", lead_id=lead).json()["done"] == 3
    assert len(_nomes(ana, f"lead_id={lead}")) == 3
    assert _lote(ana, ids[:1], "clear_company").json()["done"] == 1
    assert _nomes(ana, "no_company=true") == ["P0"]
    negocio = ana.post("/api/deals", json={"title": "Site", "contact_id": ids[0]}).json()["id"]
    assert _lote(ana, ids, "delete").json() == {"done": 3, "skipped": 0}
    db.expire_all()
    assert db.query(Contact).count() == 0
    assert db.get(Deal, negocio).contact_id is None
    for corpo in ({"ids": [], "action": "delete"}, {"ids": list(range(201)), "action": "delete"},
                  {"ids": [1], "action": "outra"}, {"ids": [1], "action": "set_company"},
                  {"ids": [1], "action": "set_source"}):
        assert ana.post("/api/contacts/bulk", json=corpo).status_code == 422


# ── Exportação ───────────────────────────────────────────────────────────────
def _exportar(cliente, filtro=""):
    resp = cliente.get(f"/api/contacts/export.csv?{filtro}")
    assert resp.status_code == 200, resp.text
    assert resp.content.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig")), delimiter=";"))


def test_exportacao_neutraliza_formula_e_esconde_cpf(como):
    como(BIA).post("/api/contacts", json={"name": "Alheia"})
    ana = como(ANA)
    _criar(ana, name="=HYPERLINK(1)", cpf=CPF, job_title="@cargo", source="+soma",
           phone="11988887777")
    _criar(ana, name="José", email="jose@acme.com.br")
    cabecalho, *linhas = _exportar(ana)
    assert "CPF" not in cabecalho and len(linhas) == 2
    formula = linhas[0]
    assert formula[0] == "'=HYPERLINK(1)" and formula[3] == "'@cargo" and formula[5] == "'+soma"
    assert formula[2] == "(11) 98888-7777"
    assert "52998224725" not in str(linhas)
    cabecalho, *linhas = _exportar(ana, "include_cpf=true&q=HYPER")
    assert cabecalho[-1] == "CPF" and len(linhas) == 1 and linhas[0][-1] == "52998224725"


# ── Importação ───────────────────────────────────────────────────────────────
def _enviar(cliente, conteudo, nome="c.csv", passo="preview", **form):
    return cliente.post(f"/api/contacts/import/{passo}",
                        files={"file": (nome, conteudo)}, data=form)


def _importar(cliente, conteudo, nome="c.csv", mapping=None, **form):
    if mapping is None:
        mapping = _enviar(cliente, conteudo, nome).json()["mapping"]
    return _enviar(cliente, conteudo, nome, "commit", mapping=json.dumps(mapping),
                   **{"legal_basis": "consent", **form})


@pytest.mark.parametrize("sep,codificacao", [
    (";", "utf-8-sig"), (",", "utf-8"), (";", "latin-1")])
def test_importa_csv_com_acentos_e_colunas_trocadas(como, db, sep, codificacao):
    texto = sep.join(["Telefone", "Função", "E-mail", "Nome completo"]) + "\n" + sep.join(
        ["(11) 98888-7777", "Direção", "JOAO@acme.com.br", "João Conceição"]) + "\n"
    ana = como(ANA)
    previa = _enviar(ana, texto.encode(codificacao)).json()
    assert previa["mapping"] == {"name": 3, "email": 2, "phone": 0, "job_title": 1}
    assert previa["rows"][0][3] == "João Conceição" and db.query(Contact).count() == 0
    assert _importar(ana, texto.encode(codificacao)).json() == {
        "created": 1, "skipped": 0, "company_not_found": 0, "errors": []}
    pessoa = db.query(Contact).one()
    assert (pessoa.name, pessoa.job_title, pessoa.email, pessoa.phone_e164) == (
        "João Conceição", "Direção", "joao@acme.com.br", "+5511988887777")
    assert (pessoa.source, pessoa.legal_basis) == ("Importação", "consent")


def test_importa_xlsx_e_recupera_zero_do_cpf(como, db):
    wb = Workbook()
    wb.active.append(["Nome", "CPF", "Telefone"])
    wb.active.append(["Ana Lima", 1234567890, 11988887777])
    buf = io.BytesIO()
    wb.save(buf)
    assert _importar(como(ANA), buf.getvalue(), "c.xlsx").json()["created"] == 1
    pessoa = db.query(Contact).one()
    assert (pessoa.cpf, pessoa.phone_e164) == ("01234567890", "+5511988887777")


def test_linha_invalida_repetido_bloqueado_e_isolamento(como, db):
    como(BIA).post("/api/contacts", json={"name": "Só da Bia"})
    ana = como(ANA)
    _criar(ana, name="Já Existe", email="ja@acme.com.br")
    optout.register(db, "email", "saiu@acme.com.br")
    db.commit()
    conteudo = ("Nome;Email\n"
                "Nova;nova@acme.com.br\n"
                "Ruim;sem-arroba\n"
                ";vazio@acme.com.br\n"
                "Outra;JA@acme.com.br\n"
                "Repete;nova@acme.com.br\n"
                "Bloqueada;saiu@acme.com.br\n"
                "Só da Bia;\n").encode()
    r = _importar(ana, conteudo).json()
    assert (r["created"], r["skipped"]) == (2, 2)
    assert [e["row"] for e in r["errors"]] == [3, 4, 7]
    assert "e-mail inválido" in r["errors"][0]["message"]
    assert "bloqueado" in r["errors"][2]["message"]
    assert _nomes(ana) == ["Já Existe", "Nova", "Só da Bia"]
    r = _importar(ana, conteudo, duplicates="create").json()
    assert (r["created"], r["skipped"]) == (4, 0)


def test_arquivo_invalido_grande_e_mapeamento_errado(como, db, monkeypatch):
    ana = como(ANA)
    for nome, conteudo in (("a.pdf", b"x"), ("a.csv", b""), ("a.xlsx", b"nao e zip")):
        assert _enviar(ana, conteudo, nome).status_code == 422
    monkeypatch.setattr("services.importer.MAX_FILE_BYTES", 20)
    assert _enviar(ana, b"Nome\n" + b"a" * 50).status_code == 422
    monkeypatch.setattr("services.importer.MAX_FILE_BYTES", 1000)
    monkeypatch.setattr("services.importer.MAX_ROWS", 2)
    monkeypatch.setattr(importar_contatos, "MAX_ROWS", 2)
    assert _enviar(ana, b"Nome\nA\nB\nC\n").status_code == 422
    for mapping in ({}, {"name": 5}, {"name": "0"}, {"name": 0, "owner_id": 0}, [1]):
        assert _importar(ana, b"Nome\nA\n", mapping=mapping).status_code == 422
    assert _importar(ana, b"Nome\nA\n", legal_basis="outra").status_code == 422
    assert db.query(Contact).count() == 0


def test_importa_homonimos_e_liga_empresa(como, db):
    lead = _lead(db, ANA)
    ana = como(ANA)
    corpo = ("Nome;E-mail;Empresa\nAna Lima;a@x.com.br;https://www.acme.com.br/contato\n"
             "Ana Lima;b@x.com.br;Não Existe\nAna Lima;;\nAna Lima;;\n")
    previa = _enviar(ana, corpo).json()
    assert previa["mapping"] == {"name": 0, "email": 1, "company": 2}
    dados = _importar(ana, corpo, mapping=previa["mapping"]).json()
    assert (dados["created"], dados["skipped"], dados["company_not_found"]) == (2, 2, 1)
    pessoas = {p["email"]: p for p in ana.get("/api/contacts").json()["contacts"]}
    assert pessoas["a@x.com.br"]["lead"]["id"] == lead
    assert pessoas["b@x.com.br"]["lead"] is None
