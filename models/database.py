import logging
import os
from datetime import datetime, UTC

from dotenv import load_dotenv
from sqlalchemy import (
    create_engine, Column, Integer, String, DateTime, Text, ForeignKey, JSON,
    BigInteger, Boolean, CheckConstraint, Float, UniqueConstraint, Index, Date, Numeric, Table, false, text, true,
    LargeBinary,
)
from sqlalchemy.orm import declarative_base, deferred
# Importado com outro nome porque `Lead.relationship` é uma coluna: dentro do
# corpo da classe, o nome `relationship` passaria a ser a Column e as ligações
# declaradas depois quebrariam com "'Column' object is not callable".
from sqlalchemy.orm import sessionmaker, relationship as orm_relationship

from services.crypto import SegredoCriptografado

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./lead_enricher.db")
if DATABASE_URL.startswith("postgres://"):
    # Supabase/Heroku entregam a connection string com o esquema legado
    # "postgres://", que o SQLAlchemy 2.0 não reconhece mais (exige "postgresql://").
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

_is_sqlite = DATABASE_URL.startswith("sqlite")
_connect_args = {"check_same_thread": False} if _is_sqlite else {}
engine = create_engine(DATABASE_URL, connect_args=_connect_args)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    """
    Agora, em UTC e com fuso explícito.

    Todo timestamp do sistema nasce daqui e toda coluna de data é
    `DateTime(timezone=True)`. Misturar datetime com e sem fuso é o tipo de
    erro que só aparece em produção: no Postgres a data naive é interpretada
    no fuso da sessão e o follow-up cai na hora errada; no SQLite as duas
    formas viram strings de formatos diferentes e a comparação passa a
    ordenar texto, não tempo.
    """
    return datetime.now(UTC)


