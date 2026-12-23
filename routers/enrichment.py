import logging

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session
from models.database import get_db, DecisionMaker, Lead, Member, Profile
from models.schemas import (
    EnrichRequest, EnrichResponse, LeadOut,
    DecisoresRequest, DecisoresResponse, DecisionMakerOut,
    ContatosResponse, RevelarRequest, RevelarResponse,
)
from services import enrichment_service
from services.decision_finder import find_decision_makers
from services.empresas import dono_de, empresa_visivel, visiveis
from services import creditos
from services.creditos import Recusa
from services.people import pagos
from services.permissoes import conferir_empresa, exigir, pode_mexer
from services.providers import lusha_prospecting
from middleware.auth import get_current_user
from middleware.limites import limiter
from routers.auth import get_or_create_profile
from routers.deals import membro_atual
from routers.extension import _lusha_key_utilizavel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["enrichment"])


@router.post("/enrich", response_model=EnrichResponse,
             dependencies=[Depends(exigir("companies.create"))])
@limiter.limit("10/minute")
def enrich(
    request: Request,
    body: EnrichRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Busca avulsa: continua síncrona porque um domínio cabe no orçamento da
    requisição (~15-30 s) e o usuário está olhando para a tela esperando a
    ficha. Volume vai pela fila — ver routers/batch.py.
    """
    if not body.domain or not body.domain.strip():
        raise HTTPException(status_code=422, detail="Domínio não pode estar vazio.")

    user_id = current_user.get("sub")
    profile = get_or_create_profile(db, user_id, current_user.get("email"))

    outcome = enrichment_service.enrich_for_user(db, profile, body.domain)

    if outcome.error == enrichment_service.ERRO_DE_COLEGA:
        raise HTTPException(status_code=409, detail=outcome.message)
    if outcome.result == enrichment_service.RESULT_ERROR:
        raise HTTPException(status_code=500, detail=outcome.message)

    return EnrichResponse(
        success=outcome.result != enrichment_service.RESULT_FAILED,
        message=outcome.message,
        data=LeadOut.model_validate(outcome.lead),
    )


@router.post("/leads/{lead_id}/enrich", response_model=EnrichResponse,
             dependencies=[Depends(membro_atual)])
@limiter.limit("120/minute")
def enrich_existing_lead(
    request: Request,
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Enriquece uma ficha que já existe — as que vieram de planilha.

    É o que a fila da planilha chama, um lead por requisição: a coleta leva
    10–30 s e o maxDuration da função na Vercel é 60 s. O limite alto por
    minuto existe para a fila rodar várias em paralelo.
    """
    user_id = current_user.get("sub")
    lead = empresa_visivel(db, user_id, lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")
    conferir_empresa(db, user_id, lead)

    profile = get_or_create_profile(db, user_id, current_user.get("email"))

    outcome = enrichment_service.enrich_existing_lead(db, profile, lead)

    if outcome.error == "dominio_desconhecido":
        raise HTTPException(status_code=422, detail=outcome.message)
    if outcome.result == enrichment_service.RESULT_ERROR:
        raise HTTPException(status_code=500, detail=outcome.message)

    return EnrichResponse(
        success=outcome.result != enrichment_service.RESULT_FAILED,
        message=outcome.message,
        data=LeadOut.model_validate(outcome.lead),
    )


@router.post("/decisores", response_model=DecisoresResponse, dependencies=[Depends(membro_atual)])
@limiter.limit("20/minute")
def buscar_decisores(
    request: Request,
    body: DecisoresRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if not body.roles:
        raise HTTPException(status_code=422, detail="Informe pelo menos um cargo.")

    user_id = current_user.get("sub")
    lead = empresa_visivel(db, user_id, body.lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")
    conferir_empresa(db, user_id, lead)

    try:
        results = find_decision_makers(
            domain=lead.domain or lead.raw_input_domain,
            company_name=lead.company_name,
            roles=body.roles,
            limit=8,
            linkedin_url=lead.linkedin_url,
            # Com a sessão, os e-mails saem do padrão aprendido do domínio e os
            # decisores encontrados entram no banco global de pessoas.
            db=db,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao buscar decisores: {e}")

    saved = []
    for r in results:
        dm = DecisionMaker(
            lead_id=lead.id,
            name=r.get("name"),
            title_searched=r.get("title_searched"),
            title_found=r.get("title_found"),
            snippet=r.get("snippet"),
            linkedin_url=r.get("linkedin_url"),
            probable_emails=r.get("probable_emails"),
            match_confidence=r.get("match_confidence"),
            phone=r.get("phone"),
        )
        db.add(dm)
        saved.append(dm)

    # Buscar decisores é grátis: o Lusha só entra no clique em cada contato.
    db.commit()
    for dm in saved:
        db.refresh(dm)

    return DecisoresResponse(
        success=True,
        message=f"{len(saved)} decisor(es) encontrado(s)." if saved else "Nenhum decisor encontrado para os cargos informados.",
        decisores=[DecisionMakerOut.model_validate(d) for d in saved],
    )


# ── Contatos da empresa (Lusha Prospecting, com queda para o gratuito) ──────


def _cargos_padrao() -> List[str]:
    """Cargos do caminho gratuito. Só é usado quando não há Lusha conectada."""
    return ["founder", "ceo", "cto", "cfo", "vp", "president", "executive"]


def _contato_lusha_para_dm(lead_id: int, c: dict) -> DecisionMaker:
    """
    Contato do search → linha em `decision_makers`, ainda não revelado.

    E-mail e telefone ficam vazios de propósito: o search não os traz, e
    inventar um palpite aqui faria a tela mostrar dado fraco com cara de dado
    pago. Quem preenche é o /reveal, sob clique.
    """
    return DecisionMaker(
        lead_id=lead_id,
        name=c.get("name"),
        title_found=c.get("title"),
        title_searched=c.get("title"),
        snippet=None,
        linkedin_url=c.get("linkedin_url"),
        probable_emails=None,
        match_confidence="high",   # veio de provedor pago e verificado
        phone=None,
        lusha_contact_id=c.get("lusha_contact_id"),
        revealed=False,
        can_reveal=c.get("can_reveal"),
        data_points=c.get("data_points"),
        department=c.get("department"),
        seniority=c.get("seniority"),
        location=c.get("location"),
        company_industries=c.get("company_industries"),
        source="lusha",
    )


def _pedido_do_contato(dm: DecisionMaker) -> pagos.Pedido:
    """O mesmo contato na busca, na ficha e na extensão é uma compra só."""
    empresa = dm.lead
    if dm.lusha_contact_id:
        identidade, preco = dm.lusha_contact_id, pagos.custos(dm.can_reveal)
    else:
        identidade, preco = pagos.identidade_do_nome(
            dm.name, empresa.domain or empresa.raw_input_domain, empresa.company_name,
            dm.linkedin_url), dict(pagos.PRECO)
    descricao = " · ".join(t for t in (dm.name, empresa.company_name) if t)[:200]
    return pagos.Pedido(identidade, dm.linkedin_url, descricao, dm.lead_id, preco)


def _com_pagos(db: Session, user_id: str, dms: List[DecisionMaker]) -> List[DecisionMakerOut]:
    """O telefone pago aparece só para quem pagou, até a pessoa salvar no CRM."""
    pedidos = {dm.id: _pedido_do_contato(dm) for dm in dms if not dm.revealed}
    meus = pagos.ja_pagos(db, user_id, list(pedidos.values())) if pedidos else {}
    saida = []
    for dm in dms:
        contato = DecisionMakerOut.model_validate(dm)
        dados = meus.get(pedidos[dm.id].id) if dm.id in pedidos else None
        if dados:
            contato.revealed = True
            contato.phone = (dados["phones"][0]["e164"] if dados["phones"] else contato.phone)
            contato.probable_emails = [
                {"email": e["email"], "status": e.get("status", "unknown"),
                 "confidence": e.get("confidence")} for e in dados["emails"]
            ] or contato.probable_emails
            contato.location = contato.location or dados.get("location")
        saida.append(contato)
    return saida


@router.get("/leads/{lead_id}/contacts", response_model=ContatosResponse,
            dependencies=[Depends(membro_atual)])
@limiter.limit("30/minute")
def contatos_da_empresa(
    request: Request,
    lead_id: int,
    page: int = 0,
    page_size: int = lusha_prospecting.PAGE_SIZE_DEFAULT,
    job_titles: Optional[List[str]] = Query(None),
    seniority: Optional[List[int]] = Query(None),
    departments: Optional[List[str]] = Query(None),
    countries: Optional[List[str]] = Query(None),
    data_points: Optional[List[str]] = Query(None),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Contatos da empresa deste lead, paginados e filtráveis.

    Substitui o antigo `/popular-contacts`, que chamava `/v2/company` — um
    endpoint de dados firmográficos que nunca devolveu lista de pessoas. Aqui
    quem responde é a Prospecting API, que é o que a extensão da Lusha usa.

    Custo: 1 crédito por 25 contatos listados. Nada de e-mail ou telefone é
    revelado nesta chamada — para isso existe o /reveal, um contato por vez.
    """
    user_id = current_user.get("sub")
    lead = empresa_visivel(db, user_id, lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")

    dominio = lead.domain or lead.raw_input_domain
    profile = get_or_create_profile(db, user_id, current_user.get("email"))
    chave = _lusha_key_utilizavel(profile)

    # A validação do page_size acontece aqui também, e não só no provedor,
    # porque o caminho gratuito não passa pelo provedor — sem isto um
    # page_size absurdo cairia direto no fatiamento da lista gratuita.
    if page_size < lusha_prospecting.PAGE_SIZE_MIN:
        page_size = lusha_prospecting.PAGE_SIZE_MIN
    elif page_size > lusha_prospecting.PAGE_SIZE_MAX:
        page_size = lusha_prospecting.PAGE_SIZE_MAX
    if page < 0:
        page = 0

    if not pode_mexer(db, db.get(Member, user_id), "companies.edit", dono_de(lead)):
        # Buscar de novo troca a lista da ficha: quem só pode ver recebe a que está salva.
        guardados = db.query(DecisionMaker).filter(
            DecisionMaker.lead_id == lead.id, DecisionMaker.source.in_(("lusha", "free")))
        total = guardados.count()
        pagina = (guardados.order_by(DecisionMaker.id).offset(page * page_size).limit(page_size).all())
        return ContatosResponse(
            success=True, message=f"{total} contato(s) salvos nesta empresa.", fonte="free",
            total=total, page=page, page_size=page_size, contatos=_com_pagos(db, user_id, pagina),
            erro="Seu papel permite ver esta empresa, mas não atualizar os contatos dela.")

    erro_lusha: dict = {}
    resultado = None
    if chave and dominio:
        filtros = dict(page=page, page_size=page_size, job_titles=job_titles,
                       seniority_ids=seniority, departments=departments, countries=countries,
                       existing_data_points=data_points)
        try:
            resultado, erro_lusha = creditos.busca_paga(
                db, db.get(Member, user_id), chave, {"domain": dominio, **filtros}, page_size,
                f"Contatos de {lead.company_name or dominio}",
                lambda erro: lusha_prospecting.search_contacts(
                    chave, [dominio], **filtros, erro_out=erro),
                lead_id=lead.id)
        except Recusa as e:
            erro_lusha = {"status": e.status, "mensagem": e.mensagem}

    if resultado is not None:
        # Uma página nova substitui a anterior daquela fonte: sem isso, folhear
        # a lista acumularia duplicata a cada página e o contador da tela
        # passaria a mentir.
        db.query(DecisionMaker).filter(
            DecisionMaker.lead_id == lead.id,
            DecisionMaker.source == "lusha",
            DecisionMaker.revealed.isnot(True),
            DecisionMaker.is_primary.isnot(True),
            DecisionMaker.lusha_contact_id.notin_(
                [c.get("lusha_contact_id") for c in resultado["contacts"]]),
        ).delete(synchronize_session=False)

        ja_revelados = {
            dm.lusha_contact_id: dm
            for dm in db.query(DecisionMaker).filter(
                DecisionMaker.lead_id == lead.id,
                DecisionMaker.lusha_contact_id.isnot(None),
            ).all()
        }

        salvos = []
        for c in resultado["contacts"]:
            # Contato já revelado antes é reaproveitado em vez de regravado:
            # regravá-lo apagaria o e-mail e o telefone que o usuário já pagou.
            existente = ja_revelados.get(c.get("lusha_contact_id"))
            if existente is not None:
                if not existente.revealed:
                    existente.can_reveal = c.get("can_reveal")
                salvos.append(existente)
                continue
            dm = _contato_lusha_para_dm(lead.id, c)
            db.add(dm)
            salvos.append(dm)

        db.commit()
        for dm in salvos:
            db.refresh(dm)

        return ContatosResponse(
            success=True,
            message=f"{len(salvos)} contato(s) na Lusha para {dominio}."
                    if salvos else "A Lusha não tem contatos desta empresa.",
            fonte="lusha",
            total=resultado["total"],
            page=resultado["page"],
            page_size=resultado["page_size"],
            contatos=_com_pagos(db, user_id, salvos),
        )

    # ── Queda para o caminho gratuito ───────────────────────────────────────
    #
    # Acontece em três situações que a tela precisa distinguir: sem chave
    # conectada, chave conectada mas Lusha recusou (sem crédito / rate limit),
    # e Lusha fora do ar. O produto funciona inteiro nos três.
    try:
        achados = find_decision_makers(
            domain=dominio,
            company_name=lead.company_name,
            roles=_cargos_padrao(),
            limit=15,
            linkedin_url=lead.linkedin_url,
            db=db,
        )
    except Exception as e:
        logger.error("Caminho gratuito falhou para %s: %s", dominio, e)
        raise HTTPException(status_code=500, detail=f"Erro ao buscar contatos: {e}")

    # FILTRO DE FIDELIDADE: sem perfil pessoal do LinkedIn não dá para afirmar
    # que a pessoa trabalha lá. Um "contato" errado custa mais que nenhum.
    achados = [
        r for r in achados
        if r.get("linkedin_url") and "linkedin.com/in/" in r.get("linkedin_url", "").lower()
    ]

    # Reabrir a ficha não pode apagar o que a equipe já sabe da pessoa
    # (telefone, resposta do WhatsApp, contato principal).
    antigos = {dm.linkedin_url: dm for dm in db.query(DecisionMaker).filter(
        DecisionMaker.lead_id == lead.id, DecisionMaker.source == "free")}
    salvos = []
    for r in achados:
        dm = antigos.pop(r.get("linkedin_url"), None)
        if dm is None:
            dm = DecisionMaker(lead_id=lead.id, name=r.get("name"),
                               linkedin_url=r.get("linkedin_url"), revealed=False, source="free")
            db.add(dm)
        for campo in ("title_searched", "title_found", "snippet", "probable_emails",
                      "match_confidence", "phone"):
            if not getattr(dm, campo):
                setattr(dm, campo, r.get(campo))
        salvos.append(dm)
    for dm in antigos.values():
        if dm.phone or dm.whatsapp is not None or dm.is_primary:
            salvos.append(dm)
        else:
            db.delete(dm)

    db.commit()
    for dm in salvos:
        db.refresh(dm)

    inicio = page * page_size
    pagina = salvos[inicio:inicio + page_size]

    if not chave:
        aviso = ("Conecte sua conta Lusha em Configurações para ver celular e "
                 "e-mail verificados desta empresa.")
    elif erro_lusha.get("status"):
        aviso = erro_lusha.get("mensagem")
    else:
        aviso = None

    return ContatosResponse(
        success=True,
        message=f"{len(pagina)} contato(s) encontrado(s) em fontes públicas."
                if pagina else "Nenhum contato encontrado em fontes públicas.",
        fonte="free",
        total=len(salvos),
        page=page,
        page_size=page_size,
        contatos=_com_pagos(db, user_id, pagina),
        erro=aviso,
    )


def _contato_visivel(db: Session, user_id: str, dm_id: int) -> DecisionMaker:
    dm = (db.query(DecisionMaker).join(Lead, DecisionMaker.lead_id == Lead.id)
          .filter(DecisionMaker.id == dm_id, visiveis(user_id)).first())
    if not dm:
        raise HTTPException(status_code=404, detail="Contato não encontrado.")
    return dm


@router.get("/decision-makers/{dm_id}/reveal")
def custo_da_revelacao(
    dm_id: int,
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """O que a ficha mostra antes do clique: custo, limite e o que já foi pago. Não gasta."""
    dm = _contato_visivel(db, membro.user_id, dm_id)
    contato = _com_pagos(db, membro.user_id, [dm])[0]
    pago = bool(contato.revealed)
    pedido = _pedido_do_contato(dm)
    comprado = pagos.guardados(db, membro.user_id, [pedido]).get(pedido.id)
    falta = {} if dm.revealed else pagos.que_falta(pedido, comprado).costs
    return {
        "connected": bool(_lusha_key_utilizavel(db.get(Profile, membro.user_id))),
        "credits": sum(falta.values()),
        "fields": sorted(falta),
        # Sem o código do Lusha, a procura é pelo nome e o custo é o máximo provável.
        "lookup": not dm.lusha_contact_id and not (comprado or {}).get("lusha_id"),
        "contact": contato if pago else None,
        "saved": bool(dm.revealed),
        "used_month": creditos.usado_no_mes(db, membro), "limit": membro.credit_limit,
    }


class PedidoDeRevelacao(RevelarRequest):
    #: Contato de fonte pública: procurar no Lusha pelo nome e pelo LinkedIn.
    lookup: bool = False


def _procurar_pelo_nome(db: Session, membro: Member, chave: str, dm: DecisionMaker,
                        pedido: pagos.Pedido) -> int:
    empresa = dm.lead
    bloqueio = pagos.optout.filter_contacts(db, [], [], dm.linkedin_url)
    if bloqueio["person_blocked"]:
        raise Recusa(410, pagos.REMOVIDO)
    achado = pagos.procurar(
        db, membro, chave, lead_id=dm.lead_id, full_name=dm.name,
        domain=empresa.domain or empresa.raw_input_domain, company_name=empresa.company_name,
        linkedin_url=dm.linkedin_url)
    if achado is None:
        raise Recusa(404, pagos.NADA_ENCONTRADO)
    dados = pagos.sem_bloqueados(db, {pedido.id: {
        "name": dm.name, "title": achado.get("title") or dm.title_found,
        "company_name": empresa.company_name, "company_domain": empresa.domain,
        "linkedin_url": dm.linkedin_url, "emails": achado["emails"], "phones": achado["phones"],
    }})
    pagos.guardar(db, membro.user_id, pedido.id, dados[pedido.id], pagos.CAMPOS)
    db.commit()
    return achado["credits"]


@router.post("/decision-makers/{dm_id}/reveal", response_model=RevelarResponse)
@limiter.limit("30/minute")
def revelar_contato(
    request: Request,
    dm_id: int,
    body: Optional[PedidoDeRevelacao] = None,
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """
    Revela e-mail e/ou telefone de UM contato, com o crédito de quem clicou:
    1 por e-mail, 5 por telefone. A trava contra cobrança dupla e o limite do
    mês estão em services/creditos.py.
    """
    user_id = membro.user_id
    dm = _contato_visivel(db, user_id, dm_id)
    body = body or PedidoDeRevelacao()
    pedido = _pedido_do_contato(dm)
    campos = [c for c in body.reveal if c in pagos.CAMPOS] if body.reveal else list(pagos.CAMPOS)
    pago = pagos.guardados(db, user_id, [pedido]).get(pedido.id)
    if pago:
        if pedido.id not in pagos.sem_bloqueados(db, {pedido.id: pago}):
            raise HTTPException(status_code=410, detail=pagos.REMOVIDO)
        # Pelo código do Lusha sai só o que falta, sem pagar de novo o que já veio.
        pedido = pagos.que_falta(pedido, pago)
    do_lusha = dm.lusha_contact_id or (pago or {}).get("lusha_id")
    procura = body.lookup and not do_lusha

    if dm.revealed or (pago and not any(c in pedido.costs for c in campos)):
        return RevelarResponse(success=True, message="Contato já revelado.", ja_revelado=True,
                               contato=_com_pagos(db, user_id, [dm])[0], creditos_gastos=0)
    if not do_lusha and not procura:
        raise HTTPException(
            status_code=422,
            detail="Este contato veio de fonte pública e não pode ser revelado pela Lusha.")
    # Pedir ao Lusha um campo que o contato não tem é erro certo.
    if not any(c in pedido.costs for c in campos):
        raise HTTPException(status_code=422, detail="A Lusha não tem esse dado para este contato.")

    chave = _lusha_key_utilizavel(db.get(Profile, user_id))
    try:
        if procura:
            if not chave:
                raise Recusa(422, creditos.SEM_CHAVE)
            gasto = _procurar_pelo_nome(db, membro, chave, dm, pedido)
        else:
            feito = pagos.revelar(db, membro, chave, [pedido], campos)
            gasto = feito.credits
            if pedido.id not in feito.pessoas:
                removido = pago or not pagos.sem_bloqueados(
                    db, {"x": {"linkedin_url": dm.linkedin_url}}) or not feito.nao_achados
                raise Recusa(*((410, pagos.REMOVIDO) if removido else (404, pagos.NADA_ENCONTRADO)))
    except Recusa as e:
        raise HTTPException(status_code=e.status, detail=e.mensagem)

    db.refresh(dm)
    ja_revelado = bool(pago) and not gasto
    return RevelarResponse(
        success=True, message="Contato já revelado." if ja_revelado else "Contato revelado.",
        contato=_com_pagos(db, user_id, [dm])[0], ja_revelado=ja_revelado, creditos_gastos=gasto)


@router.get("/lusha/filters")
def filtros_lusha():
    """
    Vocabulário dos filtros da barra lateral.

    Servido de constantes do backend, não da Lusha: os valores foram
    verificados contra a API real e não mudam a cada requisição. Buscá-los na
    Lusha a cada abertura de tela gastaria requisição do limite do usuário para
    receber sempre a mesma lista.

    Não consome crédito.
    """
    return {
        "seniority": lusha_prospecting.SENIORITY,
        "departments": lusha_prospecting.DEPARTMENTS,
        "data_points": lusha_prospecting.DATA_POINTS,
        "pricing": lusha_prospecting.PRICING,
        "page_size": {
            "min": lusha_prospecting.PAGE_SIZE_MIN,
            "max": lusha_prospecting.PAGE_SIZE_MAX,
            "default": lusha_prospecting.PAGE_SIZE_DEFAULT,
        },
    }
