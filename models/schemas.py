from datetime import date, datetime, UTC
from typing import Optional, List, Any, Dict, Literal
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from services.atividades import Prazo
from services.phone_normalizer import normalize_input


def _telefone_e_celular(phone: Optional[str]) -> Optional[bool]:
    """
    None quando não há telefone ou o formato não permite dizer.

    Serve para a tela avisar que o número guardado atende numa central: é o
    telefone da empresa que a coleta encontra, e mandar mensagem para ele não
    alcança o decisor.
    """
    if not phone:
        return None
    dados = normalize_input(phone)
    return dados["is_mobile"] if dados else None


class EnrichRequest(BaseModel):
    domain: str


class DecisoresRequest(BaseModel):
    lead_id: int
    roles: List[str]


class DecisionMakerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    name: Optional[str] = None
    title_searched: Optional[str] = None
    title_found: Optional[str] = None
    snippet: Optional[str] = None
    linkedin_url: Optional[str] = None
    probable_emails: Optional[List[Any]] = None  # aceita lista de dicts
    match_confidence: Optional[str] = None
    phone: Optional[str] = None
    #: O número tem WhatsApp? Nulo = ainda não se sabe.
    whatsapp: Optional[bool] = None
    #: O número é da empresa, não da pessoa (services/whatsapp_decisor.py).
    phone_geral: Optional[bool] = None

    # ── Prospecting ────────────────────────────────────────────────────────
    # `lusha_contact_id` sai de propósito: é a chave que gasta crédito de quem
    # a tiver, e a tela não precisa dela — quem revela é o backend, pelo id
    # interno do contato.
    revealed: Optional[bool] = None
    can_reveal: Optional[List[Any]] = None
    data_points: Optional[Dict[str, Any]] = None
    department: Optional[str] = None
    seniority: Optional[str] = None
    location: Optional[str] = None
    company_industries: Optional[List[Any]] = None
    source: Optional[str] = None
    is_primary: Optional[bool] = False

    @computed_field
    @property
    def phone_is_mobile(self) -> Optional[bool]:
        return _telefone_e_celular(self.phone)

    @computed_field
    @property
    def email(self) -> Optional[str]:
        """Primeiro e-mail não inválido — o que a tela põe no botão de e-mail."""
        for e in self.probable_emails or []:
            if isinstance(e, dict) and e.get("email") and e.get("status") != "invalid":
                return e["email"]
        return None


class LeadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    raw_input_domain: str
    domain: Optional[str] = None
    company_name: Optional[str] = None
    website: Optional[str] = None
    linkedin_url: Optional[str] = None
    linkedin_confidence: Optional[str] = None
    mx_provider: Optional[str] = None
    mx_provider_confidence: Optional[str] = None
    mx_records: Optional[List[Any]] = None
    dns_report: Optional[Dict[str, Any]] = None
    hosting_provider: Optional[str] = None
    employee_count: Optional[Any] = None
    employee_count_linkedin: Optional[int] = None
    sector: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    corporate_email: Optional[str] = None
    phone: Optional[str] = None
    status: str
    site_block_reason: Optional[str] = None
    stage: Optional[str] = "novo"
    tier: Optional[int] = None
    tier_auto: Optional[int] = None
    tier_manual: Optional[int] = None
    tier_reason: Optional[str] = None
    tier_details: Optional[Dict[str, Any]] = None
    relationship: Optional[str] = None
    cadence: Optional[str] = None
    cadence_attempt: Optional[int] = 0
    first_contact_at: Optional[datetime] = None
    ai_summary: Optional[str] = None
    created_at: datetime

    @computed_field
    @property
    def phone_is_mobile(self) -> Optional[bool]:
        return _telefone_e_celular(self.phone)


