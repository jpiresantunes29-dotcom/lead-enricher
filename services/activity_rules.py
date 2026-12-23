"""
Regras automáticas da camada de execução comercial
(docs/PROPOSTA_V3_PROSPECCAO_INTELIGENTE.md §5.2) — o "Power Automate" em Python.

apply_rules() roda ao registrar uma atividade e devolve as atividades
derivadas (follow-ups, reuniões) + mudanças de estágio. Tudo na mesma
transação do chamador — nenhum commit aqui.
"""
from datetime import datetime, timedelta, UTC
from typing import List, Optional

from models.database import Activity, Lead

#: A prospecção termina na reunião; dali em diante quem anda é o negócio.
PROSPECTING_STAGES = ("novo", "contatado", "reuniao_agendada")
#: Do funil antigo. A API ainda aceita; `POST /api/my-work/leads-to-deals` leva para Negócios.
LEGACY_DEAL_STAGES = ("oportunidade", "ganho", "perdido")
PIPELINE_STAGES = PROSPECTING_STAGES + LEGACY_DEAL_STAGES

CALL_OUTCOMES = ("no_answer", "busy", "voicemail", "talked", "meeting_scheduled")
ACTIVITY_TYPES = ("call", "email", "meeting", "note", "task")

_FOLLOW_UP_NOTES = {
    "no_answer": "Refazer contato — não atendeu.",
    "voicemail": "Refazer contato — caiu na caixa postal.",
    "busy": "Refazer contato — ocupado.",
}


def add_business_days(start: datetime, days: int) -> datetime:
    """Soma dias úteis (seg–sex), preservando o horário."""
    current = start
    remaining = days
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:  # 0–4 = seg–sex
            remaining -= 1
    return current


def _avancar(lead: Optional[Lead], estagio: str) -> None:
    """Só anda para a frente: ligação nova não tira a empresa de onde ela já chegou."""
    ordem = PROSPECTING_STAGES.index
    atual = (lead.stage or "novo") if lead else None
    if atual in PROSPECTING_STAGES and ordem(estagio) > ordem(atual):
        lead.stage = estagio


def apply_rules(
    lead: Optional[Lead],
    activity: Activity,
    meeting_at: Optional[datetime] = None,
) -> List[Activity]:
    """
    Aplica as regras automáticas para uma atividade recém-registrada, de uma
    empresa ou de um negócio (aí `lead` é nulo e nenhum estágio muda).
    Retorna a lista de atividades derivadas criadas (para o chamador dar add).
    """
    derived: List[Activity] = []
    now = datetime.now(UTC)

    if activity.type != "call" or not activity.outcome:
        return derived

    outcome = activity.outcome
    dono = {"lead_id": activity.lead_id or (lead.id if lead else None),
            "deal_id": activity.deal_id, "user_id": activity.user_id}

    if outcome == "meeting_scheduled":
        _avancar(lead, "reuniao_agendada")
        nome = (lead.company_name or lead.domain) if lead else activity.deal_title
        derived.append(Activity(
            **dono,
            type="meeting",
            notes=f"Reunião com {nome}" if nome else "Reunião",
            due_at=meeting_at or add_business_days(now, 1),
        ))

    elif outcome == "talked":
        _avancar(lead, "contatado")

    elif outcome in ("no_answer", "voicemail"):
        _avancar(lead, "contatado")
        derived.append(Activity(
            **dono,
            type="task",
            notes=_FOLLOW_UP_NOTES[outcome],
            due_at=add_business_days(now, 2),
        ))

    elif outcome == "busy":
        _avancar(lead, "contatado")
        derived.append(Activity(
            **dono,
            type="task",
            notes=_FOLLOW_UP_NOTES["busy"],
            due_at=add_business_days(now, 1),
        ))

    return derived


def _ics_escape(value: str) -> str:
    """
    Escapa um valor de texto conforme a RFC 5545 §3.3.11.

    Barra invertida, ponto e vírgula e vírgula têm significado no formato, e
    quebra de linha encerra a propriedade: uma nota com Enter no meio partia o
    VEVENT e gerava um convite que o Outlook recusa a abrir.
    """
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def build_ics(activity: Activity, lead: Optional[Lead]) -> str:
    """
    Gera um convite .ics (VCALENDAR) para uma atividade com due_at.
    Funciona com Outlook, Google e Apple Calendar — sem dependência externa.
    """
    start = activity.due_at or datetime.now(UTC)
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    end = start + timedelta(minutes=30)
    stamp = datetime.now(UTC)

    def fmt(dt: datetime) -> str:
        return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

    company = (lead.company_name or lead.domain) if lead else activity.deal_title
    company = company or "lead"
    kind = "Reunião" if activity.type == "meeting" else "Follow-up"
    summary = _ics_escape(f"{kind} — {company}")
    description = _ics_escape(activity.notes or "")

    return "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//LeadEnricher//Prospeccao//PT-BR",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:leadenricher-activity-{activity.id}@leadenricher",
        f"DTSTAMP:{fmt(stamp)}",
        f"DTSTART:{fmt(start)}",
        f"DTEND:{fmt(end)}",
        f"SUMMARY:{summary}",
        f"DESCRIPTION:{description}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])
