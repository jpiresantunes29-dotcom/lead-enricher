"""
Empresas (tabela `leads`): quem vê, quem exclui e o cadastro feito à mão.

A empresa é da organização; `user_id` só diz quem a cadastrou. Toda consulta de
empresa por pessoa passa por `visiveis`: separa um cliente do outro e respeita o
papel. `da_organizacao` não olha o papel e serve só para achar repetida.
"""
from typing import Optional

from sqlalchemy import and_, event, false, func, or_, select
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session, aliased, object_session

from models.database import (
    HIDDEN_LEAD_STATUSES, ImportBatch, Lead, Member, Org, lead_tags,
)
from services._utils import normalize_domain
from services.contatos import nome_comparavel
from services.importer import looks_like_domain


# ── Quem vê ──────────────────────────────────────────────────────────────────
def _organizacao(user_id: str):
    """
    A organização de quem tem acesso ativo; nula para quem não tem. O apelido e
    o `correlate(None)` mantêm a subconsulta fechada: sem eles, uma consulta que
    também usasse Member trocaria a pessoa logada pela da linha.
    """
    m = aliased(Member)
    return (select(m.org_id).where(m.user_id == user_id, m.active.is_(True))
            .correlate(None).scalar_subquery())


def da_organizacao(user_id: Optional[str]):
    """
    Condição: as empresas da organização da pessoa. A que ainda não tem
    organização é só de quem a cadastrou. Desativado não vê nenhuma.
    """
    if not user_id:
        return false()
    m = aliased(Member)
    desativado = (select(m.user_id).where(m.user_id == user_id, m.active.is_(False))
                  .correlate(None).exists())
    return or_(Lead.org_id == _organizacao(user_id),
               and_(Lead.org_id.is_(None), Lead.user_id == user_id, ~desativado))


def visiveis(user_id: Optional[str]):
    """Condição: as da organização que o papel da pessoa deixa ver."""
    if not user_id:
        return false()
    from services.permissoes import empresas_do_papel   # permissoes também usa este módulo
    return and_(da_organizacao(user_id), empresas_do_papel(user_id))


EMPRESA_DE_COLEGA = ("Esta empresa já está cadastrada com outro responsável. "
                     "Fale com um administrador.")


def escondida(db: Session, user_id: str, dominio: Optional[str]) -> bool:
    """O site já está cadastrado na organização, em empresa que o papel da pessoa não mostra."""
    if not dominio:
        return False
    daqui = db.query(Lead.id).filter(Lead.domain == dominio)
    return (daqui.filter(da_organizacao(user_id)).first() is not None
            and daqui.filter(visiveis(user_id)).first() is None)


def empresa_visivel(db: Session, user_id: str, lead_id: Optional[int]) -> Optional[Lead]:
    return db.query(Lead).filter(Lead.id == lead_id, visiveis(user_id)).first()


def dono():
    """O responsável da empresa em SQL. Sem ninguém escolhido, é quem a cadastrou."""
    return func.coalesce(Lead.owner_id, Lead.user_id)


def dono_de(empresa: Lead) -> Optional[str]:
    return empresa.owner_id or empresa.user_id


def lotes_visiveis(user_id: str):
    """Condição: planilhas já importadas por alguém da equipe. Rascunho é só do autor."""
    m = aliased(Member)
    equipe = select(m.user_id).where(m.org_id == _organizacao(user_id)).correlate(None)
    return or_(ImportBatch.user_id == user_id,
               and_(ImportBatch.status == "committed", ImportBatch.user_id.in_(equipe)))


def pode_excluir(membro: Member, empresa: Lead) -> bool:
    """Sem papel, excluir é do responsável ou de administrador; com papel, vale o que ele diz."""
    from services.permissoes import pode_mexer
    return pode_mexer(object_session(membro), membro, "companies.delete", dono_de(empresa))


def tem_acesso(db: Session, user_id: str) -> bool:
    """Falso só para quem foi desativado. Quem ainda não tem organização tem acesso."""
    return db.query(Member.active).filter(Member.user_id == user_id).scalar() is not False


