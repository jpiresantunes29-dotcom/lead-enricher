"""
O que cada pessoa pode ver e fazer.

Três casos, nesta ordem: administrador pode tudo; vendedor sem papel segue o
padrão de cada permissão, que é o comportamento de sempre; vendedor com papel
segue o que o papel diz. O catálogo é fechado: gestão de pessoas, de papéis e de
cobrança não está nele e continua só com o administrador.
"""
import logging
from dataclasses import dataclass, field
from typing import FrozenSet, Optional

from fastapi import Depends, HTTPException
from sqlalchemy import and_, case, event, false, func, or_, select, true
from sqlalchemy.orm import Session, aliased, object_session

from models.database import Contact, Lead, Member, Role, Team, TeamMember
from services.empresas import _organizacao as organizacao_de, dono, dono_de, visiveis

logger = logging.getLogger(__name__)

#: Do menor para o maior alcance.
NIVEIS = ("none", "mine", "team", "all")
_VER = ("mine", "team", "all")


# ── Catálogo ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Permissao:
    chave: str
    grupo: str
    rotulo: str
    ajuda: str
    #: O que vale para quem não tem papel.
    padrao: object
    #: Vazio: é sim ou não.
    niveis: tuple = ()

    def aceita(self, valor) -> bool:
        return valor in self.niveis if self.niveis else type(valor) is bool

    @property
    def minimo(self):
        return self.niveis[0] if self.niveis else False


def _registros(entidade: str, grupo: str, nomes: str, ver: str, editar: str,
               excluir: str) -> tuple:
    return (
        Permissao(f"{entidade}.view", grupo, f"Ver {nomes}",
                  "O que fica de fora não aparece em listas, buscas nem relatórios.", ver, _VER),
        Permissao(f"{entidade}.create", grupo, f"Cadastrar {nomes}",
                  "Criar um cadastro novo, um de cada vez.", True),
        Permissao(f"{entidade}.edit", grupo, f"Editar {nomes}",
                  "Mudar dados, etiquetas e responsável. Nunca passa do que a pessoa vê.",
                  editar, NIVEIS),
        Permissao(f"{entidade}.delete", grupo, f"Excluir {nomes}",
                  "Apagar de vez. Nunca passa do que a pessoa vê.", excluir, NIVEIS),
        Permissao(f"{entidade}.import", grupo, f"Importar {nomes}",
                  "Trazer muitos cadastros de uma planilha.", True),
        Permissao(f"{entidade}.export", grupo, f"Exportar {nomes}",
                  "Baixar uma planilha com os dados que a pessoa vê.", True),
    )


CATALOGO = {p.chave: p for p in (
    *_registros("companies", "Empresas", "empresas", "all", "all", "mine"),
    *_registros("contacts", "Pessoas", "pessoas", "all", "mine", "mine"),
    *_registros("deals", "Negócios e orçamentos", "negócios", "all", "mine", "mine"),
    Permissao("credits.spend", "Busca e comunicação", "Gastar créditos",
              "Revelar telefones e e-mails pagos.", True),
    Permissao("email.send", "Busca e comunicação", "Enviar e-mail",
              "Escrever para clientes pela caixa conectada.", True),
    Permissao("conversations.others", "Busca e comunicação", "Atender conversas de colegas",
              "Receber conversas de WhatsApp passadas por colegas ou por uma fila. "
              "As conversas do próprio número continuam com a pessoa.", True),
    Permissao("reports.team", "Relatórios", "Ver resultados da equipe",
              "De quem são os números por pessoa nos relatórios.", "mine", _VER),
    Permissao("reports.export", "Relatórios", "Exportar relatórios",
              "Baixar os relatórios em planilha.", True),
    Permissao("products.export", "Produtos e preços", "Exportar produtos",
              "Baixar a lista de produtos com os preços.", True),
    Permissao("products.manage", "Produtos e preços", "Gerenciar produtos e preços",
              "Criar, mudar, importar e excluir produtos e tabelas de preço.", False),
    Permissao("crm.manage", "Configurações", "Gerenciar configurações do CRM",
              "Funis, etapas, campos, cadastros, etiquetas e formulários. "
              "Não inclui pessoas, papéis nem cobrança.", False),
)}

