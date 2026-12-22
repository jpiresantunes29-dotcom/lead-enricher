"""Busca por texto sem diferença de acento nem de maiúscula, em Postgres e SQLite."""
from sqlalchemy import String, func
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement

_COM = "áàâãäéèêëíìîïóòôõöúùûüçñ"
_SEM = "aaaaaeeeeiiiiooooouuuucn"
_TABELA = str.maketrans(_COM, _SEM)


class _sem_acento(FunctionElement):
    type = String()
    inherit_cache = True


@compiles(_sem_acento)
def _postgres(elemento, compilador, **kw):
    coluna = next(iter(elemento.clauses))
    return compilador.process(func.translate(func.lower(coluna), _COM, _SEM), **kw)


@compiles(_sem_acento, "sqlite")
def _sqlite(elemento, compilador, **kw):
    # O lower() do SQLite só conhece ASCII, por isso as maiúsculas entram na troca.
    sql = compilador.process(func.lower(next(iter(elemento.clauses))), **kw)
    for de, para in zip(_COM + _COM.upper(), _SEM * 2):
        sql = f"replace({sql}, '{de}', '{para}')"
    return sql


def contem(coluna, termo: str):
    return _sem_acento(coluna).contains(termo.lower().translate(_TABELA), autoescape=True)