class Profile(Base):
    """
    A conta do usuário dentro do produto.

    Não guarda plano, cota nem contador de uso: o acesso é aberto para qualquer
    conta que entrar. O que sobra é a identidade — é ela que amarra leads,
    atividades e conversas a um dono.
    """
    __tablename__ = "profiles"

    id = Column(String(36), primary_key=True)  # UUID from Supabase Auth
    # Vem do claim `email` do JWT (Supabase sempre inclui), gravado/atualizado
    # a cada login — não é a fonte de verdade da conta, só o endereço para
    # onde o digest diário escreve. Nulo enquanto o perfil não loga nenhuma vez
    # com um token que traga o claim (nunca deveria acontecer na prática).
    email = Column(String(255), nullable=True)
    # Liga/desliga o resumo diário por e-mail. Ligado por padrão: é o
    # comportamento que a maioria quer, e quem não quer desliga uma vez.
    digest_diario = Column(Boolean, nullable=False, default=True)
    #: Chave da Lusha do próprio usuário (modelo BYOA). Nula é o estado normal:
    #: sem ela o produto roda inteiro no caminho gratuito. Cifrada porque é
    #: credencial de terceiro — quem a tiver gasta os créditos pagos dele.
    lusha_api_key = Column(SegredoCriptografado, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Lead(Base):
    __tablename__ = "leads"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(String(36), nullable=True, index=True)  # UUID from Supabase Auth
    #: A empresa é da organização; `user_id` diz quem a cadastrou.
    org_id = Column(String(36), ForeignKey("orgs.id", name="fk_leads_org_id", ondelete="SET NULL"),
                    index=True)
    owner_id = Column(String(36), index=True)
    custom = Column(JSON, nullable=False, default=dict, server_default="{}")
    tags = orm_relationship("Tag", secondary="lead_tags", order_by="Tag.name", passive_deletes=True)
    #: O que o CRM do usuário respondeu sobre a empresa, e quando foi consultado.
    crm_match = Column(JSON)
    crm_checked_at = Column(DateTime(timezone=True))
    raw_input_domain = Column(String(500), nullable=False)
    domain = Column(String(255), index=True)
    company_name = Column(String(255))
    website = Column(String(500))
    linkedin_url = Column(String(500))
    linkedin_confidence = Column(String(20))  # verified | probable | unverified
    mx_provider = Column(String(100))
    mx_provider_confidence = Column(String(20))  # high | medium | low
    mx_records = Column(JSON)
    dns_report = Column(JSON)  # full DNS Dumpster style report
    hosting_provider = Column(String(100))
    employee_count = Column(JSON)  # {raw, min, max, band, exact, source}
    employee_count_linkedin = Column(Integer, nullable=True)  # contagem exata da aba People
    sector = Column(String(255))
    location = Column(String(255))
    description = Column(Text)
    corporate_email = Column(String(255))
    phone = Column(String(100))
    status = Column(String(50), default="enriched")
    #: Por que o site não entregou conteúdo nesta coleta: `http_403`,
    #: `http_429`, `http_451` ou `bot_wall`. Nulo quando não houve bloqueio —
    #: inclusive quando o site simplesmente não respondeu, que é outra
    #: história e não rende aviso na tela.
    site_block_reason = Column(String(30), nullable=True)
    # Que relação esta empresa tem com o usuário — ver RELATIONSHIPS.
    #
    # Separado de `stage` de propósito: `stage` é onde a negociação está e
    # muda o tempo todo; `relationship` é quem a empresa é, e é a trava
    # estrutural que impede a automação de abordar quem já é cliente ou pediu
    # para não ser contatado. Regra crítica não pode depender de um campo que
    # o vendedor arrasta num kanban.
    relationship = Column(String(20), nullable=False, default="LEAD")
    # Versão da lógica de coleta que gerou a ficha (services.enricher).
    # Ficha de versão antiga não é servida do cache — ver routers/enrichment.py.
    enrichment_version = Column(Integer, nullable=True)
    # Pipeline comercial
    stage = Column(String(20), nullable=False, default="novo")
    # ── Tier comercial (services/tier_classifier.py) ────────────────────────
    #
    # Outra pergunta que a nota: a nota diz "consigo falar com quem decide?",
    # o tier diz "esta empresa é alvo?". É o tier que decide em que lote de
    # agendamento a ficha entra. Nulo = porte desconhecido, a revisar.
    tier = Column(Integer, nullable=True, index=True)
    #: O que a régua calculou. Guardado à parte para a tela mostrar "você pôs
    #: Tier 1, a régua diria Tier 2" sem recalcular.
    tier_auto = Column(Integer, nullable=True)
    #: Escolha do vendedor. Quando preenchido, vence o automático.
    tier_manual = Column(Integer, nullable=True)
    #: Frase pronta para a tela ("Porte médio e usa Locaweb — alvo prioritário").
    tier_reason = Column(String(500), nullable=True)
    #: Caminho percorrido no fluxograma, serviço de e-mail e porte usados.
    tier_details = Column(JSON, nullable=True)
    # ── Cadência comercial (services/cadence.py) ────────────────────────────
    #
    # Onde a ficha está nos fluxogramas de contato. Nulo = "base não
    # executada": é o estoque de onde o agendamento em lote tira os próximos.
    # Separado de `stage` porque o kanban é do vendedor (ele arrasta); a
    # cadência é da automação — misturar faria um arrasto desfazer tarefas.
    cadence = Column(String(20), nullable=True, index=True)
    cadence_attempt = Column(Integer, nullable=False, default=0)
    first_contact_at = Column(DateTime(timezone=True), nullable=True)
    # Fase 5 — resumo executivo gerado por IA (cacheado)
    ai_summary = Column(Text, nullable=True)
    # Planilha importada: as células como vieram do arquivo, a linha de origem
    # e o lote. É o que permite reproduzir a planilha do usuário célula a
    # célula, com os rótulos e a ordem que ele já conhece.
    cells = Column(JSON, nullable=True)
    sheet_row = Column(Integer, nullable=True)
    import_batch_id = Column(String(36), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    # Última vez que a coleta rodou para esta ficha (criação ou re-coleta).
    # Nulo até a primeira coleta bem-sucedida — antes disso `created_at` já diz
    # tudo. É o que decide quando um lead "esfriou" e precisa ser revisitado
    # (services/jobs.enqueue_stale_refreshes): sem isso, um lead recoletado
    # ontem voltaria para a fila hoje só porque `created_at` continua velho.
    refreshed_at = Column(DateTime(timezone=True), nullable=True)

    decision_makers = orm_relationship("DecisionMaker", back_populates="lead", cascade="all, delete-orphan")
    activities = orm_relationship("Activity", back_populates="lead", cascade="all, delete-orphan")
    conversations = orm_relationship("Conversation", back_populates="lead", cascade="all, delete-orphan")


#: Valores de `Lead.relationship`. Só `LEAD` autoriza automação de contato;
#: todo o resto é motivo de recusa no portão (services/wa/gate.py).
RELATIONSHIP_LEAD = "LEAD"                      # prospecto: pode receber
RELATIONSHIP_CUSTOMER = "CUSTOMER"              # cliente atual: nunca receber
RELATIONSHIP_DO_NOT_CONTACT = "DO_NOT_CONTACT"  # pediu para não receber
RELATIONSHIP_BLOCKED = "BLOCKED"                # erro ou suspeita de segurança
RELATIONSHIPS = (
    RELATIONSHIP_LEAD, RELATIONSHIP_CUSTOMER,
    RELATIONSHIP_DO_NOT_CONTACT, RELATIONSHIP_BLOCKED,
)


class DecisionMaker(Base):
    __tablename__ = "decision_makers"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, index=True)
    name = Column(String(255))
    title_searched = Column(String(255))
    title_found = Column(String(500))
    snippet = Column(Text)
    linkedin_url = Column(String(500))
    probable_emails = Column(JSON)  # lista de {email, status}
    match_confidence = Column(String(20))  # high | medium | low
    phone = Column(String(100))
    whatsapp = Column(Boolean)  # None = ainda não se sabe
    created_at = Column(DateTime(timezone=True), default=utcnow)

    # ── Contato vindo da Lusha Prospecting ──────────────────────────────────
    #
    # A Prospecting API separa listar de revelar: listar 25 contatos custa 1
    # crédito, revelar o telefone de UM custa 5. Estes campos são o que permite
    # popular a tela inteira barato e cobrar só o que o usuário clicar.

    #: ID criptografado do contato na Lusha (formato "v1.AbCd..."). Tratado como
    #: string opaca — é a única chave que permite revelar depois.
    lusha_contact_id = Column(String(64), index=True, nullable=True)

    #: Já gastou crédito revelando? Revelar duas vezes cobra duas vezes, então
    #: esta coluna é o que impede o segundo clique de custar de novo.
    revealed = Column(Boolean, default=False, nullable=True)

    #: `canReveal[]` do search: quais campos este contato deixa revelar e por
    #: quanto. Fonte da verdade do botão — pedir no enrich um campo que não está
    #: aqui é 400.
    can_reveal = Column(JSON, nullable=True)

    #: Contagem por tipo de dado, para os badges do card.
    data_points = Column(JSON, nullable=True)

    department = Column(String(100), nullable=True)
    seniority = Column(String(50), nullable=True)

    #: Localização real do contato. Antes a tela escrevia "São Paulo, Brazil"
    #: fixo no JavaScript, o que estava errado para todo mundo fora de SP.
    location = Column(String(255), nullable=True)

    company_industries = Column(JSON, nullable=True)

    #: "lusha", "free" ou "manual". Sem isso não dá para distinguir "a Lusha
    #: não tinha este contato" de "a Lusha nunca foi consultada" — nem o
    #: contato que o vendedor cadastrou de um palpite da coleta.
    source = Column(String(20), nullable=True)

    #: O contato com quem a cadência fala. A agenda monta os links de
    #: ligação, WhatsApp e e-mail a partir dele.
    is_primary = Column(Boolean, nullable=False, default=False)

    lead = orm_relationship("Lead", back_populates="decision_makers")


class Activity(Base):
    """
    Camada de execução comercial: ligações, notas, tarefas de follow-up e
    reuniões. Substitui as Phone Call Activities / Tasks do plano Dynamics.
    """
    __tablename__ = "activities"

    id = Column(Integer, primary_key=True, index=True)
    #: A atividade é de uma empresa ou de um negócio, nunca dos dois: assim,
    #: apagar a empresa não leva junto as notas da venda.
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    type = Column(String(20), nullable=False)   # call | email | meeting | note | task
    outcome = Column(String(30), nullable=True)  # no_answer | busy | voicemail | talked | meeting_scheduled
    notes = Column(Text, nullable=True)
    due_at = Column(DateTime(timezone=True), nullable=True)       # follow-ups e reuniões
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    #: Etapa da cadência que gerou a atividade (services/cadence.STEPS). Nula
    #: em atividade avulsa. É o que permite à agenda dizer "2ª tentativa" em
    #: vez de "tarefa", e ao fim do aquecimento reabrir o ciclo.
    step = Column(String(30), nullable=True, index=True)
    decision_maker_id = Column(Integer, ForeignKey("decision_makers.id", ondelete="SET NULL"),
                               nullable=True)

    lead = orm_relationship("Lead", back_populates="activities")
    deal = orm_relationship("Deal")

    @property
    def deal_title(self):
        return self.deal.title if self.deal else None


class CustomerDomain(Base):
    """
    Base de clientes do time: domínios que já são Skymail ou de revenda.

    É a primeira pergunta do fluxograma de priorização — e a única que a coleta
    não responde sozinha quando o MX não aponta para a Skymail (cliente de
    revenda costuma ter MX do parceiro). Por time, não por usuário: a carteira
    é da empresa, e cada vendedor cadastrar a sua seria pedir divergência.
    """
    __tablename__ = "customer_domains"
    __table_args__ = (UniqueConstraint("team", "domain", name="uq_customer_team_domain"),)

    id = Column(Integer, primary_key=True, index=True)
    #: Domínio do e-mail do vendedor (services/tier_classifier.team_of).
    team = Column(String(255), nullable=False, index=True)
    domain = Column(String(255), nullable=False, index=True)
    kind = Column(String(20), nullable=False, default="skymail")   # skymail | revenda
    created_by = Column(String(36), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)


# ─────────────────────────────────────────────────────────────────────────────
# Contato por WhatsApp
#
# Dois eixos separados, e a separação é a proteção:
#   Lead.relationship        — quem a empresa é (estrutural, muda raramente)
#   Conversation.ai_status   — se a automação pode falar agora (operacional)
#
# Juntar os dois num campo só faria "pausar a IA nesta conversa" e "esta
# empresa virou cliente" serem a mesma escrita, e um retomar desfaria o outro.
# ─────────────────────────────────────────────────────────────────────────────

#: Valores de `Conversation.ai_status`. Só `AI_ACTIVE` autoriza envio.
AI_ACTIVE = "AI_ACTIVE"          # automação respondendo
AI_PAUSED = "AI_PAUSED"          # o usuário pausou à mão
HUMAN_HANDOFF = "HUMAN_HANDOFF"  # o usuário assumiu, ou um gatilho transferiu
STOPPED = "STOPPED"              # encerrada
AI_STATUSES = (AI_ACTIVE, AI_PAUSED, HUMAN_HANDOFF, STOPPED)


class Conversation(Base):
    """
    Uma conversa de WhatsApp — com um lead ou com qualquer contato do número.

    `lead_id` é opcional desde a Coexistência (services/wa/coexistencia.py): o
    WhatsApp Business conectado traz o histórico e as mensagens de clientes,
    fornecedores e conhecidos, que não são prospects. Essas conversas existem
    sem lead, são só humanas (o portão recusa a automação sem lead) e podem ser
    vinculadas a um lead depois.
    """
    __tablename__ = "conversations"
    __table_args__ = (
        # A tela de conversas lista sempre "as minhas, mais recentes primeiro".
        Index("ix_conversations_user_updated", "user_id", "updated_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)
    #: Nome do contato como está na agenda do WhatsApp Business (sincronizada
    #: na Coexistência). É o que a lista mostra quando não há lead.
    contact_name = Column(String(255), nullable=True)
    decision_maker_id = Column(Integer, ForeignKey("decision_makers.id"), nullable=True)
    user_id = Column(String(36), nullable=False, index=True)
    phone_e164 = Column(String(20), nullable=False, index=True)
    channel = Column(String(20), nullable=False, default="whatsapp")
    ai_status = Column(String(20), nullable=False, default=AI_ACTIVE)
    # Fim da janela de 24 h aberta pela última mensagem do lead. Fora dela, a
    # Meta só aceita template pago — e template não é conversa.
    window_expires_at = Column(DateTime(timezone=True), nullable=True)
    last_inbound_at = Column(DateTime(timezone=True), nullable=True)
    last_outbound_at = Column(DateTime(timezone=True), nullable=True)
    # Prévia para a lista de conversas não precisar carregar as mensagens.
    last_message_body = Column(Text, nullable=True)
    # Por que saiu do automático. É o que a tela mostra para o usuário saber o
    # que aconteceu sem abrir a conversa.
    handoff_reason = Column(String(500), nullable=True)
    after_hours = Column(Boolean, nullable=False, default=False)
    # Quantas respostas automáticas já saíram na faixa de fora-do-expediente.
    # Zera quando um turno acontece dentro do horário comercial: o teto é por
    # noite/fim de semana, não para a vida da conversa.
    after_hours_turns = Column(Integer, nullable=False, default=0)
    #: Colega que atende. Nulo: quem atende é o dono do número (`user_id`).
    assigned_to = Column(String(36), index=True)
    queue_id = Column(Integer, ForeignKey("service_queues.id", ondelete="SET NULL"), index=True)
    snoozed_until = Column(DateTime(timezone=True))
    priority = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    lead = orm_relationship("Lead", back_populates="conversations")
    messages = orm_relationship(
        "WaMessage", back_populates="conversation",
        cascade="all, delete-orphan", order_by="WaMessage.id",
    )


class WaMessage(Base):
    """Cada mensagem trocada, na ordem em que aconteceu."""
    __tablename__ = "wa_messages"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id"),
                             nullable=False, index=True)
    direction = Column(String(10), nullable=False)   # in | out
    # ID da Meta. Único porque o webhook reentrega a mesma mensagem quando não
    # recebe 200 a tempo: sem esta restrição, uma lentidão nossa vira mensagem
    # duplicada na conversa e uma resposta repetida para o lead.
    wa_message_id = Column(String(128), nullable=True, unique=True, index=True)
    type = Column(String(20), nullable=False, default="text")  # text|template|image|button
    body = Column(Text, nullable=True)
    template_name = Column(String(120), nullable=True)
    status = Column(String(20), nullable=True)       # sent|delivered|read|failed
    sent_by = Column(String(10), nullable=True)      # ai | human
    intent_detected = Column(String(40), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    conversation = orm_relationship("Conversation", back_populates="messages")


class AuditLog(Base):
    """
    Trilha de decisões: quem mudou o quê, quando e por quê.

    **Não guarda mensagens.** O conteúdo trocado já vive em `wa_messages`, com
    direção, autor e horário; copiar isso aqui só criaria uma segunda cópia de
    dado pessoal para manter em dia. O que falta em qualquer outro lugar são as
    *decisões*: quem pausou, quem assumiu, quando a automação levantou a mão e
    quando uma empresa deixou de ser lead.

    A pergunta que esta tabela existe para responder é "por que essa conversa
    continuou depois de eu ter pausado?" — e `Conversation.handoff_reason`
    guarda só o último motivo, o que não conta história nenhuma.
    """
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_user_created", "user_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id"),
                             nullable=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)
    acao = Column(String(40), nullable=False)
    # Quem fez: "humano" (o dono da conta), "ia" (a automação) ou "sistema"
    # (o portão, um cron). Sem isto, "conversa encerrada" não distingue um
    # clique de um gatilho automático — que é justamente o que se quer saber.
    ator = Column(String(20), nullable=False, default="sistema")
    detalhe = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, index=True)


#: Vocabulário de `AuditLog.acao`. Curto de propósito: um vocabulário que
#: cresce a cada funcionalidade vira log que ninguém consegue ler.
AUDIT_CONVERSA_ABERTA = "conversa_aberta"      # template enviado (ação paga)
AUDIT_PAUSADA = "pausada"
AUDIT_ASSUMIDA = "assumida"
AUDIT_RETOMADA = "retomada"
AUDIT_ENCERRADA = "encerrada"
AUDIT_RELACIONAMENTO = "relacionamento"        # LEAD → CUSTOMER / DO_NOT_CONTACT
# Qualidade do número não entra aqui: ela é do WABA, não de um usuário, e
# atribuí-la a alguém seria inventar um dono. Vai para o log do servidor e
# aparece ao vivo em /api/wa/status.


# ─────────────────────────────────────────────────────────────────────────────
# Contact Intelligence — entidades globais (compartilhadas entre usuários)
#
# Lead continua sendo "a empresa dentro da pipeline de UM usuário".
# Company/Person são o banco de dados de contatos do produto: cada revelação
# alimenta o estoque próprio e a próxima consulta sai do cache, de graça.
# ─────────────────────────────────────────────────────────────────────────────

class Company(Base):
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    domain = Column(String(255), unique=True, index=True, nullable=False)
    linkedin_slug = Column(String(255), index=True, nullable=True)
    name = Column(String(255))
    cnpj = Column(String(14), index=True, nullable=True)
    sector = Column(String(255))
    location = Column(String(255))
    employee_count = Column(JSON)
    phone = Column(String(100))          # telefone comercial consolidado
    phones = Column(JSON)                # [{e164, formatted, type, source, confidence}]
    main_email = Column(String(255))
    emails = Column(JSON)                # e-mails vistos no domínio (alimenta padrão)
    cnpj_data = Column(JSON)             # recorte público da Receita (razão social, QSA...)
    enriched_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    persons = orm_relationship("Person", back_populates="company")


class Person(Base):
    __tablename__ = "persons"

    id = Column(Integer, primary_key=True, index=True)
    # Chave de deduplicação: slug do LinkedIn quando existe; senão hash de
    # nome normalizado + domínio da empresa.
    dedupe_key = Column(String(120), unique=True, index=True, nullable=False)
    linkedin_slug = Column(String(255), index=True, nullable=True)
    full_name = Column(String(255))
    first_name = Column(String(120))
    last_name = Column(String(120))
    headline = Column(String(500))
    title = Column(String(255))
    seniority = Column(String(30))       # founder|c_level|vp|director|head|manager|other
    department = Column(String(30))      # tech|sales|marketing|finance|hr|ops|legal|other
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True, index=True)
    company_name_raw = Column(String(255))
    company_domain = Column(String(255), index=True, nullable=True)
    location = Column(String(255))
    photo_url = Column(String(1000))
    source = Column(String(40))          # linkedin_dom|search|cnpj_qsa|site|manual
    last_seen_at = Column(DateTime(timezone=True), default=utcnow)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    company = orm_relationship("Company", back_populates="persons")
    emails = orm_relationship("PersonEmail", back_populates="person", cascade="all, delete-orphan")
    phones = orm_relationship("PersonPhone", back_populates="person", cascade="all, delete-orphan")