class LeadListOut(LeadOut):
    """
    Ficha na listagem: sem o relatório DNS.

    O relatório completo (hosts, TXT, registros) fica guardado dentro de
    `dns_report` e chega a dezenas de KB por lead — cem deles na tela do
    Histórico seriam megabytes que nenhuma coluna da tabela usa. A ficha
    individual (`GET /api/leads/{id}`) continua devolvendo tudo.
    """
    dns_report: Optional[Dict[str, Any]] = Field(default=None, exclude=True)
    mx_records: Optional[List[Any]] = Field(default=None, exclude=True)
    #: O caminho do fluxograma só é lido no modal "por que Tier X?".
    tier_details: Optional[Dict[str, Any]] = Field(default=None, exclude=True)

    @computed_field
    @property
    def tier_needs_review(self) -> bool:
        """
        Tier suposto (porte não encontrado) ou ausente — o filtro "Revisar".
        Lê `tier_details` mesmo com ele fora da resposta: `exclude` só tira o
        campo do JSON, não do objeto.
        """
        if self.status in ("pending", "failed"):
            return False
        if self.tier_manual:
            return False
        detalhes = self.tier_details or {}
        return self.tier is None or bool(detalhes.get("needs_review"))


class DnsReportResponse(BaseModel):
    success: bool
    cached: bool = False
    report: Optional[Dict[str, Any]] = None
    message: Optional[str] = None


class EnrichResponse(BaseModel):
    success: bool
    message: str
    data: Optional[LeadOut] = None


class DecisoresResponse(BaseModel):
    success: bool
    message: str
    decisores: List[DecisionMakerOut] = []


class ContatosResponse(BaseModel):
    """
    Lista paginada de contatos de uma empresa.

    Carrega `fonte` porque as duas origens têm garantias diferentes e a tela
    precisa explicar isso: o caminho pago devolve contatos verificados com
    e-mail e celular reveláveis; o gratuito devolve quem foi possível achar em
    fonte pública, sem celular. Esconder qual respondeu faria o usuário
    culpar o produto por um limite que é da fonte.
    """
    success: bool
    message: str
    fonte: str                    # lusha | free
    total: int = 0
    page: int = 0
    page_size: int = 20
    contatos: List[DecisionMakerOut] = []
    erro: Optional[str] = None    # preenchido quando a Lusha recusou


class RevelarRequest(BaseModel):
    #: ["emails"] | ["phones"] | None (= tudo que `canReveal` permitir).
    #: Existe para o usuário poder pagar 1 crédito por e-mail sem pagar os 5
    #: do telefone.
    reveal: Optional[List[str]] = None


class RevelarResponse(BaseModel):
    success: bool
    message: str
    contato: Optional[DecisionMakerOut] = None
    #: True quando o dado já estava gravado e nenhum crédito foi gasto.
    ja_revelado: bool = False
    creditos_gastos: Optional[int] = None


# ── Execução comercial ────────────────────────────────────────────────────────

class ActivityCreate(BaseModel):
    type: str                          # call | email | meeting | note | task
    outcome: Optional[str] = None      # para type=call
    notes: Optional[str] = None
    due_at: Optional[Prazo] = None  # para type=task/meeting manuais
    meeting_at: Optional[Prazo] = None  # quando outcome=meeting_scheduled


class ActivityUpdate(BaseModel):
    completed: Optional[bool] = None
    due_at: Optional[Prazo] = None
    notes: Optional[str] = None


class ActivityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    lead_id: Optional[int] = None
    deal_id: Optional[int] = None
    deal_title: Optional[str] = None
    type: str
    outcome: Optional[str] = None
    notes: Optional[str] = None
    due_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    step: Optional[str] = None
    decision_maker_id: Optional[int] = None

    @field_validator("due_at", "completed_at", "created_at")
    @classmethod
    def _sempre_utc(cls, v: Optional[datetime]) -> Optional[datetime]:
        """
        Toda data do banco é UTC, mas o SQLite devolve sem fuso — e sem o
        "+00:00" o navegador lê "12:00" como hora local, e a tarefa das 9h de
        Brasília aparece ao meio-dia. Saindo com fuso, a tela converte certo.
        """
        if v is not None and v.tzinfo is None:
            return v.replace(tzinfo=UTC)
        return v


