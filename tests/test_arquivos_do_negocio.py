"""Arquivos do negócio: o que entra, os limites, o download e o isolamento entre equipes."""
import io
import zipfile

import pytest
from sqlalchemy import event

from main import app
from models.database import DealEvent, DealFile, Member
from routers import deal_files
from tests.test_contatos import ANA, BIA, _colega, como, db  # noqa: F401 (fixtures)

if not any(getattr(r, "path", "").startswith("/api/deals/{deal_id}/files") for r in app.routes):
    app.include_router(deal_files.router)

PDF = b"%PDF-1.7\n1 0 obj\n%%EOF"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20


@pytest.fixture
def negocio(como):
    return como(ANA).post("/api/deals", json={"title": "Plano anual"}).json()["id"]


def _enviar(cliente, negocio, nome="proposta.pdf", conteudo=PDF, tipo="application/pdf"):
    return cliente.post(f"/api/deals/{negocio}/files", files={"file": (nome, conteudo, tipo)})


def _office(*nomes):
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w") as z:
        for nome in nomes:
            z.writestr(nome, "x")
    return saida.getvalue()


def test_envia_lista_baixa_e_exclui(db, como, negocio):
    enviado = _enviar(como(ANA), negocio)
    assert enviado.status_code == 201, enviado.text
    assert enviado.json()["name"] == "proposta.pdf" and enviado.json()["size"] == len(PDF)

    tela = como(ANA).get(f"/api/deals/{negocio}/files").json()
    assert [a["name"] for a in tela["files"]] == ["proposta.pdf"]
    assert tela["can_edit"] is True and tela["max_files"] == 20

    numero = enviado.json()["id"]
    baixado = como(ANA).get(f"/api/deals/{negocio}/files/{numero}/download")
    assert baixado.content == PDF
    assert baixado.headers["content-disposition"].startswith("attachment")
    assert baixado.headers["x-content-type-options"] == "nosniff"
    assert baixado.headers["content-type"].startswith("application/pdf")
    assert "no-store" in baixado.headers["cache-control"]

    assert como(ANA).delete(f"/api/deals/{negocio}/files/{numero}").status_code == 204
    assert db.query(DealFile).count() == 0
    acoes = [e.detail["action"] for e in db.query(DealEvent).filter_by(kind="file")
             .order_by(DealEvent.id)]
    assert acoes == ["added", "removed"]