class PersonEmail(Base):
    __tablename__ = "person_emails"
    __table_args__ = (UniqueConstraint("person_id", "email", name="uq_person_email"),)

    id = Column(Integer, primary_key=True, index=True)
    person_id = Column(Integer, ForeignKey("persons.id"), nullable=False, index=True)
    email = Column(String(320), nullable=False)
    type = Column(String(20), default="work")     # work | generic
    status = Column(String(20), default="unknown")  # valid|catch_all|invalid|unknown
    confidence = Column(Integer, default=0)         # 0-100
    source = Column(String(40))                     # pattern|site|smtp|hunter|cnpj
    pattern = Column(String(50), nullable=True)     # padrão que gerou o palpite
    verified_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    person = orm_relationship("Person", back_populates="emails")


class PersonPhone(Base):
    __tablename__ = "person_phones"
    __table_args__ = (UniqueConstraint("person_id", "e164", name="uq_person_phone"),)

    id = Column(Integer, primary_key=True, index=True)
    person_id = Column(Integer, ForeignKey("persons.id"), nullable=False, index=True)
    e164 = Column(String(20), nullable=False)
    formatted = Column(String(40))
    type = Column(String(20))            # mobile|fixed_line|company|unknown
    confidence = Column(Integer, default=0)
    source = Column(String(40))          # site|cnpj|places|apollo...
    verified_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    person = orm_relationship("Person", back_populates="phones")


