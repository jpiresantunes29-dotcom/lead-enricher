"""Versão automática e cache dos arquivos do site."""
import re

import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_app_pede_css_e_js_pelo_resumo_do_conteudo(client):
    html = client.get("/app").text
    versoes = re.findall(r"/static/[\w./-]+\.(?:css|js)\?v=([\w.]+)", html)
    assert len(versoes) > 20
    assert all(re.fullmatch(r"[0-9a-f]{12}", v) for v in versoes)


def test_arquivo_com_versao_fica_guardado_e_sem_versao_nao(client):
    html = client.get("/app").text
    endereco = re.search(r"/static/js/menu\.js\?v=\w+", html).group(0)
    assert "immutable" in client.get(endereco).headers["cache-control"]
    for solto in ("/static/js/menu.js", "/static/js/menu.js?v=1"):
        assert "immutable" not in client.get(solto).headers.get("cache-control", "")


def test_arquivo_inexistente_nao_fica_guardado(client):
    r = client.get("/static/js/nao-existe.js?v=0123456789ab")
    assert r.status_code == 404 and "immutable" not in r.headers.get("cache-control", "")


def test_menu_vem_antes_do_conteudo(client):
    html = client.get("/app").text
    assert html.index("js/menu.js") < html.index("supabase.js")