class ActivityLink(BaseModel):
    id: int
    name: Optional[str] = None
    domain: Optional[str] = None


class ActivityDealLink(BaseModel):
    id: int
    title: str


class ActivityItem(BaseModel):
    id: int
    type: str
    step: Optional[str] = None
    outcome: Optional[str] = None
    notes: Optional[str] = None
    due_at: datetime
    completed_at: Optional[datetime] = None
    lead: Optional[ActivityLink] = None
    deal: Optional[ActivityDealLink] = None


class ActivityPage(BaseModel):
    activities: List[ActivityItem]
    total: int
    page: int
    per_page: int


class ActivityResponse(BaseModel):
    success: bool
    message: str
    activity: ActivityOut
    derived: List[ActivityOut] = []    # follow-ups/reuniões criados por regra
    lead_stage: Optional[str] = None


class StageUpdate(BaseModel):
    stage: str


class ChatTurn(BaseModel):
    """Uma troca anterior da conversa, guardada na aba do navegador."""
    role: Literal["user", "assistant"]
    content: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    """Pergunta ao chat de IA (services/crm_chat.py)."""
    pergunta: str = Field(min_length=1, max_length=2000)
    historico: List[ChatTurn] = Field(default_factory=list, max_length=40)
    #: Ids dos leads citados com @. Os de outra conta são ignorados no serviço.
    mencionados: List[int] = Field(default_factory=list, max_length=10)


class LeadUpdate(BaseModel):
    """
    Correção manual da ficha. Campo ausente não é tocado; string vazia no
    telefone apaga o valor.

    - `phone`: o campo que a coleta erra com mais frequência.
    - `employees`: o porte, quando a coleta não achou — sem ele o tier não sai.
    - `relationship`: marcar "já é cliente" à mão (vira Tier 4).
    """
    phone: Optional[str] = None
    employees: Optional[int] = Field(default=None, ge=1, le=10_000_000)
    relationship: Optional[str] = None


class DecisionMakerUpdate(BaseModel):
    """Contato do decisor, corrigido por quem está prospectando."""
    name: Optional[str] = Field(default=None, max_length=255)
    title: Optional[str] = Field(default=None, max_length=255)
    phone: Optional[str] = None
    email: Optional[str] = Field(default=None, max_length=320)
    linkedin_url: Optional[str] = Field(default=None, max_length=500)
    is_primary: Optional[bool] = None
    whatsapp: Optional[bool] = None


class DecisionMakerCreate(DecisionMakerUpdate):
    """Contato cadastrado à mão: o nome é o mínimo para existir."""
    name: str = Field(min_length=1, max_length=255)


# ── Tier e cadência ──────────────────────────────────────────────────────────

class TierUpdate(BaseModel):
    """Tier escolhido pelo vendedor. `None` devolve a decisão à régua."""
    tier: Optional[int] = Field(default=None, ge=1, le=4)


class CadenciaRequest(BaseModel):
    resultado: str
    notas: Optional[str] = Field(default=None, max_length=2000)
    reuniao_em: Optional[datetime] = None


class LoteRequest(BaseModel):
    dia: date
    total: int = Field(default=50, ge=1, le=500)
    #: {"1": 40, "2": 5, "3": 5}
    mix: Optional[Dict[str, int]] = None
    preview: bool = True


class ClientesRequest(BaseModel):
    texto: str = Field(min_length=1, max_length=200_000)
    kind: str = "skymail"


# ── WhatsApp ─────────────────────────────────────────────────────────────────

