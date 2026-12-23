"""Contatos (pessoas) da organização: lista, cadastro, edição e descadastro."""
import csv
import io
import json
import re
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Query as Consulta, Session, joinedload, selectinload

from middleware.limites import limiter
from models.database import Contact, Deal, Lead, Member, Tag, contact_tags, get_db, utcnow
from models.schemas import _telefone_e_celular
from routers.deals import (
    OwnerChange, Usuario, dono_do_filtro, etiquetas_do_lote, membro_atual, nomes_da_equipe,
    novo_responsavel, responsavel, travar_organizacao, utc_na_saida,
)
from services.busca import contem
from services.cadastros import validar_opcao
from services.campos import (
    Valores, campos_da_organizacao, campos_para_tela, sugerir_colunas_dos_campos, texto_do_valor,
    validar_campos,
)
from services.consentimentos import base_padrao, guardar_recusas, permissoes
from services.contatos import (
    AVISO_BLOQUEIO, BaseLegal, Cargo, Cpf, DadosDoContato, Email, Nome, Origem, Telefone,
    buscar_duplicado, esta_bloqueado, novo_contato,
)
from services.entrada import sem_nulo
from services.etiquetas import desligar, exigir_etiquetas, ligar, resumo, soltar_todas
from services.exporter import _sanitize
from services.filtros import aplicar_filtro, filtro_pedido
from services.importar_contatos import CAMPOS_IMPORTADOS, importar, ler_planilha, sugerir_colunas
from services.importer import MAX_FILE_BYTES, SpreadsheetError
from services.permissoes import (
    alcance, condicao, condicao_de_empresas, exigir, pode, pode_mexer, recusar,
)

router = APIRouter(prefix="/api/contacts", tags=["contacts"])

OBRIGATORIOS = ("name", "source", "legal_basis")
LIMITE_EXPORTACAO = 5000
AMOSTRA_IMPORTACAO = 20


# ── Entrada ──────────────────────────────────────────────────────────────────
class ContactCreate(DadosDoContato):
    lead_id: Optional[int] = None
    custom: Optional[Valores] = None
    allow_duplicate: bool = False


class ContactUpdate(BaseModel):
    name: Optional[Nome] = None
    email: Email = None
    phone: Telefone = None
    whatsapp: Optional[bool] = None
    cpf: Cpf = None
    job_title: Cargo = None
    lead_id: Optional[int] = None
    source: Optional[Origem] = None
    legal_basis: Optional[BaseLegal] = None
    custom: Optional[Valores] = None


