"""
Pedidos do titular dos dados (LGPD): cópia do que a organização guarda sobre
uma pessoa e anonimização.

Conversa de WhatsApp de colega não entra em nenhum dos dois: nem o administrador
vê o que está no número de outra pessoa.
"""
import re
from typing import Callable, List, Optional

from sqlalchemy import String, cast, func, or_
from sqlalchemy.orm import Session

from models.database import (
    STOPPED, Activity, AuditLog, Booking, Contact, ContactConsent, Conversation, ConversationNote,
    CreditEntry, Deal, DealEvent, DecisionMaker, EmailMessage, FormSubmission, Lead, Member, Quote,
    WaContact, WaMessage, contact_tags, utcnow,
)
from services.campos import campos_da_organizacao, texto_do_valor
from services.consentimentos import configuracao
from services.contatos import nome_comparavel
from services.conversas_da_equipe import visiveis as conversas_visiveis
from services.etiquetas import soltar_todas
from services.people import optout

ANONIMO = "Pessoa anonimizada"
RETIRADO = "[dado retirado]"
LIMITE = 1000


# ── Onde a pessoa aparece ────────────────────────────────────────────────────
def _da_pessoa(modelo, contato: Contact, *emails, fones=()):
    condicoes = [modelo.contact_id == contato.id]
    if contato.email:
        condicoes += [func.lower(coluna) == contato.email for coluna in emails]
    if contato.phone_e164:
        condicoes += [coluna == contato.phone_e164 for coluna in fones]
    return (modelo.org_id == contato.org_id) & or_(*condicoes)


def _consultas(db: Session, membro: Member, contato: Contact) -> dict:
    conversas = db.query(Conversation).filter(
        conversas_visiveis(db, membro.user_id), Conversation.phone_e164 == contato.phone_e164)
    return {
        "deals": db.query(Deal).filter(
            Deal.org_id == contato.org_id, Deal.contact_id == contato.id),
        "bookings": db.query(Booking).filter(
            _da_pessoa(Booking, contato, Booking.email, fones=(Booking.phone,))),
        "form_submissions": db.query(FormSubmission).filter(
            FormSubmission.org_id == contato.org_id, FormSubmission.contact_id == contato.id),
        "emails": db.query(EmailMessage).filter(_da_pessoa(
            EmailMessage, contato, EmailMessage.from_address, EmailMessage.to_address)),
        "conversations": conversas,
    }


def _entre_quem_decide(db: Session, contato: Contact) -> List[DecisionMaker]:
    """A mesma pessoa na lista de quem decide, nas empresas da organização."""
    condicoes = [DecisionMaker.lead_id == contato.lead_id]
    if contato.email:
        condicoes.append(cast(DecisionMaker.probable_emails, String).contains(
            contato.email, autoescape=True))
    if contato.phone_e164:
        condicoes.append(DecisionMaker.phone.isnot(None))
    candidatas = (db.query(DecisionMaker).join(Lead, Lead.id == DecisionMaker.lead_id)
                  .filter(Lead.org_id == contato.org_id, or_(*condicoes)).all())
    fone = re.sub(r"\D", "", contato.phone_e164 or "").removeprefix("55")

    def mesma(p: DecisionMaker) -> bool:
        digitos = re.sub(r"\D", "", p.phone or "").removeprefix("55")
        emails = {str(e.get("email", "")).lower() for e in p.probable_emails or []
                  if isinstance(e, dict)}
        return bool((fone and digitos == fone) or (contato.email and contato.email in emails)
                    or (contato.lead_id and p.lead_id == contato.lead_id
                        and nome_comparavel(p.name) == nome_comparavel(contato.name)))
    return [p for p in candidatas if mesma(p)]


# ── Cópia dos dados ──────────────────────────────────────────────────────────
def _quando(data) -> Optional[str]:
    return data.isoformat() if data else None


