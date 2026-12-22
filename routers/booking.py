"""Link de agendamento: páginas da equipe e reserva pública."""
import os
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from middleware.auth import _ip_do_cliente
from middleware.limites import limiter
from models.database import Booking, BookingPage, Member, get_db
from routers.deals import membro_atual, utc_na_saida
from services import agendamento
from services.atividades import ano_razoavel
from services.contatos import Telefone, opcional, validar_email
from services.entrada import sem_nulo, texto
from services.equipe import nome_do_membro
from services.paginas import templates

router = APIRouter(tags=["booking"])

MAXIMO_DE_PAGINAS = 10
NAO_ENCONTRADA = "Página não encontrada."
CODIGO_INVALIDO = "Reserva não encontrada."
SEM_CACHE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}


# ── Entrada ──────────────────────────────────────────────────────────────────
Slug = Annotated[str, Field(max_length=80), AfterValidator(agendamento.validar_slug)]
Titulo = Annotated[str, Field(max_length=120), AfterValidator(texto)]
Descricao = Annotated[Optional[str], Field(max_length=500), opcional(sem_nulo)]
Duracao = Annotated[int, Field(ge=10, le=480)]
Intervalo = Annotated[int, Field(ge=0, le=240)]
Antecedencia = Annotated[int, Field(ge=0, le=720)]
Alcance = Annotated[int, Field(ge=1, le=180)]
Disponibilidade = Annotated[dict[str, list[list[str]]],
                            AfterValidator(agendamento.validar_disponibilidade)]


class PaginaNova(BaseModel):
    slug: Slug
    title: Titulo
    description: Descricao = None
    duration_min: Duracao = 30
    buffer_min: Intervalo = 0
    notice_hours: Antecedencia = 4
    max_days: Alcance = 30
    availability: Disponibilidade = Field(default_factory=dict)
    active: bool = True


class PaginaMudanca(BaseModel):
    slug: Optional[Slug] = None
    title: Optional[Titulo] = None
    description: Descricao = None
    duration_min: Optional[Duracao] = None
    buffer_min: Optional[Intervalo] = None
    notice_hours: Optional[Antecedencia] = None
    max_days: Optional[Alcance] = None
    availability: Optional[Disponibilidade] = None
    active: Optional[bool] = None


class Pedido(BaseModel):
    starts_at: Annotated[AwareDatetime, AfterValidator(ano_razoavel)]
    name: Annotated[str, Field(max_length=120), AfterValidator(texto)]
    email: Annotated[str, Field(max_length=254), AfterValidator(validar_email)]
    phone: Telefone = None
    note: Annotated[Optional[str], Field(max_length=500), opcional(sem_nulo)] = None
    #: Campo-isca: fica escondido na tela, só robô preenche.
    website: str = Field("", max_length=200)


# ── Apoio ────────────────────────────────────────────────────────────────────
def _pagina(db: Session, membro: Member, page_id: int) -> BookingPage:
    pagina = db.query(BookingPage).filter(
        BookingPage.id == page_id, BookingPage.org_id == membro.org_id).first()
    if pagina is None:
        raise HTTPException(status_code=404, detail=NAO_ENCONTRADA)
    if pagina.user_id != membro.user_id:
        raise HTTPException(status_code=403, detail="Cada pessoa cuida das próprias páginas.")
    return pagina


def _saida(p: BookingPage) -> dict:
    return {"id": p.id, "slug": p.slug, "title": p.title, "description": p.description,
            "duration_min": p.duration_min, "buffer_min": p.buffer_min,
            "notice_hours": p.notice_hours, "max_days": p.max_days,
            "availability": p.availability or {}, "active": p.active}


