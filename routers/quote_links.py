"""Link público do orçamento: enviar, ver, aprovar e recusar."""
import re
import secrets
from typing import Annotated, Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from middleware.auth import _ip_do_cliente
from middleware.limites import limiter
from models.database import Deal, DealEvent, Member, Org, Quote, get_db, utcnow
from routers.deals import membro_atual
from routers.quotes import _completo, _para_mudar
from services.entrada import sem_nulo
from services.notificacoes import avisar
from services.orcamentos import (
    aplicar_situacao, numero_curto, total_da_linha, vencido,
)
from services.paginas import templates

router = APIRouter(tags=["quote_links"])

_CODIGO = re.compile(r"[A-Za-z0-9_-]{40,64}")
_CABECALHOS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
               "X-Robots-Tag": "noindex, nofollow"}
_NAO_ACHOU = "Este orçamento não está disponível."


# ── Equipe: ligar e desligar ─────────────────────────────────────────────────
@router.post("/api/quotes/{quote_id}/link")
def criar_link(quote_id: int, db: Session = Depends(get_db),
               membro: Member = Depends(membro_atual)):
    """Devolve o link que já existe ou cria um e marca o orçamento como enviado."""
    orcamento, negocio = _para_mudar(db, membro, quote_id)
    if not orcamento.public_token:
        if orcamento.status not in ("draft", "sent"):
            raise HTTPException(status_code=409,
                                detail="Volte o orçamento para rascunho antes de enviar.")
        if vencido(orcamento):
            raise HTTPException(status_code=409,
                                detail="A validade já passou. Mude a data antes de enviar.")
        if orcamento.status == "draft":
            aplicar_situacao(db, orcamento, negocio, "sent", False, membro.user_id)
        orcamento.sent_at = orcamento.sent_at or utcnow()
        orcamento.public_token = secrets.token_urlsafe(32)
        db.commit()
    return _completo(db, orcamento, membro)


@router.delete("/api/quotes/{quote_id}/link")
def desligar_link(quote_id: int, db: Session = Depends(get_db),
                  membro: Member = Depends(membro_atual)):
    orcamento, _ = _para_mudar(db, membro, quote_id)
    orcamento.public_token = None
    db.commit()
    return _completo(db, orcamento, membro)


# ── Cliente, sem login ───────────────────────────────────────────────────────
def _achar(db: Session, codigo: str) -> Optional[Quote]:
    """Rascunho, link desligado e código errado são a mesma coisa: nada."""
    if not _CODIGO.fullmatch(codigo):
        return None
    return (db.query(Quote).join(Deal, Deal.id == Quote.deal_id)
            .filter(Quote.public_token == codigo, Quote.status != "draft",
                    Deal.org_id == Quote.org_id).first())


def _avisar_e_registrar(db: Session, o: Quote, negocio: Deal, acao: str, titulo: str,
                        nome: Optional[str] = None) -> None:
    detalhe = {"number": o.number, "action": acao, **({"by": nome} if nome else {})}
    db.add(DealEvent(deal_id=negocio.id, user_id=negocio.owner_id, kind="quote", detail=detalhe))
    avisar(db, o.org_id, negocio.owner_id, f"quote_{acao}", titulo, f"orcamento-{o.id}")


def _dinheiro(centavos: int) -> str:
    inteiro, resto = divmod(centavos, 100)
    return f"R$ {inteiro:,}".replace(",", ".") + f",{resto:02d}"


def _pagina(db: Session, o: Quote) -> dict:
    """Só o que o cliente pode ver: nada de negócio, funil, pessoas ou códigos."""
    itens = [{
        "descricao": i.description,
        "quantidade": f"{numero_curto(i.quantity).replace('.', ',')} {i.unit}",
        "preco": _dinheiro(i.unit_cents),
        "desconto": f"{numero_curto(i.discount_pct).replace('.', ',')}%",
        "total": _dinheiro(total_da_linha(i.quantity, i.unit_cents, i.discount_pct)),
    } for i in o.items]
    desconto = sum(total_da_linha(i.quantity, i.unit_cents, 0) for i in o.items) - o.total_cents
    return {
        "empresa": db.query(Org.name).filter(Org.id == o.org_id).scalar(),
        "numero": o.number,
        "validade": o.valid_until.strftime("%d/%m/%Y") if o.valid_until else None,
        "itens": itens,
        "desconto": _dinheiro(desconto) if desconto > 0 else None,
        "total": _dinheiro(o.total_cents),
        "observacoes": o.notes,
        "situacao": o.status,
        "respondido_por": o.answered_by,
        "vencido": vencido(o),
    }


