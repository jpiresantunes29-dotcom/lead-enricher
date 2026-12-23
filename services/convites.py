"""Convites para a equipe: código de uso único, envio e quem pode aceitar."""
import hashlib
import secrets
from datetime import timedelta
from typing import List, Optional

from sqlalchemy.orm import Session

from models.database import Contact, Deal, Invite, Member, Product, Quote, Role, Team, utcnow
from services import mailer
from services.equipe import grupo_da_organizacao, nome_do_membro, papel_da_organizacao

VALIDADE = timedelta(days=7)
MAX_PENDENTES = 20
#: Entre um envio e outro do mesmo convite, para não encher a caixa de ninguém.
ESPERA_PARA_REENVIAR = timedelta(minutes=1)

PAPEIS = {"admin": "administrador", "seller": "vendedor"}

_ASSUNTO = "Convite para a equipe {org} no LeadEnricher"
_CORPO = """Olá,

{autor} convidou você para a equipe {org} no LeadEnricher, como {papel}{grupo}.

Para aceitar, abra o link e entre com este e-mail ({email}):

{link}

O link vale por {dias} dias e só pode ser usado uma vez. Se você não esperava
este convite, ignore a mensagem.
"""


# ── Código ───────────────────────────────────────────────────────────────────
def _hash(codigo: str) -> str:
    return hashlib.sha256(codigo.encode("utf-8")).hexdigest()


def gerar_codigo(convite: Invite) -> str:
    """Troca o código e renova o prazo: o link anterior deixa de valer na hora."""
    codigo = secrets.token_urlsafe(32)
    convite.token_hash = _hash(codigo)
    convite.expires_at = utcnow() + VALIDADE
    return codigo


def por_codigo(db: Session, codigo: str) -> Optional[Invite]:
    return (db.query(Invite).filter(Invite.token_hash == _hash(codigo))
            .populate_existing().first())


def link(base: str, codigo: str) -> str:
    """O código vai depois do #, parte que o navegador não manda ao servidor."""
    return f"{base}/app#convite-{codigo}"


# ── Papel e grupo escolhidos ─────────────────────────────────────────────────
def escolha(db: Session, convite: Invite) -> tuple[Optional[Role], Optional[Team]]:
    return (papel_da_organizacao(db, convite.org_id, convite.role_id) if convite.role_id else None,
            grupo_da_organizacao(db, convite.org_id, convite.team_id) if convite.team_id else None)


def papel_perdido(db: Session, convite: Invite) -> bool:
    """Havia um papel e ele sumiu: entrar mesmo assim daria o acesso padrão, que é maior."""
    return convite.role_id is not None and escolha(db, convite)[0] is None


# ── Envio ────────────────────────────────────────────────────────────────────
def enviar(convite: Invite, org: str, autor: str, endereco: str,
           papel: Optional[Role] = None, grupo: Optional[Team] = None) -> bool:
    # Sem provedor, o mailer escreve o texto no log, e o texto leva o código.
    if not mailer.is_configured():
        return False
    return mailer.send(convite.email, _ASSUNTO.format(org=org), _CORPO.format(
        autor=" ".join(autor.split()), org=org, papel=papel.name if papel else PAPEIS[convite.role],
        grupo=f", no grupo {grupo.name}" if grupo else "",
        email=convite.email, link=endereco, dias=VALIDADE.days))


# ── Quem convidou e quem aceita ──────────────────────────────────────────────
def quem_convidou(db: Session, convite: Invite) -> Optional[Member]:
    """
    Quem enviou, se ainda for administrador ativo da organização. Sem isso o
    convite não vale: quem perdeu o acesso não volta por um link guardado.
    """
    return (db.query(Member)
            .filter(Member.user_id == convite.invited_by, Member.org_id == convite.org_id,
                    Member.role == "admin", Member.active.is_(True))
            .populate_existing().first())


def email_do_login(claims: dict) -> Optional[str]:
    email = str(claims.get("email") or "").strip()
    # Fora do ASCII, `lower()` pode transformar uma letra parecida na original.
    return email.lower() if email.isascii() and email else None


def login_sem_confirmacao(claims: dict) -> bool:
    """
    Só diz o que o token nega. O do Supabase não prova que o e-mail foi
    confirmado: `user_metadata` pode ser editado pelo próprio usuário.
    """
    dados = claims.get("user_metadata") or {}
    return bool(claims.get("is_anonymous")) or False in (
        claims.get("email_verified"), dados.get("email_verified"))


def conteudo_da_organizacao(db: Session, membro: Member) -> List[str]:
    """O que ficaria para trás se a pessoa trocasse de organização."""
    achados = []
    for coluna, um, varios in (
        (Deal.id, "negócio", "negócios"), (Contact.id, "contato", "contatos"),
        (Product.id, "produto", "produtos"), (Quote.id, "orçamento", "orçamentos"),
    ):
        if total := db.query(coluna).filter(coluna.class_.org_id == membro.org_id).count():
            achados.append(f"{total} {um if total == 1 else varios}")
    colegas = db.query(Member.user_id).filter(
        Member.org_id == membro.org_id, Member.user_id != membro.user_id).count()
    if colegas:
        achados.append("1 colega" if colegas == 1 else f"{colegas} colegas")
    return achados


def autor_na_tela(membro: Optional[Member]) -> str:
    return nome_do_membro(membro) if membro else "Alguém que saiu da equipe"