#: Papéis prontos: só o que muda em relação ao padrão.
_PRONTOS = (
    ("Pré-vendas", "Encontra empresas, faz o primeiro contato e passa adiante.", {
        "deals.view": "team", "companies.delete": "none", "contacts.delete": "none",
        "deals.delete": "none", "companies.export": False, "contacts.export": False,
        "deals.export": False, "reports.export": False, "products.export": False}),
    ("Vendas", "Cuida dos próprios negócios e acompanha o grupo.", {
        "contacts.view": "team", "deals.view": "team", "companies.edit": "team",
        "deals.delete": "none", "companies.import": False, "contacts.import": False,
        "deals.import": False, "companies.export": False, "contacts.export": False,
        "deals.export": False}),
    ("Gestor", "Vê tudo, corrige o que é do grupo e cuida de produtos e preços.", {
        "companies.delete": "team", "contacts.edit": "team", "contacts.delete": "team",
        "deals.edit": "team", "deals.delete": "team", "reports.team": "team",
        "products.manage": True}),
    ("Só leitura", "Consulta tudo e não muda nada.", {
        **{f"{e}.{a}": v for e in ("companies", "contacts", "deals")
           for a, v in (("create", False), ("edit", "none"), ("delete", "none"),
                        ("import", False), ("export", False))},
        "credits.spend": False, "email.send": False, "conversations.others": False,
        "reports.team": "all", "reports.export": False, "products.export": False}),
)

#: Permissões pedidas ou gravadas que o catálogo não tem.
FALTAS: set = set()


def _falta(chave) -> None:
    if chave not in FALTAS and len(FALTAS) < 200:
        FALTAS.add(chave)
        logger.warning("Permissão fora do catálogo: %.60r", chave)


def arrumar(permissoes: Optional[dict]) -> dict:
    """
    As permissões completas de um papel: ignora o que o catálogo não tem, usa o
    padrão no que falta, nega o que veio com valor estranho e não deixa editar
    nem excluir passar do que a pessoa vê.
    """
    recebidas = permissoes if isinstance(permissoes, dict) else {}
    for chave in recebidas:
        if chave not in CATALOGO:
            _falta(chave)
    completas = {}
    for chave, p in CATALOGO.items():
        valor = recebidas.get(chave, p.padrao)
        completas[chave] = valor if p.aceita(valor) else p.minimo
    for chave in completas:
        entidade, acao = chave.split(".")
        if acao in ("edit", "delete"):
            completas[chave] = min(completas[chave], completas[f"{entidade}.view"],
                                   key=NIVEIS.index)
    return completas


PADRAO = arrumar({})
_TUDO = {c: "all" if p.niveis else True for c, p in CATALOGO.items()}
_NADA = {c: p.minimo for c, p in CATALOGO.items()}


def papeis_prontos() -> list:
    return [{"name": nome, "help": ajuda, "permissions": arrumar(mudancas)}
            for nome, ajuda, mudancas in _PRONTOS]


def catalogo_para_tela() -> list:
    grupos: dict = {}
    for p in CATALOGO.values():
        grupos.setdefault(p.grupo, []).append({
            "key": p.chave, "label": p.rotulo, "help": p.ajuda, "levels": list(p.niveis),
            "default": p.padrao})
    return [{"name": nome, "permissions": lista} for nome, lista in grupos.items()]


# ── Quem é a pessoa ──────────────────────────────────────────────────────────
@dataclass
class PessoaDePrevia:
    """Responde como um membro teria respondido com estas permissões."""
    user_id: str
    org_id: str
    permissoes: dict = field(default_factory=dict)
    role: str = "seller"


def permissoes_de(membro) -> dict:
    """
    O papel é lido uma vez por requisição: a sessão guarda o objeto, e o membro
    o segura para ele não ser descartado entre uma pergunta e outra.
    """
    if membro.role == "admin":
        return _TUDO
    if isinstance(membro, PessoaDePrevia):
        return arrumar(membro.permissoes)
    if membro.role_id is None:
        return PADRAO
    db = object_session(membro)
    papel = db.get(Role, membro.role_id) if db else None
    # Papel sumido ou de outra organização não pode virar mais acesso.
    if papel is None or papel.org_id != membro.org_id:
        return _NADA
    membro._papel = papel
    return arrumar(papel.permissions)


def nivel(membro, chave: str):
    """O alcance ("none", "mine", "team", "all") ou o sim/não da permissão."""
    if chave not in CATALOGO:
        _falta(chave)
        return False
    return permissoes_de(membro)[chave]


def pode(membro, chave: str) -> bool:
    return nivel(membro, chave) not in (False, "none")


def recusar(chave: str) -> HTTPException:
    rotulo = CATALOGO[chave].rotulo if chave in CATALOGO else "esta ação"
    return HTTPException(status_code=403, detail=(
        f"Seu acesso não inclui: {rotulo[0].lower() + rotulo[1:]}. "
        "Peça a um administrador da equipe."))


def conferir(membro, chave: str) -> None:
    if not pode(membro, chave):
        raise recusar(chave)


def exigir(chave: str):
    """Dependência: `membro: Member = Depends(exigir("deals.export"))`."""
    from routers.deals import membro_atual   # deals também usa este módulo

    def _exigir(membro: Member = Depends(membro_atual)) -> Member:
        conferir(membro, chave)
        return membro
    return _exigir