def exportar(db: Session, membro: Member, contato: Contact) -> dict:
    consultas = _consultas(db, membro, contato)
    config = configuracao(db, contato.org_id)
    ultimos = {nome: consulta.order_by(consulta.column_descriptions[0]["entity"].id.desc())
               .limit(LIMITE).all() for nome, consulta in consultas.items()}
    registros = db.query(ContactConsent).filter(ContactConsent.contact_id == contato.id)
    return {
        "gerado_em": utcnow().isoformat(),
        "finalidade": config["purpose"],
        "responsavel_pelos_dados": {"nome": config["officer_name"],
                                    "email": config["officer_email"]},
        "pessoa": {
            "nome": contato.name, "email": contato.email, "telefone": contato.phone_e164,
            "cpf": contato.cpf, "cargo": contato.job_title, "origem": contato.source,
            "base_legal": {"consent": "Consentimento"}.get(
                contato.legal_basis, "Interesse legítimo"),
            "empresa": (contato.lead.company_name or contato.lead.domain) if contato.lead else None,
            "nao_quer_contato_desde": _quando(contato.opted_out_at),
            "cadastrado_em": _quando(contato.created_at),
            "alterado_em": _quando(contato.updated_at),
            "etiquetas": [t.name for t in contato.tags],
            "outros_campos": {
                f.label: texto_do_valor(f, contato.custom[str(f.id)])
                for f in campos_da_organizacao(db, contato.org_id, "contact")
                if str(f.id) in (contato.custom or {})}},
        "permissoes_de_contato": [{
            "canal": c.channel, "autorizado": c.status == "in", "origem": c.source,
            "observacao": c.note, "registrado_em": _quando(c.updated_at)} for c in registros],
        "negocios": [{"titulo": n.title, "valor_em_centavos": n.value_cents, "situacao": n.status,
                      "criado_em": _quando(n.created_at)} for n in ultimos["deals"]],
        "agendamentos": [{"nome": b.name, "email": b.email, "telefone": b.phone,
                          "observacao": b.note, "inicio": _quando(b.starts_at),
                          "situacao": b.status} for b in ultimos["bookings"]],
        "formularios": [{"respostas": f.data, "campanha": f.utm,
                         "enviado_em": _quando(f.created_at)}
                        for f in ultimos["form_submissions"]],
        # A caixa é de cada um: o texto só sai para o dono dela.
        "emails": [{"de": e.from_address, "para": e.to_address, "assunto": e.subject,
                    "enviado_em": _quando(e.sent_at),
                    **({"texto": e.body} if e.user_id == membro.user_id else {})}
                   for e in ultimos["emails"]],
        "whatsapp": [{"direcao": "recebida" if m.direction == "in" else "enviada",
                      "texto": m.body, "em": _quando(m.created_at)}
                     for m in db.query(WaMessage).filter(WaMessage.conversation_id.in_(
                         [c.id for c in ultimos["conversations"]]))
                     .order_by(WaMessage.id.desc()).limit(LIMITE)],
        "quem_decide": [{"nome": p.name, "cargo": p.title_found, "linkedin": p.linkedin_url,
                         "telefone": p.phone, "emails": p.probable_emails, "origem": p.source}
                        for p in _entre_quem_decide(db, contato)],
    }


# ── Anonimização ─────────────────────────────────────────────────────────────
def ja_anonimizado(contato: Contact) -> bool:
    return (contato.name == ANONIMO and not contato.email and not contato.phone_e164
            and not contato.cpf)


def previa(db: Session, membro: Member, contato: Contact) -> dict:
    """O que será trocado, para a pessoa conferir antes de confirmar."""
    contagens = {nome: consulta.count()
                 for nome, consulta in _consultas(db, membro, contato).items()}
    return {"id": contato.id, "name": contato.name, "already": ja_anonimizado(contato),
            "counts": {**contagens, "decision_makers": len(_entre_quem_decide(db, contato))}}


def _apagador(contato: Contact) -> Callable:
    """Função que tira nome, e-mail, telefone e CPF de um texto ou de um JSON."""
    def numero(digitos: str) -> str:
        return r"[\s().\-/]*".join(digitos)

    partes = [rf"(?<!\w){re.escape(contato.name)}(?!\w)"]
    if contato.email:
        partes.append(re.escape(contato.email))
    if contato.phone_e164:
        fone = re.sub(r"\D", "", contato.phone_e164)
        nacional = fone.removeprefix("55") if len(fone) > 11 else fone
        partes.append(rf"(?<!\d)(?:\+?\s*55[\s().\-/]*)?\(?0?{numero(nacional)}(?!\d)")
    if contato.cpf:
        partes.append(rf"(?<!\d){numero(contato.cpf)}(?!\d)")
    padrao = re.compile("|".join(partes), re.IGNORECASE)

    def limpar(valor):
        if isinstance(valor, str):
            return padrao.sub(RETIRADO, valor)
        if isinstance(valor, list):
            return [limpar(v) for v in valor]
        if isinstance(valor, dict):
            return {k: limpar(v) for k, v in valor.items()}
        return valor
    return limpar


