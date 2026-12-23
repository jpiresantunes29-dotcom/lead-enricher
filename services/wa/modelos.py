"""
Modelos oficiais do WhatsApp: as regras da Meta e a conversa com a API dela.

É o que permite falar com alguém fora da janela de 24 horas. O modelo pertence
à conta do WhatsApp Business (WABA) de quem conectou o número; aqui fica uma
cópia, no mesmo formato de `components` que a Meta usa.

Fontes: developers.facebook.com/documentation/business-messaging/whatsapp/templates
"""
import logging
import re
import unicodedata
from datetime import timedelta
from typing import Optional
from urllib.parse import quote

import requests
from sqlalchemy.orm import Session

from models.database import WaTemplate, utcnow
from services.wa import client
from services.wa.credenciais import Credenciais

logger = logging.getLogger(__name__)

CAMPO_DE_SITUACAO = "message_template_status_update"

CATEGORIAS = {"MARKETING": "Marketing", "UTILITY": "Utilidade"}
IDIOMAS = {
    "pt_BR": "Português (Brasil)", "pt_PT": "Português (Portugal)", "en_US": "Inglês (EUA)",
    "en": "Inglês", "es": "Espanhol", "es_AR": "Espanhol (Argentina)", "es_MX": "Espanhol (México)",
    "fr": "Francês", "it": "Italiano", "de": "Alemão",
}
LIMITES = {"name": 120, "header": 60, "body": 1024, "footer": 60, "button": 40, "url": 2000,
           "buttons": 10, "url_buttons": 2, "phone_buttons": 1, "example": 200}

RASCUNHO, ENVIANDO, EM_ANALISE, APROVADO = "draft", "sending", "pending", "approved"
RECUSADO, PAUSADO, EXCLUIDO = "rejected", "paused", "deleted"
#: O que dá para mudar e mandar de novo. Aprovado só muda na Meta, que limita as edições.
EDITAVEIS = (RASCUNHO, RECUSADO, PAUSADO)
#: Envio à Meta sem resposta depois disto é tratado como não concluído.
ENVIO_PARADO = timedelta(minutes=2)

MOTIVOS = {
    "ABUSIVE_CONTENT": "A Meta considerou o conteúdo abusivo.",
    "INCORRECT_CATEGORY": "A categoria não combina com o texto. Troque a categoria e envie de novo.",
    "INVALID_FORMAT": "O formato está errado. Confira as variáveis, os exemplos e os links.",
    "PROMOTIONAL": "O texto é promocional. Use a categoria Marketing.",
    "TAG_CONTENT_MISMATCH": "O idioma ou a categoria não combina com o texto.",
    "SCAM": "A Meta considerou que o texto parece golpe.",
}

_VARIAVEL = re.compile(r"\{\{(\d+)\}\}")
_NOME = re.compile(r"[a-z0-9_]+")
_TELEFONE = re.compile(r"\+?\d{8,15}")


class ModeloInvalido(ValueError):
    """`campo` diz à tela onde está o erro."""

    def __init__(self, campo: str, mensagem: str):
        super().__init__(mensagem)
        self.campo = campo


# ── Regras ───────────────────────────────────────────────────────────────────
def variaveis(texto: str) -> list[int]:
    return sorted({int(n) for n in _VARIAVEL.findall(texto or "")})


def _conferir_variaveis(campo: str, texto: str) -> int:
    if "{" in _VARIAVEL.sub("", texto) or "}" in _VARIAVEL.sub("", texto):
        raise ModeloInvalido(campo, "escreva as variáveis como {{1}}, {{2}}, só com números")
    ordem = [int(n) for n in _VARIAVEL.findall(texto)]
    vistas = list(dict.fromkeys(ordem))
    if vistas != list(range(1, len(vistas) + 1)):
        raise ModeloInvalido(campo, "numere as variáveis em ordem, começando por {{1}}")
    return len(vistas)


def _exemplos(campo: str, quantos: int, valores: list) -> list[str]:
    limpos = [" ".join(str(v or "").split()) for v in valores]
    if len(limpos) != quantos or not all(limpos):
        raise ModeloInvalido(campo, "dê um exemplo para cada variável")
    if any("{{" in v or len(v) > LIMITES["example"] for v in limpos):
        raise ModeloInvalido(
            campo, f"o exemplo é um texto comum, de até {LIMITES['example']} caracteres")
    return limpos


def _sem_enfeite(campo: str, texto: str, oque: str) -> None:
    if any(c in "*_~`\n" or unicodedata.category(c) in ("So", "Cs") for c in texto):
        raise ModeloInvalido(campo, f"{oque} não aceita emoji, formatação nem quebra de linha")


