"""
Avisos no computador (Web Push).

Precisa de VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY e VAPID_SUBJECT (mailto:...) no ambiente.
Para gerar o par de chaves, uma vez só:

python -c "from py_vapid import Vapid02 as V;from cryptography.hazmat.primitives import serialization as s;import base64;v=V();v.generate_keys();b=lambda x:base64.urlsafe_b64encode(x).decode().rstrip('=');print('VAPID_PUBLIC_KEY='+b(v.public_key.public_bytes(s.Encoding.X962,s.PublicFormat.UncompressedPoint)));print('VAPID_PRIVATE_KEY='+b(v.private_key.private_numbers().private_value.to_bytes(32,'big')))"

Não há processo em segundo plano garantido (função serverless): o envio é feito
na própria requisição, com tempo e quantidade limitados.
"""
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, wait

import requests
from sqlalchemy.orm import Session

from models.database import PushSubscription

logger = logging.getLogger(__name__)

TEMPO_POR_ENVIO = 3.0
TEMPO_TOTAL = 4.0
MAX_ENVIOS = 40

# ══════ ENDEREÇO ══════
#: O endereço vem do navegador: só serviços de push conhecidos, para o servidor
#: não poder ser usado contra a rede interna. Sem "@", "\" ou porta no nome.
_ENDERECO = re.compile(r"https://([a-z0-9.-]+)(?::443)?/[A-Za-z0-9\-._~%!$&'()*+,;=:@/?]*")
_SERVIDORES = ("fcm.googleapis.com", "android.googleapis.com",
               "updates.push.services.mozilla.com", "web.push.apple.com")
_SUFIXOS = (".push.services.mozilla.com", ".push.apple.com", ".notify.windows.com")


def endereco_permitido(endpoint: str) -> bool:
    achado = _ENDERECO.fullmatch(endpoint or "")
    if achado is None:
        return False
    nome = achado.group(1)
    return nome in _SERVIDORES or nome.endswith(_SUFIXOS)


# ══════ CONFIGURAÇÃO ══════
def _env(nome: str) -> str:
    return (os.getenv(nome) or "").strip()


def configurado() -> bool:
    return bool(_env("VAPID_PUBLIC_KEY") and _env("VAPID_PRIVATE_KEY")
                and _env("VAPID_SUBJECT").startswith(("mailto:", "https://")))


def chave_publica() -> str:
    return _env("VAPID_PUBLIC_KEY") if configurado() else ""


# ══════ ENVIO ══════
class _SemRedirecionar(requests.Session):
    """Um redirecionamento levaria o envio para fora da lista de servidores."""

    def post(self, url, *args, **kwargs):
        kwargs["allow_redirects"] = False
        return super().post(url, *args, **kwargs)


def _enviar_um(assinatura: dict, dados: str) -> int:
    """Devolve o status do serviço de push; 0 quando nem houve resposta."""
    import pywebpush
    try:
        with _SemRedirecionar() as sessao:
            pywebpush.webpush(
                assinatura, dados, vapid_private_key=_env("VAPID_PRIVATE_KEY"),
                vapid_claims={"sub": _env("VAPID_SUBJECT")}, ttl=86400,
                timeout=TEMPO_POR_ENVIO, requests_session=sessao)
        return 201
    except pywebpush.WebPushException as erro:
        status = getattr(erro.response, "status_code", 0) or 0
    except Exception:
        status = 0
    if status not in (404, 410):
        # Sem o endereço no log: quem o tem consegue mandar avisos àquele navegador.
        logger.warning("Envio de aviso ao computador falhou (status %s).", status)
    return status


def enviar(db: Session, mensagens: list) -> None:
    """mensagens: [(user_id, conteúdo)]. Apaga as inscrições que o serviço diz não existirem."""
    assinaturas = {}
    for a in (db.query(PushSubscription)
              .filter(PushSubscription.user_id.in_({u for u, _ in mensagens}))
              .order_by(PushSubscription.id.desc())):
        assinaturas.setdefault(a.user_id, []).append(a)
    envios = [(a, conteudo) for user_id, conteudo in mensagens
              for a in assinaturas.get(user_id, []) if endereco_permitido(a.endpoint)][:MAX_ENVIOS]
    if not envios:
        return

    executor = ThreadPoolExecutor(max_workers=8)
    futuros = {executor.submit(
        _enviar_um, {"endpoint": a.endpoint, "keys": {"p256dh": a.p256dh, "auth": a.auth}},
        json.dumps(conteudo, ensure_ascii=False)): a.id for a, conteudo in envios}
    prontos, _ = wait(futuros, timeout=TEMPO_TOTAL)
    executor.shutdown(wait=False, cancel_futures=True)

    mortas = {futuros[f] for f in prontos if f.result() in (404, 410)}
    if mortas:
        db.query(PushSubscription).filter(PushSubscription.id.in_(mortas)).delete(
            synchronize_session=False)
        db.commit()
