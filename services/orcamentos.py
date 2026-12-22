"""Cálculo de orçamento. O total nasce aqui, nunca no navegador."""
from decimal import ROUND_HALF_UP, Decimal

from models.database import QuoteItem

#: Mesmo teto do valor de um negócio, para o total sempre caber nele.
TOTAL_MAXIMO = 10 ** 13
ITENS_MAXIMO = 100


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
