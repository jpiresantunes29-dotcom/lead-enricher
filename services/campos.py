"""
Campos que a organização acrescenta a negócios, pessoas e empresas.

O valor fica em `Deal.custom`, `Contact.custom` e `Lead.custom`, com o id do
campo em texto como chave. Campo vazio não ocupa chave: ter a chave é o que conta como uso.

Obrigatório vale quando o formulário completo cria o registro ou quando alguém
tenta esvaziar um campo preenchido. Registro antigo sem o valor continua
editável, e criação rápida e importação não são barradas: a ficha avisa o que
falta.
"""
import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Dict, Iterable, List, Optional, Union
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr
from sqlalchemy import func
from sqlalchemy.orm import Session

from models.database import Contact, CustomField, Deal, Lead
from services.contatos import nome_comparavel, validar_email, validar_telefone
from services.entrada import sem_nulo, texto

MODELOS = {"deal": Deal, "contact": Contact, "company": Lead}
LIMITE_DE_CAMPOS = 50
TAMANHO_DO_TEXTO = 500
TAMANHO_DO_TEXTO_LONGO = 5000
TAMANHO_DO_LINK = 1000
LIMITE_DE_OPCOES = 100
#: Tipos que têm lista de opções.
COM_OPCOES = ("choice", "multi")
#: Separa as opções marcadas na planilha; por isso não pode estar no nome de uma delas.
SEPARADOR = ";"
DINHEIRO_MAXIMO = 10 ** 13
NUMERO_MAXIMO = 10 ** 12
CASAS_DO_NUMERO = 4

#: Tipo do corpo das rotas. O conteúdo é conferido por `validar_campos`.
Valores = Annotated[
    Dict[Annotated[str, Field(max_length=20)],
         Union[StrictBool, StrictInt, StrictFloat, StrictStr,
               Annotated[List[StrictStr], Field(max_length=2 * LIMITE_DE_OPCOES)], None]],
    Field(max_length=2 * LIMITE_DE_CAMPOS)]


class ErroDeCampo(HTTPException):
    """422 no formato do Pydantic, para a tela marcar o campo certo."""

    def __init__(self, erros: List[tuple]):
        self.mensagem = "; ".join(msg for _, msg in erros)
        super().__init__(status_code=422, detail=[
            {"type": "value_error", "loc": ["body", *campo.split(".")],
             "msg": f"Value error, {msg}"} for campo, msg in erros])


# ── Valor de cada tipo ───────────────────────────────────────────────────────
def _texto(campo: CustomField, valor: Any) -> str:
    if not isinstance(valor, str):
        raise ValueError("informe um texto")
    if len(valor) > TAMANHO_DO_TEXTO:
        raise ValueError(f"use até {TAMANHO_DO_TEXTO} caracteres")
    return texto(valor)


def _numero(campo: CustomField, valor: Any) -> Union[int, float]:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ValueError("informe um número")
    # Compara antes de converter: um inteiro gigante não cabe em float.
    if (isinstance(valor, float) and not math.isfinite(valor)) or abs(valor) > NUMERO_MAXIMO:
        raise ValueError("número fora do intervalo aceito")
    valor = round(valor, CASAS_DO_NUMERO)
    return int(valor) if valor == int(valor) else valor


def _dinheiro(campo: CustomField, valor: Any) -> int:
    if type(valor) is not int or not 0 <= valor <= DINHEIRO_MAXIMO:
        raise ValueError("valor em dinheiro inválido")
    return valor


def _data(campo: CustomField, valor: Any) -> str:
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", valor):
            raise ValueError
        dia = date.fromisoformat(valor)
    except (TypeError, ValueError):
        raise ValueError("data inválida")
    if not 1900 <= dia.year <= 2100:
        raise ValueError("data fora do intervalo aceito")
    return valor


def _hora(campo: CustomField, valor: Any) -> str:
    if not isinstance(valor, str) or not re.fullmatch(
            r"([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?", valor):
        raise ValueError("hora inválida")
    return valor[:5]