class WaStartRequest(BaseModel):
    """
    Pedido de primeiro contato.

    `phone` só é necessário quando o número certo não está guardado em lugar
    nenhum ainda; sem ele, o destino sai do decisor escolhido e, por último, do
    telefone da empresa.
    """
    lead_id: int
    phone: Optional[str] = None
    decision_maker_id: Optional[int] = None
    # O template aprovado pode ter uma variável no corpo (o nome da empresa).
    # Falso quando o template é fixo — mandar parâmetro a mais faz a Meta
    # recusar a mensagem.
    usar_nome_da_empresa: bool = True


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    lead_id: Optional[int] = None
    decision_maker_id: Optional[int] = None
    phone_e164: str
    channel: str
    ai_status: str
    window_expires_at: Optional[datetime] = None
    last_inbound_at: Optional[datetime] = None
    last_outbound_at: Optional[datetime] = None
    last_message_body: Optional[str] = None
    handoff_reason: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None


class WaStartResponse(BaseModel):
    success: bool
    message: str
    conversation: ConversationOut


class ConversationSeal(BaseModel):
    """
    O selo do card. Vem pronto do servidor porque o estado da conversa é uma
    regra de negócio, não uma decisão de tela: dois lugares calculando isso
    acabam discordando, e o usuário confia no que está vendo.
    """
    tom: str          # ativa | aguardando | assumida | pausada | encerrada
    rotulo: str       # o que aparece no selo
    explicacao: str   # o que isso significa, em uma frase


class ConversationCard(BaseModel):
    """Uma conversa na lista, com o que o card precisa mostrar."""
    id: int
    #: Nulo nas conversas de quem não é lead (Coexistência): clientes,
    #: fornecedores, conhecidos. A tela as separa e oferece vincular a um lead.
    lead_id: Optional[int] = None
    company_name: Optional[str] = None
    contato: Optional[str] = None       # nome do decisor, ou da agenda quando não há lead
    phone_e164: str
    ai_status: str
    selo: ConversationSeal
    last_message_body: Optional[str] = None
    last_inbound_at: Optional[datetime] = None
    last_outbound_at: Optional[datetime] = None
    handoff_reason: Optional[str] = None
    janela_aberta: bool = False
    aguardando_voce: bool = False
    updated_at: Optional[datetime] = None
    # Campos para o painel unificado (ficha + funil na mesma tela do chat).
    stage: Optional[str] = None
    janela_expira_em: Optional[str] = None


class WaMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    direction: str
    type: str
    body: Optional[str] = None
    template_name: Optional[str] = None
    status: Optional[str] = None
    sent_by: Optional[str] = None
    intent_detected: Optional[str] = None
    created_at: datetime


class AgendamentoOut(BaseModel):
    """Um compromisso futuro (Activity type=meeting) para o lead da conversa."""
    id: int
    quando: datetime
    ja_passou: bool
    notas: Optional[str] = None


class ConversationDetail(BaseModel):
    card: ConversationCard
    messages: List[WaMessageOut] = []
    # Ficha (planilha importada) e agendamentos do lead — para o painel
    # direito não precisar de uma segunda chamada a /api/leads/{id}.
    ficha: Optional[dict[str, str]] = None
    agendamentos: List[AgendamentoOut] = []


class ConversationLeadLink(BaseModel):
    """Vincula uma conversa sem lead (Coexistência) a um lead do usuário."""
    lead_id: int


class LeadSugestao(BaseModel):
    """Um lead candidato a vínculo, como a busca do painel da conversa mostra."""
    id: int
    company_name: Optional[str] = None
    domain: Optional[str] = None
    #: True quando o telefone do lead (ou de um decisor) é o desta conversa —
    #: a tela põe esses primeiro, porque é quase certamente a mesma pessoa.
    mesmo_telefone: bool = False


class ConversationAction(BaseModel):
    """
    Ação do usuário sobre a automação.

    Só quatro verbos, e nenhum deles escreve `ai_status` diretamente: quem
    traduz verbo em estado é o serviço, para a tela não poder inventar um
    estado que o portão não conhece.
    """
    acao: str          # pausar | assumir | retomar | encerrar
    motivo: Optional[str] = None