@pytest.mark.parametrize("nome, conteudo", [
    ("pagina.html", b"<script>alert(1)</script>"),
    ("desenho.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
    ("programa.exe", b"MZ\x90"),
    ("falso.pdf", b"MZ\x90\x00 programa"),
    ("falsa.png", b"<html></html>"),
    ("pacote.docx", _office("qualquer.txt")),
    ("macro.xlsx", _office("[Content_Types].xml", "xl/workbook.xml", "xl/vbaProject.bin")),
    ("texto.txt", b"abc\x00\x01\x02"),
    ("vazio.pdf", b""),
    ("semextensao", PDF),
])
def test_recusa_tipo_fora_da_lista_e_conteudo_que_nao_confere(db, como, negocio, nome, conteudo):
    resp = _enviar(como(ANA), negocio, nome, conteudo, "application/pdf")
    assert resp.status_code == 422, resp.text
    assert db.query(DealFile).count() == 0


def test_aceita_imagem_planilha_e_texto_com_o_tipo_do_conteudo(como, negocio):
    planilha = _office("[Content_Types].xml", "xl/workbook.xml")
    for nome, conteudo, tipo in (
            ("foto.PNG", PNG, "image/png"),
            ("lista.xlsx", planilha,
             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("anotacao.txt", "Reunião às 10h".encode(), "text/plain")):
        # O tipo que o navegador diz não vale nada.
        resp = _enviar(como(ANA), negocio, nome, conteudo, "text/html")
        assert resp.status_code == 201, resp.text
        assert resp.json()["mime"].startswith(tipo)


def test_nome_sai_limpo_no_registro_e_no_cabecalho(como, negocio):
    resp = _enviar(como(ANA), negocio, '../../pasta/con"trato\u202efdp.pdf')
    assert resp.status_code == 201, resp.text
    nome = resp.json()["name"]
    assert "/" not in nome and "\u202e" not in nome and nome.endswith(".pdf")
    cabecalho = como(ANA).get(
        f"/api/deals/{negocio}/files/{resp.json()['id']}/download").headers["content-disposition"]
    assert "\n" not in cabecalho and cabecalho.count('"') in (0, 2)


def test_limites_de_tamanho_quantidade_e_espaco(db, como, negocio, monkeypatch):
    exato = _enviar(como(ANA), negocio, conteudo=PDF + b" " * (4 * 1024 * 1024 - len(PDF)))
    assert exato.status_code == 201

    monkeypatch.setattr(deal_files, "LIMITE_POR_NEGOCIO", 1)
    assert _enviar(como(ANA), negocio).status_code == 409
    monkeypatch.setattr(deal_files, "LIMITE_POR_NEGOCIO", 20)
    monkeypatch.setattr(deal_files, "LIMITE_DA_ORGANIZACAO", 4 * 1024 * 1024 + 5)
    outro = como(ANA).post("/api/deals", json={"title": "Outro"}).json()["id"]
    assert _enviar(como(ANA), outro).status_code == 409
    assert db.query(DealFile).count() == 1


def test_arquivo_acima_de_quatro_megas_e_recusado(db, como, negocio):
    resp = _enviar(como(ANA), negocio, conteudo=PDF + b" " * 4 * 1024 * 1024)
    assert resp.status_code == 422 and db.query(DealFile).count() == 0


def test_colega_ve_e_baixa_mas_nao_mexe_e_outra_equipe_nao_encontra(db, como, negocio):
    numero = _enviar(como(ANA), negocio).json()["id"]
    endereco = f"/api/deals/{negocio}/files"
    for resp in (como(BIA).get(endereco), como(BIA).get(f"{endereco}/{numero}/download"),
                 _enviar(como(BIA), negocio), como(BIA).delete(f"{endereco}/{numero}")):
        assert resp.status_code == 404

    db.query(Member).filter(Member.user_id == BIA).delete()
    db.commit()
    _colega(db)
    assert como(BIA).get(endereco).json()["can_edit"] is False
    assert como(BIA).get(f"{endereco}/{numero}/download").content == PDF
    assert _enviar(como(BIA), negocio).status_code == 403
    assert como(BIA).delete(f"{endereco}/{numero}").status_code == 403


def test_arquivo_so_responde_pelo_proprio_negocio(como, negocio):
    numero = _enviar(como(ANA), negocio).json()["id"]
    outro = como(ANA).post("/api/deals", json={"title": "Outro"}).json()["id"]
    assert como(ANA).get(f"/api/deals/{outro}/files/{numero}/download").status_code == 404
    assert como(ANA).delete(f"/api/deals/{outro}/files/{numero}").status_code == 404


def test_listagens_nunca_leem_o_conteudo(db, como, negocio):
    _enviar(como(ANA), negocio)
    db.expire_all()
    consultas = []
    ouvir = lambda *a: consultas.append(a[2])  # noqa: E731
    event.listen(db.get_bind(), "before_cursor_execute", ouvir)
    try:
        for endereco in (f"/api/deals/{negocio}/files", f"/api/deals/{negocio}",
                         f"/api/deals/{negocio}/timeline", "/api/deals"):
            assert como(ANA).get(endereco).status_code == 200
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", ouvir)
    assert consultas and not any("deal_files.content" in c for c in consultas)


def test_excluir_o_negocio_leva_os_arquivos(db, como, negocio):
    _enviar(como(ANA), negocio)
    assert como(ANA).delete(f"/api/deals/{negocio}").status_code == 204
    assert db.query(DealFile).count() == 0
