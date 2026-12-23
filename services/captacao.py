"""Formulários de captação: campos, envio público, aceite e avisos."""
import json
import logging
import re
from datetime import timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.database import (Activity, Contact, Deal, DealEvent, FormSubmission, LeadForm, Member,
                             Org, Pipeline, Stage, utcnow)
from services.contatos import esta_bloqueado, validar_email, validar_telefone
from services.equipe import membros_da_organizacao
from services.notificacoes import avisar
from services.tarefas_de_etapa import ao_entrar_na_etapa

logger = logging.getLogger(__name__)

#: Campos prontos, na ordem sugerida, com o tamanho máximo de cada resposta.
PADRAO = {"name": 200, "email": 254, "phone": 40, "company": 200, "job_title": 120,
          "message": 2000}
ROTULOS = {"name": "Nome", "email": "E-mail", "phone": "Telefone", "company": "Empresa",
           "job_title": "Cargo", "message": "Mensagem"}
PERGUNTAS = ("text", "choice", "yesno")
MAXIMO_DE_CAMPOS = 20
MAXIMO_DE_OPCOES = 20
UTM = ("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content")
ORIGEM = "Formulário"
#: Um envio idêntico dentro deste prazo é o mesmo (duplo clique, recarregar).
JANELA_DE_REPETICAO = timedelta(minutes=10)


class Recusa(ValueError):
    """Valor que a pessoa precisa corrigir, com o campo quando dá para apontar."""

    def __init__(self, mensagem: str, campo: Optional[str] = None):
        super().__init__(mensagem)
        self.campo = campo


# ── Campos do formulário ────────────────────────────────────────────────────
def _linha(valor: str) -> str:
    return " ".join(valor.replace("\0", "").split())


def arrumar_campos(campos: list[dict]) -> list[dict]:
    """A lista como será gravada. Nome e e-mail sempre entram e são obrigatórios."""
    if len(campos) > MAXIMO_DE_CAMPOS:
        raise Recusa(f"Use no máximo {MAXIMO_DE_CAMPOS} campos.", "fields")
    usadas = {c.get("key") for c in campos if re.fullmatch(r"q[0-9]{1,4}", c.get("key") or "")}
    proxima = max((int(k[1:]) for k in usadas), default=0)
    saida, vistas = [], set()
    for campo in campos:
        tipo = campo["type"]
        rotulo = _linha(campo.get("label") or "")
        if tipo in PADRAO:
            chave = tipo
            rotulo = rotulo or ROTULOS[tipo]
            if chave in vistas:
                raise Recusa(f"O campo {ROTULOS[tipo]} está repetido.", "fields")
        else:
            if not rotulo:
                raise Recusa("Escreva o texto de cada pergunta.", "fields")
            chave = campo.get("key")
            if chave not in usadas or chave in vistas:
                proxima += 1
                chave = f"q{proxima}"
        vistas.add(chave)
        item = {"key": chave, "type": tipo, "label": rotulo,
                "required": bool(campo.get("required")) or tipo in ("name", "email")}
        if tipo == "choice":
            opcoes = list(dict.fromkeys(filter(None, map(_linha, campo.get("options") or []))))
            if not 2 <= len(opcoes) <= MAXIMO_DE_OPCOES:
                raise Recusa(f"A pergunta “{rotulo}” precisa de 2 a {MAXIMO_DE_OPCOES} opções.",
                             "fields")
            item["options"] = opcoes
        saida.append(item)
    for posicao, tipo in enumerate(("name", "email")):
        if tipo not in vistas:
            saida.insert(posicao, {"key": tipo, "type": tipo, "label": ROTULOS[tipo],
                                   "required": True})
    if len(saida) > MAXIMO_DE_CAMPOS:
        raise Recusa(f"Use no máximo {MAXIMO_DE_CAMPOS} campos.", "fields")
    return saida


# ── Envio público ───────────────────────────────────────────────────────────
def ler_respostas(campos: list[dict], valores: dict) -> dict:
    """Só o que o formulário pede entra; o resto é ignorado."""
    dados, respostas = {}, []
    for campo in campos:
        chave, tipo, rotulo = campo["key"], campo["type"], campo["label"]
        valor = valores.get(chave)
        if valor is None:
            valor = ""
        if not isinstance(valor, str):
            raise Recusa(f"Valor inválido em “{rotulo}”.", chave)
        valor = valor.replace("\0", "").strip()
        if tipo != "message":
            valor = " ".join(valor.split())
        if not valor:
            if campo["required"]:
                raise Recusa(f"Preencha “{rotulo}”.", chave)
            continue
        maximo = PADRAO.get(tipo, 500)
        if len(valor) > maximo:
            raise Recusa(f"“{rotulo}” aceita até {maximo} caracteres.", chave)
        try:
            if tipo == "email":
                valor = validar_email(valor)
            elif tipo == "phone":
                valor = validar_telefone(valor)
        except ValueError as erro:
            raise Recusa(f"{rotulo}: {erro}.", chave)
        if tipo == "choice" and valor not in campo["options"]:
            raise Recusa(f"Escolha uma opção em “{rotulo}”.", chave)
        if tipo == "yesno" and valor not in ("Sim", "Não"):
            raise Recusa(f"Responda sim ou não em “{rotulo}”.", chave)
        if tipo in PADRAO:
            dados[chave] = valor
        else:
            respostas.append({"label": rotulo, "value": valor})
    # Sem nome ou e-mail não há lead, mesmo que os campos salvos estejam estragados.
    if not dados.get("name") or not dados.get("email"):
        raise Recusa("Informe nome e e-mail.")
    if respostas:
        dados["answers"] = respostas
    return dados