class EmailPattern(Base):
    """
    Padrão de e-mail aprendido por domínio — a peça de maior ROI do produto.
    Um e-mail confirmado ensina o formato da empresa inteira.
    """
    __tablename__ = "email_patterns"

    domain = Column(String(255), primary_key=True)
    pattern = Column(String(50), nullable=True)   # ex.: "{first}.{last}"
    confidence = Column(Integer, default=0)
    samples_count = Column(Integer, default=0)
    votes = Column(JSON)                          # {"{first}.{last}": 3, "{f}{last}": 1}
    evidence = Column(JSON)                       # [{email, name, source}] (máx. 5)
    catch_all = Column(Boolean, nullable=True)    # domínio aceita qualquer destinatário
    mx_ok = Column(Boolean, nullable=True)
    last_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PremiumEmailCheck(Base):
    """
    Cache de verificação premium (Hunter e afins) por e-mail.

    Existe para nunca pagar duas vezes pela mesma resposta — a chave é o
    e-mail, não a pessoa, porque o mesmo candidato pode aparecer em buscas de
    decisores diferentes antes de qualquer `Person` existir para ele. É
    também a base da contagem de uso do dia (`ProviderCall`, mais abaixo):
    quando o teto diário é atingido, a resposta aqui guardada — mesmo velha —
    ainda vale mais do que nada.
    """
    __tablename__ = "premium_email_checks"

    email = Column(String(320), primary_key=True)
    status = Column(String(20), nullable=False)   # valid|catch_all|invalid|unknown
    provider = Column(String(40), nullable=False, default="hunter")
    checked_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Reveal(Base):
    """
    Histórico de revelações: quem revelou quem, quando e por qual caminho.

    Não é medidor de nada — a revelação é livre. Serve para a extensão saber que
    aquela pessoa já foi buscada por este usuário (e mostrar isso na tela) e
    para auditar de qual fonte cada contato veio.
    """
    __tablename__ = "reveals"
    __table_args__ = (Index("ix_reveals_user_person", "user_id", "person_id"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    person_id = Column(Integer, ForeignKey("persons.id"), nullable=False, index=True)
    kind = Column(String(20), default="both")     # email|phone|both
    found_email = Column(Boolean, default=False)
    found_phone = Column(Boolean, default=False)
    provider_chain = Column(JSON)                 # ["cache", "pattern+smtp", "cnpj"]
    contacts = Column(JSON(none_as_null=True))    # o que ESTA pessoa pagou para ver
    cost_usd = Column(Float, default=0.0)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class ProviderCall(Base):
    """Auditoria de custo/latência por provedor externo."""
    __tablename__ = "provider_calls"

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(40), nullable=False, index=True)
    operation = Column(String(40))
    hit = Column(Boolean, default=False)
    cost_usd = Column(Float, default=0.0)
    latency_ms = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class OptOut(Base):
    """
    LGPD: bloqueio permanente. Guardamos apenas o HASH do valor — o pedido de
    remoção não pode virar mais uma base de dados pessoais.

    Pedido feito pelo formulário público nasce `pending` e só vira `confirmed`
    quando o link enviado por e-mail é aberto. Sem essa etapa, qualquer pessoa
    apagaria contatos alheios em massa — o direito do titular viraria uma
    ferramenta de sabotagem da base.
    """
    __tablename__ = "opt_outs"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(20), nullable=False)      # email|phone|linkedin
    value_hash = Column(String(64), nullable=False, unique=True, index=True)
    reason = Column(String(500), nullable=True)
    status = Column(String(20), nullable=False, default="confirmed")  # pending|confirmed
    # Só o hash do token de confirmação — o link vale uma vez e expira.
    token_hash = Column(String(64), nullable=True, index=True)
    token_expires_at = Column(DateTime(timezone=True), nullable=True)
    # Hash do e-mail que pediu a remoção: auditoria sem guardar o e-mail.
    requested_by_hash = Column(String(64), nullable=True)
    # Valor a remover, em claro, APENAS enquanto o pedido está pendente: a
    # exclusão em `persons`/`person_emails` casa por valor, não por hash, e
    # não dá para reconstruí-lo do digest. Apagado no instante da confirmação
    # — depois disso resta só o hash.
    pending_value = Column(String(320), nullable=True)
    source = Column(String(30), nullable=True)     # form_publico|extensao|interno
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class Job(Base):
    """
    Fila de trabalho. Hoje só enriquecimento de domínio, que é a operação lenta
    do produto (~15-30 s por empresa).

    Existe porque a função serverless morre em 60 s: pedir 200 domínios de uma
    vez em requisição síncrona não é lento, é impossível. Com a fila, o pedido
    responde na hora e o processamento acontece em rodadas curtas.
    """
    __tablename__ = "jobs"
    __table_args__ = (
        # A varredura do worker é sempre "próximos da fila": sem este índice
        # ela vira scan da tabela inteira à medida que o histórico cresce.
        Index("ix_jobs_status_id", "status", "id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    batch_id = Column(String(36), nullable=True, index=True)
    kind = Column(String(20), nullable=False, default="enrich")
    payload = Column(JSON)                       # {"domain": "acme.com.br"}
    status = Column(String(20), nullable=False, default="queued", index=True)
    # queued | running | done | failed
    attempts = Column(Integer, nullable=False, default=0)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True)
    result = Column(String(40), nullable=True)   # enriched | partial | cached | failed
    error = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)


class ExtensionToken(Base):
    """Pareamento navegador ↔ conta, via código curto exibido no /app."""
    __tablename__ = "extension_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    code = Column(String(16), nullable=True, index=True)      # código de pareamento
    code_expires_at = Column(DateTime(timezone=True), nullable=True)
    token_hash = Column(String(64), nullable=True, index=True)
    device_label = Column(String(120), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


# Fichas que não devem aparecer para o usuário:
#   failed  — a coleta rodou e não achou nada aproveitável
#   pending — a coleta começou e não chegou a terminar (timeout da função
#             serverless, por exemplo). A ficha fica reservada: a próxima
#             tentativa do mesmo domínio reaproveita a linha em vez de abrir
#             uma segunda para a mesma empresa.
HIDDEN_LEAD_STATUSES = ("failed", "pending")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _missing_columns() -> dict:
    """
    Colunas que existem no modelo e faltam no banco, por tabela.

    Comparação automática contra os modelos — antes isto era uma lista escrita
    à mão, que só protegia as colunas de que alguém lembrou de escrever nela.
    """
    from sqlalchemy import inspect

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    # Uma consulta para todas as tabelas: get_columns por tabela custa uma ida
    # e volta ao banco cada, e com o banco remoto isso sozinho levava segundos
    # no boot e em cada /health.
    to_check = [t.name for t in Base.metadata.sorted_tables if t.name in existing_tables]
    columns_by_table = inspector.get_multi_columns(filter_names=to_check)

    missing: dict = {}
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        present = {c["name"] for c in columns_by_table.get((None, table.name), [])}
        absent = [c for c in table.columns if c.name not in present]
        if absent:
            missing[table.name] = absent
    return missing


def _column_ddl(column) -> str:
    """
    DDL de um ADD COLUMN, sempre nullable.

    Coluna nova NOT NULL em tabela com linhas é rejeitada pelo banco; o
    DEFAULT do modelo preenche as próximas gravações e o backfill de linhas
    antigas, quando necessário, é decisão de migração — não de boot.
    """
    ddl_type = column.type.compile(dialect=engine.dialect)
    default = getattr(column, "default", None)
    if default is not None and getattr(default, "is_scalar", False):
        value = default.arg
        if isinstance(value, bool):
            # TRUE/FALSE (não 1/0): o Postgres recusa DEFAULT 1 numa coluna
            # BOOLEAN ("column is of type boolean but default expression is
            # of type integer"), e o SQLite aceita TRUE/FALSE desde a 3.23.
            literal = "TRUE" if value else "FALSE"
        elif isinstance(value, str):
            literal = f"'{value}'"
        else:
            literal = str(value)
        return f"{column.name} {ddl_type} DEFAULT {literal}"
    return f"{column.name} {ddl_type}"


def _sync_schema() -> None:
    """
    Rede de segurança: aplica os ADD COLUMN que faltarem.

    Com o Alembic adotado, chegar aqui com colunas faltando significa que
    alguém mudou o modelo sem gerar a migração — por isso o log é WARNING, não
    INFO. Continua existindo porque um schema incompleto quebra o produto
    inteiro, e preferimos consertar e avisar a recusar o boot.
    """
    from sqlalchemy import text

    missing = _missing_columns()
    if not missing:
        return

    with engine.begin() as conn:
        for table, columns in missing.items():
            for column in columns:
                ddl = _column_ddl(column)
                logger.warning(
                    "Coluna ausente no banco — aplicando ALTER TABLE %s ADD COLUMN %s. "
                    "Gere a migração correspondente (alembic revision --autogenerate).",
                    table, ddl,
                )
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {ddl}"))


def schema_status() -> dict:
    """
    O banco atende ao que o código espera? Serve ao /health: sem isto, um
    schema incompleto só aparece como 500 no clique do usuário.
    """
    from sqlalchemy import inspect

    try:
        inspector = inspect(engine)
        existing = set(inspector.get_table_names())
        expected = {t.name for t in Base.metadata.sorted_tables}
        missing_tables = sorted(expected - existing)
        missing_columns = {
            table: [c.name for c in columns]
            for table, columns in _missing_columns().items()
        }
        return {
            "ok": not missing_tables and not missing_columns,
            "missing_tables": missing_tables,
            "missing_columns": missing_columns,
        }
    except Exception as e:  # banco fora do ar
        return {"ok": False, "error": str(e), "missing_tables": [], "missing_columns": {}}


class ImportBatch(Base):
    """
    Uma planilha importada. Guarda a ordem e os rótulos originais das colunas
    (é isso que faz a view de planilha reproduzir o arquivo do usuário) e,
    enquanto está em rascunho, as linhas lidas — assim o preview não precisa
    devolver 1.000 linhas para o navegador e recebê-las de volta no commit.
    """
    __tablename__ = "import_batches"

    id = Column(String(36), primary_key=True)
    user_id = Column(String(36), nullable=False, index=True)
    filename = Column(String(500))
    sheet_name = Column(String(255))
    columns = Column(JSON)          # [{label, field, kind}] na ordem do arquivo
    row_count = Column(Integer, default=0)
    status = Column(String(20), default="draft")   # draft | committed
    draft_rows = Column(JSON)       # linhas lidas; limpo após o commit
    org_id = Column(String(36), index=True)
    entity = Column(String(10), nullable=False, default="company", server_default="company")
    created_refs = Column(JSON)     # o que a importação criou, para desfazer
    reverted_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), default=utcnow)
    committed_at = Column(DateTime(timezone=True), nullable=True)