# ── De qual organização ──────────────────────────────────────────────────────
def _organizacao_para_gravar(db: Session, user_id: str) -> Optional[str]:
    """
    Segura a organização até o fim da transação. Quem troca de equipe trava a
    mesma linha antes de levar as empresas: a que está sendo gravada agora ou
    vai junto, ou já nasce na equipe nova.
    """
    segura = None
    while True:
        org_id = db.execute(select(Member.org_id).where(Member.user_id == user_id)).scalar()
        if org_id is None or org_id == segura:
            return org_id
        db.execute(select(Org.id).where(Org.id == org_id)
                   .with_for_update(read=True, key_share=True))
        segura = org_id


@event.listens_for(Session, "before_flush")
def _nasce_na_organizacao(db: Session, *_) -> None:
    """Ponto único: toda empresa nova ganha aqui a organização e o responsável."""
    por_pessoa: dict = {}
    for objeto in db.new:
        if not isinstance(objeto, Lead) or not objeto.user_id:
            continue
        if objeto.owner_id is None:
            objeto.owner_id = objeto.user_id
        if objeto.org_id is None:
            por_pessoa.setdefault(objeto.user_id, []).append(objeto)
    for user_id, empresas in por_pessoa.items():
        org_id = _organizacao_para_gravar(db, user_id)
        for empresa in empresas:
            empresa.org_id = org_id


@event.listens_for(Lead, "before_delete")
def _soltar_etiquetas(_mapper, conexao, empresa: Lead) -> None:
    # O SQLite não aplica a cascata e reaproveita o número: a próxima herdaria as etiquetas.
    conexao.execute(lead_tags.delete().where(lead_tags.c.lead_id == empresa.id))


def adotar_empresas(db: Session, user_id: str, org_id: str) -> None:
    """As empresas de quem ainda não tinha organização passam a ser dela. Não commita."""
    db.query(Lead).filter(Lead.user_id == user_id, Lead.org_id.is_(None)).update(
        {Lead.org_id: org_id}, synchronize_session=False)


def levar_empresas(db: Session, user_id: str, origem_id: str, destino_id: str) -> None:
    """
    Quem troca de equipe leva as empresas: a organização antiga fica sem ninguém
    e elas sumiriam. Quem chama já travou as duas organizações. Não commita.

    Responsável e etiquetas são da organização antiga e não valem na nova.
    """
    db.execute(lead_tags.delete().where(
        lead_tags.c.lead_id.in_(select(Lead.id).where(Lead.org_id == origem_id))))
    db.query(Lead).filter(Lead.org_id == origem_id).update(
        {Lead.org_id: destino_id, Lead.owner_id: user_id}, synchronize_session=False)
    adotar_empresas(db, user_id, destino_id)


def quantas_visiveis(db: Session, user_id: str) -> int:
    """Quantas `levar_empresas` leva: todas, também as que o papel esconde."""
    return db.query(func.count(Lead.id)).filter(
        da_organizacao(user_id), Lead.status.notin_(HIDDEN_LEAD_STATUSES)).scalar()


# ── Cadastro à mão ───────────────────────────────────────────────────────────
def validar_site(valor: str) -> str:
    dominio = normalize_domain(valor)
    if not looks_like_domain(dominio) or len(dominio) > 253:
        raise ValueError("site inválido. Use o formato empresa.com.br")
    return dominio


def empresa_parecida(db: Session, user_id: str, nome: str, dominio: Optional[str]) -> Optional[Row]:
    """
    Mesmo site ou mesmo nome na equipe, sem ligar para acento e maiúscula. Acha
    também a que o papel esconde: quem chama confere antes de mostrar o nome.
    """
    linhas = (db.query(Lead.id, Lead.company_name, Lead.domain)
              .filter(da_organizacao(user_id), Lead.status.notin_(HIDDEN_LEAD_STATUSES))
              .order_by(Lead.id.desc()).yield_per(1000))
    alvo = nome_comparavel(nome)
    return next((e for e in linhas if (dominio and e.domain == dominio)
                 or nome_comparavel(e.company_name) == alvo), None)


def nova_empresa(user_id: str, nome: str, dominio: Optional[str]) -> Lead:
    # "imported" é a ficha que ainda não foi analisada; dá para analisar depois.
    return Lead(user_id=user_id, company_name=nome, raw_input_domain=dominio or nome,
                domain=dominio, website=f"https://{dominio}" if dominio else None,
                status="imported", stage="novo")