def _tamanho(campo: str, texto: str, limite: int) -> None:
    if len(texto) > limite:
        raise ModeloInvalido(campo, f"o limite é de {limite} caracteres")


def _cabecalho(dados: dict) -> list[dict]:
    texto = (dados.get("header") or "").strip()
    if not texto:
        return []
    _tamanho("header", texto, LIMITES["header"])
    _sem_enfeite("header", _VARIAVEL.sub("", texto), "o cabeçalho")
    quantos = _conferir_variaveis("header", texto)
    if quantos > 1:
        raise ModeloInvalido("header", "o cabeçalho aceita só uma variável")
    parte = {"type": "HEADER", "format": "TEXT", "text": texto}
    if quantos:
        parte["example"] = {"header_text": _exemplos(
            "header_example", 1, [dados.get("header_example")])}
    return [parte]


def _corpo(dados: dict) -> dict:
    texto = (dados.get("body") or "").replace("\r\n", "\n").strip()
    if not texto:
        raise ModeloInvalido("body", "escreva a mensagem")
    _tamanho("body", texto, LIMITES["body"])
    quantos = _conferir_variaveis("body", texto)
    if re.match(r"\{\{\d+\}\}", texto) or re.search(r"\{\{\d+\}\}$", texto):
        raise ModeloInvalido("body", "a mensagem não pode começar nem terminar com uma variável")
    if re.search(r"\}\}\s*\{\{", texto):
        raise ModeloInvalido("body", "coloque algum texto entre uma variável e outra")
    parte = {"type": "BODY", "text": texto}
    if quantos:
        parte["example"] = {"body_text": [
            _exemplos("body_examples", quantos, dados.get("body_examples") or [])]}
    return parte


def _rodape(dados: dict) -> list[dict]:
    texto = (dados.get("footer") or "").strip()
    if not texto:
        return []
    _tamanho("footer", texto, LIMITES["footer"])
    if "{" in texto or "}" in texto or "\n" in texto:
        raise ModeloInvalido("footer", "o rodapé não aceita variável nem quebra de linha")
    return [{"type": "FOOTER", "text": texto}]


def _botao(botao: dict) -> dict:
    tipo, texto = botao.get("type"), " ".join((botao.get("text") or "").split())
    if not texto:
        raise ModeloInvalido("buttons", "escreva o texto de cada botão")
    _tamanho("buttons", texto, LIMITES["button"])
    if "{" in texto or "}" in texto:
        raise ModeloInvalido("buttons", "o texto do botão não aceita variável")
    if tipo == "QUICK_REPLY":
        return {"type": tipo, "text": texto}
    if tipo == "PHONE_NUMBER":
        numero = re.sub(r"[\s().-]", "", botao.get("phone") or "")
        if not _TELEFONE.fullmatch(numero):
            raise ModeloInvalido("buttons", "informe o telefone do botão com país e DDD")
        return {"type": tipo, "text": texto, "phone_number": numero}
    url = (botao.get("url") or "").strip()
    _tamanho("buttons", url, LIMITES["url"])
    if not re.fullmatch(r"https?://[^\s/{}]+\.[^\s{}]+?(\{\{1\}\})?", url):
        raise ModeloInvalido(
            "buttons", "o link começa com https:// e a variável {{1}} só pode ficar no fim")
    pronto = {"type": "URL", "text": texto, "url": url}
    if url.endswith("{{1}}"):
        pronto["example"] = _exemplos("buttons", 1, [botao.get("url_example")])
    return pronto


def _botoes(dados: dict) -> list[dict]:
    prontos = [_botao(b) for b in dados.get("buttons") or []]
    if not prontos:
        return []
    contagem = {t: sum(b["type"] == t for b in prontos) for t in ("URL", "PHONE_NUMBER")}
    if len(prontos) > LIMITES["buttons"]:
        raise ModeloInvalido("buttons", f"são até {LIMITES['buttons']} botões")
    if contagem["URL"] > LIMITES["url_buttons"]:
        raise ModeloInvalido("buttons", f"são até {LIMITES['url_buttons']} botões de link")
    if contagem["PHONE_NUMBER"] > LIMITES["phone_buttons"]:
        raise ModeloInvalido("buttons", "só um botão pode ligar para um telefone")
    if len({b["text"].casefold() for b in prontos}) != len(prontos):
        raise ModeloInvalido("buttons", "dois botões não podem ter o mesmo texto")
    # A Meta recusa resposta rápida intercalada com os outros tipos.
    prontos.sort(key=lambda b: b["type"] != "QUICK_REPLY")
    return [{"type": "BUTTONS", "buttons": prontos}]


