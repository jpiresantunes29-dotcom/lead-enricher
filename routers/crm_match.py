"""
Consulta da empresa no CRM do usuário: a resposta da ficha, a conexão de
leitura (HubSpot, Pipedrive e Dynamics 365) e a carteira importada por planilha.
"""
import json
import logging
import re
import uuid
from datetime import UTC, datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import CRMConnection, ImportBatch, Lead, Member, get_db
from routers.deals import membro_atual
from services import consulta_crm, crypto
from services.crm import leitura
from services.equipe import membros_da_organizacao, nome_do_membro
from services.importer import SpreadsheetError, _cell_text, _normalize_header, _read_sheets

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/crm-match", tags=["crm_match"])

TAMANHO_DA_PLANILHA = 4 * 1024 * 1024
LINHAS_DA_PLANILHA = 5000

Provedor = Literal["hubspot", "pipedrive", "dynamics"]


# ── Ficha ────────────────────────────────────────────────────────────────────
def _lead_da_equipe(db: Session, membro: Member, lead_id: int) -> Lead:
    lead = db.get(Lead, lead_id) if 0 < lead_id < 2 ** 31 else None
    if lead is not None:
        if lead.org_id == membro.org_id:
            return lead
        if lead.org_id is None and lead.user_id:
            dono = db.get(Member, lead.user_id)
            if lead.user_id == membro.user_id or (dono and dono.org_id == membro.org_id):
                return lead
    raise HTTPException(status_code=404, detail="Empresa não encontrada.")


@router.get("/leads/{lead_id}")
@limiter.limit("60/minute")
def ver(request: Request, lead_id: int, db: Session = Depends(get_db),
        membro: Member = Depends(membro_atual)):
    return consulta_crm.consultar(db, membro, _lead_da_equipe(db, membro, lead_id))


@router.post("/leads/{lead_id}")
@limiter.limit("20/minute")
def consultar_de_novo(request: Request, lead_id: int, db: Session = Depends(get_db),
                      membro: Member = Depends(membro_atual)):
    return consulta_crm.consultar(db, membro, _lead_da_equipe(db, membro, lead_id), de_novo=True)


# ── Conexão de leitura ───────────────────────────────────────────────────────
class Mapa(BaseModel):
    campo_cliente: str = Field("", max_length=100, pattern=r"^[A-Za-z0-9_]*$")
    valores_cliente: List[str] = Field(default=[], max_length=20)
    campo_revenda: str = Field("", max_length=100, pattern=r"^[A-Za-z0-9_]*$")
    valores_revenda: List[str] = Field(default=[], max_length=20)
    campo_cnpj: str = Field("", max_length=100, pattern=r"^[A-Za-z0-9_]*$")


class Teste(BaseModel):
    chave: str = Field("", max_length=300)          # no Dynamics, o segredo do aplicativo
    ambiente: str = Field("", max_length=200)       # os três abaixo são só do Dynamics
    locatario: str = Field("", max_length=36)
    aplicativo: str = Field("", max_length=36)


class Conexao(Teste):
    mapa: Optional[Mapa] = None


def _minha_conexao(db: Session, membro: Member, provedor: str) -> Optional[CRMConnection]:
    return db.query(CRMConnection).filter(
        CRMConnection.user_id == membro.user_id, CRMConnection.provider == provedor).first()


def _chave_para_usar(digitada: str, conexao: Optional[CRMConnection]) -> str:
    chave = digitada.strip() or (conexao.access_token if conexao else "") or ""
    if not chave or chave == crypto.ILEGIVEL:
        raise HTTPException(status_code=422, detail="Cole a chave da sua conta.")
    if not re.fullmatch(r"[\x21-\x7e]{10,300}", chave):
        raise HTTPException(status_code=422, detail="Essa chave não parece válida.")
    return chave


def _conta_digitada(provedor: str, corpo: Teste, salva: dict) -> dict:
    """Os dados do Dynamics que não são segredo. Campo em branco mantém o salvo."""
    if provedor != "dynamics":
        return salva
    conta = {c: getattr(corpo, c).strip().lower() or str(salva.get(c) or "")
             for c in ("ambiente", "locatario", "aplicativo")}
    conta["ambiente"] = leitura.ambiente_valido(conta["ambiente"])
    if not conta["ambiente"]:
        raise HTTPException(status_code=422, detail="Endereço do ambiente inválido. Use o formato "
                                                    "https://suaempresa.crm2.dynamics.com")
    for campo, rotulo in (("locatario", "ID do locatário"), ("aplicativo", "ID do aplicativo")):
        try:
            conta[campo] = str(uuid.UUID(conta[campo]))
        except ValueError:
            raise HTTPException(status_code=422, detail=f"{rotulo} inválido.")
    return conta


