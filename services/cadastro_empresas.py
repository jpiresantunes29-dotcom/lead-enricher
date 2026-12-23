"""Empresa cadastrada ou corrigida à mão: dados aceitos, CNPJ ligado e aviso de repetida."""
import re
from collections import defaultdict
from difflib import SequenceMatcher
from typing import Annotated, Iterable, List, Optional

from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from models.database import HIDDEN_LEAD_STATUSES, Company, Lead, Member
from services import cnpj as cartoes
from services._utils import normalize_domain
from services.campos import Valores
from services.contatos import nome_comparavel, opcional
from services.empresas import da_organizacao, dono_de, validar_site
from services.entrada import texto
from services.phone_normalizer import normalize_input


# ── Dados aceitos ────────────────────────────────────────────────────────────
def _cnpj(valor: str) -> str:
    if (numero := cartoes.validar(valor)) is None:
        raise ValueError("CNPJ inválido. Confira os números")
    return numero


def _telefone(valor: str) -> str:
    # Guardado como a coleta guarda, pronto para ler e para discar.
    numero = normalize_input(valor) if re.fullmatch(r"[0-9\s()+.\-/]+", valor) else None
    if numero is None:
        raise ValueError("telefone inválido (informe o DDD)")
    return numero["formatted"]


Nome = Annotated[str, Field(max_length=200), AfterValidator(texto)]
Site = Annotated[Optional[str], Field(max_length=300), opcional(validar_site)]
Cnpj = Annotated[Optional[str], Field(max_length=30), opcional(_cnpj)]
Telefone = Annotated[Optional[str], Field(max_length=40), opcional(_telefone)]
Linha = Annotated[Optional[str], Field(max_length=200), opcional(texto)]


class DadosDaEmpresa(BaseModel):
    site: Site = None
    cnpj: Cnpj = None
    phone: Telefone = None
    city: Linha = None
    sector: Linha = None
    custom: Optional[Valores] = None


class EmpresaNova(DadosDaEmpresa):
    name: Nome
    allow_duplicate: bool = False


class EmpresaEditada(DadosDaEmpresa):
    """Só o que veio é alterado; vazio apaga."""
    name: Optional[Nome] = None
    allow_duplicate: bool = False


# ── CNPJ ─────────────────────────────────────────────────────────────────────
def ligar_cnpj(db: Session, empresa: Lead, cnpj: Optional[str]) -> None:
    """O mesmo vínculo de `cnpj.ligar`, na transação de quem chama. Vazio desfaz."""
    db.flush()
    db.refresh(empresa, ["created_at"])
    chave = cartoes._chave_vinculo(empresa)
    linha = db.query(Company).filter(Company.domain == chave).first()
    if cnpj and linha:
        linha.cnpj = cnpj
    elif cnpj:
        db.add(Company(domain=chave, cnpj=cnpj))
    elif linha:
        db.delete(linha)


# ── Gravação ─────────────────────────────────────────────────────────────────
#: O que a análise descobriu no site. Trocado o site, nada disso vale mais.
DO_SITE = ("mx_provider", "mx_provider_confidence", "mx_records", "dns_report",
           "hosting_provider", "site_block_reason", "enrichment_version")
DO_TIER = ("tier", "tier_auto", "tier_reason", "tier_details")


def trocar_site(empresa: Lead, dominio: Optional[str]) -> None:
    if (dominio or None) == (empresa.domain or None):
        return
    empresa.domain = dominio
    empresa.website = f"https://{dominio}" if dominio else None
    empresa.raw_input_domain = dominio or empresa.company_name or empresa.raw_input_domain
    for campo in DO_SITE + DO_TIER:
        setattr(empresa, campo, None)
    empresa.tier = empresa.tier_manual
    empresa.status = "imported"


def aplicar_dados(db: Session, empresa: Lead, dados: dict) -> None:
    """`dados`: só os campos enviados. Os personalizados já vêm conferidos. Não commita."""
    if dados.get("name"):
        empresa.company_name = dados["name"]
    if "site" in dados:
        trocar_site(empresa, dados["site"])
    for campo, coluna in (("phone", "phone"), ("city", "location"), ("sector", "sector")):
        if campo in dados:
            setattr(empresa, coluna, dados[campo])
    if "cnpj" in dados:
        ligar_cnpj(db, empresa, dados["cnpj"])


# ── Repetida ─────────────────────────────────────────────────────────────────
#: Do sinal mais forte para o mais fraco.
MOTIVOS = {"cnpj": "mesmo CNPJ", "domain": "mesmo site", "name": "mesmo nome",
           "similar": "nome parecido"}
LIMITE_DE_PARECIDAS = 5
_FORMA_JURIDICA = {"ltda", "limitada", "me", "epp", "mei", "eireli", "sa", "cia", "companhia",
                   "inc", "llc", "ltd"}


def chave_do_nome(nome: Optional[str]) -> str:
    """O nome sem acento, pontuação e forma jurídica: "Sol & Cia. Ltda." vira "sol"."""
    limpo = re.sub(r"\bs\s*[/.]\s*a\b\.?", " sa ", nome_comparavel(nome))
    palavras = re.findall(r"[^\W_]+", limpo)
    return " ".join([p for p in palavras if p not in _FORMA_JURIDICA] or palavras)


def _parecidos(a: str, b: str) -> bool:
    menor, maior = sorted((a.split(), b.split()), key=len)
    if len(menor) > 1 and maior[:len(menor)] == menor:
        return True
    if min(len(a), len(b)) < 6:
        return False
    conta = SequenceMatcher(None, a, b)
    return (conta.real_quick_ratio() >= 0.9 and conta.quick_ratio() >= 0.9
            and conta.ratio() >= 0.9)


def parecidas(db: Session, membro: Member, nome: Optional[str], dominio: Optional[str],
              do_cnpj: Iterable[int] = (), menos: Optional[int] = None) -> List[dict]:
    """
    Empresas da equipe que podem ser a mesma, da mais certa para a menos.
    `do_cnpj`: as que já têm o CNPJ informado. Lê a lista uma vez só.
    """
    do_cnpj, chave = set(do_cnpj), chave_do_nome(nome)
    achadas = defaultdict(list)
    linhas = (db.query(Lead.id, Lead.company_name, Lead.domain, Lead.raw_input_domain,
                       Lead.owner_id, Lead.user_id)
              .filter(da_organizacao(membro.user_id), Lead.status.notin_(HIDDEN_LEAD_STATUSES))
              .order_by(Lead.id.desc()).yield_per(1000))
    for e in linhas:
        if e.id == menos:
            continue
        outra = chave_do_nome(e.company_name)
        if e.id in do_cnpj:
            motivo = "cnpj"
        elif dominio and normalize_domain(e.domain or "") == dominio:
            motivo = "domain"
        elif chave and outra == chave:
            motivo = "name"
        elif chave and outra and _parecidos(chave, outra):
            motivo = "similar"
        else:
            continue
        if len(achadas[motivo]) < LIMITE_DE_PARECIDAS:
            achadas[motivo].append({
                "kind": "company", "id": e.id, "domain": e.domain,
                "name": e.company_name or e.domain or e.raw_input_domain,
                "reason": MOTIVOS[motivo], "owner_id": dono_de(e)})
    return [e for motivo in MOTIVOS for e in achadas[motivo]][:LIMITE_DE_PARECIDAS]