def conferir_nome(nome: str) -> str:
    nome = (nome or "").strip()
    if not _NOME.fullmatch(nome) or len(nome) > LIMITES["name"]:
        raise ModeloInvalido("name", "use só letras minúsculas sem acento, números e _ , "
                                     f"com até {LIMITES['name']} caracteres")
    return nome


def montar(dados: dict) -> list[dict]:
    """Do formulário para o formato da Meta. Recusa o que ela recusaria."""
    return [*_cabecalho(dados), _corpo(dados), *_rodape(dados), *_botoes(dados)]


# ── Leitura ──────────────────────────────────────────────────────────────────
def _parte(componentes: list, tipo: str) -> dict:
    return next((c for c in componentes or [] if (c.get("type") or "").upper() == tipo), {})


def desmontar(componentes: list) -> dict:
    """Do formato da Meta para o formulário."""
    cabecalho, corpo = _parte(componentes, "HEADER"), _parte(componentes, "BODY")
    exemplo = lambda parte, chave: (parte.get("example") or {}).get(chave) or []
    corpo_ex = exemplo(corpo, "body_text")
    return {
        "header": cabecalho.get("text") or "",
        "header_example": next(iter(exemplo(cabecalho, "header_text")), "") or "",
        "body": corpo.get("text") or "",
        "body_examples": list(corpo_ex[0]) if corpo_ex and isinstance(corpo_ex[0], list) else [],
        "footer": _parte(componentes, "FOOTER").get("text") or "",
        "buttons": [
            {"type": (b.get("type") or "").upper(), "text": b.get("text") or "",
             "url": b.get("url") or "", "phone": b.get("phone_number") or "",
             "url_example": next(iter(b.get("example") or []), "") or ""}
            for b in _parte(componentes, "BUTTONS").get("buttons") or []],
    }


def sem_suporte(componentes: list) -> Optional[str]:
    """Por que este modelo, criado direto na Meta, não pode ser usado daqui."""
    partes = {(c.get("type") or "").upper() for c in componentes or []}
    formato = (_parte(componentes, "HEADER").get("format") or "TEXT").upper()
    campos = desmontar(componentes)
    if partes - {"HEADER", "BODY", "FOOTER", "BUTTONS"} or formato != "TEXT":
        return "Usa imagem, vídeo ou outro formato que ainda não enviamos por aqui."
    if any(b["type"] not in ("QUICK_REPLY", "URL", "PHONE_NUMBER") for b in campos["buttons"]):
        return "Usa um tipo de botão que ainda não enviamos por aqui."
    for texto in (campos["header"], campos["body"], *(b["url"] for b in campos["buttons"])):
        if "{{" in _VARIAVEL.sub("", texto):
            return "Usa variáveis com nome, que ainda não enviamos por aqui."
    return None


# ── Preenchimento ────────────────────────────────────────────────────────────
def _trocar(texto: str, valores: list[str]) -> str:
    return _VARIAVEL.sub(lambda m: valores[int(m.group(1)) - 1], texto)


def _valores(campo: str, texto: str, recebidos: list) -> list[str]:
    # A Meta recusa quebra de linha e espaços repetidos dentro de variável.
    limpos = [" ".join(str(v or "").split()) for v in recebidos]
    if len(limpos) != max(variaveis(texto), default=0) or not all(limpos):
        raise ModeloInvalido(campo, "preencha todas as variáveis")
    return limpos


def preencher(componentes: list, cabecalho: list, corpo: list, links: list) -> tuple[list, str]:
    """(componentes do envio, texto como o cliente vai ler)."""
    campos, partes = desmontar(componentes), []
    valores = {"header": _valores("header", campos["header"], cabecalho),
               "body": _valores("body", campos["body"], corpo)}
    lido = {c: _trocar(campos[c], v) for c, v in valores.items()}
    _tamanho("header", lido["header"], LIMITES["header"])
    _tamanho("body", lido["body"], LIMITES["body"])
    for tipo, lista in valores.items():
        if lista:
            partes.append({"type": tipo,
                           "parameters": [{"type": "text", "text": v} for v in lista]})
    com_link = [(i, b) for i, b in enumerate(campos["buttons"]) if variaveis(b["url"])]
    finais = [" ".join(str(v or "").split()) for v in links]
    if len(finais) != len(com_link) or not all(finais):
        raise ModeloInvalido("buttons", "preencha o final do link de cada botão")
    for (indice, _), final in zip(com_link, finais):
        partes.append({"type": "button", "sub_type": "url", "index": str(indice),
                       "parameters": [{"type": "text",
                                       "text": quote(final, safe="/?&=%#._-~")}]})
    return partes, "\n\n".join(t for t in (lido["header"], lido["body"], campos["footer"]) if t)


