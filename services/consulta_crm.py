"""
A empresa já é de alguém? Procura na base da equipe, na carteira importada e no
CRM que alguém da equipe conectou.

Todos devolvem o mesmo formato. Site ou CNPJ iguais são certeza; nome parecido é
só "possível". CRM que falhou vira aviso em `falhas`, nunca "não é cliente".
"""
import json
import logging
import re
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher

from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload

from models.database import (
    HIDDEN_LEAD_STATUSES, RELATIONSHIP_CUSTOMER, Company, Contact, CRMConnection, Deal,
    ImportBatch, Lead, Member,
)
from services import crypto
from services._utils import host_matches, normalize_domain, registrable_domain
from services.crm import leitura
from services.empresas import dono as dono_da_empresa, visiveis
from services.equipe import membros_da_organizacao, nome_do_membro
from services.permissoes import pode_mexer

logger = logging.getLogger(__name__)

SITUACAO_CARTEIRA = "carteira"
VALIDADE = timedelta(days=3)
VALIDADE_COM_FALHA = timedelta(minutes=5)
PRAZO_TOTAL = 20          # segundos para todos os CRMs juntos
MAXIMO_DE_RESULTADOS = 6

PRIORIDADE = {"revenda": 0, "cliente": 1, "em_negociacao": 2, "cadastrado": 3}

#: Sites que não identificam uma empresa: e-mail pessoal, rede social, página grátis.
_SITES_DE_TODOS = (
    "gmail.com", "hotmail.com", "outlook.com", "outlook.com.br", "live.com", "yahoo.com",
    "yahoo.com.br", "icloud.com", "uol.com.br", "bol.com.br", "terra.com.br", "ig.com.br",
    "linkedin.com", "facebook.com", "instagram.com", "youtube.com", "tiktok.com", "twitter.com",
    "x.com", "wa.me", "whatsapp.com", "linktr.ee", "google.com", "sites.google.com", "wix.com",
    "wixsite.com", "blogspot.com", "wordpress.com", "github.io", "business.site",
    "negocio.site", "webnode.page", "weebly.com",
)
_FIM_DE_NOME = {"ltda", "limitada", "sa", "s", "a", "me", "epp", "eireli", "mei", "cia", "inc", "llc"}


# ── Comparação ───────────────────────────────────────────────────────────────
def dominio_de(valor) -> str:
    texto = str(valor or "").strip()
    if not texto or " " in texto or "." not in texto:
        return ""
    host = normalize_domain(texto)
    if "." not in host or any(host_matches(host, s) for s in _SITES_DE_TODOS):
        return ""
    return registrable_domain(host)


def cnpj_de(valor) -> str:
    limpo = re.sub(r"[^0-9A-Za-z]", "", str(valor or "")).upper()
    if not re.fullmatch(r"[0-9A-Z]{12}\d{2}", limpo) or len(set(limpo)) == 1:
        return ""
    return limpo


def nome_de(valor) -> str:
    sem_acento = unicodedata.normalize("NFKD", str(valor or "").lower())
    palavras = re.findall(r"[a-z0-9]+",
                          "".join(c for c in sem_acento if not unicodedata.combining(c)))
    while palavras and palavras[-1] in _FIM_DE_NOME:
        palavras.pop()
    return " ".join(palavras)


def _nomes_parecidos(a: str, b: str) -> bool:
    if len(a) < 3 or len(b) < 3:
        return False
    if a == b:
        return True
    curto, longo = sorted((a, b), key=len)
    if len(curto) >= 4 and longo.startswith(curto + " "):
        return True
    if len(curto) < 5:
        return False
    s = SequenceMatcher(None, a, b)
    return s.real_quick_ratio() >= 0.88 and s.quick_ratio() >= 0.88 and s.ratio() >= 0.88


def comparar(alvo: dict, sites, cnpj, nome) -> tuple[str, str] | None:
    """(o que combinou, confiança), ou None."""
    if alvo["dominio"] and any(dominio_de(s) == alvo["dominio"] for s in sites if s):
        return "site", "certeza"
    outro = cnpj_de(cnpj)
    if alvo["cnpj"] and outro:
        if outro == alvo["cnpj"]:
            return "cnpj", "certeza"
        if outro[:8] == alvo["cnpj"][:8]:      # matriz e filial
            return "cnpj", "possivel"
    if _nomes_parecidos(nome_de(alvo["nome"]), nome_de(nome)):
        return "nome", "possivel"
    return None