def _limpar_campos(registro, limpar: Callable, *campos: str) -> None:
    for campo in campos:
        antes = getattr(registro, campo)
        depois = limpar(antes)
        if depois != antes:
            limite = getattr(registro.__table__.c[campo].type, "length", None)
            setattr(registro, campo, depois[:limite] if limite else depois)


def anonimizar(db: Session, membro: Member, contato: Contact) -> dict:
    """
    Troca os dados da pessoa e mantém os negócios, com valor e histórico. Quem
    chama já travou a pessoa. Não commita.
    """
    feito = previa(db, membro, contato)["counts"]
    limpar, consultas = _apagador(contato), _consultas(db, membro, contato)

    negocios = consultas["deals"].all()
    ids = [n.id for n in negocios]
    for negocio in negocios:
        _limpar_campos(negocio, limpar, "title", "lost_reason", "custom")
    for modelo, campos in ((DealEvent, ("detail",)), (Activity, ("notes",)),
                           (Quote, ("notes", "answer_note"))):
        for registro in db.query(modelo).filter(modelo.deal_id.in_(ids)):
            _limpar_campos(registro, limpar, *campos)
    db.query(Quote).filter(Quote.deal_id.in_(ids), Quote.answered_by.isnot(None)).update(
        {Quote.answered_by: ANONIMO}, synchronize_session=False)

    for agendamento in consultas["bookings"]:
        if agendamento.activity_id:
            atividade = db.get(Activity, agendamento.activity_id)
            if atividade:
                _limpar_campos(atividade, limpar, "notes")
        agendamento.name, agendamento.email = ANONIMO, ""
        agendamento.phone = agendamento.note = None
    for envio in consultas["form_submissions"]:
        envio.data, envio.utm = {"name": ANONIMO}, {}
    for email in consultas["emails"]:
        email.subject = email.body = None
        for campo in ("from_address", "to_address"):
            if (getattr(email, campo) or "").lower() == contato.email or (
                    campo == ("from_address" if email.direction == "in" else "to_address")):
                setattr(email, campo, "")
    for conversa in consultas["conversations"]:
        conversa.contact_name, conversa.last_message_body = ANONIMO, None
        conversa.phone_e164, conversa.ai_status = f"anonimo-{conversa.id}", STOPPED
        db.query(WaMessage).filter(WaMessage.conversation_id == conversa.id).update(
            {WaMessage.body: None}, synchronize_session=False)
        for modelo, campo in ((ConversationNote, "body"), (AuditLog, "detalhe")):
            for registro in db.query(modelo).filter(modelo.conversation_id == conversa.id):
                _limpar_campos(registro, limpar, campo)
    if contato.phone_e164:
        db.query(WaContact).filter(
            WaContact.user_id == membro.user_id, WaContact.phone_e164 == contato.phone_e164
        ).delete(synchronize_session=False)

    pessoas = [p.id for p in _entre_quem_decide(db, contato)]
    for modelo in (Activity, Conversation):
        db.query(modelo).filter(modelo.decision_maker_id.in_(pessoas)).update(
            {modelo.decision_maker_id: None}, synchronize_session=False)
    db.query(DecisionMaker).filter(DecisionMaker.id.in_(pessoas)).delete(synchronize_session=False)
    db.query(CreditEntry).filter(
        CreditEntry.org_id == contato.org_id, CreditEntry.contact_id == contato.id
    ).update({CreditEntry.description: ANONIMO}, synchronize_session=False)
    db.query(ContactConsent).filter(ContactConsent.contact_id == contato.id).delete(
        synchronize_session=False)
    soltar_todas(db, contact_tags, [contato.id])

    if contato.email:
        optout.sair_da_organizacao(db, contato.org_id, contato.email)
    if contato.phone_e164:
        # A recusa registrada some com o cadastro, mas o número segue nas conversas dos colegas.
        optout.sair_da_organizacao(db, contato.org_id, contato.phone_e164, "phone")
    contato.name = ANONIMO
    contato.email = contato.phone_e164 = contato.cpf = contato.job_title = None
    contato.whatsapp = contato.lead_id = None
    contato.custom = {}
    contato.opted_out_at = contato.opted_out_at or utcnow()
    db.flush()
    return feito
