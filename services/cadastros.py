"""
Motivos de perda e origens de cada organização.

Sem nenhum item gravado, vale a lista padrão e qualquer texto é aceito, como
sempre foi. Ao personalizar, a lista passa a ser fechada.

O negócio e a pessoa guardam o nome, não o id do item. Renomear troca também o
nome nos registros, então relatórios e filtros não se dividem em dois; o
histórico do negócio mantém o texto do dia em que o fato aconteceu.
"""
from collections import Counter
from typing import Callable, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.database import CatalogItem, Contact, Deal
from services.campos import ErroDeCampo
from services.contatos import nome_comparavel

LIMITE_DE_ITENS = 50
TAMANHO_DO_NOME = 60
#: Quantos valores já usados entram na lista quando ela é personalizada.
LIMITE_DE_APROVEITADOS = 20

PADROES = {
    "lost_reason": ("Preço", "Escolheu um concorrente", "Sem orçamento", "Parou de responder",
                    "Não era o momento"),
    "source": ("Indicação", "Site", "Feira"),
}
#: Valores que o próprio sistema grava: valem mesmo fora da lista.
DO_SISTEMA = {"lost_reason": (), "source": ("manual", "Importação", "Lusha", "Receita Federal")}
#: Onde cada lista é usada, e o nome do campo na tela e na rota.
COLUNAS = {"lost_reason": (Deal.lost_reason,), "source": (Contact.source, Deal.source)}
CAMPOS = {"lost_reason": "reason", "source": "source"}
NOMES = {"lost_reason": "motivos de perda", "source": "origens"}


# ── Consulta ─────────────────────────────────────────────────────────────────
def itens(db: Session, org_id: str, tipo: str, travar: bool = False) -> List[CatalogItem]:
    consulta = db.query(CatalogItem).filter(
        CatalogItem.org_id == org_id, CatalogItem.kind == tipo)
    if travar:
        # Quem renomeia espera este registro ser gravado antes de trocar os nomes.
        consulta = consulta.with_for_update(read=True, key_share=True)
    return consulta.order_by(CatalogItem.position, CatalogItem.id).all()


def opcoes(db: Session, org_id: str, tipo: str) -> List[str]:
    """Nomes que a tela oferece, na ordem."""
    gravados = itens(db, org_id, tipo)
    return [i.name for i in gravados if i.active] if gravados else list(PADROES[tipo])


def uso_dos_nomes(db: Session, org_id: str, tipo: str) -> Dict[str, int]:
    """Registros por nome, juntando as grafias que só mudam em acento e maiúscula."""
    uso = Counter()
    for coluna in COLUNAS[tipo]:
        for nome, qtd in (db.query(coluna, func.count()).filter(
                coluna.class_.org_id == org_id, coluna.isnot(None)).group_by(coluna)):
            uso[nome_comparavel(nome)] += qtd
    return uso


# ── Validação ────────────────────────────────────────────────────────────────
def conferidor(db: Session, org_id: str, tipo: str,
               travar: bool = False) -> Callable[[str], str]:
    """Função que confere vários valores com uma leitura só da lista (importação)."""
    gravados = itens(db, org_id, tipo, travar)
    if not gravados:
        return lambda valor: valor
    aceitos = {nome_comparavel(nome): nome for nome in DO_SISTEMA[tipo]}
    aceitos.update({nome_comparavel(i.name): i.name for i in gravados if i.active})

    def conferir(valor: str) -> str:
        nome = aceitos.get(nome_comparavel(valor))
        if nome is None:
            raise ErroDeCampo([(CAMPOS[tipo], (
                f"“{valor[:TAMANHO_DO_NOME]}” não está na lista de {NOMES[tipo]}"))])
        return nome
    return conferir


def validar_opcao(db: Session, org_id: str, tipo: str, valor: str,
                  atual: Optional[str] = None) -> str:
    """O nome como está na lista. O valor que o registro já tinha continua aceito."""
    if valor == atual:
        return valor
    return conferidor(db, org_id, tipo, travar=True)(valor)


# ── Mudanças ─────────────────────────────────────────────────────────────────
def personalizar(db: Session, org_id: str, tipo: str) -> List[CatalogItem]:
    """
    Grava a lista padrão, somada aos valores que a equipe já repete, para o
    administrador mudar. Chamar de novo não altera nada.
    """
    gravados = itens(db, org_id, tipo)
    if gravados:
        return gravados
    usos = Counter()
    for coluna in COLUNAS[tipo]:
        for nome, qtd in (db.query(coluna, func.count()).filter(
                coluna.class_.org_id == org_id, coluna.isnot(None),
                func.length(coluna) <= TAMANHO_DO_NOME).group_by(coluna)):
            usos[nome] += qtd
    repetidos = [nome for nome, qtd in sorted(usos.items(), key=lambda u: (-u[1], u[0]))
                 if qtd > 1][:LIMITE_DE_APROVEITADOS]
    vistos = {nome_comparavel(nome) for nome in DO_SISTEMA[tipo]} | {""}
    for nome in (*PADROES[tipo], *repetidos):
        if (chave := nome_comparavel(nome)) not in vistos:
            vistos.add(chave)
            gravados.append(CatalogItem(org_id=org_id, kind=tipo, name=nome,
                                        position=len(gravados), active=True))
    db.add_all(gravados)
    db.flush()
    return gravados


def _trocar_nos_registros(db: Session, item: CatalogItem, novo: str) -> None:
    for coluna in COLUNAS[item.kind]:
        modelo = coluna.class_
        antigos = [nome for (nome,) in db.query(coluna).filter(
            modelo.org_id == item.org_id, coluna.isnot(None)).distinct()
            if nome != novo and nome_comparavel(nome) == nome_comparavel(item.name)]
        if antigos:
            # `updated_at` fica como está: renomear não é mexer no registro.
            db.query(modelo).filter(modelo.org_id == item.org_id, coluna.in_(antigos)).update(
                {coluna: novo, modelo.updated_at: modelo.updated_at}, synchronize_session=False)


def renomear(db: Session, item: CatalogItem, novo: str) -> None:
    # Duas passadas: a primeira espera quem edita um registro; a segunda, com o
    # item travado, alcança quem gravou o nome antigo nesse meio-tempo. Travar o
    # item primeiro poderia deixar as duas transações esperando uma pela outra.
    _trocar_nos_registros(db, item, novo)
    db.query(CatalogItem.id).filter(CatalogItem.id == item.id).with_for_update().one()
    _trocar_nos_registros(db, item, novo)
    item.name = novo
