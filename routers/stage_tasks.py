"""Tarefas criadas sozinhas quando o negócio muda de etapa."""
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from models.database import Member, Pipeline, Stage, StageTask, get_db
from routers.deals import membro_atual
from services.entrada import texto
from services.permissoes import pode

router = APIRouter(prefix="/api/stage-tasks", tags=["stage_tasks"])

LIMITE_POR_ETAPA = 10


# ── Entrada ──────────────────────────────────────────────────────────────────
class TarefaIn(BaseModel):
    type: Literal["call", "email", "meeting", "task"]
    notes: Annotated[str, Field(max_length=500), AfterValidator(texto)]
    due_days: int = Field(0, ge=0, le=365, strict=True)


class Ordem(BaseModel):
    ids: List[int] = Field(max_length=LIMITE_POR_ETAPA)


# ── Acesso ───────────────────────────────────────────────────────────────────
def _so_admin(membro: Member = Depends(membro_atual)) -> Member:
    if not pode(membro, "crm.manage"):
        raise HTTPException(status_code=403,
                            detail="Só um administrador pode mudar as tarefas automáticas.")
    return membro


def _etapa(db: Session, membro: Member, stage_id: int) -> Stage:
    """Travada: duas criações ao mesmo tempo não passam do limite."""
    etapa = (db.query(Stage).join(Pipeline, Pipeline.id == Stage.pipeline_id)
             .filter(Stage.id == stage_id, Pipeline.org_id == membro.org_id)
             .with_for_update(key_share=True, of=Stage).first())
    if etapa is None:
        raise HTTPException(status_code=404, detail="Etapa não encontrada.")
    return etapa


def _tarefa(db: Session, membro: Member, task_id: int) -> StageTask:
    tarefa = (db.query(StageTask).join(Stage, Stage.id == StageTask.stage_id)
              .join(Pipeline, Pipeline.id == Stage.pipeline_id)
              .filter(StageTask.id == task_id, Pipeline.org_id == membro.org_id).first())
    if tarefa is None:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada.")
    return tarefa


def _saida(t: StageTask) -> dict:
    return {"id": t.id, "type": t.type, "notes": t.notes, "due_days": t.due_days}


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(pipeline_id: Optional[int] = Query(None, ge=1, le=2 ** 31 - 1),
           db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Os funis, e as etapas do escolhido com as tarefas de cada uma."""
    funis = (db.query(Pipeline).filter(Pipeline.org_id == membro.org_id)
             .order_by(Pipeline.id).all())
    funil = next((p for p in funis if pipeline_id in (None, p.id)), None)
    if funil is None:
        raise HTTPException(status_code=404, detail="Funil não encontrado.")
    por_etapa = {s.id: [] for s in funil.stages}
    for t in (db.query(StageTask).filter(StageTask.stage_id.in_(por_etapa))
              .order_by(StageTask.position, StageTask.id)):
        por_etapa[t.stage_id].append(_saida(t))
    return {
        "can_manage": pode(membro, "crm.manage"), "limit": LIMITE_POR_ETAPA,
        "pipeline_id": funil.id,
        "pipelines": [{"id": p.id, "name": p.name} for p in funis],
        "stages": [{"id": s.id, "name": s.name, "tasks": por_etapa[s.id]} for s in funil.stages],
    }


@router.post("/stages/{stage_id}", status_code=201)
def criar(stage_id: int, body: TarefaIn, db: Session = Depends(get_db),
          membro: Member = Depends(_so_admin)):
    etapa = _etapa(db, membro, stage_id)
    quantas, ultima = (db.query(func.count(StageTask.id), func.max(StageTask.position))
                       .filter(StageTask.stage_id == etapa.id).one())
    if quantas >= LIMITE_POR_ETAPA:
        raise HTTPException(status_code=409,
                            detail=f"Cada etapa aceita até {LIMITE_POR_ETAPA} tarefas.")
    tarefa = StageTask(stage_id=etapa.id, position=0 if ultima is None else ultima + 1,
                       **body.model_dump())
    db.add(tarefa)
    db.commit()
    return _saida(tarefa)


@router.put("/stages/{stage_id}/order", status_code=204)
def reordenar(stage_id: int, body: Ordem, db: Session = Depends(get_db),
              membro: Member = Depends(_so_admin)):
    etapa = _etapa(db, membro, stage_id)
    atuais = {t.id: t for t in db.query(StageTask).filter(StageTask.stage_id == etapa.id)}
    if sorted(body.ids) != sorted(atuais):
        raise HTTPException(status_code=409,
                            detail="A lista mudou enquanto você ordenava. Tente de novo.")
    for posicao, task_id in enumerate(body.ids):
        atuais[task_id].position = posicao
    db.commit()


@router.put("/{task_id}")
def editar(task_id: int, body: TarefaIn, db: Session = Depends(get_db),
           membro: Member = Depends(_so_admin)):
    tarefa = _tarefa(db, membro, task_id)
    for campo, valor in body.model_dump().items():
        setattr(tarefa, campo, valor)
    db.commit()
    return _saida(tarefa)


@router.delete("/{task_id}", status_code=204)
def excluir(task_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(_so_admin)):
    db.delete(_tarefa(db, membro, task_id))
    db.commit()
