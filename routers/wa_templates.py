"""Modelos oficiais do WhatsApp: criar, aprovar na Meta e enviar com a janela fechada."""
from datetime import timedelta
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import (
    AI_ACTIVE, AUDIT_CONVERSA_ABERTA, RELATIONSHIP_BLOCKED, RELATIONSHIP_DO_NOT_CONTACT,
    Contact, Conversation, DecisionMaker, Lead, Member, WaMessage, WaTemplate, get_db, utcnow,
)
from routers.deals import membro_atual, travar_organizacao
from routers.wa import _conversa_visivel, assumir_se_na_fila, ver_conversa
from services.consentimentos import pode_contatar
from services.conversas_da_equipe import nome_de, rotulo_da_conversa
from services.entrada import sem_nulo
from services.people import optout
from services.wa import client, credenciais, gate, modelos, states

router = APIRouter(prefix="/api/wa", tags=["wa_templates"])

LIMITE_DE_MODELOS = 250
REPETIDO = "Já existe um modelo com esse nome neste idioma."


# ── Entrada ──────────────────────────────────────────────────────────────────
Texto = Annotated[str, Field(max_length=4000), AfterValidator(sem_nulo)]


class Botao(BaseModel):
    type: Literal["QUICK_REPLY", "URL", "PHONE_NUMBER"]
    text: Texto
    url: Texto = ""
    url_example: Texto = ""
    phone: Texto = ""


class Modelo(BaseModel):
    name: Texto
    category: Literal["MARKETING", "UTILITY"]
    language: str = Field(max_length=10)
    header: Texto = ""
    header_example: Texto = ""
    body: Texto
    body_examples: list[Texto] = Field(default=[], max_length=50)
    footer: Texto = ""
    buttons: list[Botao] = Field(default=[], max_length=20)


class Envio(BaseModel):
    template_id: int = Field(ge=1, le=2**31 - 1)
    header: list[Texto] = Field(default=[], max_length=1)
    body: list[Texto] = Field(default=[], max_length=50)
    buttons: list[Texto] = Field(default=[], max_length=10)


# ── Apoio ────────────────────────────────────────────────────────────────────
def _recusar(e: modelos.ModeloInvalido) -> HTTPException:
    """No formato dos erros de campo, para a tela marcar onde está o problema."""
    return HTTPException(status_code=422, detail=[
        {"type": "value_error", "loc": ["body", e.campo], "msg": f"Value error, {e}"}])


def _conferido(body: Modelo) -> dict:
    try:
        nome = modelos.conferir_nome(body.name)
        if body.language not in modelos.IDIOMAS:
            raise modelos.ModeloInvalido("language", "escolha um idioma da lista")
        componentes = modelos.montar(body.model_dump())
    except modelos.ModeloInvalido as e:
        raise _recusar(e)
    return {"name": nome, "language": body.language, "category": body.category,
            "components": componentes}


def _modelo(db: Session, membro: Member, template_id: int, travar: bool = False) -> WaTemplate:
    consulta = db.query(WaTemplate).filter(
        WaTemplate.id == template_id, WaTemplate.org_id == membro.org_id,
        WaTemplate.user_id == membro.user_id)
    if travar:
        consulta = consulta.with_for_update().populate_existing()
    modelo = consulta.first()
    if modelo is None:
        raise HTTPException(status_code=404, detail="Modelo não encontrado.")
    return modelo


def _conectado(db: Session, membro: Member) -> tuple:
    """(credenciais, id da conta na Meta) da conta oficial da pessoa, ou 409/503."""
    cred = credenciais.do_usuario(db, membro.user_id)
    if not cred.configurado:
        raise HTTPException(status_code=503, detail=cred.erro or (
            "Conecte seu WhatsApp Business em Configurações para usar modelos oficiais."))
    waba = modelos.conta(cred)
    if not waba:
        raise HTTPException(status_code=409, detail=(
            "Não achamos a conta do WhatsApp Business deste número. "
            "Reconecte o WhatsApp em Configurações, pela opção da Meta."))
    return cred, waba


def _gravar(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=REPETIDO)


def _saida(m: WaTemplate) -> dict:
    return {
        "id": m.id, "name": m.name, "language": m.language, "category": m.category,
        "status": m.status, "rejected_reason": m.rejected_reason, "synced_at": m.synced_at,
        "sent_before": m.meta_id is not None, **modelos.desmontar(m.components),
        "unsupported": modelos.sem_suporte(m.components),
        "can_edit": m.status in modelos.EDITAVEIS and not modelos.sem_suporte(m.components),
    }


