"""
Link de agendamento: regra dos horários livres e da reserva.

A disponibilidade é escrita no horário de Brasília; o banco guarda UTC.
"""
import logging
import re
import secrets
from datetime import UTC, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import (
    Activity, Booking, BookingPage, Contact, Lead, Member, utcnow,
)
from services import mailer
from services.activity_rules import _ics_escape
from services.atividades import sem_negocio_encerrado
from services.contatos import esta_bloqueado
from services.empresas import visiveis
from services.equipe import nome_do_membro
from services.notificacoes import avisar

logger = logging.getLogger(__name__)

FUSO = ZoneInfo("America/Sao_Paulo")
#: Atividade não tem duração própria; vale a mesma do convite .ics do CRM.
DURACAO_DA_ATIVIDADE = timedelta(minutes=30)
MAXIMO_DE_PERIODOS = 6
RESERVAS_FUTURAS_POR_EMAIL = 3
OCUPADO = "Esse horário acabou de ser ocupado. Escolha outro."

_SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_HORA = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


def agora() -> datetime:
    return utcnow()


def em_utc(data: datetime) -> datetime:
    """O SQLite devolve sem fuso; no banco é sempre UTC."""
    return data.replace(tzinfo=UTC) if data.tzinfo is None else data.astimezone(UTC)


def quando(data: datetime) -> str:
    return em_utc(data).astimezone(FUSO).strftime("%d/%m/%Y às %H:%M")


# ── Entrada ──────────────────────────────────────────────────────────────────
def validar_slug(valor: str) -> str:
    slug = valor.strip().lower()
    if not (3 <= len(slug) <= 60 and _SLUG.fullmatch(slug)):
        raise ValueError("use de 3 a 60 letras sem acento, números e hífens")
    return slug


def _minutos(hora, fim: bool = False) -> int:
    if fim and hora == "24:00":
        return 24 * 60
    if not isinstance(hora, str) or not _HORA.fullmatch(hora):
        raise ValueError("horário inválido")
    return int(hora[:2]) * 60 + int(hora[3:])


def validar_disponibilidade(valor: dict) -> dict:
    """{"0": [["09:00", "12:00"]]} com 0 = segunda. Devolve ordenado, sem dia vazio."""
    limpo = {}
    for dia, periodos in valor.items():
        if dia not in ("0", "1", "2", "3", "4", "5", "6"):
            raise ValueError("dia da semana inválido")
        if len(periodos) > MAXIMO_DE_PERIODOS:
            raise ValueError(f"use no máximo {MAXIMO_DE_PERIODOS} períodos por dia")
        faixas = []
        for periodo in periodos:
            if len(periodo) != 2:
                raise ValueError("cada período tem início e fim")
            inicio, fim = _minutos(periodo[0]), _minutos(periodo[1], fim=True)
            if fim <= inicio:
                raise ValueError("o fim do período precisa ser depois do início")
            faixas.append((inicio, fim, list(periodo)))
        faixas.sort()
        if any(b[0] < a[1] for a, b in zip(faixas, faixas[1:])):
            raise ValueError("há períodos sobrepostos no mesmo dia")
        if faixas:
            limpo[dia] = [f[2] for f in faixas]
    return limpo


# ── Horários livres ──────────────────────────────────────────────────────────
def ocupados(db: Session, user_id: str, inicio: datetime, fim: datetime) -> list:
    """Reservas confirmadas e reuniões ou ligações em aberto da pessoa no intervalo."""
    reservas = db.query(Booking.starts_at, Booking.ends_at, Booking.activity_id).filter(
        Booking.user_id == user_id, Booking.status == "confirmed",
        Booking.starts_at < fim, Booking.ends_at > inicio).all()
    faixas = [(em_utc(r.starts_at), em_utc(r.ends_at)) for r in reservas]
    #: A atividade criada pela reserva já conta com a duração da reserva. Se
    #: alguém a remarcar em Atividades, o horário novo também fica ocupado.
    das_reservas = {(r.activity_id, em_utc(r.starts_at)) for r in reservas}
    atividades = sem_negocio_encerrado(db.query(Activity.id, Activity.due_at)).filter(
        Activity.user_id == user_id, Activity.type.in_(("meeting", "call")),
        Activity.completed_at.is_(None), Activity.due_at < fim,
        Activity.due_at > inicio - DURACAO_DA_ATIVIDADE).all()
    for a in atividades:
        comeco = em_utc(a.due_at)
        if (a.id, comeco) not in das_reservas:
            faixas.append((comeco, comeco + DURACAO_DA_ATIVIDADE))
    return faixas