@router.get("/orcamento/{codigo}", response_class=HTMLResponse)
@limiter.limit("30/minute", key_func=_ip_do_cliente)
def pagina_publica(request: Request, codigo: str, db: Session = Depends(get_db)):
    o = _achar(db, codigo)
    if o is None:
        return templates.TemplateResponse(
            request, "orcamento.html", {"o": None}, status_code=404, headers=_CABECALHOS)
    if o.viewed_at is None and o.status == "sent":
        # O "where" garante um aviso só, mesmo com duas aberturas juntas.
        primeira = db.query(Quote).filter(Quote.id == o.id, Quote.viewed_at.is_(None)).update(
            {Quote.viewed_at: utcnow(), Quote.updated_at: Quote.updated_at},
            synchronize_session=False)
        if primeira:
            _avisar_e_registrar(db, o, o.deal, "viewed",
                                f"O cliente abriu o orçamento nº {o.number}")
        db.commit()
    return templates.TemplateResponse(
        request, "orcamento.html", {"o": _pagina(db, o)}, headers=_CABECALHOS)


class Resposta(BaseModel):
    decision: Literal["approve", "reject"]
    name: Annotated[str, Field(min_length=1, max_length=200), AfterValidator(sem_nulo)]
    note: Annotated[str, Field(max_length=500), AfterValidator(sem_nulo)] = ""


def _exigir_mesmo_site(request: Request) -> None:
    """
    Formulário de outro site não manda JSON sem permissão do navegador, e os
    cabeçalhos abaixo o navegador preenche sozinho: a página não os falsifica.
    """
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        raise HTTPException(status_code=415, detail="Envie pela própria página do orçamento.")
    sitio = request.headers.get("sec-fetch-site")
    origem = request.headers.get("origin")
    if sitio:
        de_fora = sitio != "same-origin"
    else:
        de_fora = origem is not None and urlsplit(origem).netloc != request.headers.get("host")
    if de_fora:
        raise HTTPException(status_code=403, detail="Envie pela própria página do orçamento.")


@router.post("/orcamento/{codigo}/resposta", dependencies=[Depends(_exigir_mesmo_site)])
@limiter.limit("10/minute", key_func=_ip_do_cliente)
def responder(request: Request, codigo: str, body: Resposta, db: Session = Depends(get_db)):
    nome = " ".join(body.name.split())
    observacao = body.note.strip() or None
    if not nome:
        raise HTTPException(status_code=422, detail="Escreva o seu nome.")
    o = _achar(db, codigo)
    if o is None:
        raise HTTPException(status_code=404, detail=_NAO_ACHOU)
    # Mesma ordem de travas do botão interno: organização, negócio, orçamento.
    db.query(Org.id).filter(Org.id == o.org_id).with_for_update(key_share=True).one()
    negocio_id = o.deal_id
    negocio = db.query(Deal).filter(Deal.id == negocio_id).with_for_update().first()
    db.expire_all()
    o = _achar(db, codigo)
    if o is None or negocio is None:
        raise HTTPException(status_code=404, detail=_NAO_ACHOU)
    aprovar = body.decision == "approve"
    if o.status == "sent" and aprovar and vencido(o):
        raise HTTPException(status_code=409,
                            detail="A validade deste orçamento já passou. Peça um novo.")
    # Só uma resposta passa por aqui, mesmo com dois cliques ao mesmo tempo.
    ganhou = db.query(Quote).filter(
        Quote.id == o.id, Quote.public_token == codigo, Quote.status == "sent",
        Quote.answered_at.is_(None),
    ).update({Quote.answered_at: utcnow(), Quote.answered_by: nome,
              Quote.answer_note: observacao}, synchronize_session=False)
    if not ganhou:
        db.rollback()
        raise HTTPException(status_code=409, detail="Este orçamento já foi respondido.")
    db.refresh(o)
    db.refresh(negocio)
    # Como no botão interno: o total vira o valor do negócio, se ele está aberto.
    aplicar_situacao(db, o, negocio, "approved" if aprovar else "rejected",
                     aprovar and negocio.status == "open", negocio.owner_id)
    verbo = "aprovou" if aprovar else "recusou"
    _avisar_e_registrar(db, o, negocio, "approved" if aprovar else "rejected",
                        f"{nome} {verbo} o orçamento nº {o.number}", nome)
    status = o.status
    db.commit()
    return {"status": status}