# ── Conversa com a Meta ──────────────────────────────────────────────────────
NEM_SAIU = "Não foi possível falar com a Meta agora. Tente de novo."
SEM_RESPOSTA = "Não foi possível falar com a Meta agora. Atualize a lista antes de tentar de novo."
ENVIO_SEM_RESPOSTA = ("A Meta não confirmou se recebeu o modelo. Espere 2 minutos e atualize a "
                      "lista para ver como ficou.")


def _chamar(cred: Credenciais, metodo: str, caminho: str, **opcoes) -> tuple:
    """(True, dados) ou (False, mensagem para a tela, sem segredo)."""
    try:
        resp = requests.request(
            metodo, f"https://graph.facebook.com/{client.GRAPH_VERSION}/{caminho}",
            headers={"Authorization": f"Bearer {cred.access_token}"},
            timeout=client.TIMEOUT, **opcoes)
    except requests.RequestException as e:
        logger.warning("Falha de rede ao cuidar de modelos na Meta: %s", type(e).__name__)
        return False, NEM_SAIU if client._nem_saiu(e) else SEM_RESPOSTA
    try:
        dados = resp.json()
    except ValueError:
        dados = None
    dados = dados if isinstance(dados, dict) else {}
    if resp.status_code < 400:
        return True, dados
    erro = dados.get("error") if isinstance(dados.get("error"), dict) else {}
    logger.warning("Meta recusou a operação em modelos (código %s).",
                   erro.get("code") or f"HTTP {resp.status_code}")
    if resp.status_code >= 500:
        return False, SEM_RESPOSTA
    frase = str(erro.get("error_user_msg") or erro.get("message") or f"HTTP {resp.status_code}")
    return False, f"A Meta recusou: {frase.replace(cred.access_token, '***')[:300]}"


def conta(cred: Credenciais) -> Optional[str]:
    """Id da conta do WhatsApp Business. Sem ele não há como cuidar de modelos."""
    if cred.waba_id:
        return cred.waba_id
    ok, dados = client.conferir(cred)
    return (dados.get("waba_id") if ok else None) or None


def enviar_para_aprovacao(cred: Credenciais, waba: str, modelo: WaTemplate) -> tuple:
    corpo = {"category": modelo.category, "components": modelo.components}
    if modelo.meta_id:
        return _chamar(cred, "POST", modelo.meta_id, json=corpo)
    return _chamar(cred, "POST", f"{waba}/message_templates", json={
        **corpo, "name": modelo.name, "language": modelo.language,
        "parameter_format": "POSITIONAL"})


def excluir_na_meta(cred: Credenciais, waba: str, modelo: WaTemplate) -> tuple:
    # Com o id junto, só este idioma sai; só pelo nome, a Meta apagaria todos.
    return _chamar(cred, "DELETE", f"{waba}/message_templates",
                   params={"hsm_id": modelo.meta_id, "name": modelo.name})


def listar_na_meta(cred: Credenciais, waba: str) -> tuple:
    """(True, (modelos, se veio a lista inteira)) ou (False, mensagem)."""
    achados, depois = [], None
    for _ in range(30):
        params = {"fields": "id,name,status,category,language,components,rejected_reason",
                  "limit": 100}
        if depois:
            params["after"] = depois
        ok, dados = _chamar(cred, "GET", f"{waba}/message_templates", params=params)
        if not ok:
            return False, dados
        achados += dados.get("data") or []
        paginas = dados.get("paging") or {}
        depois = (paginas.get("cursors") or {}).get("after")
        if not paginas.get("next") or not depois:
            return True, (achados, True)
    return True, (achados, False)


# ── Situação ─────────────────────────────────────────────────────────────────
def _motivo(bruto) -> Optional[str]:
    codigo = str(bruto or "").strip()
    if not codigo or codigo.upper() == "NONE":
        return None
    return MOTIVOS.get(codigo.upper(), codigo)[:300]


def _situacao(bruta) -> str:
    return (str(bruta or "").strip().lower() or EM_ANALISE)[:20]


#: O aviso traz o nome do acontecimento. Estes não são situações do modelo.
_ACONTECIMENTOS = {"reinstated": APROVADO, "flagged": None, "locked": None, "unlocked": None,
                   "disabled": "disabled", "paused": PAUSADO}