class WaReplyRequest(BaseModel):
    """Resposta escrita pelo próprio usuário, com a IA fora do caminho."""
    texto: str


class AuditEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: Optional[int] = None
    lead_id: Optional[int] = None
    acao: str
    ator: str
    detalhe: Optional[str] = None
    created_at: datetime


class WaMetrics(BaseModel):
    """
    Números da operação de WhatsApp no período.

    Sem estimativa de custo em reais: o preço do template muda por país e por
    categoria, e um valor inventado na tela vira uma decisão de negócio errada.
    O que aparece é a **contagem de convites**, que é o que se multiplica pela
    tabela atual da Meta.
    """
    dias: int
    conversas_iniciadas: int = 0
    convites_enviados: int = 0
    leads_que_responderam: int = 0
    taxa_de_resposta: float = 0.0        # 0 a 1
    respostas_da_ia: int = 0
    respostas_suas: int = 0
    handoffs: int = 0
    taxa_de_handoff: float = 0.0         # sobre as conversas com resposta
    motivos_de_handoff: List[Dict[str, Any]] = []
    viraram_cliente: int = 0
    pediram_para_parar: int = 0
    aguardando_voce: int = 0
    # Como a Meta classifica o número agora. None quando não dá para consultar.
    qualidade_do_numero: Optional[Dict[str, Any]] = None


# ── Extensão / Contact Intelligence ──────────────────────────────────────────

class ExtensionPairRequest(BaseModel):
    code: str
    device_label: Optional[str] = None


class ResolveRequest(BaseModel):
    """Contexto capturado do DOM da página que o usuário abriu no LinkedIn."""
    linkedin_url: Optional[str] = None
    linkedin_slug: Optional[str] = None
    full_name: Optional[str] = None
    headline: Optional[str] = None
    title: Optional[str] = None
    company_name: Optional[str] = None
    company_domain: Optional[str] = None
    company_linkedin_slug: Optional[str] = None
    location: Optional[str] = None
    photo_url: Optional[str] = None
    # true = pode usar rede para descobrir o domínio da empresa (mais lento)
    deep: bool = False


class ContactPreview(BaseModel):
    masked: Optional[str] = None
    has: bool = False
    confidence: int = 0
    status: Optional[str] = None
    is_company_phone: Optional[bool] = None


class ResolveResponse(BaseModel):
    person_id: Optional[int] = None
    full_name: Optional[str] = None
    title: Optional[str] = None
    seniority: Optional[str] = None
    department: Optional[str] = None
    company_name: Optional[str] = None
    company_domain: Optional[str] = None
    domain_confidence: Optional[int] = None
    linkedin_url: Optional[str] = None
    email: ContactPreview = ContactPreview()
    phone: ContactPreview = ContactPreview()
    known_pattern: bool = False
    likely_findable: bool = False
    already_revealed: bool = False
    blocked: bool = False
    needs_domain: bool = False


class RevealRequest(BaseModel):
    person_id: Optional[int] = None
    linkedin_slug: Optional[str] = None
    kind: str = "both"        # email | phone | both
    company_domain: Optional[str] = None


class RevealedEmail(BaseModel):
    email: str
    status: Optional[str] = None
    confidence: int = 0
    source: Optional[str] = None
    pattern: Optional[str] = None


class RevealedPhone(BaseModel):
    e164: str
    formatted: Optional[str] = None
    type: Optional[str] = None
    confidence: int = 0
    source: Optional[str] = None
    is_company_phone: bool = False


class RevealResponse(BaseModel):
    success: bool
    message: str
    person_id: Optional[int] = None
    full_name: Optional[str] = None
    title: Optional[str] = None
    company_name: Optional[str] = None
    company_domain: Optional[str] = None
    emails: List[RevealedEmail] = []
    phones: List[RevealedPhone] = []
    company_phone: Optional[str] = None
    from_cache: bool = False
    chain: List[str] = []