def _telefone(campo: CustomField, valor: Any) -> str:
    if not isinstance(valor, str) or len(valor) > 40:
        raise ValueError("telefone inválido (informe o DDD)")
    return validar_telefone(valor.strip())


def _booleano(campo: CustomField, valor: Any) -> bool:
    if not isinstance(valor, bool):
        raise ValueError("escolha sim ou não")
    return valor


def _opcao(campo: CustomField, valor: Any) -> str:
    if isinstance(valor, str):
        for opcao in campo.options:
            if nome_comparavel(opcao) == nome_comparavel(valor):
                return opcao
    raise ValueError("escolha uma opção da lista")


def _varias(campo: CustomField, valor: Any, antigo: Any = None) -> List[str]:
    """Na ordem da lista e sem repetir. A opção retirada fica no registro que já a tinha."""
    if not isinstance(valor, list):
        raise ValueError("escolha as opções da lista")
    guardadas = antigo if isinstance(antigo, list) else []
    marcadas = {o if o in guardadas and o not in campo.options else _opcao(campo, o)
                for o in valor}
    return ([o for o in campo.options if o in marcadas]
            + [o for o in guardadas if o in marcadas and o not in campo.options])


def _email(campo: CustomField, valor: Any) -> str:
    if not isinstance(valor, str) or len(valor) > 254:
        raise ValueError("e-mail inválido")
    return validar_email(valor)


def _link(campo: CustomField, valor: Any) -> str:
    """Só http e https: o endereço vira um link clicável na ficha."""
    if not isinstance(valor, str) or len(valor) > TAMANHO_DO_LINK:
        raise ValueError(f"use um endereço de até {TAMANHO_DO_LINK} caracteres")
    endereco = valor.strip()
    # Barra invertida e espaço no meio fazem o navegador ler um endereço diferente.
    if re.search(r"[\s\\\x00-\x1f\x7f]", endereco):
        raise ValueError("link inválido")
    if not re.match(r"[A-Za-z][A-Za-z0-9+.\-]*:", endereco) or re.match(
            r"[\w.\-]+:[0-9]{1,5}(/|$)", endereco):
        endereco = "https://" + endereco
    try:
        partes = urlsplit(endereco)
        host, _ = partes.hostname or "", partes.port
    except ValueError:
        raise ValueError("link inválido")
    if partes.scheme.lower() not in ("http", "https"):
        raise ValueError("use um link que comece com http:// ou https://")
    if "." not in host.strip(".") or partes.username is not None:
        raise ValueError("link inválido")
    return endereco


def _texto_longo(campo: CustomField, valor: Any) -> str:
    if not isinstance(valor, str):
        raise ValueError("informe um texto")
    valor = sem_nulo(valor).replace("\r\n", "\n").replace("\r", "\n").strip()
    valor = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f]", "", valor)
    if len(valor) > TAMANHO_DO_TEXTO_LONGO:
        raise ValueError(f"use até {TAMANHO_DO_TEXTO_LONGO} caracteres")
    return valor


NORMALIZAR = {"text": _texto, "number": _numero, "money": _dinheiro, "date": _data,
              "time": _hora, "phone": _telefone, "boolean": _booleano, "choice": _opcao,
              "multi": _varias, "email": _email, "link": _link, "longtext": _texto_longo}


# ── Consulta ─────────────────────────────────────────────────────────────────
def campos_da_organizacao(db: Session, org_id: str, entidade: str, so_ativos: bool = False,
                          travar: bool = False) -> List[CustomField]:
    consulta = db.query(CustomField).filter(
        CustomField.org_id == org_id, CustomField.entity == entidade)
    if so_ativos:
        consulta = consulta.filter(CustomField.active.is_(True))
    if travar:
        # Ninguém exclui nem muda o tipo do campo antes de o valor ser gravado.
        consulta = consulta.with_for_update(read=True, key_share=True)
    return consulta.order_by(CustomField.position, CustomField.id).all()