def horarios_livres(db: Session, pagina: BookingPage) -> list:
    """Inícios livres, em UTC, respeitando antecedência, alcance e intervalo."""
    momento = agora()
    minimo = momento + timedelta(hours=pagina.notice_hours)
    hoje = momento.astimezone(FUSO).date()
    duracao = timedelta(minutes=pagina.duration_min)
    folga = timedelta(minutes=pagina.buffer_min)
    limite = datetime.combine(hoje + timedelta(days=pagina.max_days + 1), time(), tzinfo=FUSO)
    cheio = ocupados(db, pagina.user_id, momento - folga, limite.astimezone(UTC) + folga)
    livres = []
    for n in range(pagina.max_days + 1):
        dia = hoje + timedelta(days=n)
        meia_noite = datetime.combine(dia, time(), tzinfo=FUSO)
        for inicio, fim in (pagina.availability or {}).get(str(dia.weekday()), []):
            minuto, ultimo = _minutos(inicio), _minutos(fim, fim=True)
            while minuto + pagina.duration_min <= ultimo:
                comeco = (meia_noite + timedelta(minutes=minuto)).astimezone(UTC)
                termino = comeco + duracao
                if comeco >= minimo and not any(
                        comeco < b + folga and termino + folga > a for a, b in cheio):
                    livres.append(comeco)
                minuto += pagina.duration_min + pagina.buffer_min
    return livres


# ── Reserva ──────────────────────────────────────────────────────────────────
def travar_membro(db: Session, user_id: str) -> None:
    """Enfileira as reservas da mesma pessoa: a segunda já enxerga a primeira."""
    db.query(Member.user_id).filter(Member.user_id == user_id).with_for_update(key_share=True).first()


def pagina_no_ar(db: Session, slug: str) -> Optional[tuple]:
    """(página, membro) só se a página está ligada e a pessoa segue ativa na equipe."""
    return (db.query(BookingPage, Member)
            .join(Member, (Member.user_id == BookingPage.user_id)
                  & (Member.org_id == BookingPage.org_id))
            .filter(BookingPage.slug == slug, BookingPage.active.is_(True),
                    Member.active.is_(True))
            .first())


def _contato(db: Session, pagina: BookingPage, nome: str, email: str,
             telefone: Optional[str]) -> tuple:
    """
    Liga a reserva ao contato de mesmo e-mail, sem alterar o que já está
    cadastrado. Quem pediu para não ser contatado não vira contato novo.
    Devolve (contato, bloqueado).
    """
    contato = db.query(Contact).filter(
        Contact.org_id == pagina.org_id, func.lower(Contact.email) == email,
    ).order_by(Contact.id).first()
    bloqueado = esta_bloqueado(db, email, telefone) or bool(contato and contato.opted_out_at)
    if contato is None and not bloqueado:
        contato = Contact(org_id=pagina.org_id, owner_id=pagina.user_id, name=nome,
                          email=email, phone_e164=telefone, source="agendamento")
        db.add(contato)
        db.flush()
    return contato, bloqueado


