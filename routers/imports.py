"""
Importação de planilhas de empresas.

Fluxo em duas etapas, sem trafegar a planilha inteira duas vezes:
  1. POST /api/import/preview     — sobe o arquivo; o servidor lê, guarda um
     rascunho (import_batches.draft_rows) e devolve as colunas reconhecidas,
     a contagem e as primeiras linhas.
  2. POST /api/import/{id}/commit — confirma; o rascunho vira leads, cada um
     com TODAS as células originais em Lead.cells.

Importar não consome cota (não há coleta externa aqui). O enriquecimento é o
passo seguinte e roda um lead por requisição — cada coleta leva 10–30 s e o
maxDuration da função na Vercel é 60 s.

Os negócios por planilha e o histórico (com o desfazer) ficam no fim do arquivo.
"""
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import ImportBatch, Lead, Member, Pipeline, get_db
from models.schemas import (
    ImportBatchOut, ImportCommitRequest, ImportCommitResponse, ImportPreviewResponse,
)
from routers.deals import membro_atual, nomes_da_equipe, responsavel, travar_organizacao, utc_na_saida
from services import historico_importacoes as historico
from services import importar_negocios as negocios
from services.campos import campos_da_organizacao, sugerir_colunas_dos_campos
from services.consentimentos import base_padrao
from services.contatos import BaseLegal
from services.empresas import da_organizacao, lotes_visiveis, pode_excluir, visiveis
from services.importer import (
    MAX_FILE_BYTES, MAX_ROWS, SpreadsheetError, identity_keys,
    build_template_csv, build_template_xlsx, parse_spreadsheet,
)
from services.permissoes import exigir, pode

logger = logging.getLogger(__name__)

# Quem foi desativado da equipe recebe 403 em todas as rotas daqui.
router = APIRouter(prefix="/api", tags=["import"], dependencies=[Depends(membro_atual)])

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MIME = "text/csv; charset=utf-8"

PREVIEW_ROWS = 50   # o resto o usuário vê na planilha, depois de importar


def _existing_keys(db: Session, user_id: str) -> set[str]:
    """Identidades que a equipe já tem (domínio, LinkedIn ou nome)."""
    rows = (
        db.query(Lead.domain, Lead.linkedin_url, Lead.company_name)
        .filter(da_organizacao(user_id))
        .all()
    )
    keys = set()
    for domain, linkedin, name in rows:
        keys |= identity_keys({
            "domain": domain, "linkedin_url": linkedin, "company_name": name,
        })
    return keys


def _get_batch(db: Session, batch_id: str, user_id: str) -> ImportBatch:
    """As planilhas importadas são da equipe; o rascunho, só de quem enviou."""
    batch = (
        db.query(ImportBatch)
        .filter(ImportBatch.id == batch_id, ImportBatch.entity == "company",
                lotes_visiveis(user_id))
        .first()
    )
    if not batch:
        raise HTTPException(status_code=404, detail="Importação não encontrada.")
    return batch


@router.get("/import/template")
def download_template(
    fmt: str = Query("xlsx", alias="format", pattern="^(xlsx|csv)$"),
    current_user: dict = Depends(get_current_user),
):
    """Modelo de planilha com as colunas que o importador reconhece."""
    if fmt == "csv":
        return Response(
            content=build_template_csv(),
            media_type=CSV_MIME,
            headers={"Content-Disposition": 'attachment; filename="modelo_importacao.csv"'},
        )
    return Response(
        content=build_template_xlsx(),
        media_type=XLSX_MIME,
        headers={"Content-Disposition": 'attachment; filename="modelo_importacao.xlsx"'},
    )


@router.post("/import/preview", response_model=ImportPreviewResponse,
             dependencies=[Depends(exigir("companies.import"))])