def _resultado(origem, rotulo, situacao, combinou, responsavel, nome, link=None) -> dict:
    return {"encontrado": True, "origem": origem, "origem_rotulo": rotulo, "situacao": situacao,
            "responsavel": responsavel, "nome_no_crm": nome, "link": link,
            "combinou": combinou[0], "confianca": combinou[1]}


def _ordem(r: dict):
    return (r["confianca"] != "certeza", PRIORIDADE[r["situacao"]], r["origem"] != "base")


def alvo_do_lead(db: Session, lead: Lead) -> dict:
    dominio = dominio_de(lead.domain) or dominio_de(lead.website)
    cnpj = ""
    for rotulo, valor in (lead.cells or {}).items():
        if "cnpj" in str(rotulo).lower():
            cnpj = cnpj or cnpj_de(valor)
    if not cnpj and lead.domain:
        linha = db.query(Company.cnpj).filter(Company.domain == lead.domain).first()
        cnpj = cnpj_de(linha.cnpj) if linha else ""
    if not cnpj:
        relatorio = lead.dns_report or {}
        cnpj = cnpj_de((relatorio.get("registration") or {}).get("owner_cnpj"))
    return {"dominio": dominio, "cnpj": cnpj, "nome": lead.company_name or ""}


# ── Base da equipe ───────────────────────────────────────────────────────────
def _nomes(membros: list[Member]) -> dict:
    return {m.user_id: nome_do_membro(m) + ("" if m.active else " (saiu da equipe)")
            for m in membros}


def na_base(db: Session, membro: Member, lead: Lead, alvo: dict, nomes: dict) -> list[dict]:
    org = membro.org_id
    linhas = (db.query(Lead.id, dono_da_empresa().label("dono"), Lead.company_name, Lead.domain, Lead.website,
                       Lead.relationship, Lead.cells)
              .filter(visiveis(membro.user_id),
                      or_(Lead.status.notin_(HIDDEN_LEAD_STATUSES), Lead.id == lead.id))
              .order_by(Lead.id).yield_per(500))
    empresas = {}
    for linha in linhas:
        cnpj = next((v for k, v in (linha.cells or {}).items() if "cnpj" in str(k).lower()), None)
        achou = comparar(alvo, [linha.domain, linha.website], cnpj, linha.company_name)
        if linha.id == lead.id:
            achou = achou or ("site", "certeza")
        if achou:
            empresas[linha.id] = (linha, achou)

    contatos = []
    filtros = [Contact.lead_id.in_(list(empresas))]
    if alvo["dominio"]:
        filtros.append(Contact.email.ilike(f"%@{alvo['dominio']}"))
    if empresas or alvo["dominio"]:
        contatos = (db.query(Contact).options(selectinload(Contact.tags))
                    .filter(Contact.org_id == org, or_(*filtros))
                    .order_by(Contact.id).limit(500).all())
    negocios = (db.query(Deal).options(selectinload(Deal.tags))
                .filter(Deal.org_id == org,
                        or_(Deal.lead_id.in_(list(empresas)),
                            Deal.contact_id.in_([c.id for c in contatos])))
                .order_by(Deal.id.desc()).limit(500).all())

    contato_por_id = {c.id: c for c in contatos}
    grupos = {i: {"negocios": [], "contatos": []} for i in empresas}
    avulso = {"negocios": [], "contatos": []}
    for c in contatos:
        grupos.get(c.lead_id, avulso)["contatos"].append(c)
    for n in negocios:
        chave = n.lead_id
        if chave not in grupos and n.contact_id in contato_por_id:
            chave = contato_por_id[n.contact_id].lead_id
        grupos.get(chave, avulso)["negocios"].append(n)

    def ve(entidade, registro):
        return pode_mexer(db, membro, f"{entidade}.view", registro.owner_id)

    def montar(nome, combinou, grupo, dono_da_ficha, relacao):
        ganho = next((n for n in grupo["negocios"] if n.status == "won"), None)
        aberto = next((n for n in grupo["negocios"] if n.status == "open"), None)
        marcados = grupo["negocios"] + grupo["contatos"]
        revenda = next((x for x in marcados if any(t.key == "revenda" for t in x.tags)), None)
        if revenda:
            situacao = "revenda"
        elif ganho or relacao == RELATIONSHIP_CUSTOMER:
            situacao = "cliente"
        elif aberto:
            situacao = "em_negociacao"
        else:
            situacao = "cadastrado"
        principal = revenda or ganho or aberto
        dono = (principal.owner_id if principal
                else grupo["contatos"][0].owner_id if grupo["contatos"]
                else grupo["negocios"][0].owner_id if grupo["negocios"] else dono_da_ficha)
        negocio = ganho or aberto
        return _resultado("base", "Base da equipe", situacao, combinou, nomes.get(dono), nome,
                          f"#negocio-{negocio.id}" if negocio and ve("deals", negocio) else None)

    saida = []
    for ident, (linha, combinou) in empresas.items():
        grupo = grupos[ident]
        # A própria ficha, sem nada ligado a ela, não diz que a empresa é de alguém.
        if (ident == lead.id and linha.dono == membro.user_id and not grupo["negocios"]
                and not grupo["contatos"] and linha.relationship != RELATIONSHIP_CUSTOMER):
            continue
        saida.append(montar(linha.company_name or linha.domain, combinou, grupo,
                            linha.dono, linha.relationship))
    if avulso["contatos"] or avulso["negocios"]:
        # Que a empresa já tem alguém, todos podem saber; quem é a pessoa, só quem a enxerga.
        nome = next((c.name for c in avulso["contatos"] if ve("contacts", c)), None) or next(
            (n.title for n in avulso["negocios"] if ve("deals", n)), "Cadastro de um colega")
        saida.append(montar(nome, ("site", "certeza"), avulso, None, None))
    return saida