def uso_dos_campos(db: Session, org_id: str, entidade: str,
                   campos: Iterable[CustomField]) -> Dict[int, int]:
    """Quantos registros têm valor em cada campo, numa leitura só da tabela."""
    ids = [c.id for c in campos]
    if not ids:
        return {}
    modelo = MODELOS[entidade]
    contagens = db.query(*(func.count(modelo.custom[str(i)].as_string()) for i in ids)).filter(
        modelo.org_id == org_id).one()
    return dict(zip(ids, contagens))


def saida_do_campo(campo: CustomField) -> dict:
    return {"id": campo.id, "entity": campo.entity, "label": campo.label, "kind": campo.kind,
            "options": list(campo.options or []), "required": campo.required,
            "active": campo.active}


def campos_para_tela(db: Session, org_id: str, entidade: str,
                     custom: Optional[dict]) -> List[dict]:
    """Campos ativos com o valor do registro, na ordem definida pelo administrador."""
    custom = custom or {}
    return [{**saida_do_campo(c), "value": custom.get(str(c.id))}
            for c in campos_da_organizacao(db, org_id, entidade, so_ativos=True)]


def nomes_alterados(db: Session, org_id: str, entidade: str, antes: Optional[dict],
                    depois: dict) -> List[str]:
    """Nomes dos campos que mudaram, para o histórico."""
    antes = antes or {}
    return [c.label for c in campos_da_organizacao(db, org_id, entidade)
            if not _igual(antes.get(str(c.id)), depois.get(str(c.id)))]


# ── Validação ────────────────────────────────────────────────────────────────
def _vazio(valor: Any) -> bool:
    return (valor is None or (isinstance(valor, str) and not valor.strip())
            or (isinstance(valor, list) and not valor))


def _igual(a: Any, b: Any) -> bool:
    # Em Python True == 1; para um campo são valores diferentes.
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def validar_valores(campos: List[CustomField], valores: dict, atuais: Optional[dict] = None,
                    exigir: bool = True) -> dict:
    """`validar_campos` com os campos já lidos, para quem confere muitas linhas."""
    por_chave = {str(c.id): c for c in campos}
    resultado, erros = dict(atuais or {}), []
    for chave, valor in valores.items():
        antigo = resultado.get(chave)
        # O que não mudou passa sempre: opção retirada, campo desativado, obrigatório vazio.
        if (_vazio(valor) and _vazio(antigo)) or _igual(valor, antigo):
            continue
        campo = por_chave.get(chave)
        if campo is None:
            erros.append((chave, "um dos campos não existe mais. Atualize a página"))
        elif not campo.active:
            erros.append((chave, f"{campo.label}: campo desativado. Atualize a página"))
        elif _vazio(valor):
            if campo.required and exigir:
                erros.append((chave, f"{campo.label}: preencha este campo"))
            else:
                resultado.pop(chave)
        else:
            try:
                resultado[chave] = (_varias(campo, valor, antigo) if campo.kind == "multi"
                                    else NORMALIZAR[campo.kind](campo, valor))
            except ValueError as erro:
                erros.append((chave, f"{campo.label}: {erro}"))
    if atuais is None and exigir:
        com_erro = {chave for chave, _ in erros}
        erros += [(chave, f"{c.label}: preencha este campo") for chave, c in por_chave.items()
                  if c.active and c.required and chave not in resultado and chave not in com_erro]
    if erros:
        raise ErroDeCampo([(f"custom.{chave}", msg) for chave, msg in erros])
    return resultado


def validar_campos(db: Session, org_id: str, entidade: str, valores: Optional[dict],
                   atuais: Optional[dict] = None) -> dict:
    """
    O dicionário pronto para gravar em `custom`.

    `valores` None: a chamada não trata de campos personalizados (criação
    rápida, edição de outro dado) e nada é exigido nem alterado.
    `atuais` None: registro novo, com todos os obrigatórios exigidos. Na edição,
    passe `registro.custom or {}`; só as chaves enviadas são conferidas.
    """
    if valores is None:
        return dict(atuais or {})
    return validar_valores(campos_da_organizacao(db, org_id, entidade, travar=True),
                           valores, atuais)