def reservar(db: Session, slug: str, inicio: datetime, nome: str, email: str,
             telefone: Optional[str], observacao: Optional[str]) -> tuple:
    """Grava reserva, atividade, contato e aviso. Devolve (reserva, página, bloqueado)."""
    achado = pagina_no_ar(db, slug)
    if achado is None:
        raise HTTPException(status_code=404, detail="Página não encontrada.")
    travar_membro(db, achado[1].user_id)
    # Na espera da trava a página pode ter sido desligada ou a pessoa desativada.
    db.expire_all()
    achado = pagina_no_ar(db, slug)
    if achado is None:
        raise HTTPException(status_code=404, detail="Página não encontrada.")
    pagina = achado[0]

    futuras = db.query(func.count(Booking.id)).filter(
        Booking.page_id == pagina.id, Booking.email == email, Booking.status == "confirmed",
        Booking.ends_at > agora()).scalar()
    if futuras >= RESERVAS_FUTURAS_POR_EMAIL:
        raise HTTPException(status_code=409, detail="Você já tem o máximo de horários marcados "
                            "aqui. Cancele um para marcar outro.")
    inicio = em_utc(inicio)
    if inicio not in horarios_livres(db, pagina):
        raise HTTPException(status_code=409, detail=OCUPADO)

    try:
        contato, bloqueado = _contato(db, pagina, nome, email, telefone)
        lead_id = None
        if contato is not None and contato.lead_id:
            lead_id = db.query(Lead.id).filter(
                Lead.id == contato.lead_id, visiveis(pagina.user_id)).scalar()
        notas = [f"Reunião marcada pelo link: {pagina.title}",
                 f"Com: {nome} ({email}{', ' + telefone if telefone else ''})",
                 f"Observação: {observacao}" if observacao else "",
                 "Esta pessoa pediu para não ser contatada: trate só desta reunião."
                 if bloqueado else ""]
        atividade = Activity(user_id=pagina.user_id, type="meeting", due_at=inicio,
                             lead_id=lead_id, notes="\n".join(n for n in notas if n))
        db.add(atividade)
        db.flush()
        reserva = Booking(
            org_id=pagina.org_id, page_id=pagina.id, user_id=pagina.user_id,
            contact_id=contato.id if contato else None, activity_id=atividade.id,
            name=nome, email=email, phone=telefone, note=observacao, starts_at=inicio,
            ends_at=inicio + timedelta(minutes=pagina.duration_min),
            cancel_token=secrets.token_urlsafe(32))
        db.add(reserva)
        avisar(db, pagina.org_id, pagina.user_id, "booking_new",
               f"Reunião marcada por {nome} em {quando(inicio)}", "agendamento")
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=OCUPADO)
    return reserva, pagina, bloqueado


def cancelar(db: Session, reserva: Booking, pelo_cliente: bool) -> bool:
    """Devolve False se já estava cancelada. Faz o commit."""
    travar_membro(db, reserva.user_id)
    db.refresh(reserva)
    if reserva.status == "cancelled":
        db.rollback()
        return False
    if em_utc(reserva.ends_at) <= agora():
        raise HTTPException(status_code=409, detail="Essa reunião já passou.")
    reserva.status = "cancelled"
    if reserva.activity_id:
        atividade = db.get(Activity, reserva.activity_id)
        if atividade is not None and atividade.completed_at is None:
            reserva.activity_id = None
            db.flush()
            db.delete(atividade)
    if pelo_cliente:
        avisar(db, reserva.org_id, reserva.user_id, "booking_cancelled",
               f"{reserva.name} cancelou a reunião de {quando(reserva.starts_at)}",
               "agendamento")
    db.commit()
    return True


# ── Convite e e-mail ─────────────────────────────────────────────────────────
def convite_ics(reserva: Booking, titulo: str) -> str:
    def formato(data: datetime) -> str:
        return em_utc(data).strftime("%Y%m%dT%H%M%SZ")

    return "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//LeadEnricher//Agendamento//PT-BR",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:leadenricher-booking-{reserva.id}@leadenricher",
        f"DTSTAMP:{formato(agora())}",
        f"DTSTART:{formato(reserva.starts_at)}",
        f"DTEND:{formato(reserva.ends_at)}",
        f"SUMMARY:{_ics_escape(titulo)}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])


def _enviar_email(para: str, assunto: str, texto: str) -> bool:
    """Só envia com o provedor configurado; falha nunca derruba a reserva."""
    if not mailer.is_configured():
        return False
    try:
        return bool(mailer.send(para, assunto, texto))
    except Exception:  # noqa: BLE001
        logger.warning("Falha ao enviar e-mail de agendamento", exc_info=True)
        return False


def email_de_confirmacao(db: Session, reserva: Booking, pagina: BookingPage, link: str) -> bool:
    """Não leva nome nem observação: são texto de quem preencheu o formulário público."""
    membro = db.get(Member, pagina.user_id)
    return _enviar_email(
        reserva.email, f"Reunião confirmada: {pagina.title}",
        f"Sua reunião com {nome_do_membro(membro)} está marcada para "
        f"{quando(reserva.starts_at)} (horário de Brasília).\n\n"
        f"Para cancelar ou baixar o convite, acesse:\n{link}\n")


def email_de_cancelamento(reserva: Booking, titulo: str) -> bool:
    if reserva.contact_id is None:
        return False
    return _enviar_email(
        reserva.email, f"Reunião cancelada: {titulo}",
        f"A reunião de {quando(reserva.starts_at)} (horário de Brasília) foi cancelada.\n")