class CRMConnection(Base):
    """
    Configuração de integração CRM por usuário.

    Os três campos de credencial usam `SegredoCriptografado`: no banco eles
    aparecem como `enc:v1:...` e só voltam legíveis dentro do processo, com a
    `SECRETS_KEY`. `webhook_url` e `account_id` ficam em claro de propósito —
    o motivo está em services/crypto.py.
    """
    __tablename__ = "crm_connections"

    user_id = Column(String, primary_key=True)
    provider = Column(String, primary_key=True)  # webhook, dynamics, hubspot, pipedrive
    webhook_url = Column(String, nullable=True)
    webhook_secret = Column(SegredoCriptografado, nullable=True)
    access_token = Column(SegredoCriptografado, nullable=True)
    refresh_token = Column(SegredoCriptografado, nullable=True)
    account_id = Column(String, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


#: Valores de `WhatsAppConnection.onboarding`.
ONBOARDING_MANUAL = "manual"
ONBOARDING_CADASTRO = "cadastro"
ONBOARDING_COEXISTENCIA = "coexistencia"

#: Valores de `WhatsAppConnection.historico_status`.
HISTORICO_SOLICITADO = "solicitado"   # pedimos à Meta; nenhum lote chegou ainda
HISTORICO_IMPORTANDO = "importando"
HISTORICO_CONCLUIDO = "concluido"
HISTORICO_RECUSADO = "recusado"       # o dono não autorizou compartilhar no celular
HISTORICO_FALHOU = "falhou"           # a Meta não aceitou o pedido de sincronização


class WhatsAppConnection(Base):
    """
    O WhatsApp Business de um usuário. Uma conta, um número.

    Existe para o usuário conectar o próprio número sem depender de quem
    administra o servidor: enquanto as credenciais viviam só em variável de
    ambiente, havia um WhatsApp para a instalação inteira e trocá-lo exigia
    deploy. Aqui cada conta traz o seu, e o envio passa a ser feito pelo número
    de quem está falando.

    `phone_number_id` fica em claro e é único no banco por dois motivos que se
    somam: é ele que o webhook lê no corpo da Meta para descobrir de quem é a
    mensagem que chegou, e dois usuários reivindicando o mesmo número tornariam
    essa resposta ambígua — o segundo receberia conversa do primeiro.

    `access_token`, `app_secret` e `verify_token` são credenciais e usam
    `SegredoCriptografado` (services/crypto.py). O resto identifica, não
    autentica, e é lido em claro.
    """
    __tablename__ = "whatsapp_connections"

    user_id = Column(String(36), primary_key=True)
    phone_number_id = Column(String(64), nullable=False, unique=True, index=True)
    waba_id = Column(String(64), nullable=True)
    #: Número legível ("+55 11 98888-7777"), como a Meta o devolve. Só para a
    #: tela mostrar qual número está conectado — não é usado para enviar.
    display_phone_number = Column(String(32), nullable=True)
    access_token = Column(SegredoCriptografado, nullable=False)
    app_secret = Column(SegredoCriptografado, nullable=True)
    verify_token = Column(SegredoCriptografado, nullable=True)
    template_name = Column(String(120), nullable=True)
    template_language = Column(String(10), nullable=False, default="pt_BR")
    is_active = Column(Boolean, nullable=False, default=True)
    #: Quando a Meta confirmou as credenciais pela última vez. Nulo significa
    #: "gravado mas nunca testado" — a tela diz isso em vez de fingir que está
    #: pronto, porque descobrir token inválido no primeiro convite é caro.
    verified_at = Column(DateTime(timezone=True), nullable=True)
    #: Como o número chegou aqui: `manual` (credenciais coladas na tela),
    #: `cadastro` (Embedded Signup com número novo) ou `coexistencia` (o
    #: WhatsApp Business do celular, que continua funcionando lá).
    onboarding = Column(String(20), nullable=False, default=ONBOARDING_MANUAL)
    #: Importação do histórico da Coexistência. A Meta entrega em lotes por
    #: webhook, sem aviso de fim — `historico_progresso` (0-100) é o que ela
    #: informa em cada lote, e é o que a tela mostra enquanto chega.
    historico_status = Column(String(20), nullable=True)
    historico_progresso = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WaContact(Base):
    """
    A agenda do WhatsApp Business, como a Coexistência a sincroniza.

    Tabela própria, e não uma coluna da conversa, porque a agenda chega antes
    das conversas e inclui gente com quem nunca se falou: o nome precisa estar
    guardado em algum lugar quando a primeira mensagem dessa pessoa chegar.
    """
    __tablename__ = "wa_contacts"
    __table_args__ = (UniqueConstraint("user_id", "phone_e164", name="uq_wa_contact_user_phone"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    phone_e164 = Column(String(20), nullable=False)
    name = Column(String(255), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ── Organização e funil de negócios ─────────────────────────────────────────

class Org(Base):
    """
    A empresa que usa o sistema. É dela que são o funil e os negócios, para que
    um vendedor possa sair sem levar a carteira.
    """
    __tablename__ = "orgs"

    id = Column(String(36), primary_key=True)
    name = Column(String(255), nullable=False)
    #: Último número de orçamento usado. Contador próprio para que excluir um
    #: rascunho não devolva o número dele a outro documento.
    last_quote_number = Column(Integer, nullable=False, default=0, server_default="0")
    settings = Column(JSON, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Member(Base):
    __tablename__ = "members"

    #: Chave só no usuário: cada pessoa está em uma organização. É também o que
    #: impede duas requisições simultâneas de criarem duas para a mesma pessoa.
    user_id = Column(String(36), primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    role = Column(String(10), nullable=False, default="seller")   # admin | seller
    #: Vêm do login, para a equipe ver um nome no lugar do código do usuário.
    name = Column(String(200))
    email = Column(String(254))
    #: Desativado perde o acesso, mas o histórico dele continua com nome.
    active = Column(Boolean, nullable=False, default=True, server_default=true())
    #: Escolhas da pessoa, como quais avisos quer receber.
    preferences = Column(JSON, nullable=False, default=dict, server_default="{}")
    role_id = Column(Integer, ForeignKey("roles.id", ondelete="SET NULL"), index=True)
    credit_limit = Column(Integer)   # por mês; None = sem limite
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("role IN ('admin','seller')", name="ck_members_role"),
    )


class Pipeline(Base):
    __tablename__ = "pipelines"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(120), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    stages = orm_relationship("Stage", order_by="Stage.position", cascade="all, delete-orphan")

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_pipeline_org_name"),)


class Stage(Base):
    __tablename__ = "stages"

    id = Column(Integer, primary_key=True)
    pipeline_id = Column(Integer, ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(120), nullable=False)
    position = Column(Integer, nullable=False)
    win_probability = Column(Integer, nullable=False, default=0)
    #: Dias que um negócio pode ficar na etapa antes de contar como parado.
    stale_days = Column(Integer)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("pipeline_id", "position", name="uq_stage_position"),
        CheckConstraint("win_probability BETWEEN 0 AND 100", name="ck_stages_probability"),
        CheckConstraint("stale_days > 0", name="ck_stages_stale_days"),
    )


class Tag(Base):
    """Etiqueta da organização, usada em negócios e pessoas."""
    __tablename__ = "tags"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(40), nullable=False)
    #: Nome em minúsculas e sem acento: "Quente" e "quente" são a mesma etiqueta.
    key = Column(String(40), nullable=False)
    color = Column(String(10), nullable=False, default="gray")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("org_id", "key", name="uq_tag_org_key"),
        CheckConstraint("color IN ('gray','green','blue','amber','red','purple')",
                        name="ck_tags_color"),
    )


class Contact(Base):
    """Uma pessoa com quem a organização fala, ligada ou não a uma empresa."""
    __tablename__ = "contacts"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    lead_id = Column(Integer, ForeignKey("leads.id", ondelete="SET NULL"), index=True)
    owner_id = Column(String(36), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    email = Column(String(254))
    phone_e164 = Column(String(20))
    whatsapp = Column(Boolean)  # None = ainda não se sabe
    cpf = Column(String(11))
    job_title = Column(String(120))
    source = Column(String(60), nullable=False, default="manual")
    legal_basis = Column(String(20), nullable=False, default="legitimate_interest")
    opted_out_at = Column(DateTime(timezone=True))
    #: Campos criados pela organização: {"id do campo": valor}.
    custom = Column(JSON, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    lead = orm_relationship("Lead")
    tags = orm_relationship(Tag, secondary="contact_tags", order_by=Tag.name,
                            passive_deletes=True)

    __table_args__ = (
        CheckConstraint("legal_basis IN ('consent','legitimate_interest')",
                        name="ck_contacts_legal_basis"),
        Index("ix_contacts_org_email", "org_id", "email"),
        Index("ix_contacts_org_phone", "org_id", "phone_e164"),
        Index("ix_contacts_org_cpf", "org_id", "cpf"),
    )


class Deal(Base):
    """Uma negociação com valor e desfecho. A mesma empresa pode ter várias."""
    __tablename__ = "deals"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    stage_id = Column(Integer, ForeignKey("stages.id", ondelete="RESTRICT"),
                      nullable=False, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id", ondelete="SET NULL"), index=True)
    contact_id = Column(Integer, ForeignKey("contacts.id", ondelete="SET NULL"), index=True)
    owner_id = Column(String(36), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    value_cents = Column(BigInteger, nullable=False, default=0)
    currency = Column(String(3), nullable=False, default="BRL")
    status = Column(String(10), nullable=False, default="open")   # open | won | lost
    lost_reason = Column(String(300))
    stage_since = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    closed_at = Column(DateTime(timezone=True))
    expected_close = Column(Date)
    source = Column(String(60))
    #: Campos criados pela organização: {"id do campo": valor}.
    custom = Column(JSON, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    lead = orm_relationship("Lead")
    tags = orm_relationship(Tag, secondary="deal_tags", order_by=Tag.name,
                            passive_deletes=True)
    contact = orm_relationship("Contact")
    stage = orm_relationship("Stage")

    __table_args__ = (
        CheckConstraint("status IN ('open','won','lost')", name="ck_deals_status"),
        CheckConstraint("value_cents >= 0", name="ck_deals_value"),
        CheckConstraint("status <> 'lost' OR lost_reason IS NOT NULL", name="ck_deals_lost_reason"),
        Index("ix_deals_org_status", "org_id", "status"),
    )


class DealEvent(Base):
    __tablename__ = "deal_events"

    id = Column(Integer, primary_key=True)
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    user_id = Column(String(36), nullable=False)
    kind = Column(String(20), nullable=False)  # created | moved | edited | won | lost | reopened
    detail = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


# ── Produtos e orçamentos ───────────────────────────────────────────────────

deal_tags = Table(
    "deal_tags", Base.metadata,
    Column("deal_id", ForeignKey("deals.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
)

contact_tags = Table(
    "contact_tags", Base.metadata,
    Column("contact_id", ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class SavedFilter(Base):
    """Filtro com grupos E/OU guardado para reusar (segmentação)."""
    __tablename__ = "saved_filters"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    user_id = Column(String(36), nullable=False)
    entity = Column(String(10), nullable=False)   # deal | contact
    name = Column(String(80), nullable=False)
    definition = Column(JSON, nullable=False)
    shared = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("entity IN ('deal','contact','company','search')", name="ck_saved_filters_entity"),
    )


class Invite(Base):
    """Convite para entrar na organização. O código do link só existe no e-mail."""
    __tablename__ = "invites"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    email = Column(String(254), nullable=False)
    role = Column(String(10), nullable=False, default="seller")
    # Papel apagado leva o convite junto: sem ele, a pessoa entraria com mais acesso.
    role_id = Column(Integer, ForeignKey("roles.id", ondelete="CASCADE"), index=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="SET NULL"), index=True)
    token_hash = Column(String(64), nullable=False, unique=True)
    invited_by = Column(String(36), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    accepted_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("role IN ('admin','seller')", name="ck_invites_role"),
    )


class CustomField(Base):
    """Campo que a organização acrescenta a negócios ou pessoas."""
    __tablename__ = "custom_fields"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    entity = Column(String(10), nullable=False)   # deal | contact
    label = Column(String(80), nullable=False)
    kind = Column(String(10), nullable=False)
    options = Column(JSON, nullable=False, default=list)
    required = Column(Boolean, nullable=False, default=False)
    active = Column(Boolean, nullable=False, default=True)
    position = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("org_id", "entity", "label", name="uq_custom_field_label"),
        CheckConstraint("entity IN ('deal','contact','company')", name="ck_custom_fields_entity"),
        CheckConstraint("kind IN ('text','number','money','date','time','phone','boolean','choice',"
                        "'multi','email','link','longtext')",
                        name="ck_custom_fields_kind"),
    )


class CatalogItem(Base):
    """Opção de uma lista configurável: motivos de perda e origens."""
    __tablename__ = "catalog_items"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(20), nullable=False)   # lost_reason | source
    name = Column(String(60), nullable=False)
    position = Column(Integer, nullable=False, default=0)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("org_id", "kind", "name", name="uq_catalog_item"),
        CheckConstraint("kind IN ('lost_reason','source')", name="ck_catalog_items_kind"),
    )


class Product(Base):
    """Item do catálogo da organização: produto ou serviço."""
    __tablename__ = "products"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(200), nullable=False)
    code = Column(String(60))
    description = Column(Text)
    kind = Column(String(10), nullable=False, default="product")   # product | service
    unit = Column(String(20), nullable=False, default="un")
    category = Column(String(60))
    price_cents = Column(BigInteger, nullable=False, default=0)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("org_id", "code", name="uq_product_org_code"),
        CheckConstraint("kind IN ('product','service')", name="ck_products_kind"),
        CheckConstraint("price_cents >= 0", name="ck_products_price"),
    )


class Quote(Base):
    """Orçamento de um negócio. O total é calculado no servidor."""
    __tablename__ = "quotes"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    number = Column(Integer, nullable=False)
    status = Column(String(10), nullable=False, default="draft")
    valid_until = Column(Date)
    notes = Column(Text)
    total_cents = Column(BigInteger, nullable=False, default=0)
    #: Código do link que o cliente abre sem login. Nulo enquanto não há link.
    public_token = Column(String(64), unique=True, index=True)
    sent_at = Column(DateTime(timezone=True))
    viewed_at = Column(DateTime(timezone=True))
    answered_at = Column(DateTime(timezone=True))
    answered_by = Column(String(200))
    answer_note = Column(String(500))
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    deal = orm_relationship("Deal")
    items = orm_relationship("QuoteItem", order_by="QuoteItem.position",
                             cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("org_id", "number", name="uq_quote_org_number"),
        CheckConstraint("status IN ('draft','sent','approved','rejected')",
                        name="ck_quotes_status"),
        CheckConstraint("total_cents >= 0", name="ck_quotes_total"),
        Index("ix_quotes_org_status", "org_id", "status"),
    )


class QuoteItem(Base):
    """Linha do orçamento, com nome e preço copiados do produto na hora."""
    __tablename__ = "quote_items"

    id = Column(Integer, primary_key=True)
    quote_id = Column(Integer, ForeignKey("quotes.id", ondelete="CASCADE"),
                      nullable=False, index=True)
    product_id = Column(Integer, ForeignKey("products.id", ondelete="SET NULL"), index=True)
    position = Column(Integer, nullable=False)
    description = Column(String(500), nullable=False)
    unit = Column(String(20), nullable=False, default="un")
    quantity = Column(Numeric(12, 3), nullable=False)
    unit_cents = Column(BigInteger, nullable=False)
    discount_pct = Column(Numeric(5, 2), nullable=False, default=0)

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_quote_items_quantity"),
        CheckConstraint("unit_cents >= 0", name="ck_quote_items_unit"),
        CheckConstraint("discount_pct BETWEEN 0 AND 100", name="ck_quote_items_discount"),
    )


class MessageTemplate(Base):
    """Texto pronto de e-mail ou WhatsApp, com variáveis como {{nome}}."""
    __tablename__ = "message_templates"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    channel = Column(String(10), nullable=False)   # email | whatsapp
    name = Column(String(80), nullable=False)
    subject = Column(String(200))
    body = Column(Text, nullable=False)
    created_by = Column(String(36), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("org_id", "channel", "name", name="uq_message_template"),
        CheckConstraint("channel IN ('email','whatsapp')", name="ck_message_templates_channel"),
    )


class PriceTable(Base):
    """Lista de preços alternativa, como "Atacado"."""
    __tablename__ = "price_tables"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(80), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    items = orm_relationship("PriceTableItem", cascade="all, delete-orphan", passive_deletes=True)

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_price_table_name"),)


class PriceTableItem(Base):
    __tablename__ = "price_table_items"

    table_id = Column(Integer, ForeignKey("price_tables.id", ondelete="CASCADE"), primary_key=True)
    product_id = Column(Integer, ForeignKey("products.id", ondelete="CASCADE"), primary_key=True,
                        index=True)
    price_cents = Column(BigInteger, nullable=False)

    __table_args__ = (CheckConstraint("price_cents >= 0", name="ck_price_table_items_price"),)


class BookingPage(Base):
    """Página pública em que o cliente escolhe um horário com a pessoa da equipe."""
    __tablename__ = "booking_pages"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    slug = Column(String(60), nullable=False, unique=True)
    title = Column(String(120), nullable=False)
    description = Column(String(500))
    duration_min = Column(Integer, nullable=False, default=30)
    buffer_min = Column(Integer, nullable=False, default=0)
    notice_hours = Column(Integer, nullable=False, default=4)
    max_days = Column(Integer, nullable=False, default=30)
    #: Horário de Brasília por dia da semana (0 = segunda): {"0": [["09:00", "12:00"]]}.
    availability = Column(JSON, nullable=False, default=dict)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("duration_min > 0 AND buffer_min >= 0 AND notice_hours >= 0 "
                        "AND max_days > 0", name="ck_booking_pages_numbers"),
    )


class Booking(Base):
    __tablename__ = "bookings"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True)
    page_id = Column(Integer, ForeignKey("booking_pages.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    user_id = Column(String(36), nullable=False)
    contact_id = Column(Integer, ForeignKey("contacts.id", ondelete="SET NULL"), index=True)
    activity_id = Column(Integer, ForeignKey("activities.id", ondelete="SET NULL"), index=True)
    name = Column(String(200), nullable=False)
    email = Column(String(254), nullable=False)
    phone = Column(String(30))
    note = Column(String(500))
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(10), nullable=False, default="confirmed")   # confirmed | cancelled
    cancel_token = Column(String(64), nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('confirmed','cancelled')", name="ck_bookings_status"),
        CheckConstraint("ends_at > starts_at", name="ck_bookings_period"),
        # Duas pessoas não reservam o mesmo início com o mesmo vendedor.
        Index("uq_bookings_slot", "user_id", "starts_at", unique=True,
              postgresql_where=text("status = 'confirmed'"),
              sqlite_where=text("status = 'confirmed'")),
    )


class Notification(Base):
    """Aviso para uma pessoa da equipe. Criar sempre por `services/notificacoes.avisar`."""
    __tablename__ = "notifications"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), nullable=False)
    kind = Column(String(30), nullable=False)
    title = Column(String(200), nullable=False)
    link = Column(String(200))
    read_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (Index("ix_notifications_user_read", "user_id", "read_at"),)