_SITUACOES = {EM_ANALISE, APROVADO, RECUSADO, PAUSADO, EXCLUIDO, "disabled", "in_appeal",
              "pending_deletion", "limit_exceeded", "archived"}


def _situacao_do_aviso(evento) -> Optional[str]:
    """A situação nova, ou None quando o aviso não muda a que o modelo já tem."""
    nome = str(evento or "").strip().lower()
    return _ACONTECIMENTOS.get(nome, nome if nome in _SITUACOES else None)


def _mesmo_texto(a, b) -> bool:
    def textos(componentes):
        return sorted((str(c.get("type")).upper(), (c.get("text") or "").strip(),
                       tuple((b.get("text") or "").strip() for b in c.get("buttons") or []))
                      for c in componentes or [])
    return textos(a) == textos(b)


def _envio_parado(modelo: WaTemplate) -> bool:
    desde = modelo.synced_at
    if desde is None:
        return True
    agora = utcnow()
    return desde < (agora if desde.tzinfo else agora.replace(tzinfo=None)) - ENVIO_PARADO


def sincronizar(db: Session, org_id: str, user_id: str, remotos: list, completa: bool) -> dict:
    """Iguala a cópia daqui ao que está na Meta. Não commita."""
    locais = db.query(WaTemplate).filter(
        WaTemplate.org_id == org_id, WaTemplate.user_id == user_id).with_for_update().all()
    por_meta = {m.meta_id: m for m in locais if m.meta_id}
    por_nome = {(m.name, m.language): m for m in locais}
    vistos, novos, agora = set(), 0, utcnow()
    for remoto in remotos:
        meta_id = str(remoto.get("id") or "")
        nome, idioma = remoto.get("name") or "", remoto.get("language") or ""
        if not meta_id or not nome or len(nome) > LIMITES["name"] or not 0 < len(idioma) <= 10:
            continue
        modelo = por_meta.get(meta_id) or por_nome.get((nome, idioma))
        if modelo is None:
            modelo = WaTemplate(org_id=org_id, user_id=user_id, name=nome, language=idioma)
            db.add(modelo)
            por_nome[(nome, idioma)] = modelo
            novos += 1
        elif modelo.status == RASCUNHO and modelo.meta_id == meta_id:
            # Correção ainda não enviada: o texto daqui é o mais novo.
            vistos.add(modelo)
            continue
        elif modelo.status == ENVIANDO and not _envio_parado(modelo):
            vistos.add(modelo)
            continue
        elif (modelo.status == ENVIANDO and modelo.meta_id == meta_id
              and not _mesmo_texto(modelo.components, remoto.get("components"))):
            # A correção não chegou lá: volta a rascunho sem perder o texto daqui.
            modelo.status, modelo.synced_at = RASCUNHO, agora
            vistos.add(modelo)
            continue
        modelo.meta_id = meta_id
        modelo.category = str(remoto.get("category") or "MARKETING")[:20]
        modelo.components = remoto.get("components") or []
        modelo.status = _situacao(remoto.get("status"))
        modelo.rejected_reason = (_motivo(remoto.get("rejected_reason"))
                                  if modelo.status == RECUSADO else None)
        modelo.synced_at = agora
        vistos.add(modelo)
    if completa:
        for modelo in locais:
            if modelo in vistos:
                continue
            if modelo.status == ENVIANDO and _envio_parado(modelo):
                modelo.status = RASCUNHO
            elif modelo.meta_id and modelo.status not in (ENVIANDO, EXCLUIDO):
                modelo.status, modelo.synced_at = EXCLUIDO, agora
    db.flush()
    return {"total": len(vistos), "new": novos}


def situacao_recebida(db: Session, valor: dict, dono: Optional[str]) -> None:
    """Aviso da Meta de que um modelo mudou de situação. Não commita."""
    meta_id = str(valor.get("message_template_id") or "")
    if not meta_id:
        return
    consulta = db.query(WaTemplate).filter(WaTemplate.meta_id == meta_id,
                                           WaTemplate.status != RASCUNHO)
    if dono:
        # Quem assinou o aviso só pode mudar os próprios modelos.
        consulta = consulta.filter(WaTemplate.user_id == dono)
    situacao = _situacao_do_aviso(valor.get("event"))
    if situacao is None:
        return
    for modelo in consulta:
        modelo.status = situacao
        modelo.rejected_reason = _motivo(valor.get("reason")) if modelo.status == RECUSADO else None
        modelo.synced_at = utcnow()
