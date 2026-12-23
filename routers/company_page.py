"""Ficha da empresa: dados, negócios, pessoas e atividades ligados a ela, em uma consulta só."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, case, func, not_, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from models.database import Activity, Contact, Deal, Lead, Member, Pipeline, Profile, get_db
from routers.deals import (
    _pode_editar, _saida, membro_atual, nomes_da_equipe, responsavel, utc_na_saida,
)
from routers.extension import _lusha_key_utilizavel
from services import cnpj as cartoes
from services.atividades import sem_negocio_encerrado
from services.campos import campos_para_tela
from services.empresas import dono_de
from services.etiquetas import resumo
from services.permissoes import condicao, condicao_de_empresas, pode, pode_mexer

router = APIRouter(prefix="/api/leads", tags=["company-page"])

LIMITE = 200


# ── Saída ────────────────────────────────────────────────────────────────────
def _atividade(a: Activity, membro: Member, nomes: dict) -> dict:
    # A mesma regra de PATCH /api/activities/{id}: a do negócio é de quem cuida dele.
    pode = _pode_editar(membro, a.deal) if a.deal else a.user_id == membro.user_id
    return {
        "id": a.id, "type": a.type, "step": a.step, "outcome": a.outcome, "notes": a.notes,
        "due_at": utc_na_saida(a.due_at), "completed_at": utc_na_saida(a.completed_at),
        "created_at": utc_na_saida(a.created_at), "can_edit": pode,
        "author": responsavel(nomes, a.user_id)["name"],
        "deal": {"id": a.deal.id, "title": a.deal.title} if a.deal else None,
    }


# ── Ficha ────────────────────────────────────────────────────────────────────
@router.get("/{lead_id}/ficha")
def ficha(lead_id: int, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    empresa = db.query(Lead).filter(Lead.id == lead_id, condicao_de_empresas(membro)).first()
    if empresa is None:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    nomes = nomes_da_equipe(db, membro.org_id)
    funis = dict(db.query(Pipeline.id, Pipeline.name).filter(Pipeline.org_id == membro.org_id).all())

    # As atividades de um negócio que a pessoa não vê também ficam de fora.
    dela = and_(Deal.org_id == membro.org_id, Deal.lead_id == empresa.id,
                condicao(membro, "deals.view", Deal.owner_id))
    negocios = (db.query(Deal).filter(dela)
                .options(joinedload(Deal.stage), joinedload(Deal.contact), selectinload(Deal.tags))
                .order_by(case((Deal.status == "open", 0), else_=1), Deal.updated_at.desc(),
                          Deal.id.desc()).limit(LIMITE).all())
    pessoas = (db.query(Contact)
               .filter(Contact.org_id == membro.org_id, Contact.lead_id == empresa.id,
                       condicao(membro, "contacts.view", Contact.owner_id))
               .order_by(Contact.name, Contact.id).limit(LIMITE).all())

    atividades = db.query(Activity).options(joinedload(Activity.deal)).filter(
        or_(Activity.lead_id == empresa.id, Activity.deal_id.in_(select(Deal.id).where(dela))))
    aberta = and_(Activity.type != "note", Activity.due_at.isnot(None),
                  Activity.completed_at.is_(None))
    tarefas = (sem_negocio_encerrado(atividades).filter(aberta)
               .order_by(Activity.due_at, Activity.id).limit(LIMITE).all())
    historico = (atividades.filter(not_(aberta))
                 .order_by(func.coalesce(Activity.completed_at, Activity.created_at).desc(),
                           Activity.id.desc()).limit(LIMITE).all())
    proximas = {}
    for t in tarefas:
        if t.deal_id:
            proximas.setdefault(t.deal_id, t.due_at)

    cnpj, origem_do_cnpj = cartoes.cnpj_da_ficha(db, empresa)
    return {
        "company": {
            "id": empresa.id, "name": empresa.company_name, "site": empresa.domain,
            "cnpj": cartoes.formatar(cnpj) if cnpj else None, "cnpj_origin": origem_do_cnpj,
            "phone": empresa.phone, "city": empresa.location, "sector": empresa.sector},
        "owner": responsavel(nomes, dono_de(empresa)),
        "tags": [resumo(t) for t in empresa.tags],
        "custom_fields": campos_para_tela(db, membro.org_id, "company", empresa.custom),
        "can_edit": pode_mexer(db, membro, "companies.edit", dono_de(empresa)),
        "can_merge": membro.role == "admin",
        "can_email": pode(membro, "email.send"),
        "stage": empresa.stage,
        "created_by": responsavel(nomes, empresa.user_id)["name"],
        # Com a Lusha ligada, listar contatos gasta crédito: a tela espera o clique.
        "lusha": bool(_lusha_key_utilizavel(db.get(Profile, membro.user_id))),
        "deals": [{**_saida(db, membro, n, proximas.get(n.id), nomes), "stage": n.stage.name,
                   "pipeline": funis.get(n.stage.pipeline_id)} for n in negocios],
        "contacts": [{"id": p.id, "name": p.name, "job_title": p.job_title, "email": p.email,
                      "phone": p.phone_e164} for p in pessoas],
        "tasks": [_atividade(a, membro, nomes) for a in tarefas],
        "history": [_atividade(a, membro, nomes) for a in historico],
    }