class CompanyContextRequest(BaseModel):
    domain: Optional[str] = None
    company_name: Optional[str] = None
    linkedin_slug: Optional[str] = None
    deep: bool = False


class CompanyPersonOut(BaseModel):
    person_id: int
    full_name: Optional[str] = None
    title: Optional[str] = None
    seniority: Optional[str] = None
    linkedin_url: Optional[str] = None
    source: Optional[str] = None
    email_preview: Optional[str] = None
    has_email: bool = False
    has_phone: bool = False


class CompanyContextResponse(BaseModel):
    domain: Optional[str] = None
    name: Optional[str] = None
    sector: Optional[str] = None
    location: Optional[str] = None
    cnpj: Optional[str] = None
    razao_social: Optional[str] = None
    situacao: Optional[str] = None
    porte: Optional[str] = None
    phones: List[Dict[str, Any]] = []
    main_email: Optional[str] = None
    email_pattern: Optional[str] = None
    pattern_confidence: int = 0
    employee_count: Optional[Any] = None
    people: List[CompanyPersonOut] = []
    lead_id: Optional[int] = None


class SaveRequest(BaseModel):
    person_id: int
    lead_id: Optional[int] = None
    note: Optional[str] = None


class ReportRequest(BaseModel):
    person_id: Optional[int] = None
    kind: str                      # email | phone | linkedin
    value: Optional[str] = None
    reason: Optional[str] = None


# ── Enriquecimento em lote ───────────────────────────────────────────────────

class BatchCreateRequest(BaseModel):
    """Aceita a lista pronta ou o texto cru (CSV colado, uma coluna, URLs)."""
    domains: Optional[List[str]] = None
    text: Optional[str] = None


class BatchCreateResponse(BaseModel):
    batch_id: str
    total: int
    ignorados: int = 0
    message: str


class BatchItemOut(BaseModel):
    domain: Optional[str] = None
    status: str
    result: Optional[str] = None
    lead_id: Optional[int] = None
    error: Optional[str] = None


class BatchProgressOut(BaseModel):
    batch_id: str
    total: int
    concluidos: int
    na_fila: int
    rodando: int
    com_erro: int
    finalizado: bool
    itens: List[BatchItemOut] = []


class BatchRunResponse(BaseModel):
    processed: int
    done: int
    failed: int
    remaining: int
    elapsed_ms: int
    progresso: BatchProgressOut


class OptOutRequest(BaseModel):
    """Pedido público de remoção (LGPD art. 18). Não exige conta."""
    kind: str                      # email | phone | linkedin
    value: str
    # Canal de confirmação. Para kind="email" é o próprio valor; para telefone
    # e LinkedIn é obrigatório, porque nenhum pedido vale sem confirmação.
    contact_email: Optional[str] = None
    reason: Optional[str] = None


# ── Importação de planilha e visão de grade ──────────────────────────────────
# A planilha importada é reproduzida célula a célula na tela; estes schemas
# carregam a ordem e o rótulo original de cada coluna, para o arquivo do
# usuário chegar igual do outro lado.

class SheetColumn(BaseModel):
    """Coluna da planilha, na ordem original do arquivo."""
    label: str                        # rótulo exato do cabeçalho ("📩 Email")
    field: Optional[str] = None       # campo do Lead que ela alimenta, se houver
    kind: str = "text"                # text | number | date | bool


class SheetSummary(BaseModel):
    name: str
    rows: int = 0
    columns: int = 0
    mapped_fields: List[str] = []
    score: int = 0


class ImportRowOut(BaseModel):
    """Linha lida do arquivo, com diagnóstico e todas as células preservadas."""
    row_number: int
    status: str                       # ok | invalid | duplicate_file | duplicate_db
    reason: Optional[str] = None
    cells: Dict[str, Any] = {}
    lead: Dict[str, Any] = {}