# ── Planilhas ────────────────────────────────────────────────────────────────
_SIM = {"sim", "s", "true", "verdadeiro", "1", "x"}
_NAO = {"nao", "n", "false", "falso", "0"}


def _decimal(txt: str) -> Decimal:
    """Aceita "2.500,90", "2500.9" e "R$ 2.500", como o campo de valor da tela."""
    limpo = re.sub(r"R\$|\s", "", txt)
    if "," in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?[0-9]{1,3}(\.[0-9]{3})+", limpo):
        limpo = limpo.replace(".", "")
    if len(limpo) > 40 or not re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", limpo):
        raise ValueError("número inválido")
    try:
        return Decimal(limpo)
    except InvalidOperation:
        raise ValueError("número inválido")


def valor_do_texto(campo: CustomField, txt: str) -> Any:
    """Converte a célula para o tipo do campo; a conferência é de `validar_valores`."""
    txt = txt.strip()
    if not txt:
        return None
    if campo.kind == "number":
        numero = _decimal(txt)
        return int(numero) if numero == int(numero) else float(numero)
    if campo.kind == "money":
        centavos = _decimal(txt) * 100
        if centavos != int(centavos):
            raise ValueError("use no máximo duas casas nos centavos")
        return int(centavos)
    if campo.kind == "date":
        if br := re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})", txt):
            return f"{br[3]}-{br[2]:0>2}-{br[1]:0>2}"
        # Célula de data com hora: só o dia interessa.
        return re.sub(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})[ T].*$", r"\1", txt)
    if campo.kind == "time":
        return txt.zfill(5) if re.fullmatch(r"[0-9]:[0-9]{2}", txt) else txt
    if campo.kind == "boolean":
        chave = nome_comparavel(txt)
        return True if chave in _SIM else False if chave in _NAO else txt
    if campo.kind == "multi":
        return [parte.strip() for parte in txt.split(SEPARADOR) if parte.strip()]
    return txt


def valores_da_linha(campos: List[CustomField], textos: Dict[str, str]) -> dict:
    """Valores de uma linha importada, {"id do campo": texto}. Obrigatório vazio passa."""
    por_chave, valores = {str(c.id): c for c in campos}, {}
    for chave, txt in textos.items():
        campo = por_chave.get(chave)
        try:
            valores[chave] = valor_do_texto(campo, txt) if campo else txt
        except ValueError as erro:
            raise ErroDeCampo([(f"custom.{chave}", f"{campo.label}: {erro}")])
    return validar_valores(campos, valores, exigir=False)


def sugerir_colunas_dos_campos(campos: List[CustomField], colunas: List[str],
                               ocupadas: Iterable[int] = ()) -> Dict[str, int]:
    """Coluna com o mesmo nome do campo já entra ligada: {"custom.12": 3}."""
    usadas, sugeridas = set(ocupadas), {}
    for campo in campos:
        for i, coluna in enumerate(colunas):
            if i not in usadas and nome_comparavel(coluna) == nome_comparavel(campo.label):
                sugeridas[f"custom.{campo.id}"] = i
                usadas.add(i)
                break
    return sugeridas


def texto_do_valor(campo: CustomField, valor: Any) -> str:
    """O valor como sai na exportação, em formato que a importação lê de volta."""
    if valor is None:
        return ""
    if campo.kind == "money":
        return f"{valor // 100},{valor % 100:02d}"
    if campo.kind == "number":
        return f"{Decimal(str(valor)):f}".replace(".", ",")
    if campo.kind == "multi":
        return f"{SEPARADOR} ".join(valor)
    if campo.kind == "date":
        return "/".join(reversed(valor.split("-")))
    if campo.kind == "boolean":
        return "Sim" if valor else "Não"
    if campo.kind == "phone":
        # Sem o "+" na frente, a planilha não lê o telefone como fórmula.
        partes = re.fullmatch(r"\+55(\d{2})(\d{4,5})(\d{4})", valor)
        return f"({partes[1]}) {partes[2]}-{partes[3]}" if partes else valor
    return str(valor)
