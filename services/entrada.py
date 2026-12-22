"""Limpeza dos textos que chegam pelas rotas do CRM."""


def sem_nulo(valor: str) -> str:
    """O Postgres não guarda o caractere nulo e derrubaria a requisição."""
    if "\0" in valor:
        raise ValueError("contém um caractere inválido")
    return valor


def texto(valor: str) -> str:
    valor = " ".join(sem_nulo(valor).split())
    if not valor:
        raise ValueError("não pode ficar em branco")
    return valor
