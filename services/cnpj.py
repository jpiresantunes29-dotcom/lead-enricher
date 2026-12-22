"""
Cartão CNPJ: consulta guardada em `companies` e vínculo com a ficha.

`companies` é compartilhada entre organizações, então este módulo só escreve em
linhas próprias, com domínio reservado (`.invalid`):
  <cnpj>.cnpj.invalid    dado público da Receita, igual para todos
  v<ficha>-<t>.cnpj.invalid   CNPJ que alguém ligou a uma ficha
Assim, o que uma organização digita não muda a ficha de outra. As linhas não
levam nome, para a busca de empresa por nome não as encontrar.
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import Company, Lead, utcnow
from services.providers import cnpj_receita as receita

VALIDADE = timedelta(days=30)
SUFIXO = ".cnpj.invalid"


def validar(valor: str) -> Optional[str]:
    """CNPJ sem pontuação, ou None se não for válido."""
    if not valor or len(valor) > 30 or not receita.is_valid_cnpj(valor):
        return None
    return receita.normalizar_cnpj(valor)


def formatar(cnpj: str) -> str:
    return f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"


# ── Cartão ───────────────────────────────────────────────────────────────────
def _sem_cpf(texto) -> Optional[str]:
    """A razão social de MEI traz o CPF do titular."""
    texto = str(texto or "").strip()
    return re.sub(r"(?<!\d)(\d{3})\.?(\d{3})\.?(\d{3})-?(\d{2})(?!\d)",
                  r"***.\2.\3-**", texto) or None


def _data(valor) -> Optional[str]:
    texto = str(valor or "").strip()
    if m := re.match(r"(\d{2})/(\d{2})/(\d{4})", texto):
        return f"{m[3]}-{m[2]}-{m[1]}"
    return texto[:10] if re.match(r"\d{4}-\d{2}-\d{2}", texto) else None


def _telefone(bruto) -> Optional[str]:
    d = re.sub(r"\D", "", str(bruto or ""))
    if len(d) not in (10, 11):
        return d or None
    return f"({d[:2]}) {d[2:-4]}-{d[-4:]}"


def _numero(valor) -> Optional[float]:
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _cartao(cnpj: str, d: dict) -> dict:
    codigo = re.sub(r"\D", "", str(d.get("cnae_codigo") or ""))
    return {
        "cnpj": cnpj,
        "cnpj_formatado": formatar(cnpj),
        "razao_social": _sem_cpf(d.get("razao_social")),
        "nome_fantasia": _sem_cpf(d.get("nome_fantasia")),
        "situacao": d.get("situacao"),
        "situacao_data": _data(d.get("situacao_data")),
        "abertura": _data(d.get("abertura")),
        "natureza": d.get("natureza"),
        "porte": d.get("porte"),
        "capital_social": _numero(d.get("capital_social")),
        "atividade_principal": {"codigo": codigo or None, "descricao": d["cnae"]}
        if d.get("cnae") else None,
        "atividades_secundarias": d.get("secundarias") or [],
        "endereco": {k: (str(d.get(k) or "").strip() or None) for k in
                     ("logradouro", "numero", "complemento", "bairro", "cep", "municipio", "uf")},
        "telefones": [t for t in map(_telefone, d.get("phones") or []) if t],
        "email": d.get("email"),
        "socios": [{
            "nome": _sem_cpf(s.get("nome")),
            "qualificacao": receita.clean_qualification(s.get("qualificacao") or "") or None,
            "entrada": _data(s.get("entrada")),
            "documento": s.get("documento"),
        } for s in d.get("qsa") or []],
    }


def _linha(db: Session, dominio: str) -> Optional[Company]:
    return db.query(Company).filter(Company.domain == dominio).first()


def _gravar(db: Session, dominio: str, **campos) -> None:
    """Grava a linha própria. Se outra requisição a criou agora, atualiza a dela."""
    for _ in range(2):
        linha = _linha(db, dominio)
        if linha is None:
            linha = Company(domain=dominio)
            db.add(linha)
        for chave, valor in campos.items():
            setattr(linha, chave, valor)
        try:
            db.commit()
            return
        except IntegrityError:
            db.rollback()


def consultar(db: Session, cnpj: str) -> dict:
    """
    Cartão guardado há menos de 30 dias, ou consulta nova. Com a Receita fora do
    ar, serve o antigo marcado como desatualizado. Recebe um CNPJ já validado.
    """
    dominio = cnpj.lower() + SUFIXO
    linha = _linha(db, dominio)
    guardado, quando = (linha.cnpj_data, linha.enriched_at) if linha else (None, None)
    if quando is not None and quando.tzinfo is None:
        quando = quando.replace(tzinfo=timezone.utc)
    if guardado and quando and utcnow() - quando < VALIDADE:
        return guardado
    try:
        cartao = _cartao(cnpj, receita.consultar_cnpj(cnpj))
    except receita.CnpjIndisponivel:
        if guardado:
            return {**guardado, "desatualizado": True}
        raise
    _gravar(db, dominio, cnpj=cnpj, cnpj_data=cartao, enriched_at=utcnow())
    return cartao


# ── Vínculo com a ficha ──────────────────────────────────────────────────────
def _chave_vinculo(lead: Lead) -> str:
    # O horário de criação impede que um id reaproveitado herde o vínculo.
    criado: Optional[datetime] = lead.created_at
    marca = criado.strftime("%y%m%d%H%M%S%f") if criado else "0"
    return f"v{lead.id}-{marca}{SUFIXO}"


def ligar(db: Session, lead: Lead, cnpj: str) -> None:
    _gravar(db, _chave_vinculo(lead), cnpj=cnpj)


def cnpj_da_ficha(db: Session, lead: Lead) -> tuple[Optional[str], Optional[str]]:
    """(cnpj, origem): o ligado à mão, o achado na análise ou o do titular do domínio."""
    linha = _linha(db, _chave_vinculo(lead))
    if linha and linha.cnpj:
        return linha.cnpj, "vinculo"
    if lead.domain:
        linha = _linha(db, lead.domain.lower())
        if linha and (achado := validar(linha.cnpj or "")):
            return achado, "analise"
    registro = (lead.dns_report or {}).get("registration") or {}
    if achado := validar(registro.get("owner_cnpj") or ""):
        return achado, "dominio"
    return None, None


def fichas_do_cnpj(db: Session, cnpj: str) -> tuple[list[int], list[str]]:
    """Candidatas a já serem esta empresa. Quem pode ver é decidido por quem chama."""
    ids, dominios = [], []
    for (dominio,) in db.query(Company.domain).filter(Company.cnpj == cnpj):
        if m := re.match(r"v(\d+)-\d+\.cnpj\.invalid$", dominio):
            ids.append(int(m[1]))
        elif not dominio.endswith(SUFIXO):
            dominios.append(dominio)
    return ids, dominios