def ler_utm(utm: dict) -> dict:
    limpos = {k: _linha(v)[:200] for k in UTM if isinstance(v := utm.get(k), str)}
    return {k: v for k, v in limpos.items() if v}


def _repetido(db: Session, formulario: LeadForm, dados: dict) -> bool:
    recentes = db.query(FormSubmission.data).filter(
        FormSubmission.form_id == formulario.id,
        FormSubmission.created_at >= utcnow() - JANELA_DE_REPETICAO,
    ).order_by(FormSubmission.id.desc()).limit(200)
    alvo = json.dumps(dados, sort_keys=True)
    return any(json.dumps(linha.data, sort_keys=True) == alvo for linha in recentes)


def receber(db: Session, formulario: LeadForm, dados: dict, utm: dict) -> None:
    """Grava o envio, cria o que o formulário manda criar, avisa e faz o commit."""
    # Enfileira envios iguais e aceites da mesma organização.
    db.query(Org.id).filter(Org.id == formulario.org_id).with_for_update(key_share=True).one()
    if _repetido(db, formulario, dados):
        db.commit()
        return
    envio = FormSubmission(org_id=formulario.org_id, form_id=formulario.id, data=dados, utm=utm)
    db.add(envio)
    db.flush()
    dono = _membro_ativo(db, formulario.org_id, formulario.owner_id)
    negocio = None
    if formulario.stage_id and dono:
        try:
            with db.begin_nested():
                negocio = _negocio_no_envio(db, envio, formulario.stage_id, dono)
        except Exception:
            negocio = None
            logger.exception("Envio %s ficou na caixa: o negócio não foi criado.", envio.id)
    titulo = f"Novo lead: {dados['name']} ({formulario.name})"
    destinos = [dono] if dono else [
        m for m in membros_da_organizacao(db, formulario.org_id) if m.role == "admin"]
    for pessoa in destinos:
        avisar(db, formulario.org_id, pessoa.user_id, "lead_new", titulo,
               f"negocio-{negocio.id}" if negocio else "captacao")
    db.commit()


def _negocio_no_envio(db: Session, envio: FormSubmission, stage_id: int,
                      dono: Member) -> Optional[Deal]:
    etapa = achar_etapa(db, envio.org_id, stage_id)
    if etapa is None:
        return None
    contato = achar_contato(db, envio.org_id, envio.data)
    # Quem pediu para não ser contatado fica na caixa, para uma pessoa decidir.
    if contato is not None and contato.opted_out_at is not None:
        return None
    if contato is None:
        if esta_bloqueado(db, envio.data.get("email"), envio.data.get("phone")):
            return None
        contato = criar_contato(db, envio, dono.user_id)
    negocio = criar_negocio(db, envio, contato, etapa, dono.user_id, dono.user_id)
    envio.status, envio.contact_id, envio.deal_id = "accepted", contato.id, negocio.id
    db.flush()
    return negocio


# ── Contato e negócio ───────────────────────────────────────────────────────
def _membro_ativo(db: Session, org_id: str, user_id: Optional[str]) -> Optional[Member]:
    if not user_id:
        return None
    return db.query(Member).filter(Member.user_id == user_id, Member.org_id == org_id,
                                   Member.active.is_(True)).first()


def achar_etapa(db: Session, org_id: str, stage_id: int) -> Optional[Stage]:
    return (db.query(Stage).join(Pipeline, Pipeline.id == Stage.pipeline_id)
            .filter(Stage.id == stage_id, Pipeline.org_id == org_id)
            .with_for_update(read=True, key_share=True, of=Stage).first())


def achar_contato(db: Session, org_id: str, dados: dict) -> Optional[Contact]:
    """Primeiro pelo e-mail, depois pelo telefone."""
    base = db.query(Contact).filter(Contact.org_id == org_id).order_by(Contact.id)
    if email := dados.get("email"):
        if achado := base.filter(func.lower(Contact.email) == email).first():
            return achado
    if telefone := dados.get("phone"):
        return base.filter(Contact.phone_e164 == telefone).first()
    return None


def criar_contato(db: Session, envio: FormSubmission, dono_id: str) -> Contact:
    d = envio.data
    contato = Contact(org_id=envio.org_id, owner_id=dono_id, name=d["name"], email=d.get("email"),
                      phone_e164=d.get("phone"), job_title=d.get("job_title"), source=ORIGEM,
                      legal_basis="consent")
    db.add(contato)
    db.flush()
    return contato


def resumo(envio: FormSubmission) -> str:
    """O que a pessoa escreveu, para ficar no histórico do negócio."""
    linhas = [f"{ROTULOS[k]}: {envio.data[k]}" for k in PADRAO if envio.data.get(k)]
    linhas += [f"{r['label']}: {r['value']}" for r in envio.data.get("answers", [])]
    linhas += [f"{k}: {v}" for k, v in (envio.utm or {}).items()]
    return "Recebido pelo formulário\n" + "\n".join(linhas)


def criar_negocio(db: Session, envio: FormSubmission, contato: Contact, etapa: Stage,
                  dono_id: str, autor_id: str) -> Deal:
    empresa = envio.data.get("company")
    titulo = f"{envio.data['name']} ({empresa})" if empresa else envio.data["name"]
    negocio = Deal(org_id=envio.org_id, owner_id=dono_id, stage_id=etapa.id,
                   contact_id=contato.id, title=titulo[:200], source=ORIGEM)
    db.add(negocio)
    db.flush()
    db.add(DealEvent(deal_id=negocio.id, user_id=autor_id, kind="created",
                     detail={"stage": etapa.name}))
    db.add(Activity(deal_id=negocio.id, user_id=autor_id, type="note", notes=resumo(envio)[:5000]))
    ao_entrar_na_etapa(db, negocio)
    return negocio