# ── Cadastro ─────────────────────────────────────────────────────────────────
@router.get("/templates")
def listar(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Cada pessoa vê os modelos do próprio número."""
    cred = credenciais.do_usuario(db, membro.user_id)
    linhas = db.query(WaTemplate).filter(
        WaTemplate.org_id == membro.org_id, WaTemplate.user_id == membro.user_id,
    ).order_by(WaTemplate.name, WaTemplate.language).all()
    return {"connected": cred.configurado, "problem": cred.erro,
            "templates": [_saida(m) for m in linhas], "limits": modelos.LIMITES,
            "categories": modelos.CATEGORIAS, "languages": modelos.IDIOMAS}


@router.post("/templates", status_code=201)
def criar(body: Modelo, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    dados = _conferido(body)
    travar_organizacao(db, membro)
    if db.query(WaTemplate.id).filter(WaTemplate.org_id == membro.org_id,
                                      WaTemplate.user_id == membro.user_id,
                                      WaTemplate.status != modelos.EXCLUIDO,
                                      ).count() >= LIMITE_DE_MODELOS:
        raise HTTPException(status_code=409, detail=(
            f"O limite é de {LIMITE_DE_MODELOS} modelos. Exclua algum antes."))
    modelo = WaTemplate(org_id=membro.org_id, user_id=membro.user_id,
                        status=modelos.RASCUNHO, **dados)
    db.add(modelo)
    _gravar(db)
    return _saida(modelo)


@router.put("/templates/{template_id}")
def editar(template_id: int, body: Modelo, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    dados = _conferido(body)
    modelo = _modelo(db, membro, template_id, travar=True)
    if modelo.status not in modelos.EDITAVEIS:
        raise HTTPException(status_code=409, detail=(
            "Só dá para editar rascunho, recusado ou pausado. Duplique o modelo para mudar o texto."))
    if modelo.meta_id and (modelo.name, modelo.language) != (dados["name"], dados["language"]):
        raise HTTPException(status_code=409, detail=(
            "A Meta não deixa trocar o nome nem o idioma de um modelo já enviado."))
    for campo, valor in dados.items():
        setattr(modelo, campo, valor)
    modelo.status = modelos.RASCUNHO
    _gravar(db)
    return _saida(modelo)


@router.post("/templates/sync")
@limiter.limit("6/minute")
def sincronizar(request: Request, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    org_id, user_id = membro.org_id, membro.user_id
    cred, waba = _conectado(db, membro)
    db.commit()   # solta o banco enquanto a Meta responde
    ok, resposta = modelos.listar_na_meta(cred, waba)
    if not ok:
        raise HTTPException(status_code=502, detail=resposta)
    resultado = modelos.sincronizar(db, org_id, user_id, *resposta)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A lista mudou no meio. Atualize de novo.")
    return resultado


@router.post("/templates/{template_id}/submit")
@limiter.limit("10/minute")
def enviar_para_aprovacao(request: Request, template_id: int, db: Session = Depends(get_db),
                          membro: Member = Depends(membro_atual)):
    _modelo(db, membro, template_id)
    cred, waba = _conectado(db, membro)
    modelo = _modelo(db, membro, template_id, travar=True)
    if modelo.status not in modelos.EDITAVEIS:
        raise HTTPException(status_code=409, detail="Este modelo já foi enviado para a Meta.")
    anterior = modelo.status
    # Marcado antes da chamada: dois cliques não criam dois pedidos na Meta.
    modelo.status, modelo.synced_at = modelos.ENVIANDO, utcnow()
    db.commit()
    ok, resposta = modelos.enviar_para_aprovacao(cred, waba, modelo)
    modelo = _modelo(db, membro, template_id, travar=True)
    if not ok:
        # Sem resposta, a Meta pode ter recebido: fica "enviando" até atualizar a lista.
        if resposta != modelos.SEM_RESPOSTA and modelo.status == modelos.ENVIANDO:
            modelo.status = anterior
        db.commit()
        raise HTTPException(status_code=502, detail=(
            modelos.ENVIO_SEM_RESPOSTA if resposta == modelos.SEM_RESPOSTA else resposta))
    modelo.meta_id = modelo.meta_id or str(resposta.get("id") or "")[:60] or None
    if modelo.status == modelos.ENVIANDO:
        modelo.status = modelos._situacao(resposta.get("status"))
    # A Meta pode trocar a categoria, e ela muda o preço.
    modelo.category = str(resposta.get("category") or modelo.category)[:20]
    modelo.rejected_reason, modelo.synced_at = None, utcnow()
    db.commit()
    return _saida(modelo)


@router.delete("/templates/{template_id}", status_code=204)
@limiter.limit("10/minute")
def excluir(request: Request, template_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    modelo = _modelo(db, membro, template_id)
    if modelo.status == modelos.ENVIANDO:
        raise HTTPException(status_code=409, detail=(
            "Este modelo está sendo enviado. Atualize a lista em alguns minutos."))
    if modelo.status == "disabled":
        raise HTTPException(status_code=409,
                            detail="A Meta desativou este modelo e não deixa excluí-lo.")
    if modelo.meta_id and modelo.status != modelos.EXCLUIDO:
        cred, waba = _conectado(db, membro)
        ok, resposta = modelos.excluir_na_meta(cred, waba, modelo)
        if not ok:
            raise HTTPException(status_code=502, detail=resposta)
    db.query(WaTemplate).filter(WaTemplate.id == modelo.id).delete(synchronize_session=False)
    db.commit()


# ── Uso na conversa ──────────────────────────────────────────────────────────
def _pessoa_recusou(db: Session, membro: Member, conversa: Conversation) -> Optional[str]:
    if optout.is_blocked(db, "phone", conversa.phone_e164):
        return "Este número pediu para não receber mensagens."
    lead = db.get(Lead, conversa.lead_id) if conversa.lead_id is not None else None
    if lead and lead.relationship in (RELATIONSHIP_DO_NOT_CONTACT, RELATIONSHIP_BLOCKED):
        return "Esta empresa está marcada para não receber contato."
    pessoas = db.query(Contact).filter(Contact.org_id == membro.org_id,
                                       Contact.phone_e164 == conversa.phone_e164).limit(20).all()
    if not pessoas and optout.saiu_da_organizacao(
            db, membro.org_id, conversa.phone_e164, "phone"):
        return "Este número pediu para não receber mensagens."
    for pessoa in pessoas:
        pode, motivo = pode_contatar(db, pessoa, "whatsapp")
        if not pode:
            return motivo
    return None


def _sem_resposta_ao_ultimo(db: Session, conversa: Conversation) -> bool:
    """Insistir com quem não respondeu é o que faz a Meta restringir o número."""
    consulta = db.query(WaMessage.id).filter(
        WaMessage.conversation_id == conversa.id, WaMessage.direction == "out",
        WaMessage.type == "template", WaMessage.status.is_distinct_from("failed"),
        WaMessage.created_at > utcnow() - timedelta(hours=gate.TEMPLATE_RETRY_HOURS))
    if conversa.last_inbound_at is not None:
        consulta = consulta.filter(WaMessage.created_at > conversa.last_inbound_at)
    return consulta.first() is not None


def _impedimento(db: Session, membro: Member, conversa: Conversation,
                 cred: credenciais.Credenciais) -> Optional[tuple]:
    """(código, frase) do que impede o envio de um modelo agora, ou None."""
    dona = conversa.user_id == membro.user_id
    if not cred.configurado:
        return 503, (cred.erro if dona and cred.erro else
                     "Nenhum WhatsApp Business oficial conectado nesta conta." if dona else
                     "O WhatsApp do dono desta conversa não está conectado.")
    if not dona and cred.origem == credenciais.ORIGEM_AMBIENTE:
        return 403, "Só o dono deste número pode enviar modelos por ele."
    if gate._janela_aberta(conversa, utcnow()):
        return 409, "A janela de 24 horas está aberta. Responda por texto, sem custo."
    if recusa := _pessoa_recusou(db, membro, conversa):
        return 409, recusa
    if _sem_resposta_ao_ultimo(db, conversa):
        return 409, ("Já foi um modelo e a pessoa ainda não respondeu. Espere "
                     f"{gate.TEMPLATE_RETRY_HOURS} horas entre um e outro.")
    return None


def _aprovados(db: Session, membro: Member, conversa: Conversation):
    return db.query(WaTemplate).filter(
        WaTemplate.org_id == membro.org_id, WaTemplate.user_id == conversa.user_id,
        WaTemplate.status == modelos.APROVADO)


@router.get("/conversations/{conversa_id}/templates")
def modelos_da_conversa(conversa_id: int, db: Session = Depends(get_db),
                        membro: Member = Depends(membro_atual)):
    conversa = _conversa_visivel(db, conversa_id, membro.user_id)
    impede = _impedimento(db, membro, conversa, credenciais.do_usuario(db, conversa.user_id))
    decisor = (db.get(DecisionMaker, conversa.decision_maker_id)
               if conversa.decision_maker_id else None)
    contato = (decisor.name if decisor else None) or conversa.contact_name
    prontos = [m for m in _aprovados(db, membro, conversa).order_by(WaTemplate.name)
               if not modelos.sem_suporte(m.components)]
    return {
        "blocked": impede[1] if impede else None,
        "is_owner": conversa.user_id == membro.user_id,
        "templates": [_saida(m) for m in prontos],
        "suggestions": {
            "Nome do contato": contato,
            "Empresa": rotulo_da_conversa(db, conversa) if conversa.lead_id is not None else None,
            "Meu nome": nome_de(db, membro.user_id),
        },
    }


@router.post("/conversations/{conversa_id}/template")
@limiter.limit("10/minute")
def enviar_modelo(request: Request, conversa_id: int, body: Envio,
                  db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Envio pago, sempre por um clique de alguém. Sai pelo número do dono da conversa."""
    user_id = membro.user_id
    conversa = _conversa_visivel(db, conversa_id, user_id)
    cred = credenciais.do_usuario(db, conversa.user_id)
    # Travada até a mensagem ficar gravada: o segundo clique já a encontra.
    db.query(Conversation.id).filter(Conversation.id == conversa.id).with_for_update().first()
    db.refresh(conversa)
    if impede := _impedimento(db, membro, conversa, cred):
        raise HTTPException(status_code=impede[0], detail=impede[1])
    modelo = _aprovados(db, membro, conversa).filter(WaTemplate.id == body.template_id).first()
    if modelo is None:
        raise HTTPException(status_code=404, detail="Modelo não encontrado ou não aprovado.")
    if motivo := modelos.sem_suporte(modelo.components):
        raise HTTPException(status_code=409, detail=motivo)
    try:
        componentes, texto = modelos.preencher(
            modelo.components, body.header, body.body, body.buttons)
    except modelos.ModeloInvalido as e:
        raise _recusar(e)
    nome, idioma = modelo.name, modelo.language

    mensagem = WaMessage(conversation_id=conversa.id, direction="out", type="template",
                         template_name=nome, status="sending", sent_by="human", body=texto)
    db.add(mensagem)
    db.flush()
    mensagem_id = mensagem.id
    try:
        assumir_se_na_fila(db, conversa, user_id)
    except HTTPException:
        db.query(WaMessage).filter(WaMessage.id == mensagem_id).delete()
        db.commit()
        raise
    db.commit()

    envio = client.send_template(conversa.phone_e164, nome, cred=cred, idioma=idioma,
                                 componentes=componentes)
    if envio.sem_resposta:
        # A mensagem fica como "enviando": ela segura um segundo envio pago, daqui ou da ficha.
        states.register_outbound(db, conversa, texto)
        db.commit()
        raise HTTPException(status_code=504, detail=client.AVISO_SEM_RESPOSTA)
    if not envio.ok:
        db.query(WaMessage).filter(WaMessage.id == mensagem_id).delete()
        db.commit()
        raise HTTPException(status_code=502, detail=f"A Meta recusou o envio ({envio.error}).")

    mensagem = db.get(WaMessage, mensagem_id)
    mensagem.status, mensagem.wa_message_id = "sent", envio.wa_message_id
    if conversa.ai_status == AI_ACTIVE:
        states.handoff(db, conversa, "Você enviou um modelo.", states.ATOR_HUMANO)
    states.register_outbound(db, conversa, texto)
    conversa.snoozed_until = None
    states.registrar(db, AUDIT_CONVERSA_ABERTA, states.ATOR_HUMANO, conversa=conversa,
                     detalhe=f"Modelo {nome} enviado por {nome_de(db, user_id) or 'você'}.")
    db.commit()
    return ver_conversa(conversa.id, db, {"sub": user_id})