# ── Carteira importada ───────────────────────────────────────────────────────
def carteiras(db: Session, ids: list[str]) -> list[ImportBatch]:
    return (db.query(ImportBatch)
            .filter(ImportBatch.user_id.in_(ids), ImportBatch.status == SITUACAO_CARTEIRA)
            .order_by(ImportBatch.created_at, ImportBatch.id).all())


def na_carteira(db: Session, alvo: dict, nomes: dict) -> list[dict]:
    saida = []
    for lote in carteiras(db, list(nomes)):
        for linha in lote.draft_rows or []:
            achou = comparar(alvo, [linha.get("d")], linha.get("c"), linha.get("n"))
            if achou:
                saida.append(_resultado(
                    "planilha", "Carteira importada", linha.get("s") or "cadastrado", achou,
                    linha.get("r") or nomes.get(lote.user_id), linha.get("n") or linha.get("d")))
    return saida


# ── CRM conectado ────────────────────────────────────────────────────────────
def dados_da_conexao(conexao: CRMConnection) -> dict:
    """`account_id` guarda, em JSON, o mapa de campos e a conta. Nada secreto."""
    try:
        dados = json.loads(conexao.account_id or "")
    except ValueError:
        return {}
    if not isinstance(dados, dict):
        return {}
    # Há outra rota que grava neste campo: só vale o que tem o formato esperado.
    return {c: dados[c] for c in ("mapa", "conta") if isinstance(dados.get(c), dict)}


def conexoes_de_leitura(db: Session, ids: list[str]) -> list[CRMConnection]:
    return (db.query(CRMConnection)
            .filter(CRMConnection.user_id.in_(ids),
                    CRMConnection.provider.in_(list(leitura.PROVEDORES)),
                    CRMConnection.is_active.is_(True))
            .order_by(CRMConnection.provider, CRMConnection.user_id).all())


