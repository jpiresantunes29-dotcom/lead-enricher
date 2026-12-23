"""
Extrato de créditos do Lusha: quem gastou, em quê, e o limite de cada pessoa.

Toda compra passa por aqui em dois passos. `reservar` grava a linha como
pendente e faz commit antes de chamar o Lusha; `concluir` ou `falhar` fecha a
linha depois. A chave única da linha impede pagar duas vezes: o segundo clique
encontra a linha pendente (espera) ou pronta (devolve o que já foi pago).
"""
import hashlib
import json
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Callable, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import CreditEntry, Member, utcnow
from services.permissoes import pode
from services.providers import lusha_prospecting

FUSO = ZoneInfo("America/Sao_Paulo")
#: Sem resposta do Lusha não se sabe se cobrou: a linha segura nova tentativa por este tempo.
ESPERA = timedelta(minutes=2)
SALDO_VALE = 60
PENDENTE, PRONTO, FALHOU = "pending", "done", "failed"

SEM_CHAVE = "Conecte sua conta Lusha em Configurações para revelar contatos."
EM_ANDAMENTO = "Este pedido já está em andamento. Aguarde um pouco e tente de novo: nada é cobrado duas vezes."
SEM_RESPOSTA = ("A Lusha não respondeu agora. Tente de novo em 2 minutos: "
                "o que já foi cobrado não é cobrado outra vez.")


class Recusa(Exception):
    """Não gastou nada. `status` é o código HTTP e `extra` vai junto na resposta."""

    def __init__(self, status: int, mensagem: str, **extra):
        super().__init__(mensagem)
        self.status, self.mensagem, self.extra = status, mensagem, extra


@dataclass
class Compra:
    key: str
    operation: str
    credits: int
    description: Optional[str] = None
    lead_id: Optional[int] = None


# ── Consumo ──────────────────────────────────────────────────────────────────
def inicio_do_mes(agora: Optional[datetime] = None) -> datetime:
    """O mês vira à meia-noite de Brasília."""
    local = (agora or utcnow()).astimezone(FUSO)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def _do_mes(db: Session, org_id: str):
    # A pendente conta: ela pode ter sido cobrada.
    return db.query(CreditEntry).filter(
        CreditEntry.org_id == org_id, CreditEntry.status != FALHOU,
        CreditEntry.created_at >= inicio_do_mes())


def usado_no_mes(db: Session, membro: Member, exceto: Iterable[int] = ()) -> int:
    consulta = _do_mes(db, membro.org_id).filter(CreditEntry.user_id == membro.user_id)
    if exceto := list(exceto):
        consulta = consulta.filter(CreditEntry.id.notin_(exceto))
    return int(consulta.with_entities(func.coalesce(func.sum(CreditEntry.credits), 0)).scalar())


def usado_pela_equipe(db: Session, org_id: str) -> Dict[str, int]:
    return {user_id: int(total) for user_id, total in _do_mes(db, org_id)
            .with_entities(CreditEntry.user_id, func.sum(CreditEntry.credits))
            .group_by(CreditEntry.user_id)}


# ── Reserva e fechamento ─────────────────────────────────────────────────────
def _recente(entrada: CreditEntry) -> bool:
    criada = entrada.created_at
    if criada.tzinfo is None:
        criada = criada.replace(tzinfo=UTC)
    return utcnow() - criada < ESPERA


def _travar(db: Session, membro: Member) -> Member:
    """Cliques simultâneos da mesma pessoa entram um por vez: o limite vale para a soma."""
    return (db.query(Member).filter(Member.user_id == membro.user_id)
            .with_for_update(key_share=True).populate_existing().one())


