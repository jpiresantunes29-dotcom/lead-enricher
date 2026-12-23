"""Arquivos anexados ao negócio. O conteúdo fica no banco e só sai no download."""
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Path, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import Deal, DealFile, Member, get_db
from routers.deals import (
    _negocio, _pode_editar, _registrar, membro_atual, nomes_da_equipe, responsavel,
    travar_organizacao, utc_na_saida,
)
from services.arquivos_do_negocio import (
    LIMITE_DA_ORGANIZACAO, LIMITE_POR_NEGOCIO, TAMANHO_MAXIMO, ArquivoRecusado,
    cabecalho_de_anexo, conferir,
)

router = APIRouter(prefix="/api/deals/{deal_id}/files", tags=["deal_files"])

Id = Annotated[int, Path(ge=1, le=2 ** 31 - 1)]


def _saida(arquivo: DealFile, nomes: dict) -> dict:
    return {"id": arquivo.id, "name": arquivo.name, "mime": arquivo.mime, "size": arquivo.size,
            "created_at": utc_na_saida(arquivo.created_at),
            "author": responsavel(nomes, arquivo.user_id)}


def _arquivo(db: Session, deal_id: int, file_id: int) -> DealFile:
    arquivo = db.query(DealFile).filter(
        DealFile.id == file_id, DealFile.deal_id == deal_id).first()
    if arquivo is None:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    return arquivo


@router.get("")
def listar(deal_id: Id, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id)
    arquivos = (db.query(DealFile).filter(DealFile.deal_id == negocio.id)
                .order_by(DealFile.id.desc()).all())
    nomes = nomes_da_equipe(db, membro.org_id)
    return {"files": [_saida(a, nomes) for a in arquivos],
            "can_edit": _pode_editar(membro, negocio),
            "max_files": LIMITE_POR_NEGOCIO, "max_bytes": TAMANHO_MAXIMO}


@router.post("", status_code=201)
@limiter.limit("30/minute")
def enviar(request: Request, deal_id: Id, file: UploadFile = File(...),
           db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    _negocio(db, membro, deal_id)
    # Um byte além do limite basta para recusar sem carregar o resto.
    conteudo = file.file.read(TAMANHO_MAXIMO + 1)
    try:
        nome, tipo = conferir(file.filename, conteudo)
    except ArquivoRecusado as erro:
        raise HTTPException(status_code=422, detail=str(erro))

    # A trava enfileira envios simultâneos: cada um conta o que o anterior gravou.
    travar_organizacao(db, membro)
    negocio = _negocio(db, membro, deal_id, editar=True)
    if (db.query(DealFile.id).filter(DealFile.deal_id == negocio.id).count()
            >= LIMITE_POR_NEGOCIO):
        raise HTTPException(status_code=409, detail=(
            f"Este negócio já tem {LIMITE_POR_NEGOCIO} arquivos. Exclua algum para enviar outro."))
    usado = (db.query(func.coalesce(func.sum(DealFile.size), 0))
             .join(Deal, Deal.id == DealFile.deal_id)
             .filter(Deal.org_id == membro.org_id).scalar())
    if usado + len(conteudo) > LIMITE_DA_ORGANIZACAO:
        raise HTTPException(status_code=409, detail=(
            "O espaço para arquivos da sua equipe acabou. Exclua os que não usam mais."))
    arquivo = DealFile(org_id=membro.org_id, deal_id=negocio.id, user_id=membro.user_id,
                       name=nome, mime=tipo, size=len(conteudo), content=conteudo)
    db.add(arquivo)
    db.flush()
    _registrar(db, negocio, membro, "file", action="added", name=nome, file_id=arquivo.id)
    db.commit()
    return _saida(arquivo, nomes_da_equipe(db, membro.org_id))


@router.get("/{file_id}/download")
@limiter.limit("60/minute")
def baixar(request: Request, deal_id: Id, file_id: Id, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    arquivo = _arquivo(db, _negocio(db, membro, deal_id).id, file_id)
    return Response(content=bytes(arquivo.content), media_type=arquivo.mime, headers={
        "Content-Disposition": cabecalho_de_anexo(arquivo.name),
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
        "Content-Security-Policy": "default-src 'none'; sandbox"})


@router.delete("/{file_id}", status_code=204)
def excluir(deal_id: Id, file_id: Id, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id, editar=True)
    arquivo = _arquivo(db, negocio.id, file_id)
    _registrar(db, negocio, membro, "file", action="removed", name=arquivo.name)
    db.delete(arquivo)
    db.commit()
