"""
Limite de requisições, um só para o app inteiro.

As rotas com `@limiter.limit` seguem o próprio limite; as demais em `/api/`
recebem o padrão daqui. O limitador precisa ser o mesmo objeto nos dois casos:
com um por router, o padrão se somaria ao limite declarado na rota.

A contagem fica na memória de cada instância do servidor.
"""
from slowapi import Limiter
from slowapi.middleware import SlowAPIMiddleware

from middleware.auth import rate_limit_key

limiter = Limiter(
    key_func=rate_limit_key,
    default_limits=["60/minute"],
    # O padrão conta por endereço; este teto impede contorná-lo variando o id.
    application_limits=["240/minute"],
)

#: Chamadas de máquina, já protegidas por assinatura ou CRON_SECRET. Vêm todas
#: de poucos IPs, e recusar uma entrega da Meta atrasaria a resposta do lead.
SEM_LIMITE = ("/api/wa/webhook", "/api/internal/")


class LimitePadrao(SlowAPIMiddleware):
    async def dispatch(self, request, call_next):
        caminho = request.url.path
        if not caminho.startswith("/api/") or caminho.startswith(SEM_LIMITE):
            return await call_next(request)
        return await super().dispatch(request, call_next)