class PushSubscription(Base):
    """Navegador que aceitou receber avisos."""
    __tablename__ = "push_subscriptions"

    id = Column(Integer, primary_key=True)
    user_id = Column(String(36), nullable=False, index=True)
    endpoint = Column(String(1000), nullable=False, unique=True)
    p256dh = Column(String(200), nullable=False)
    auth = Column(String(100), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class StageTask(Base):
    """Tarefa criada sozinha quando um negócio entra na etapa."""
    __tablename__ = "stage_tasks"

    id = Column(Integer, primary_key=True)
    stage_id = Column(Integer, ForeignKey("stages.id", ondelete="CASCADE"), nullable=False,
                      index=True)
    type = Column(String(20), nullable=False)   # call | email | meeting | task
    notes = Column(String(500), nullable=False)
    due_days = Column(Integer, nullable=False, default=0)
    position = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("type IN ('call','email','meeting','task')", name="ck_stage_tasks_type"),
        CheckConstraint("due_days BETWEEN 0 AND 365", name="ck_stage_tasks_due"),
    )


class LeadForm(Base):
    """Formulário público que recebe interessados."""
    __tablename__ = "lead_forms"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True)
    slug = Column(String(60), nullable=False, unique=True)
    name = Column(String(120), nullable=False)
    title = Column(String(200), nullable=False)
    description = Column(String(1000))
    fields = Column(JSON, nullable=False, default=list)
    button_text = Column(String(60), nullable=False, default="Enviar")
    success_text = Column(String(500), nullable=False, default="Recebemos seus dados. Obrigado!")
    owner_id = Column(String(36))
    #: Etapa em que nasce um negócio a cada envio. Nula: só entra na caixa.
    stage_id = Column(Integer, ForeignKey("stages.id", ondelete="SET NULL"), index=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class FormSubmission(Base):
    """Envio de um formulário: é a caixa de leads."""
    __tablename__ = "form_submissions"

    id = Column(Integer, primary_key=True)
    org_id = Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False)
    form_id = Column(Integer, ForeignKey("lead_forms.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    data = Column(JSON, nullable=False, default=dict)
    utm = Column(JSON, nullable=False, default=dict)
    status = Column(String(10), nullable=False, default="new")   # new | accepted | discarded
    contact_id = Column(Integer, ForeignKey("contacts.id", ondelete="SET NULL"), index=True)
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="SET NULL"), index=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('new','accepted','discarded')",
                        name="ck_form_submissions_status"),
        Index("ix_form_submissions_org_status", "org_id", "status"),
    )