@limiter.limit("20/minute")
async def preview_import(
    request: Request,
    file: UploadFile = File(...),
    sheet: str | None = Form(None),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user_id = current_user.get("sub")
    # Lê no máximo o limite + 1 byte: arquivo maior é rejeitado pelo parser sem
    # nunca carregar o resto na memória da função.
    content = await file.read(MAX_FILE_BYTES + 1)

    try:
        parsed = parse_spreadsheet(file.filename or "", content, sheet_name=sheet)
    except SpreadsheetError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.exception("Falha inesperada ao ler planilha: %s", e)
        raise HTTPException(status_code=422, detail="Não consegui ler esta planilha.")

    # Marca o que a equipe já tem — o commit decide se pula ou não
    already = _existing_keys(db, user_id)
    counts = dict(parsed["counts"])
    counts["duplicate_db"] = 0
    for row in parsed["rows"]:
        if row["status"] == "ok" and identity_keys(row["lead"]) & already:
            row["status"] = "duplicate_db"
            row["reason"] = "Esta empresa já está na base da equipe."
            counts["ok"] -= 1
            counts["duplicate_db"] += 1

    # Um rascunho por vez: o anterior do mesmo usuário já cumpriu seu papel
    db.query(ImportBatch).filter(
        ImportBatch.user_id == user_id, ImportBatch.status == "draft"
    ).delete(synchronize_session=False)

    batch = ImportBatch(
        id=str(uuid.uuid4()),
        user_id=user_id,
        filename=(file.filename or "planilha")[:500],
        sheet_name=parsed["sheet"][:255],
        columns=parsed["columns"],
        row_count=parsed["total_rows"],
        status="draft",
        draft_rows=parsed["rows"],
    )
    db.add(batch)
    db.commit()

    importable = counts["ok"] + counts["duplicate_file"]
    parts = [f"{importable} empresa(s) prontas para importar"]
    if counts["duplicate_db"]:
        parts.append(f"{counts['duplicate_db']} já no histórico")
    if counts["invalid"]:
        parts.append(f"{counts['invalid']} sem identificação")
    message = " · ".join(parts) + "."
    if parsed["truncated"]:
        message += f" O arquivo foi cortado nas primeiras {MAX_ROWS} linhas."

    logger.info(
        "Import preview user=%s file=%s sheet=%s rows=%d importable=%d",
        user_id, file.filename, parsed["sheet"], parsed["total_rows"], importable,
    )

    return ImportPreviewResponse(
        success=importable > 0,
        message=message,
        batch_id=batch.id,
        filename=batch.filename,
        sheet=parsed["sheet"],
        sheets=parsed["sheets"],
        columns=parsed["columns"],
        total_rows=parsed["total_rows"],
        importable=importable,
        counts=counts,
        truncated=parsed["truncated"],
        rows=parsed["rows"][:PREVIEW_ROWS],
    )


@router.post("/import/{batch_id}/commit", response_model=ImportCommitResponse)
@limiter.limit("10/minute")
def commit_import(
    request: Request,
    batch_id: str,
    body: ImportCommitRequest = Body(default=ImportCommitRequest()),
    db: Session = Depends(get_db),
    membro: Member = Depends(exigir("companies.import")),
):
    user_id = membro.user_id
    batch = _get_batch(db, batch_id, user_id)
    if batch.status != "draft" or not batch.draft_rows:
        raise HTTPException(status_code=409, detail="Esta importação já foi concluída.")

    created = 0
    skipped = 0
    novas = []
    for row in batch.draft_rows:
        status = row.get("status")
        if status == "invalid":
            skipped += 1
            continue
        if status == "duplicate_db" and body.skip_existing:
            skipped += 1
            continue
        if status == "duplicate_file" and body.skip_duplicates:
            skipped += 1
            continue

        lead_data = row.get("lead") or {}
        lead = Lead(
            user_id=user_id,
            raw_input_domain=lead_data.get("domain") or lead_data.get("company_name") or "",
            domain=lead_data.get("domain"),
            website=lead_data.get("website"),
            company_name=lead_data.get("company_name"),
            linkedin_url=lead_data.get("linkedin_url"),
            corporate_email=lead_data.get("corporate_email"),
            phone=lead_data.get("phone"),
            sector=lead_data.get("sector"),
            location=lead_data.get("location"),
            description=lead_data.get("description"),
            mx_provider=lead_data.get("mx_provider"),
            employee_count=lead_data.get("employee_count"),
            status="imported",
            stage="novo",
            cells=row.get("cells") or {},
            import_batch_id=batch.id,
            sheet_row=row.get("row_number"),
        )
        db.add(lead)
        novas.append(lead)
        created += 1

    db.flush()
    historico.guardar_criados(batch, membro, "company", {"company": novas})
    batch.status = "committed"
    batch.draft_rows = None
    batch.row_count = created
    batch.committed_at = datetime.now(UTC)
    db.commit()

    logger.info("Import commit user=%s batch=%s created=%d skipped=%d",
                user_id, batch.id, created, skipped)

    return ImportCommitResponse(
        success=created > 0,
        message=(f"{created} empresa(s) importada(s)." if created
                 else "Nenhuma empresa nova para importar."),
        batch_id=batch.id,
        created=created,
        skipped=skipped,
    )


@router.get("/import/batches", response_model=list[ImportBatchOut])
def list_batches(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user_id = current_user.get("sub")
    batches = (
        db.query(ImportBatch)
        .filter(lotes_visiveis(user_id), ImportBatch.status == "committed")
        .order_by(ImportBatch.created_at.desc())
        .all()
    )
    out = []
    for batch in batches:
        total = db.query(Lead).filter(
            visiveis(user_id), Lead.import_batch_id == batch.id
        ).count()
        enriched = db.query(Lead).filter(
            visiveis(user_id), Lead.import_batch_id == batch.id,
            Lead.status.notin_(("imported", "failed")),
        ).count()
        out.append(ImportBatchOut(
            id=batch.id, filename=batch.filename, sheet_name=batch.sheet_name,
            row_count=total, enriched_count=enriched, created_at=batch.created_at,
        ))
    return out


@router.delete("/import/batches/{batch_id}", status_code=204)
def delete_batch(
    batch_id: str,
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """Desfaz uma importação: remove o lote e todos os leads que vieram dele."""
    user_id = membro.user_id
    batch = _get_batch(db, batch_id, user_id)
    leads = (
        db.query(Lead)
        .filter(da_organizacao(user_id), Lead.import_batch_id == batch.id)
        .all()
    )
    if membro.role != "admin" and (
            batch.user_id != user_id or not all(pode_excluir(membro, lead) for lead in leads)):
        raise HTTPException(status_code=403, detail=(
            "Esta planilha tem empresas cadastradas por um colega. "
            "Peça a um administrador para excluí-la."))
    # Um a um para o cascade do ORM levar junto decisores e atividades —
    # delete() em massa deixaria essas linhas órfãs.
    for lead in leads:
        db.delete(lead)
    removed = len(leads)
    db.delete(batch)
    db.commit()
    logger.info("Import batch removido user=%s batch=%s leads=%d", user_id, batch_id, removed)


# ── Negócios por planilha ────────────────────────────────────────────────────
def _ler_negocios(arquivo: UploadFile):
    conteudo = arquivo.file.read(MAX_FILE_BYTES + 1)
    try:
        return negocios.ler_planilha(arquivo.filename or "", conteudo)
    except SpreadsheetError as erro:
        raise HTTPException(status_code=422, detail=str(erro))
    except Exception:
        raise HTTPException(status_code=422, detail="Não consegui ler esta planilha.")


def _conferir_negocios(db: Session, membro: Member, arquivo: UploadFile, mapping: str,
                       stage_id: int, legal_basis: Optional[str], duplicates: str) -> dict:
    colunas, linhas = _ler_negocios(arquivo)
    personalizados = campos_da_organizacao(db, membro.org_id, "deal", so_ativos=True)
    aceitos = {*negocios.CAMPOS_IMPORTADOS, *(f"custom.{f.id}" for f in personalizados)}
    try:
        campos = json.loads(mapping)
        valido = "title" in campos and all(
            campo in aceitos and type(i) is int and 0 <= i < len(colunas)
            for campo, i in campos.items())
    except (ValueError, TypeError, AttributeError):
        valido = False
    if not valido:
        raise HTTPException(status_code=422, detail="Escolha a coluna do título e confira as demais.")
    return negocios.conferir(
        db, membro, linhas, campos, stage_id, legal_basis or base_padrao(db, membro.org_id),
        duplicates == "skip", personalizados)


@router.get("/deals/import/template")
def modelo_de_negocios(fmt: str = Query("xlsx", alias="format", pattern="^(xlsx|csv)$")):
    return Response(
        content=negocios.modelo_csv() if fmt == "csv" else negocios.modelo_xlsx(),
        media_type=CSV_MIME if fmt == "csv" else XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="modelo_negocios.{fmt}"'})


@router.post("/deals/import/preview")
@limiter.limit("20/minute")
def ler_negocios(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db),
                 membro: Member = Depends(exigir("deals.import"))):
    """Passo 1: as colunas do arquivo, já ligadas ao que deu para reconhecer."""
    colunas, linhas = _ler_negocios(file)
    campos = campos_da_organizacao(db, membro.org_id, "deal", so_ativos=True)
    sugeridas = negocios.sugerir_colunas(colunas)
    sugeridas |= sugerir_colunas_dos_campos(campos, colunas, sugeridas.values())
    funis = db.query(Pipeline).filter(Pipeline.org_id == membro.org_id).order_by(Pipeline.id)
    return {"columns": colunas, "mapping": sugeridas, "total": len(linhas),
            "custom_fields": [{"id": f.id, "label": f.label} for f in campos],
            "pipelines": [{"id": f.id, "name": f.name, "stages": [
                {"id": e.id, "name": e.name} for e in f.stages]} for f in funis],
            "default_legal_basis": base_padrao(db, membro.org_id),
            "rows": [[negocios.como_texto(v) for v in valores]
                     for _, valores in linhas[:negocios.AMOSTRA]]}


@router.post("/deals/import/check")
@limiter.limit("20/minute")
def conferir_negocios(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(..., max_length=4000),
    stage_id: int = Form(..., ge=1, le=2 ** 31 - 1),
    legal_basis: Optional[BaseLegal] = Form(None),
    duplicates: Literal["skip", "create"] = Form("skip"),
    db: Session = Depends(get_db),
    membro: Member = Depends(exigir("deals.import")),
):
    """Passo 2: o que vai acontecer, linha por linha. Não grava nada."""
    return negocios.resumo(_conferir_negocios(
        db, membro, file, mapping, stage_id, legal_basis, duplicates))


@router.post("/deals/import/commit")
@limiter.limit("10/minute")
def importar_negocios(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(..., max_length=4000),
    stage_id: int = Form(..., ge=1, le=2 ** 31 - 1),
    legal_basis: Optional[BaseLegal] = Form(None),
    duplicates: Literal["skip", "create"] = Form("skip"),
    db: Session = Depends(get_db),
    membro: Member = Depends(exigir("deals.import")),
):
    """Passo 3: grava as linhas certas. As com erro voltam na resposta."""
    travar_organizacao(db, membro)
    negocios.segurar_cadastros(db, membro.org_id)
    plano = _conferir_negocios(db, membro, file, mapping, stage_id, legal_basis, duplicates)
    return negocios.importar(db, membro, plano, file.filename or "")


# ── Histórico e desfazer ─────────────────────────────────────────────────────
POR_PAGINA = 20
SEM_REGISTRO = "Importada antes de existir o histórico."


_ENTIDADES = {"company": "companies", "contact": "contacts", "deal": "deals"}


def _pode_desfazer(membro: Member, dono_id: str, criados: Optional[dict]) -> bool:
    """Desfazer apaga: precisa poder excluir cada tipo que a planilha criou."""
    return (membro.role == "admin" or dono_id == membro.user_id) and all(
        pode(membro, f"{_ENTIDADES[tipo]}.delete") for tipo, n in (criados or {}).items() if n)


def _lote_para_desfazer(db: Session, membro: Member, batch_id: str, travar: bool) -> ImportBatch:
    consulta = db.query(ImportBatch).filter(
        ImportBatch.id == batch_id, ImportBatch.org_id == membro.org_id,
        ImportBatch.status.in_(historico.NO_HISTORICO))
    if travar:
        consulta = consulta.with_for_update()
    lote = consulta.first()
    if lote is None:
        raise HTTPException(status_code=404, detail="Importação não encontrada.")
    if not _pode_desfazer(membro, lote.user_id, (lote.created_refs or {}).get("counts")):
        raise HTTPException(status_code=403, detail=(
            "Só um administrador, ou quem importou e pode excluir, desfaz esta importação."))
    if lote.reverted_at is not None:
        raise HTTPException(status_code=409, detail="Esta importação já foi desfeita.")
    if not (lote.created_refs or {}).get("ids"):
        raise HTTPException(status_code=409, detail=SEM_REGISTRO)
    return lote


def _saida_da_analise(analise: dict) -> dict:
    return {"remove": {tipo: len(ids) for tipo, ids in analise["remove"].items()},
            "keeps": analise["keeps"][:100], "keeps_total": len(analise["keeps"]),
            "missing": analise["missing"]}


@router.get("/import/history")
def historico_das_importacoes(
    page: int = Query(1, ge=1, le=10000),
    entity: Optional[Literal["company", "contact", "deal"]] = Query(None),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    # As linhas e os ids do lote são grandes; a lista só precisa das contagens.
    consulta = db.query(
        ImportBatch.id, ImportBatch.user_id, ImportBatch.entity, ImportBatch.filename,
        ImportBatch.row_count, ImportBatch.reverted_at,
        ImportBatch.created_at, ImportBatch.committed_at,
        ImportBatch.created_refs["counts"].label("contagem"),
        ImportBatch.created_refs["result"].label("resultado"),
    ).filter(ImportBatch.status.in_(historico.NO_HISTORICO),
             or_(ImportBatch.org_id == membro.org_id,
                 and_(ImportBatch.org_id.is_(None), lotes_visiveis(membro.user_id))))
    if entity:
        consulta = consulta.filter(ImportBatch.entity == entity)
    total = consulta.count()
    lotes = (consulta.order_by(ImportBatch.created_at.desc(), ImportBatch.id)
             .offset((page - 1) * POR_PAGINA).limit(POR_PAGINA).all())
    nomes = nomes_da_equipe(db, membro.org_id)
    return {"total": total, "page": page, "per_page": POR_PAGINA, "batches": [{
        "id": lote.id, "entity": lote.entity, "filename": lote.filename,
        "imported_at": utc_na_saida(lote.committed_at or lote.created_at),
        "by": responsavel(nomes, lote.user_id)["name"],
        "created": lote.contagem or {lote.entity: lote.row_count},
        "reverted_at": utc_na_saida(lote.reverted_at), "result": lote.resultado,
        "can_undo": bool(any((lote.contagem or {}).values()) and lote.reverted_at is None
                         and _pode_desfazer(membro, lote.user_id, lote.contagem)),
        "note": None if lote.contagem else SEM_REGISTRO,
    } for lote in lotes]}


@router.get("/import/history/{batch_id}/undo")
def previa_do_desfazer(batch_id: str, db: Session = Depends(get_db),
                       membro: Member = Depends(membro_atual)):
    """Quantos registros saem e quais ficam, com o motivo. Não muda nada."""
    lote = _lote_para_desfazer(db, membro, batch_id, travar=False)
    return _saida_da_analise(historico.analisar(db, lote))


@router.post("/import/history/{batch_id}/undo")
@limiter.limit("10/minute")
def desfazer_importacao(request: Request, batch_id: str, db: Session = Depends(get_db),
                        membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    lote = _lote_para_desfazer(db, membro, batch_id, travar=True)
    analise = historico.desfazer(db, lote)
    if not any(analise["remove"].values()):
        db.rollback()
        raise HTTPException(status_code=409, detail=(
            "Nada para desfazer: tudo o que veio desta planilha já foi alterado, "
            "ligado a outro registro ou excluído."))
    db.commit()
    logger.info("Importação desfeita user=%s lote=%s removidos=%s ficaram=%d", membro.user_id,
                batch_id, {t: len(i) for t, i in analise["remove"].items()}, len(analise["keeps"]))
    return _saida_da_analise(analise)