def _testar(provedor: str, chave: str, conta: dict) -> dict:
    try:
        return leitura.conector(provedor, chave, {}, conta).testar()
    except leitura.FalhaCRM as erro:
        raise HTTPException(status_code=422, detail=str(erro))


@router.get("/connections")
def conexoes(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    membros = membros_da_organizacao(db, membro.org_id, so_ativos=False)
    nomes = {m.user_id: nome_do_membro(m) for m in membros}
    ativos = [m.user_id for m in membros if m.active]
    minhas = {c.provider: c for c in db.query(CRMConnection).filter(
        CRMConnection.user_id == membro.user_id,
        CRMConnection.provider.in_(list(leitura.PROVEDORES))).all()}
    provedores = []
    for ident, rotulo in leitura.PROVEDORES.items():
        c = minhas.get(ident)
        dados = consulta_crm.dados_da_conexao(c) if c else {}
        salvo, conta = dados.get("mapa"), dados.get("conta", {})
        provedores.append({
            "id": ident, "nome": rotulo,
            "conectado": bool(c and c.access_token and c.is_active),
            "ilegivel": bool(c and c.access_token == crypto.ILEGIVEL),
            "mapa": {**leitura.MAPA_PADRAO[ident], **(salvo or {})},
            "conta": {k: conta.get(k, "") for k in ("ambiente", "locatario", "aplicativo")}
            if ident == "dynamics" else {},
        })
    return {
        "provedores": provedores,
        "equipe": [{"provedor": leitura.PROVEDORES[c.provider], "nome": nomes.get(c.user_id)}
                   for c in consulta_crm.conexoes_de_leitura(db, ativos)
                   if c.user_id != membro.user_id],
        "carteiras": [{
            "id": lote.id, "arquivo": lote.filename, "linhas": lote.row_count,
            "nome": nomes.get(lote.user_id),
            "pode_remover": lote.user_id == membro.user_id or membro.role == "admin",
            "em": lote.created_at.isoformat() if lote.created_at else None,
        } for lote in consulta_crm.carteiras(db, list(nomes))],
    }


@router.post("/connections/{provedor}/test")
@limiter.limit("10/minute")
def testar(request: Request, provedor: Provedor, corpo: Teste, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    conexao = _minha_conexao(db, membro, provedor)
    chave = _chave_para_usar(corpo.chave, conexao)
    salva = consulta_crm.dados_da_conexao(conexao).get("conta", {}) if conexao else {}
    _testar(provedor, chave, _conta_digitada(provedor, corpo, salva))
    return {"ok": True}


@router.put("/connections/{provedor}")
@limiter.limit("10/minute")
def salvar(request: Request, provedor: Provedor, corpo: Conexao, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    conexao = _minha_conexao(db, membro, provedor)
    chave = _chave_para_usar(corpo.chave, conexao)
    dados = consulta_crm.dados_da_conexao(conexao) if conexao else {}
    salva = dados.get("conta", {})
    conta = _conta_digitada(provedor, corpo, salva)
    if corpo.chave.strip() or not conexao or conta != salva:
        dados["conta"] = _testar(provedor, chave, conta)
    if corpo.mapa is not None:
        mapa = corpo.mapa.model_dump()
        for campo in ("valores_cliente", "valores_revenda"):
            mapa[campo] = [v.strip()[:100] for v in mapa[campo] if v.strip()]
        dados["mapa"] = mapa
    if conexao is None:
        conexao = CRMConnection(user_id=membro.user_id, provider=provedor)
        db.add(conexao)
    conexao.access_token = chave
    conexao.account_id = json.dumps(dados)
    conexao.is_active = True
    conexao.updated_at = datetime.now(UTC)
    db.commit()
    return {"provedor": provedor, "conectado": True}


@router.delete("/connections/{provedor}")
def desconectar(provedor: Provedor, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    conexao = _minha_conexao(db, membro, provedor)
    if not conexao:
        raise HTTPException(status_code=404, detail="Conexão não encontrada.")
    db.delete(conexao)
    db.commit()
    return {"removido": True}


# ── Carteira por planilha ────────────────────────────────────────────────────
COLUNAS = {
    "n": ("nome", "empresa", "razao social", "cliente", "nome da empresa", "nome fantasia",
          "organizacao", "company", "company name", "name"),
    "d": ("site", "dominio", "website", "url", "domain"),
    "c": ("cnpj", "documento"),
    "r": ("responsavel", "vendedor", "dono", "proprietario", "consultor", "owner",
          "responsavel pela conta"),
    "s": ("situacao", "status", "tipo", "estagio", "fase", "classificacao"),
}


def _situacao(texto: str, padrao: str) -> str:
    t = _normalize_header(texto)
    if not t:
        return padrao
    # As negativas vêm antes: "inativo" contém "ativo".
    if re.search(r"\b(ex|nao|inativ\w*|cancelad\w*|perdid\w*|prospect\w*|lead)\b", t):
        return "cadastrado"
    if re.search(r"revend|resell|distribuid", t):
        return "revenda"
    if re.search(r"negocia|oportunidade|proposta|andamento", t):
        return "em_negociacao"
    if re.search(r"\b(cliente|customer|ativo|ativa|ganho)\b", t):
        return "cliente"
    return "cadastrado"


def _ler_carteira(nome_do_arquivo: str, conteudo: bytes, padrao: str) -> list[dict]:
    try:
        abas = _read_sheets(nome_do_arquivo, conteudo)
    except SpreadsheetError as erro:
        raise HTTPException(status_code=422, detail=str(erro))
    except Exception:
        raise HTTPException(status_code=422, detail="Não consegui abrir esse arquivo.")
    for linhas in abas.values():
        for inicio, cabecalho in enumerate(linhas[:15]):
            colunas = {}
            for i, celula in enumerate(cabecalho):
                titulo = _normalize_header(_cell_text(celula))
                for campo, apelidos in COLUNAS.items():
                    if titulo in apelidos and campo not in colunas:
                        colunas[campo] = i
            if not {"n", "d", "c"} & set(colunas):
                continue
            saida = []
            for linha in linhas[inicio + 1:]:
                v = {campo: _cell_text(linha[i])[:200] if i < len(linha) else ""
                     for campo, i in colunas.items()}
                registro = {
                    "n": v.get("n", ""), "d": consulta_crm.dominio_de(v.get("d")),
                    # O Excel come o zero à esquerda do CNPJ.
                    "c": consulta_crm.cnpj_de(v.get("c", "").zfill(14) if v.get("c", "").isdigit()
                                              else v.get("c")),
                    "r": v.get("r", ""), "s": _situacao(v.get("s", ""), padrao),
                }
                if registro["n"] or registro["d"] or registro["c"]:
                    saida.append(registro)
            if len(saida) > LINHAS_DA_PLANILHA:
                raise HTTPException(status_code=422,
                                    detail=f"A planilha passa de {LINHAS_DA_PLANILHA} linhas. "
                                           "Divida ou tire o que não precisa.")
            if saida:
                return saida
    raise HTTPException(status_code=422, detail="Não achei as colunas. A planilha precisa de uma "
                                                "linha de título com Nome, Site ou CNPJ.")


@router.post("/portfolio", status_code=201)
@limiter.limit("10/minute")
def importar_carteira(request: Request, file: UploadFile = File(...),
                      situacao_padrao: Literal["cliente", "cadastrado", "revenda"] =
                      Form("cadastrado"),
                      db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    conteudo = file.file.read(TAMANHO_DA_PLANILHA + 1)
    if len(conteudo) > TAMANHO_DA_PLANILHA:
        raise HTTPException(status_code=413, detail="Arquivo muito grande (máximo 4 MB).")
    linhas = _ler_carteira(file.filename or "", conteudo, situacao_padrao)
    # Uma carteira por pessoa: enviar de novo substitui.
    db.query(ImportBatch).filter(
        ImportBatch.user_id == membro.user_id,
        ImportBatch.status == consulta_crm.SITUACAO_CARTEIRA).delete()
    db.add(ImportBatch(id=str(uuid.uuid4()), user_id=membro.user_id,
                       filename=(file.filename or "carteira")[:200],
                       status=consulta_crm.SITUACAO_CARTEIRA,
                       row_count=len(linhas), draft_rows=linhas))
    db.commit()
    return {"linhas": len(linhas)}


@router.delete("/portfolio/{lote_id}")
def remover_carteira(lote_id: str, db: Session = Depends(get_db),
                     membro: Member = Depends(membro_atual)):
    ids = [m.user_id for m in membros_da_organizacao(db, membro.org_id, so_ativos=False)]
    lote = next((x for x in consulta_crm.carteiras(db, ids) if x.id == lote_id), None)
    if not lote:
        raise HTTPException(status_code=404, detail="Carteira não encontrada.")
    if lote.user_id != membro.user_id and membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só quem enviou ou um administrador remove.")
    db.delete(lote)
    db.commit()
    return {"removido": True}