class Lote(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    action: Literal["delete", "opt_out", "set_company", "clear_company", "set_source",
                    "add_tags", "remove_tags", "set_owner"]
    lead_id: Optional[int] = None
    source: Optional[Origem] = None
    tag_ids: list[int] = Field(default=[], max_length=20)
    owner_id: Optional[Usuario] = None


# ── Acesso ───────────────────────────────────────────────────────────────────
def _contato(db: Session, membro: Member, contact_id: int, acao: str = "view") -> Contact:
    consulta = db.query(Contact).filter(
        Contact.id == contact_id, Contact.org_id == membro.org_id,
        condicao(membro, "contacts.view", Contact.owner_id))
    if acao != "view":
        consulta = consulta.with_for_update()
    contato = consulta.first()
    if contato is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    if not pode_mexer(db, membro, f"contacts.{acao}", contato.owner_id):
        if not pode(membro, f"contacts.{acao}"):
            raise recusar(f"contacts.{acao}")
        raise HTTPException(status_code=403, detail="Só o responsável pode alterar esta pessoa.")
    return contato


def _exigir_empresa(db: Session, membro: Member, lead_id: Optional[int]) -> None:
    if lead_id is not None and not db.query(Lead.id).filter(
        Lead.id == lead_id, condicao_de_empresas(membro)
    ).first():
        raise HTTPException(status_code=422, detail="Empresa não encontrada.")


def _exigir_sem_bloqueio(db: Session, email: Optional[str], phone: Optional[str]) -> None:
    if esta_bloqueado(db, email, phone):
        raise HTTPException(status_code=422, detail=AVISO_BLOQUEIO)


# ── Saída ────────────────────────────────────────────────────────────────────
def _saida(db: Session, c: Contact, nomes: Optional[dict] = None) -> dict:
    nomes = nomes_da_equipe(db, c.org_id) if nomes is None else nomes
    return {
        "id": c.id, "name": c.name, "email": c.email, "phone": c.phone_e164, "cpf": c.cpf,
        "phone_is_mobile": _telefone_e_celular(c.phone_e164), "whatsapp": c.whatsapp,
        "job_title": c.job_title, "source": c.source, "legal_basis": c.legal_basis,
        "owner_id": c.owner_id, "opted_out_at": utc_na_saida(c.opted_out_at),
        "created_at": utc_na_saida(c.created_at), "updated_at": utc_na_saida(c.updated_at),
        "lead": {"id": c.lead.id, "name": c.lead.company_name or c.lead.domain,
                 "domain": c.lead.domain} if c.lead else None,
        "owner": responsavel(nomes, c.owner_id), "tags": [resumo(t) for t in c.tags],
    }


# ── Lista e cadastro ─────────────────────────────────────────────────────────
def _filtro_de_busca(termo: str):
    campos = [contem(campo, termo)
              for campo in (Contact.name, Contact.email, Contact.job_title)]
    digitos = re.sub(r"\D", "", termo)
    if len(digitos) >= 3 and re.fullmatch(r"[0-9\s()+.\-/]+", termo):
        campos += [Contact.phone_e164.contains(digitos), Contact.cpf.contains(digitos)]
    return or_(*campos)


def filtros_da_lista(
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    lead_id: Optional[int] = Query(None),
    no_company: bool = Query(False),
    has_email: Optional[bool] = Query(None),
    has_phone: Optional[bool] = Query(None),
    legal_basis: Optional[BaseLegal] = Query(None),
    source: Annotated[str, Query(max_length=60), AfterValidator(sem_nulo)] = "",
    opted_out: Optional[bool] = Query(None),
    tag_id: Optional[int] = Query(None),
    owner_id: Annotated[str, Query(max_length=36), AfterValidator(sem_nulo)] = "",
    filtro_json: Optional[str] = Query(None, alias="filter", max_length=12000),
    filter_id: Optional[int] = Query(None, ge=1, le=2 ** 31 - 1),
    sort: Literal["name", "recent"] = Query("name"),
) -> dict:
    return dict(q=q.strip(), lead_id=lead_id, no_company=no_company, has_email=has_email,
                has_phone=has_phone, legal_basis=legal_basis, source=source.strip(),
                opted_out=opted_out, tag_id=tag_id, owner_id=owner_id, sort=sort,
                filter=filtro_json, filter_id=filter_id)


def consulta_de_contatos(db: Session, membro: Member, f: dict) -> Consulta:
    consulta = db.query(Contact).filter(
        Contact.org_id == membro.org_id, condicao(membro, "contacts.view", Contact.owner_id))
    if f["q"]:
        consulta = consulta.filter(_filtro_de_busca(f["q"]))
    if f["lead_id"] is not None:
        consulta = consulta.filter(Contact.lead_id == f["lead_id"])
    if f["no_company"]:
        consulta = consulta.filter(Contact.lead_id.is_(None))
    for chave, coluna in (("has_email", Contact.email), ("has_phone", Contact.phone_e164),
                          ("opted_out", Contact.opted_out_at)):
        if f[chave] is not None:
            consulta = consulta.filter(coluna.isnot(None) if f[chave] else coluna.is_(None))
    if f["legal_basis"]:
        consulta = consulta.filter(Contact.legal_basis == f["legal_basis"])
    if f["source"]:
        consulta = consulta.filter(contem(Contact.source, f["source"]))
    if f["tag_id"] is not None:
        consulta = consulta.filter(Contact.tags.any(Tag.id == f["tag_id"]))
    if f["owner_id"]:
        consulta = consulta.filter(Contact.owner_id == dono_do_filtro(membro, f["owner_id"]))
    filtro, f["warnings"] = filtro_pedido("contact", f["filter"], f["filter_id"], membro, db)
    return aplicar_filtro(consulta, "contact", filtro, membro, db)


def _ordenar(consulta, sort: str):
    if sort == "recent":
        return consulta.order_by(Contact.created_at.desc(), Contact.id.desc())
    return consulta.order_by(func.lower(Contact.name), Contact.id)


@router.get("")
def listar(
    filtros: dict = Depends(filtros_da_lista),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    consulta = consulta_de_contatos(db, membro, filtros)
    total = consulta.count()
    contatos = (_ordenar(consulta.options(joinedload(Contact.lead), selectinload(Contact.tags)),
                         filtros["sort"])
                .offset((page - 1) * per_page).limit(per_page).all())
    nomes = nomes_da_equipe(db, membro.org_id)
    return {"contacts": [_saida(db, c, nomes) for c in contatos], "total": total,
            "page": page, "per_page": per_page, "filter_warnings": filtros["warnings"]}


@router.post("", status_code=201)
def criar(body: ContactCreate, db: Session = Depends(get_db),
          membro: Member = Depends(exigir("contacts.create"))):
    travar_organizacao(db, membro)
    _exigir_empresa(db, membro, body.lead_id)
    _exigir_sem_bloqueio(db, body.email, body.phone)
    body.source = validar_opcao(db, membro.org_id, "source", body.source)
    custom = validar_campos(db, membro.org_id, "contact", body.custom)
    if "legal_basis" not in body.model_fields_set:
        body.legal_basis = base_padrao(db, membro.org_id)
    dados = body.model_dump(exclude={"allow_duplicate", "custom"})
    if not body.allow_duplicate and (igual := buscar_duplicado(db, membro.org_id, dados)):
        if not db.query(Contact.id).filter(
            Contact.id == igual.id, condicao(membro, "contacts.view", Contact.owner_id)
        ).first():
            raise HTTPException(status_code=409, detail=(
                "Já existe uma pessoa parecida com outro responsável. Fale com um administrador."))
        raise HTTPException(status_code=409, detail={
            "message": "Já existe uma pessoa parecida.",
            "duplicate": {"id": igual.id, "name": igual.name}})
    contato = novo_contato(membro, body, body.lead_id)
    contato.custom = custom
    db.add(contato)
    db.commit()
    return _saida(db, contato)


# ── Lote ─────────────────────────────────────────────────────────────────────
@router.post("/bulk")
def em_lote(body: Lote, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    if body.action == "set_company":
        if body.lead_id is None:
            raise HTTPException(status_code=422, detail="Escolha a empresa.")
        _exigir_empresa(db, membro, body.lead_id)
    if body.action == "set_source" and not body.source:
        raise HTTPException(status_code=422, detail="Informe a origem.")
    if body.action == "set_source":
        body.source = validar_opcao(db, membro.org_id, "source", body.source)
    mexe_em_etiqueta = body.action in ("add_tags", "remove_tags")
    etiquetas = etiquetas_do_lote(db, membro, body.tag_ids) if mexe_em_etiqueta else []
    novo = novo_responsavel(db, membro, body.owner_id) if body.action == "set_owner" else None

    # Recusa de contato qualquer colega que vê a pessoa registra.
    acao = {"delete": "delete", "opt_out": "view"}.get(body.action, "edit")
    donos = alcance(db, membro, "contacts", acao)
    pedidos = set(body.ids)
    contatos = (db.query(Contact)
                .filter(Contact.org_id == membro.org_id, Contact.id.in_(pedidos))
                .order_by(Contact.id).with_for_update().all())
    ids = [c.id for c in contatos if donos is None or c.owner_id in donos]
    if ids:
        alvo = db.query(Contact).filter(Contact.org_id == membro.org_id, Contact.id.in_(ids))
        if body.action == "delete":
            saem = set(ids)
            guardar_recusas(db, [c for c in contatos if c.id in saem])
            db.query(Deal).filter(Deal.org_id == membro.org_id, Deal.contact_id.in_(ids)).update(
                {Deal.contact_id: None}, synchronize_session=False)
            soltar_todas(db, contact_tags, ids)
            alvo.delete(synchronize_session=False)
        elif body.action == "opt_out":
            alvo.filter(Contact.opted_out_at.is_(None)).update(
                {Contact.opted_out_at: utcnow()}, synchronize_session=False)
        elif body.action == "set_source":
            alvo.update({Contact.source: body.source}, synchronize_session=False)
        elif mexe_em_etiqueta:
            (ligar if body.action == "add_tags" else desligar)(db, contact_tags, ids, etiquetas)
        elif novo:
            alvo.update({Contact.owner_id: novo.user_id}, synchronize_session=False)
        else:
            lead_id = body.lead_id if body.action == "set_company" else None
            alvo.update({Contact.lead_id: lead_id}, synchronize_session=False)
    db.commit()
    return {"done": len(ids), "skipped": len(pedidos) - len(ids)}


# ── Exportação ───────────────────────────────────────────────────────────────
def _telefone_legivel(e164: Optional[str]) -> str:
    # O formato nacional não começa com "+", então a planilha não o lê como fórmula.
    partes = re.fullmatch(r"\+55(\d{2})(\d{4,5})(\d{4})", e164 or "")
    return f"({partes[1]}) {partes[2]}-{partes[3]}" if partes else e164 or ""


@router.get("/export.csv")
@limiter.limit("10/minute")
def exportar(
    request: Request,
    filtros: dict = Depends(filtros_da_lista),
    include_cpf: bool = Query(False),
    db: Session = Depends(get_db),
    membro: Member = Depends(exigir("contacts.export")),
):
    contatos = (_ordenar(consulta_de_contatos(db, membro, filtros).options(joinedload(Contact.lead)),
                         filtros["sort"]).limit(LIMITE_EXPORTACAO).all())
    campos = campos_da_organizacao(db, membro.org_id, "contact", so_ativos=True)
    saida = io.StringIO()
    planilha = csv.writer(saida, delimiter=";")
    planilha.writerow(["Nome", "E-mail", "Telefone", "Cargo", "Empresa", "Origem",
                       "Base legal", "Não quer contato", "Cadastrado em"]
                      + [_sanitize(f.label) for f in campos]
                      + (["CPF"] if include_cpf else []))
    bases = {"consent": "Consentimento", "legitimate_interest": "Interesse legítimo"}
    for c in contatos:
        linha = [c.name, c.email, _telefone_legivel(c.phone_e164), c.job_title,
                 (c.lead.company_name or c.lead.domain) if c.lead else "", c.source,
                 bases.get(c.legal_basis, c.legal_basis), "sim" if c.opted_out_at else "não",
                 c.created_at.strftime("%d/%m/%Y"),
                 *(texto_do_valor(f, (c.custom or {}).get(str(f.id))) for f in campos)]
        if include_cpf:
            linha.append(c.cpf)
        planilha.writerow([_sanitize(valor or "") for valor in linha])
    return Response(
        saida.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="contatos.csv"',
                 "Cache-Control": "no-store"})


# ── Importação ───────────────────────────────────────────────────────────────
def _ler_envio(arquivo: UploadFile):
    # Um byte além do limite basta para o leitor recusar sem carregar o resto.
    conteudo = arquivo.file.read(MAX_FILE_BYTES + 1)
    try:
        return ler_planilha(arquivo.filename or "", conteudo)
    except SpreadsheetError as erro:
        raise HTTPException(status_code=422, detail=str(erro))
    except Exception:
        raise HTTPException(status_code=422, detail="Não consegui ler esta planilha.")


@router.post("/import/preview")
@limiter.limit("20/minute")
def previa_da_importacao(request: Request, file: UploadFile = File(...),
                         db: Session = Depends(get_db),
                         membro: Member = Depends(exigir("contacts.import"))):
    colunas, linhas = _ler_envio(file)
    campos = campos_da_organizacao(db, membro.org_id, "contact", so_ativos=True)
    sugeridas = sugerir_colunas(colunas)
    sugeridas |= sugerir_colunas_dos_campos(campos, colunas, sugeridas.values())
    return {"columns": colunas, "mapping": sugeridas, "total": len(linhas),
            "custom_fields": [{"id": f.id, "label": f.label} for f in campos],
            "rows": [valores for _, valores in linhas[:AMOSTRA_IMPORTACAO]]}


@router.post("/import/commit")
@limiter.limit("10/minute")
def confirmar_importacao(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(..., max_length=4000),
    legal_basis: BaseLegal = Form(...),
    duplicates: Literal["skip", "create"] = Form("skip"),
    db: Session = Depends(get_db),
    membro: Member = Depends(exigir("contacts.import")),
):
    colunas, linhas = _ler_envio(file)
    personalizados = campos_da_organizacao(db, membro.org_id, "contact", so_ativos=True)
    aceitos = {*CAMPOS_IMPORTADOS, *(f"custom.{f.id}" for f in personalizados)}
    try:
        campos = json.loads(mapping)
        valido = "name" in campos and all(
            campo in aceitos and type(i) is int and 0 <= i < len(colunas)
            for campo, i in campos.items())
    except (ValueError, TypeError, AttributeError):
        valido = False
    if not valido:
        raise HTTPException(status_code=422, detail="Escolha a coluna do nome e confira as demais.")
    travar_organizacao(db, membro)
    return importar(db, membro, linhas, campos, legal_basis, duplicates == "skip",
                    personalizados, arquivo=file.filename or "")


# ── Uma pessoa ───────────────────────────────────────────────────────────────
@router.get("/{contact_id}")
def detalhe(contact_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id)
    negocios = (db.query(Deal)
                .filter(Deal.contact_id == contato.id,
                        condicao(membro, "deals.view", Deal.owner_id))
                .order_by(Deal.id.desc()).limit(100).all())
    return {**_saida(db, contato), "can_edit": pode_mexer(db, membro, "contacts.edit", contato.owner_id),
            "can_delete": pode_mexer(db, membro, "contacts.delete", contato.owner_id),
            "refused": [canal for canal, (livre, _) in permissoes(db, contato).items() if not livre],
            "custom_fields": campos_para_tela(db, membro.org_id, "contact", contato.custom),
            "deals": [{"id": n.id, "title": n.title, "value_cents": n.value_cents,
                       "status": n.status} for n in negocios]}


@router.patch("/{contact_id}")
def editar(contact_id: int, body: ContactUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id, "edit")
    mudancas = body.model_dump(exclude_unset=True, exclude={"custom"})
    if mudancas.get("source"):
        mudancas["source"] = validar_opcao(db, membro.org_id, "source", mudancas["source"],
                                           contato.source)
    contato.custom = validar_campos(db, membro.org_id, "contact", body.custom,
                                    contato.custom or {})
    _exigir_sem_bloqueio(db, mudancas.get("email"), mudancas.get("phone"))
    if "lead_id" in mudancas and mudancas["lead_id"] != contato.lead_id:
        _exigir_empresa(db, membro, mudancas["lead_id"])
    for campo, valor in mudancas.items():
        if valor is not None or campo not in OBRIGATORIOS:
            setattr(contato, "phone_e164" if campo == "phone" else campo, valor)
    db.commit()
    return _saida(db, contato)


@router.delete("/{contact_id}", status_code=204)
def excluir(contact_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id, "delete")
    guardar_recusas(db, [contato])
    db.query(Deal).filter(Deal.contact_id == contato.id).update({Deal.contact_id: None})
    soltar_todas(db, contact_tags, [contato.id])
    db.delete(contato)
    db.commit()


# ── Responsável e etiquetas ──────────────────────────────────────────────────
@router.patch("/{contact_id}/owner")
def trocar_responsavel(contact_id: int, body: OwnerChange, db: Session = Depends(get_db),
                       membro: Member = Depends(membro_atual)):
    novo = novo_responsavel(db, membro, body.owner_id)
    contato = _contato(db, membro, contact_id, "edit")
    contato.owner_id = novo.user_id
    db.commit()
    return _saida(db, contato)


@router.put("/{contact_id}/tags/{tag_id}")
def por_etiqueta(contact_id: int, tag_id: int, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    etiquetas = exigir_etiquetas(db, membro.org_id, [tag_id])
    contato = _contato(db, membro, contact_id, "edit")
    ligar(db, contact_tags, [contato.id], etiquetas)
    db.commit()
    return _saida(db, contato)


@router.delete("/{contact_id}/tags/{tag_id}")
def tirar_etiqueta(contact_id: int, tag_id: int, db: Session = Depends(get_db),
                   membro: Member = Depends(membro_atual)):
    etiquetas = exigir_etiquetas(db, membro.org_id, [tag_id])
    contato = _contato(db, membro, contact_id, "edit")
    desligar(db, contact_tags, [contato.id], etiquetas)
    db.commit()
    return _saida(db, contato)


# ── Descadastro ──────────────────────────────────────────────────────────────
@router.post("/{contact_id}/opt-out")
def descadastrar(contact_id: int, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    """Quem vê a pessoa registra a recusa; só quem pode editar desfaz."""
    contato = _contato(db, membro, contact_id)
    contato.opted_out_at = contato.opted_out_at or utcnow()
    db.commit()
    return _saida(db, contato)


@router.delete("/{contact_id}/opt-out")
def recadastrar(contact_id: int, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    contato = _contato(db, membro, contact_id, "edit")
    contato.opted_out_at = None
    db.commit()
    return _saida(db, contato)