def reservar(db: Session, membro: Member, compras: List[Compra]) -> Tuple[Dict[str, int], set]:
    """
    Grava as compras como pendentes e faz commit. Devolve {chave: id da linha}
    e as chaves que já estavam pagas, que não devem ser compradas de novo.
    """
    if not compras:
        return {}, set()
    org_id = membro.org_id
    membro = _travar(db, membro)
    try:
        if not membro.active or membro.org_id != org_id:
            raise Recusa(403, "Seu acesso a esta equipe mudou. Recarregue a página.")
        if not pode(membro, "credits.spend"):
            raise Recusa(403, "Seu acesso não inclui gastar créditos. "
                              "Peça a um administrador da equipe.")
        atuais = {e.key: e for e in db.query(CreditEntry).filter(
            CreditEntry.org_id == org_id, CreditEntry.key.in_([c.key for c in compras]))}
        prontas, novas = set(), []
        for compra in compras:
            linha = atuais.get(compra.key)
            if linha is not None and linha.status == PRONTO:
                prontas.add(compra.key)
            elif linha is not None and linha.status == PENDENTE and _recente(linha):
                raise Recusa(409, EM_ANDAMENTO)
            else:
                novas.append(compra)

        total, limite = sum(c.credits for c in novas), membro.credit_limit
        if total and limite is not None:
            refeitas = [atuais[c.key].id for c in novas if c.key in atuais]
            gasto = usado_no_mes(db, membro, exceto=refeitas)
            if gasto + total > limite:
                raise Recusa(409, (
                    f"Este pedido usa {total} crédito{'s' if total > 1 else ''} e passa do seu "
                    f"limite do mês ({gasto} de {limite} usados). "
                    "Peça a um administrador para aumentar."), limit=limite, used_month=gasto)

        linhas = {}
        for compra in novas:
            linha = atuais.get(compra.key)
            if linha is None:
                linha = CreditEntry(org_id=org_id, user_id=membro.user_id, key=compra.key)
                db.add(linha)
            linha.operation, linha.credits = compra.operation, compra.credits
            linha.description, linha.lead_id = compra.description, compra.lead_id
            linha.status, linha.created_at = PENDENTE, utcnow()
            linhas[compra.key] = linha
        db.flush()
        ids = {key: linha.id for key, linha in linhas.items()}
        db.commit()
    except IntegrityError:
        db.rollback()
        raise Recusa(409, EM_ANDAMENTO)
    except Recusa:
        db.rollback()
        raise
    return ids, prontas


def concluir(db: Session, entrada_id: int, creditos: int, descricao: Optional[str] = None,
             nova_chave: Optional[str] = None) -> None:
    """Não faz commit: fecha junto com o dado comprado, na mesma transação."""
    linha = db.get(CreditEntry, entrada_id)
    linha.status, linha.credits = PRONTO, creditos
    if descricao:
        linha.description = descricao[:200]
    if nova_chave:
        linha.key = nova_chave


def falhar(db: Session, ids: Iterable[int]) -> None:
    db.query(CreditEntry).filter(CreditEntry.id.in_(list(ids))).update(
        {CreditEntry.status: FALHOU, CreditEntry.credits: 0}, synchronize_session="fetch")
    db.commit()


# ── Busca paga ───────────────────────────────────────────────────────────────
def custo_da_busca(resultados: int) -> int:
    preco = lusha_prospecting.PRICING["contactSearch"]
    return math.ceil(resultados / preco["per"]) * preco["credits"]


def assinatura(pedido: dict) -> str:
    return hashlib.sha256(json.dumps(pedido, sort_keys=True, default=str).encode()).hexdigest()[:40]


def busca_paga(db: Session, membro: Member, api_key: str, pedido: dict, tamanho: int,
               descricao: str, chamar: Callable[[dict], Optional[dict]],
               lead_id: Optional[int] = None) -> Tuple[Optional[dict], dict]:
    """
    Uma página da busca do Lusha. Dois cliques iguais ao mesmo tempo pagam uma
    vez só. Devolve (resultado ou None, erro do Lusha).
    """
    user_id = membro.user_id
    chave = f"search:{user_id}:{assinatura(pedido)}"
    ids, _ = reservar(db, membro, [Compra(chave, "search", custo_da_busca(tamanho),
                                          descricao[:200], lead_id)])
    linha, erro = ids[chave], {}
    resultado = chamar(erro)
    if resultado is None:
        if "status" in erro and erro["status"] is None:
            erro["mensagem"] = SEM_RESPOSTA
        else:
            falhar(db, [linha])
        return None, erro
    creditos = resultado.get("credits")
    if creditos is None:
        creditos = custo_da_busca(len(resultado["contacts"]))
    # Com a chave liberada, a pessoa pode repetir a mesma busca outro dia.
    concluir(db, linha, creditos, nova_chave=f"{chave}:{linha}")
    db.commit()
    descontar(api_key, creditos)
    resultado["credits"] = creditos
    return resultado, erro


# ── Saldo ────────────────────────────────────────────────────────────────────
_saldos: "OrderedDict[str, list]" = OrderedDict()


def _marca_da_chave(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def saldo(api_key: str) -> Optional[int]:
    """Créditos na conta Lusha; nulo quando ela não responde. O Lusha aceita 5 consultas por minuto."""
    marca = _marca_da_chave(api_key)
    guardado = _saldos.get(marca)
    if guardado and time.monotonic() - guardado[0] < SALDO_VALE:
        return guardado[1]
    uso = lusha_prospecting.get_account_usage(api_key)
    valor = uso.get("creditos_restantes") if uso else None
    _saldos[marca] = [time.monotonic(), valor]
    while len(_saldos) > 500:
        _saldos.popitem(last=False)
    return valor


def descontar(api_key: str, creditos: int) -> None:
    guardado = _saldos.get(_marca_da_chave(api_key))
    if guardado and guardado[1] is not None:
        guardado[1] = max(0, guardado[1] - creditos)