def nos_crms(consultas: list[dict], alvo: dict) -> tuple[list, list]:
    """Recebe dados soltos, não linhas do banco: a rede não segura transação."""
    resultados, falhas, contas_lidas = [], [], set()
    inicio = time.monotonic()
    for c in consultas:
        provedor, rotulo = c["provedor"], leitura.PROVEDORES[c["provedor"]]
        # Várias pessoas com a chave da mesma conta: uma leitura basta.
        conta = c["conta"]
        identidade = (provedor, str(conta.get("portal") or conta.get("empresa")
                                    or conta.get("ambiente") or c["dono"]),
                      json.dumps(c["mapa"], sort_keys=True))
        if identidade in contas_lidas:
            continue
        falha = {"origem": provedor, "origem_rotulo": rotulo, "conectado_por": c["dono_nome"]}
        if not c["chave"] or c["chave"] == crypto.ILEGIVEL:
            falhas.append({**falha, "mensagem": "A chave salva não abre mais. Grave de novo."})
            continue
        if time.monotonic() - inicio > PRAZO_TOTAL:
            falhas.append({**falha, "mensagem": f"O {rotulo} demorou demais."})
            continue
        try:
            crm = leitura.conector(provedor, c["chave"], c["mapa"], c["conta"])
            achados = []
            for registro in crm.buscar(alvo):
                achou = comparar(alvo, registro["sites"], registro["cnpj"], registro["nome"])
                if achou:
                    achados.append((registro, achou))
            achados.sort(key=lambda a: (a[1][1] != "certeza", PRIORIDADE[a[0]["situacao"]]))
            for registro, achou in achados[:MAXIMO_DE_RESULTADOS]:
                try:
                    dono = crm.responsavel(registro["dono"])
                except leitura.FalhaCRM:
                    dono = None      # sem permissão para ver nomes: o resto vale
                resultados.append(_resultado(provedor, rotulo, registro["situacao"], achou, dono,
                                             registro["nome"], registro["link"]))
            contas_lidas.add(identidade)
        except leitura.FalhaCRM as erro:
            falhas.append({**falha, "mensagem": str(erro)})
        except Exception as erro:       # resposta fora do formato esperado
            logger.warning("Leitura %s falhou (%s)", provedor, type(erro).__name__)
            falhas.append({**falha, "mensagem": f"Não entendi a resposta do {rotulo}."})
    return resultados, falhas


def _com_fuso(quando: datetime) -> datetime:
    return quando if quando.tzinfo else quando.replace(tzinfo=UTC)


def consultar(db: Session, membro: Member, lead: Lead, de_novo: bool = False) -> dict:
    """
    A base e a carteira são lidas na hora. Só a resposta dos CRMs, que custa
    rede, fica guardada em `Lead.crm_match` por alguns dias.
    """
    membros = membros_da_organizacao(db, membro.org_id, so_ativos=False)
    nomes = _nomes(membros)
    ativos = [m.user_id for m in membros if m.active]
    alvo = alvo_do_lead(db, lead)
    locais = na_base(db, membro, lead, alvo, nomes) + na_carteira(db, alvo, nomes)

    consultas = []
    for c in conexoes_de_leitura(db, ativos):
        dados = dados_da_conexao(c)
        consultas.append({
            "provedor": c.provider, "dono": c.user_id, "dono_nome": nomes.get(c.user_id),
            "chave": c.access_token, "mapa": dados.get("mapa") or {},
            "conta": dados.get("conta") or {},
            "versao": c.updated_at.isoformat() if c.updated_at else "",
        })
    assinatura = [[c["provedor"], c["dono"], c["versao"]] for c in consultas]
    chave_do_alvo = [membro.org_id, alvo["dominio"], alvo["cnpj"], nome_de(alvo["nome"])]

    externos, falhas, consultado_em = [], [], None
    if consultas:
        guardado = lead.crm_match if isinstance(lead.crm_match, dict) else {}
        agora = datetime.now(UTC)
        validade = VALIDADE_COM_FALHA if guardado.get("falhas") else VALIDADE
        if (not de_novo and lead.crm_checked_at and guardado.get("alvo") == chave_do_alvo
                and guardado.get("conexoes") == assinatura
                and agora - _com_fuso(lead.crm_checked_at) < validade):
            externos, falhas = guardado["resultados"], guardado["falhas"]
            consultado_em = _com_fuso(lead.crm_checked_at)
        else:
            lead_id = lead.id
            db.commit()
            externos, falhas = nos_crms(consultas, alvo)
            consultado_em = agora
            db.query(Lead).filter(Lead.id == lead_id).update(
                {Lead.crm_match: {"alvo": chave_do_alvo, "conexoes": assinatura,
                                  "resultados": externos, "falhas": falhas},
                 Lead.crm_checked_at: agora}, synchronize_session=False)
            db.commit()

    todos = sorted(locais + externos, key=_ordem)[:MAXIMO_DE_RESULTADOS]
    return {
        "encontrado": bool(todos),
        "principal": todos[0] if todos else None,
        "outros": todos[1:],
        "falhas": falhas,
        "crm_conectado": bool(consultas),
        "consultado_em": consultado_em.isoformat() if consultado_em else None,
    }
