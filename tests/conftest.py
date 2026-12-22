"""
Ajustes que valem para a suíte inteira.

O principal: **nenhum teste vai à rede buscar o JWKS do Supabase**. A
verificação de login consulta a chave pública do projeto, e deixar isso solto
tornaria a suíte lenta, dependente de internet e — pior — capaz de passar ou
falhar por motivo que não está no código. Quem testa o caminho do JWKS enche
o cache explicitamente (ver `tests/test_seguranca.py`).
"""
import pytest

from middleware import auth as auth_mod
from middleware.limites import limiter

# Guardada antes de qualquer monkeypatch: é o que permite testar a busca de
# verdade (cache, resposta vazia, falha de rede) mesmo com a suíte offline.
JWKS_REAL = auth_mod._jwks


@pytest.fixture(autouse=True)
def jwks_offline(monkeypatch):
    """Sem chaves publicadas, a não ser que o próprio teste coloque alguma."""
    auth_mod._jwks_cache["em"] = 0.0
    auth_mod._jwks_cache["chaves"] = []
    monkeypatch.setattr(auth_mod, "_jwks", lambda forcar=False: [])
    yield
    auth_mod._jwks_cache["em"] = 0.0
    auth_mod._jwks_cache["chaves"] = []


@pytest.fixture(autouse=True)
def instalacao_de_teste(monkeypatch):
    """
    Sem limite de requisições (a contagem em memória atravessaria os testes) e
    com o usuário padrão da suíte como dono da instalação. Os dois
    comportamentos são testados em `tests/test_marco_seguranca.py`.
    """
    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.setenv("SERVER_OWNER_USER_ID", "test-user-123")