def _gravar_pagina(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Esse endereço já está em uso. Escolha outro.")


def _reserva_por_codigo(db: Session, token: str) -> Optional[Booking]:
    if len(token) > 64:
        return None
    return db.query(Booking).filter(Booking.cancel_token == token).first()


def _site_url(request: Request) -> str:
    return (os.getenv("SITE_URL") or "").strip().rstrip("/") or str(request.base_url).rstrip("/")


# ── Páginas da pessoa ────────────────────────────────────────────────────────
@router.get("/api/booking/pages")
def listar(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    paginas = db.query(BookingPage).filter(
        BookingPage.org_id == membro.org_id, BookingPage.user_id == membro.user_id,
    ).order_by(BookingPage.id).all()
    return {"pages": [_saida(p) for p in paginas], "max": MAXIMO_DE_PAGINAS}


@router.post("/api/booking/pages", status_code=201)
def criar(body: PaginaNova, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    agendamento.travar_membro(db, membro.user_id)
    if db.query(BookingPage.id).filter(
            BookingPage.org_id == membro.org_id,
            BookingPage.user_id == membro.user_id).count() >= MAXIMO_DE_PAGINAS:
        raise HTTPException(status_code=409,
                            detail=f"Você pode ter até {MAXIMO_DE_PAGINAS} páginas.")
    pagina = BookingPage(org_id=membro.org_id, user_id=membro.user_id, **body.model_dump())
    db.add(pagina)
    _gravar_pagina(db)
    return _saida(pagina)


@router.patch("/api/booking/pages/{page_id}")
def mudar(page_id: int, body: PaginaMudanca, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    pagina = _pagina(db, membro, page_id)
    for campo, valor in body.model_dump(exclude_unset=True).items():
        if valor is not None or campo == "description":
            setattr(pagina, campo, valor)
    _gravar_pagina(db)
    return _saida(pagina)


@router.delete("/api/booking/pages/{page_id}", status_code=204)
def excluir(page_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    pagina = _pagina(db, membro, page_id)
    if db.query(Booking.id).filter(
            Booking.page_id == pagina.id, Booking.status == "confirmed",
            Booking.ends_at > agendamento.agora()).first():
        raise HTTPException(status_code=409, detail="Há reuniões marcadas. Cancele-as ou só "
                            "desligue a página.")
    db.query(Booking).filter(Booking.page_id == pagina.id).delete(synchronize_session=False)
    db.delete(pagina)
    db.commit()
    return Response(status_code=204)


# ── Reservas da pessoa ───────────────────────────────────────────────────────
@router.get("/api/booking/reservations")
def proximas(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    linhas = (db.query(Booking, BookingPage.title)
              .join(BookingPage, BookingPage.id == Booking.page_id)
              .filter(Booking.org_id == membro.org_id, Booking.user_id == membro.user_id,
                      Booking.status == "confirmed", Booking.ends_at > agendamento.agora())
              .order_by(Booking.starts_at, Booking.id).limit(100).all())
    return {"reservations": [
        {"id": r.id, "page": titulo, "name": r.name, "email": r.email, "phone": r.phone,
         "note": r.note, "contact_id": r.contact_id,
         "starts_at": utc_na_saida(r.starts_at), "ends_at": utc_na_saida(r.ends_at)}
        for r, titulo in linhas]}


@router.post("/api/booking/reservations/{booking_id}/cancel")
def cancelar_da_equipe(booking_id: int, db: Session = Depends(get_db),
                       membro: Member = Depends(membro_atual)):
    reserva = db.query(Booking).filter(
        Booking.id == booking_id, Booking.org_id == membro.org_id).first()
    if reserva is None:
        raise HTTPException(status_code=404, detail=CODIGO_INVALIDO)
    if reserva.user_id != membro.user_id:
        raise HTTPException(status_code=403, detail="Só quem recebe a reunião pode cancelar.")
    avisado = False
    if agendamento.cancelar(db, reserva, pelo_cliente=False):
        titulo = db.get(BookingPage, reserva.page_id).title
        avisado = agendamento.email_de_cancelamento(reserva, titulo)
    return {"ok": True, "email_sent": avisado}


# ── Público, sem login ───────────────────────────────────────────────────────
@router.get("/agendar/{slug}", response_class=HTMLResponse)
@limiter.limit("60/minute", key_func=_ip_do_cliente)
def pagina_publica(request: Request, slug: str, db: Session = Depends(get_db)):
    achado = agendamento.pagina_no_ar(db, slug.lower()) if len(slug) <= 60 else None
    contexto = {"pagina": None}
    if achado:
        pagina, membro = achado
        contexto = {"pagina": pagina, "pessoa": nome_do_membro(membro)}
    return templates.TemplateResponse(request, "agendar.html", contexto,
                                      status_code=200 if achado else 404, headers=SEM_CACHE)


@router.get("/api/public/agendar/{slug}/horarios")
@limiter.limit("30/minute", key_func=_ip_do_cliente)
def horarios(request: Request, slug: str, db: Session = Depends(get_db)):
    achado = agendamento.pagina_no_ar(db, slug.lower()) if len(slug) <= 60 else None
    if achado is None:
        raise HTTPException(status_code=404, detail=NAO_ENCONTRADA)
    return {"timezone": "America/Sao_Paulo",
            "slots": agendamento.horarios_livres(db, achado[0])}


@router.post("/api/public/agendar/{slug}", status_code=201)
@limiter.limit("5/minute;20/hour", key_func=_ip_do_cliente)
def reservar(request: Request, slug: str, body: Pedido, db: Session = Depends(get_db)):
    if len(slug) > 60:
        raise HTTPException(status_code=404, detail=NAO_ENCONTRADA)
    if body.website:
        # Robô recebe um "deu certo" sem nada gravado.
        return {"ok": True, "starts_at": body.starts_at, "cancel_url": None, "email_sent": False}
    reserva, pagina, bloqueado = agendamento.reservar(
        db, slug.lower(), body.starts_at, body.name, body.email, body.phone, body.note)
    caminho = f"/agendar/cancelar/{reserva.cancel_token}"
    enviado = False if bloqueado else agendamento.email_de_confirmacao(
        db, reserva, pagina, _site_url(request) + caminho)
    return {"ok": True, "starts_at": utc_na_saida(reserva.starts_at), "cancel_url": caminho,
            "email_sent": enviado}


@router.get("/agendar/cancelar/{token}", response_class=HTMLResponse)
@limiter.limit("30/minute", key_func=_ip_do_cliente)
def pagina_de_cancelamento(request: Request, token: str, db: Session = Depends(get_db)):
    """Só mostra: abrir o link (antivírus de e-mail abre) não cancela nada."""
    reserva = _reserva_por_codigo(db, token)
    contexto = {"reserva": None}
    if reserva:
        membro = db.get(Member, reserva.user_id)
        contexto = {
            "reserva": reserva, "token": token,
            "titulo": db.get(BookingPage, reserva.page_id).title,
            "pessoa": nome_do_membro(membro) if membro else "",
            "quando": agendamento.quando(reserva.starts_at),
            "inicio": agendamento.em_utc(reserva.starts_at).isoformat(),
            "passada": agendamento.em_utc(reserva.ends_at) <= agendamento.agora(),
        }
    return templates.TemplateResponse(request, "agendar-cancelar.html", contexto,
                                      status_code=200 if reserva else 404, headers=SEM_CACHE)


@router.post("/api/public/agendamentos/{token}/cancelar")
@limiter.limit("10/minute", key_func=_ip_do_cliente)
def cancelar_publico(request: Request, token: str, db: Session = Depends(get_db)):
    reserva = _reserva_por_codigo(db, token)
    if reserva is None:
        raise HTTPException(status_code=404, detail=CODIGO_INVALIDO)
    agendamento.cancelar(db, reserva, pelo_cliente=True)
    return {"ok": True}


@router.get("/agendar/cancelar/{token}/convite.ics")
@limiter.limit("30/minute", key_func=_ip_do_cliente)
def convite(request: Request, token: str, db: Session = Depends(get_db)):
    reserva = _reserva_por_codigo(db, token)
    if reserva is None or reserva.status != "confirmed":
        raise HTTPException(status_code=404, detail=CODIGO_INVALIDO)
    titulo = db.get(BookingPage, reserva.page_id).title
    return Response(
        content=agendamento.convite_ics(reserva, titulo),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="reuniao.ics"', **SEM_CACHE})