# ── De quem são os registros ─────────────────────────────────────────────────
def _colegas_de_grupo(membro):
    """Subconsulta: todos dos grupos da pessoa, na organização dela."""
    meus = (select(TeamMember.team_id).join(Team, Team.id == TeamMember.team_id)
            .where(TeamMember.user_id == membro.user_id, Team.org_id == membro.org_id)
            .correlate(None))
    return select(TeamMember.user_id).where(TeamMember.team_id.in_(meus)).correlate(None)


@event.listens_for(Member, "expire")
def _esquecer_o_grupo(membro: Member, _campos) -> None:
    membro.__dict__.pop("_do_grupo", None)


def alcance(db: Session, membro, entidade: str, acao: str = "view") -> Optional[FrozenSet[str]]:
    """
    De quem são os registros que a pessoa alcança; None quer dizer de todos.
    Consulta o banco no máximo uma vez, e só quando o alcance é "do meu grupo".
    """
    n = nivel(membro, f"{entidade}.{acao}")
    if n == "all":
        return None
    if n == "mine":
        return frozenset((membro.user_id,))
    if n != "team":
        return frozenset()
    grupo = membro.__dict__.get("_do_grupo")
    if grupo is None:
        grupo = frozenset(db.execute(_colegas_de_grupo(membro)).scalars()) | {membro.user_id}
        membro.__dict__["_do_grupo"] = grupo
    return grupo


def condicao(membro, chave: str, coluna):
    """A mesma regra como condição SQL sobre a coluna do responsável, sem ir ao banco."""
    n = nivel(membro, chave)
    if n == "all":
        return true()
    if n == "mine":
        return coluna == membro.user_id
    if n == "team":
        return or_(coluna == membro.user_id, coluna.in_(_colegas_de_grupo(membro)))
    return false()


def pode_mexer(db: Session, membro, chave: str, dono_id: Optional[str]) -> bool:
    """Um registro só: `chave` é "deals.edit", "contacts.delete" e assim por diante."""
    donos = alcance(db, membro, *chave.split("."))
    return donos is None or dono_id in donos


# ── Empresas ─────────────────────────────────────────────────────────────────
def condicao_de_empresas(membro, acao: str = "view"):
    """As empresas da organização que a pessoa alcança."""
    # A prévia responde pelo papel em teste, e não pelo que a pessoa tem hoje.
    da_equipe = (Lead.org_id == membro.org_id if isinstance(membro, PessoaDePrevia)
                 else visiveis(membro.user_id))
    return and_(da_equipe, condicao(membro, f"companies.{acao}", dono()))


def empresas_do_papel(user_id: str):
    """
    O mesmo limite de "companies.view" para quem só tem o código da pessoa: o
    papel é lido dentro da própria consulta. Não separa uma organização da outra:
    usar sempre junto com a condição que faz isso, em `services.empresas`.
    """
    m, r = aliased(Member), aliased(Role)
    ver = (select(case((or_(m.role == "admin", m.role_id.is_(None)), "all"),
                       else_=func.coalesce(r.permissions["companies.view"].as_string(), "mine")))
           .select_from(m).outerjoin(r, and_(r.id == m.role_id, r.org_id == m.org_id))
           .where(m.user_id == user_id).correlate(None).scalar_subquery())
    pessoa = PessoaDePrevia(user_id, organizacao_de(user_id))
    return or_(func.coalesce(ver, "all") == "all", dono() == user_id,
               and_(ver == "team", dono().in_(_colegas_de_grupo(pessoa))))


def nomes_escondidos(db: Session, membro, mensagens) -> dict:
    """
    {id: nome} das pessoas que o papel esconde nos e-mails dos colegas. Quem vê o
    negócio vê a mensagem, mas no lugar do endereço da pessoa aparece o nome.
    """
    donos = alcance(db, membro, "contacts", "view")
    ids = {m.contact_id for m in mensagens if m.contact_id and m.user_id != membro.user_id}
    if donos is None or not ids:
        return {}
    return {c.id: c.name for c in db.query(Contact.id, Contact.name, Contact.owner_id).filter(
        Contact.id.in_(ids), Contact.org_id == membro.org_id) if c.owner_id not in donos}


def pode_mudar_etapa(db: Session, membro, empresa: Optional[Lead]) -> bool:
    """Registrar uma ligação é livre; avançar a etapa da empresa é alterá-la."""
    return empresa is None or pode_mexer(db, membro, "companies.edit", dono_de(empresa))


def conferir_empresa(db: Session, user_id: str, empresa: Lead, acao: str = "edit") -> None:
    """Para rotas que só têm o código da pessoa e já acharam a empresa."""
    membro = db.get(Member, user_id)
    if membro is None:
        return
    conferir(membro, f"companies.{acao}")
    if not pode_mexer(db, membro, f"companies.{acao}", dono_de(empresa)):
        raise HTTPException(status_code=403, detail=(
            f"Só o responsável pode {'excluir' if acao == 'delete' else 'alterar'} esta empresa."))
