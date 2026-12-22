"""Cálculo de orçamento. O total nasce aqui, nunca no navegador."""
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.orm import Session

from models.database import Deal, DealEvent, Quote, QuoteItem, utcnow

#: Mesmo teto do valor de um negócio, para o total sempre caber nele.
TOTAL_MAXIMO = 10 ** 13
ITENS_MAXIMO = 100
FUSO = ZoneInfo("America/Sao_Paulo")

#: Aprovado e recusado só saem voltando para rascunho.
PASSAGENS = {
    "draft": {"sent", "approved", "rejected"},
    "sent": {"draft", "approved", "rejected"},
    "approved": {"draft"},
    "rejected": {"draft"},
}


def vencido(orcamento: Quote) -> bool:
    """Vale até o fim do dia da validade, no horário de Brasília."""
    hoje: date = datetime.now(FUSO).date()
    return orcamento.valid_until is not None and orcamento.valid_until < hoje


def aplicar_situacao(db: Session, orcamento: Quote, negocio: Deal, status: str,
                     usar_total: bool, autor_id: str) -> None:
    """
    A regra única de mudança de situação, usada pelo botão interno e pela
    resposta do cliente. Quem chama trava antes e faz o commit depois.
    """
    if usar_total and status != "approved":
        raise HTTPException(status_code=422,
                            detail="O valor do negócio só muda ao aprovar o orçamento.")
    muda_valor = usar_total and negocio.value_cents != orcamento.total_cents
    # Antes de mexer no orçamento: a recusa não pode deixar nada pela metade.
    if muda_valor and negocio.status != "open":
        raise HTTPException(status_code=409, detail="Negócio encerrado. Reabra para alterar.")
    if status != orcamento.status:
        if status not in PASSAGENS[orcamento.status]:
            raise HTTPException(status_code=409,
                                detail="Volte o orçamento para rascunho antes de mudar.")
        if status != "draft" and not orcamento.items:
            raise HTTPException(status_code=422, detail="Adicione ao menos um item.")
        orcamento.status = status
        if status == "sent":
            orcamento.sent_at = utcnow()
        elif status == "draft":
            # O conteúdo vai poder mudar: o link antigo morre, para o cliente
            # nunca aprovar uma versão diferente da que viu.
            orcamento.public_token = None
            orcamento.sent_at = orcamento.viewed_at = orcamento.answered_at = None
            orcamento.answered_by = orcamento.answer_note = None
    elif not usar_total:
        raise HTTPException(status_code=409, detail="O orçamento já está nessa situação.")
    if muda_valor:
        db.add(DealEvent(deal_id=negocio.id, user_id=autor_id, kind="edited",
                         detail={"value_cents": [negocio.value_cents, orcamento.total_cents]}))
        negocio.value_cents = orcamento.total_cents


def total_da_linha(quantidade: Decimal, unitario_cents: int, desconto_pct: Decimal) -> int:
    """
    Centavos da linha, já com desconto. O arredondamento é um só, no fim da
    linha, com a metade indo para cima. O total do orçamento soma as linhas
    arredondadas, para o papel fechar com a conta de quem lê.
    """
    bruto = Decimal(quantidade) * unitario_cents
    liquido = bruto * (100 - Decimal(desconto_pct)) / 100
    return int(liquido.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def total_dos_itens(itens: list[QuoteItem]) -> int:
    return sum(total_da_linha(i.quantity, i.unit_cents, i.discount_pct) for i in itens)


def numero_curto(valor: Decimal) -> str:
    """2.500 vira "2.5" e 100.00 vira "100"."""
    return format(Decimal(valor).normalize(), "f")


def copiar_item(item: QuoteItem) -> QuoteItem:
    return QuoteItem(**{campo: getattr(item, campo) for campo in (
        "product_id", "position", "description", "unit", "quantity",
        "unit_cents", "discount_pct")})
