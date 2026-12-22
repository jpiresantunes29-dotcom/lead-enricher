"""Arquivos do site guardados no navegador até o conteúdo mudar."""
import hashlib
import re
from functools import lru_cache
from pathlib import Path

from jinja2.ext import Extension
from starlette.staticfiles import StaticFiles

_REFERENCIA = re.compile(r"/(static/[\w./-]+\.(?:css|js))\?v=[\w.]+")
_VERSAO = re.compile(rb"(?:^|&)v=[0-9a-f]{12}(?:&|$)")


@lru_cache(maxsize=None)
def _resumo(caminho: str, _mudou_em: int) -> str:
    return hashlib.sha256(Path(caminho).read_bytes()).hexdigest()[:12]


def _com_versao(achado: re.Match) -> str:
    arquivo = Path(achado.group(1))
    if not arquivo.is_file():
        return achado.group(0)
    return f"/{achado.group(1)}?v={_resumo(str(arquivo), arquivo.stat().st_mtime_ns)}"


class VersaoDosArquivos(Extension):
    """Troca o ?v= de cada CSS e JS pelo resumo do conteúdo, sem número manual."""

    def preprocess(self, source, name, filename=None):
        return _REFERENCIA.sub(_com_versao, source)


class ArquivosComCache(StaticFiles):
    """Cache longo só para o endereço que muda junto com o conteúdo."""

    async def get_response(self, path, scope):
        resposta = await super().get_response(path, scope)
        fixo = path.endswith(".woff2") or _VERSAO.search(scope.get("query_string", b""))
        if fixo and resposta.status_code in (200, 304):
            resposta.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resposta