class ImportPreviewResponse(BaseModel):
    success: bool
    message: str
    batch_id: str
    filename: str
    sheet: str
    sheets: List[SheetSummary] = []
    columns: List[SheetColumn] = []
    total_rows: int = 0
    importable: int = 0
    counts: Dict[str, int] = {}
    truncated: bool = False
    rows: List[ImportRowOut] = []     # só as primeiras linhas, para conferência


class ImportCommitRequest(BaseModel):
    skip_existing: bool = True        # pula empresas que já estão no histórico
    skip_duplicates: bool = False     # pula linhas repetidas dentro do arquivo


class ImportCommitResponse(BaseModel):
    success: bool
    message: str
    batch_id: str
    created: int = 0
    skipped: int = 0


class ImportBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: Optional[str] = None
    sheet_name: Optional[str] = None
    row_count: int = 0
    enriched_count: int = 0
    created_at: datetime


class SheetRowOut(BaseModel):
    """Uma linha do grid: id do lead + valores por rótulo de coluna."""
    id: int
    sheet_row: Optional[int] = None
    status: str
    values: Dict[str, Any] = {}


class SheetResponse(BaseModel):
    batch: Optional[ImportBatchOut] = None
    batches: List[ImportBatchOut] = []
    columns: List[SheetColumn] = []
    system_columns: List[SheetColumn] = []
    rows: List[SheetRowOut] = []
    total: int = 0
    page: int = 1
    per_page: int = 100
    enrichable: int = 0               # linhas ainda não enriquecidas
    pending_ids: List[int] = []       # ids da fila, respeitando busca/filtro


class CellUpdate(BaseModel):
    lead_id: int
    column: str
    value: Optional[Any] = None


class SheetRowCreate(BaseModel):
    batch_id: Optional[str] = None
    values: Dict[str, Any] = {}


class SheetRowsDelete(BaseModel):
    ids: List[int]


# ── Simulador da IA de WhatsApp ──────────────────────────────────────────────
# A conversa de teste não existe no banco: estes modelos descrevem uma sessão
# em memória (services/wa/sandbox.py), e por isso nenhum deles tem `id`.

class SandboxStatus(BaseModel):
    """O que o simulador consegue fazer agora, e o que falta para funcionar."""
    ia_configurada: bool
    modelo: Optional[str] = None
    confianca_minima: float
    intencoes: List[str] = []
    dentro_do_horario: bool = False   # horário comercial: resposta completa
    pode_enviar_agora: bool = False   # fora disto a produção ficaria calada
    fora_do_horario: bool = False     # responde, mas em uma frase só


class SandboxMessageOut(BaseModel):
    """Uma mensagem da conversa de teste. `created_at` é epoch em segundos."""
    direction: str
    body: str
    created_at: float
    sent_by: Optional[str] = None
    intent_detected: Optional[str] = None


class SandboxTurn(BaseModel):
    """
    O raio-x de um turno: o que a IA entendeu e o que se decidiu com isso.

    É o que o simulador entrega além do chat. A conversa qualquer um vê; a
    intenção classificada, a confiança e a regra que ligou uma à outra não
    aparecem em lugar nenhum do produto.
    """
    acao: str                          # respondeu | chamou_humano | encerrou | nao_enviou
    intencao: Optional[str] = None
    confianca: float = 0.0
    confiavel: bool = False
    texto: Optional[str] = None
    motivo: Optional[str] = None
    erro: Optional[str] = None
    fora_do_horario: bool = False
    ms: int = 0


class SandboxSession(BaseModel):
    empresa: str
    mensagens: List[SandboxMessageOut] = []
    turnos: List[SandboxTurn] = []


class SandboxMessageRequest(BaseModel):
    texto: str
    # A trava de madrugada é da produção. Quem configura a IA às 23h precisa
    # poder testá-la às 23h — a tela continua mostrando o que a trava faria.
    ignorar_horario: bool = True


class SandboxResetRequest(BaseModel):
    empresa: Optional[str] = None
