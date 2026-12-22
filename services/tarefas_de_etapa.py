"""Tarefas que nascem sozinhas quando um negócio entra em uma etapa."""
from datetime import UTC, datetime, time, timedelta
from typing import List
from zoneinfo import ZoneInfo

from sqlalchemy import event
from sqlalchemy.orm import Session

from models.database import Activity, Deal, Stage, StageTask, utcnow

FUSO = ZoneInfo("America/Sao_Paulo")
FIM_DO_EXPEDIENTE = time(18, 0)

#: Vale só dentro de uma transação: evita reler o mesmo a cada negócio do lote.
_MEMORIA = "tarefas_de_etapa"


@event.listens_for(Stage, "before_delete")
def _apagar_com_a_etapa(mapper, connection, etapa) -> None:
    # O SQLite não aplica a cascata e reusa ids: uma etapa nova herdaria as tarefas.
    connection.execute(StageTask.__table__.delete().where(StageTask.stage_id == etapa.id))


def _dia_util(dia):
    while dia.weekday() >= 5:
        dia += timedelta(days=1)
    return dia


def prazo(dias: int, agora: datetime) -> datetime:
    """Fim do expediente em Brasília, contando só de segunda a sexta (0 = hoje)."""
    dia = _dia_util(agora.astimezone(FUSO).date())
    for _ in range(dias):
        dia = _dia_util(dia + timedelta(days=1))
    return datetime.combine(dia, FIM_DO_EXPEDIENTE, FUSO).astimezone(UTC)


def _memoria(db: Session) -> dict:
    transacao = db.get_transaction()
    dona, dados = db.info.get(_MEMORIA, (None, None))
    if transacao is None or dona is not transacao:
        dados = {"etapas": {}, "abertas": {}}
        db.info[_MEMORIA] = (transacao, dados)
    return dados


def _tarefas_da_etapa(db: Session, stage_id: int) -> list:
    etapas = _memoria(db)["etapas"]
    if stage_id in etapas:
        return etapas[stage_id]
    tarefas = (db.query(StageTask.type, StageTask.notes, StageTask.due_days)
               .filter(StageTask.stage_id == stage_id)
               .order_by(StageTask.position, StageTask.id).all())
    _memoria(db)["etapas"][stage_id] = tarefas
    return tarefas


def _abertas(db: Session, ids: List[int]) -> dict:
    """{negócio: {(tipo, texto)}} das tarefas ainda não concluídas."""
    achadas = {i: set() for i in ids}
    for deal_id, tipo, notas in (
        db.query(Activity.deal_id, Activity.type, Activity.notes)
        .filter(Activity.deal_id.in_(ids), Activity.type != "note",
                Activity.completed_at.is_(None))
    ):
        achadas[deal_id].add((tipo, notas))
    return achadas


def preparar_lote(db: Session, negocios: List[Deal], etapa: Stage) -> None:
    """Antes de mover vários: lê de uma vez o que cada um já tem em aberto."""
    if negocios and _tarefas_da_etapa(db, etapa.id):
        abertas = _abertas(db, [n.id for n in negocios])
        _memoria(db)["abertas"].update(abertas)


def ao_entrar_na_etapa(db: Session, negocio: Deal) -> None:
    """Cria as tarefas da etapa na transação de quem chama, que faz o commit."""
    if negocio.id is None:
        db.flush()
    if negocio.status not in (None, "open"):
        return
    tarefas = _tarefas_da_etapa(db, negocio.stage.id)
    if not tarefas:
        return
    abertas = _memoria(db)["abertas"].pop(negocio.id, None)
    if abertas is None:
        abertas = _abertas(db, [negocio.id])[negocio.id]
    agora = utcnow()
    db.add_all([
        Activity(deal_id=negocio.id, user_id=negocio.owner_id, type=t.type, notes=t.notes,
                 due_at=prazo(t.due_days, agora))
        for t in tarefas if (t.type, t.notes) not in abertas])