class ConversationNote(Base):
    """Nota interna da equipe. Fica fora de `wa_messages` para nunca ir ao cliente nem à IA."""
    __tablename__ = "conversation_notes"

    id = Column(Integer, primary_key=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    user_id = Column(String(36), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


conversation_tags = Table(
    "conversation_tags", Base.metadata,
    Column("conversation_id", Integer, ForeignKey("conversations.id", ondelete="CASCADE"),
           primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True,
           index=True),
)


# ── Rodada 17: busca de clientes, créditos, e-mail, filas, papéis e arquivos ──

def _org_fk():
    return Column(String(36), ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True)


def _criado():
    return Column(DateTime(timezone=True), default=utcnow, nullable=False)


lead_tags = Table(
    "lead_tags", Base.metadata,
    Column("lead_id", Integer, ForeignKey("leads.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class CompanyList(Base):
    """Lista de empresas montada na busca, antes de virarem empresas do CRM."""
    __tablename__ = "company_lists"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    user_id = Column(String(36), nullable=False)
    name = Column(String(80), nullable=False)
    created_at = _criado()


class CompanyListItem(Base):
    __tablename__ = "company_list_items"

    id = Column(Integer, primary_key=True)
    list_id = Column(Integer, ForeignKey("company_lists.id", ondelete="CASCADE"), nullable=False)
    cnpj = Column(String(14), nullable=False)
    uf = Column(String(2), nullable=False)
    data = Column(JSON, nullable=False, default=dict)
    created_at = _criado()

    __table_args__ = (UniqueConstraint("list_id", "cnpj", name="uq_company_list_cnpj"),)


class CreditEntry(Base):
    """Extrato de créditos. `key` impede cobrar duas vezes pela mesma revelação."""
    __tablename__ = "credit_entries"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    user_id = Column(String(36), nullable=False)
    provider = Column(String(20), nullable=False, default="lusha")
    operation = Column(String(20), nullable=False)
    credits = Column(Integer, nullable=False, default=0)
    status = Column(String(10), nullable=False, default="done")   # pending | done | failed
    lead_id = Column(Integer, ForeignKey("leads.id", ondelete="SET NULL"))
    contact_id = Column(Integer, ForeignKey("contacts.id", ondelete="SET NULL"))
    description = Column(String(200))
    key = Column(String(120), nullable=False)
    created_at = _criado()

    __table_args__ = (
        UniqueConstraint("org_id", "key", name="uq_credit_entry_key"),
        CheckConstraint("status IN ('pending','done','failed')", name="ck_credit_entries_status"),
        Index("ix_credit_entries_user_created", "user_id", "created_at"),
    )


class EmailAccount(Base):
    """Caixa de e-mail que a pessoa conectou. Só o dono dela envia por aqui."""
    __tablename__ = "email_accounts"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    user_id = Column(String(36), nullable=False, index=True)
    address = Column(String(254), nullable=False)
    sender_name = Column(String(120))
    smtp_host = Column(String(255), nullable=False)
    smtp_port = Column(Integer, nullable=False)
    imap_host = Column(String(255))
    imap_port = Column(Integer)
    username = Column(String(254), nullable=False)
    secret = Column(SegredoCriptografado, nullable=False)
    signature = Column(Text)
    active = Column(Boolean, nullable=False, default=True, server_default=true())
    last_error = Column(String(300))
    last_sync_at = Column(DateTime(timezone=True))
    last_uid = Column(BigInteger)
    created_at = _criado()

    __table_args__ = (UniqueConstraint("user_id", "address", name="uq_email_account_address"),)


class EmailMessage(Base):
    __tablename__ = "email_messages"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    account_id = Column(Integer, ForeignKey("email_accounts.id", ondelete="SET NULL"))
    user_id = Column(String(36), nullable=False, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id", ondelete="SET NULL"), index=True)
    contact_id = Column(Integer, ForeignKey("contacts.id", ondelete="SET NULL"), index=True)
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="SET NULL"), index=True)
    direction = Column(String(3), nullable=False)
    message_id = Column(String(255), nullable=False)
    thread_key = Column(String(255), index=True)
    from_address = Column(String(254), nullable=False)
    to_address = Column(String(254), nullable=False)
    subject = Column(String(300))
    body = Column(Text)
    status = Column(String(10), nullable=False, default="sent")
    error = Column(String(300))
    read_at = Column(DateTime(timezone=True))
    sent_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_at = _criado()

    __table_args__ = (
        UniqueConstraint("account_id", "message_id", name="uq_email_message"),
        CheckConstraint("direction IN ('in','out')", name="ck_email_messages_direction"),
        CheckConstraint("status IN ('sending','sent','failed','received')",
                        name="ck_email_messages_status"),
    )


class ContactConsent(Base):
    """Aceite ou recusa por canal. Sem linha = segue a regra geral da pessoa."""
    __tablename__ = "contact_consents"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    contact_id = Column(Integer, ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False)
    channel = Column(String(10), nullable=False)
    status = Column(String(3), nullable=False)
    source = Column(String(40), nullable=False, default="manual")
    note = Column(String(300))
    user_id = Column(String(36))
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("contact_id", "channel", name="uq_contact_consent_channel"),
        CheckConstraint("channel IN ('email','whatsapp','phone','sms')",
                        name="ck_contact_consents_channel"),
        CheckConstraint("status IN ('in','out')", name="ck_contact_consents_status"),
    )


class WaTemplate(Base):
    """Modelo oficial do WhatsApp, aprovado pela Meta para falar fora das 24 horas."""
    __tablename__ = "wa_templates"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    user_id = Column(String(36), nullable=False)
    name = Column(String(120), nullable=False)
    language = Column(String(10), nullable=False, default="pt_BR")
    category = Column(String(20), nullable=False)
    components = Column(JSON, nullable=False, default=list)
    status = Column(String(20), nullable=False, default="draft")
    meta_id = Column(String(60))
    rejected_reason = Column(String(300))
    synced_at = Column(DateTime(timezone=True))
    created_at = _criado()

    __table_args__ = (
        UniqueConstraint("org_id", "user_id", "name", "language", name="uq_wa_template_name"),
    )


class ServiceQueue(Base):
    """Fila de atendimento: quem recebe as conversas novas."""
    __tablename__ = "service_queues"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    name = Column(String(80), nullable=False)
    mode = Column(String(12), nullable=False, default="manual")
    is_default = Column(Boolean, nullable=False, default=False, server_default=false())
    last_user_id = Column(String(36))
    created_at = _criado()

    __table_args__ = (
        UniqueConstraint("org_id", "name", name="uq_service_queue_name"),
        CheckConstraint("mode IN ('manual','rotation')", name="ck_service_queues_mode"),
    )


class ServiceQueueMember(Base):
    __tablename__ = "service_queue_members"

    queue_id = Column(Integer, ForeignKey("service_queues.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(String(36), primary_key=True)


class Role(Base):
    """Papel criado pela equipe. O vendedor com papel segue estas permissões."""
    __tablename__ = "roles"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    name = Column(String(60), nullable=False)
    permissions = Column(JSON, nullable=False, default=dict)
    created_at = _criado()

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_role_name"),)


class Team(Base):
    """Grupo de pessoas dentro da organização."""
    __tablename__ = "teams"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    name = Column(String(80), nullable=False)
    created_at = _criado()

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_team_name"),)


class TeamMember(Base):
    __tablename__ = "team_members"

    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(String(36), primary_key=True)
    leader = Column(Boolean, nullable=False, default=False, server_default=false())


activity_participants = Table(
    "activity_participants", Base.metadata,
    Column("activity_id", Integer, ForeignKey("activities.id", ondelete="CASCADE"),
           primary_key=True),
    Column("user_id", String(36), primary_key=True, index=True),
)


class DealFile(Base):
    """Arquivo anexado ao negócio."""
    __tablename__ = "deal_files"

    id = Column(Integer, primary_key=True)
    org_id = _org_fk()
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), nullable=False)
    name = Column(String(200), nullable=False)
    mime = Column(String(120), nullable=False)
    size = Column(Integer, nullable=False)
    content = deferred(Column(LargeBinary, nullable=False))
    created_at = _criado()


#: Revisão mais recente em alembic/versions. Precisa acompanhar a última
#: migração criada — o teste tests/test_migracoes.py falha se divergir.
ALEMBIC_HEAD = "e3b8d15f7a29"


def _stamp_alembic_head() -> None:
    """
    Marca o banco como já estando na revisão mais recente.

    Schema criado por `create_all` (desenvolvimento e testes) é idêntico ao que
    as migrações produzem, mas o Alembic não sabe disso: sem o carimbo, um
    `alembic upgrade head` tentaria criar tudo de novo e falharia com "tabela
    já existe". Feito por SQL direto de propósito — o Alembic é ferramenta de
    desenvolvimento e não precisa estar instalado em produção.
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    tabelas = set(inspector.get_table_names())
    with engine.begin() as conn:
        if "alembic_version" not in tabelas:
            conn.execute(text(
                "CREATE TABLE alembic_version ("
                "version_num VARCHAR(32) NOT NULL, "
                "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
            ))
        atual = conn.execute(text("SELECT version_num FROM alembic_version")).fetchone()
        if atual is None:
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:v)"),
                {"v": ALEMBIC_HEAD},
            )


def _revisao_do_banco():
    from sqlalchemy import inspect, text

    if not inspect(engine).has_table("alembic_version"):
        return None
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


def _proteger_tabelas() -> None:
    """
    Liga o RLS em toda tabela do app que estiver sem.

    O `create_all` cria tabela aberta, e o Supabase publica o schema `public`
    pela API REST: quando o deploy chega antes da migração, a tabela nova fica
    legível com a chave pública. O motivo de RLS sem política bastar está na
    migração 0006.
    """
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import text

    with engine.begin() as conn:
        abertas = {linha[0] for linha in conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND NOT rowsecurity"
        ))}
        for tabela in sorted(abertas & set(Base.metadata.tables)):
            logger.warning("Tabela %s sem RLS; ligando agora.", tabela)
            conn.execute(text(f'ALTER TABLE public."{tabela}" ENABLE ROW LEVEL SECURITY'))


def init_db():
    """
    Garante o schema no ambiente local.

    Em produção a fonte da verdade é o Alembic (`alembic upgrade head`, ver
    docs/MIGRACOES.md). Aqui o create_all continua servindo desenvolvimento e
    testes — onde criar do zero é mais rápido do que aplicar o histórico — e o
    carimbo mantém os dois mundos compatíveis.
    """
    revisao = _revisao_do_banco()
    if engine.dialect.name == "postgresql" and revisao not in (None, ALEMBIC_HEAD):
        # Criar as tabelas aqui deixaria o banco pela metade e faria a migração
        # falhar depois com "already exists".
        logger.error("Banco na revisão %s, código na %s. Aplique as migrações; "
                     "nada foi alterado.", revisao, ALEMBIC_HEAD)
        _proteger_tabelas()
        return
    Base.metadata.create_all(bind=engine)
    _sync_schema()
    _proteger_tabelas()
    try:
        _stamp_alembic_head()
    except Exception:
        # Carimbo é conveniência: banco sem permissão de DDL não pode impedir
        # a aplicação de subir por causa disso.
        logger.warning("Não foi possível carimbar a revisão do Alembic.", exc_info=True)
