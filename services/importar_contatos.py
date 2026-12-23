"""Importação de contatos por CSV ou XLSX, sem guardar o arquivo."""
import re

from pydantic import ValidationError
from sqlalchemy.orm import Session

from models.database import HIDDEN_LEAD_STATUSES, Contact, Lead, Member
from services.cadastros import conferidor
from services.campos import ErroDeCampo, valores_da_linha
from services.contatos import (
    AVISO_BLOQUEIO, DadosDoContato, chaves_de_duplicado, nome_comparavel, novo_contato,
)
from services.historico_importacoes import registrar
# A leitura da planilha, os limites e as proteções são os da importação de empresas.
from services.importer import (
    MAX_ROWS, SpreadsheetError, _normalize_header, parse_spreadsheet,
)
from services.people import optout
from services.permissoes import condicao_de_empresas

APELIDOS = {
    "name": ("nome", "nome completo", "pessoa", "contato", "name", "full name"),
    "email": ("email", "e mail", "mail"),
    "phone": ("telefone", "celular", "whatsapp", "fone", "tel", "phone"),
    "cpf": ("cpf",),
    "job_title": ("cargo", "funcao", "job title", "title"),
    "source": ("origem", "source"),
    "company": ("empresa", "nome da empresa", "organizacao", "site", "dominio", "company"),
}
CAMPOS_IMPORTADOS = tuple(APELIDOS)
ROTULOS = {"name": "Nome", "email": "E-mail", "phone": "Telefone", "cpf": "CPF",
           "job_title": "Cargo", "source": "Origem", "company": "Empresa"}


# ── Leitura ──────────────────────────────────────────────────────────────────
def ler_planilha(nome: str, conteudo: bytes):
    """Devolve (colunas, [(número da linha, [textos])])."""
    lida = parse_spreadsheet(nome, conteudo)
    if lida["truncated"]:
        raise SpreadsheetError(f"O arquivo passa de {MAX_ROWS} linhas. Divida em partes menores.")
    colunas = [c["label"] for c in lida["columns"]]
    linhas = [(r["row_number"], [str(r["cells"].get(c, "")).strip() for c in colunas])
              for r in lida["rows"]]
    return colunas, linhas


def sugerir_colunas(colunas: list) -> dict:
    nomes = [_normalize_header(c) for c in colunas]
    escolhidas = {}
    # Nome igual vale mais que nome parecido, por isso são duas passadas.
    for exato in (True, False):
        for campo, apelidos in APELIDOS.items():
            if campo in escolhidas:
                continue
            for i, nome in enumerate(nomes):
                # "Nome da empresa" e "E-mail da empresa" não são dados da pessoa.
                da_empresa = "empresa" in nome or "company" in nome
                if i in escolhidas.values() or (da_empresa and campo != "company"):
                    continue
                if nome in apelidos if exato else any(
                        nome.startswith(a + " ") or nome.endswith(" " + a) for a in apelidos):
                    escolhidas[campo] = i
                    break
    return escolhidas


# ── Gravação ─────────────────────────────────────────────────────────────────
def _valor(campo: str, texto: str) -> str:
    # A exportação põe um apóstrofo antes de sinais de fórmula; aqui ele sai.
    if re.match(r"'[=+\-@]", texto):
        texto = texto[1:]
    # O Excel trata CPF como número e perde os zeros da frente.
    if campo == "cpf" and re.fullmatch(r"\d{9,10}", texto):
        texto = texto.zfill(11)
    return texto


def _motivo(erro: ValidationError) -> str:
    primeiro = erro.errors()[0]
    rotulo = ROTULOS.get(primeiro["loc"][0], "Linha")
    if primeiro["type"] == "string_too_long":
        return f"{rotulo}: texto longo demais."
    return f"{rotulo}: {primeiro['msg'].removeprefix('Value error, ')}."


def _empresas(db: Session, membro: Member) -> dict:
    """Nome e site de cada empresa da equipe, apontando para o cadastro."""
    achadas = {}
    for id_, nome, dominio in (
        db.query(Lead.id, Lead.company_name, Lead.domain)
        .filter(condicao_de_empresas(membro), Lead.status.notin_(HIDDEN_LEAD_STATUSES))
        .order_by(Lead.id)
    ):
        for chave in (nome, dominio):
            if chave:
                achadas.setdefault(nome_comparavel(chave), id_)
    return achadas


def _chave_da_empresa(texto: str) -> str:
    sem_endereco = re.sub(r"^(https?://)?(www\.)?", "", texto.strip(), flags=re.IGNORECASE)
    return nome_comparavel(sem_endereco.split("/")[0] if "." in sem_endereco else texto)


def _chaves_da_linha(dados: DadosDoContato) -> set:
    # Homônimos são comuns numa planilha: o nome só decide quando é o único dado.
    chaves = chaves_de_duplicado(dados.model_dump())
    return {c for c in chaves if c[0] != "name"} or chaves


def importar(db: Session, membro: Member, linhas: list, colunas: dict,
             base_legal: str, pular_repetidos: bool, personalizados: list = (),
             arquivo: str = "") -> dict:
    conferir_origem = conferidor(db, membro.org_id, "source")
    empresas = _empresas(db, membro) if "company" in colunas else {}
    validas, erros, sem_empresa = [], [], 0
    for numero, valores in linhas:
        dados = {campo: _valor(campo, valores[i]) for campo, i in colunas.items()}
        empresa = dados.pop("company", "")
        dados["source"] = dados.get("source") or "Importação"
        textos = {c.removeprefix("custom."): dados.pop(c)
                  for c in list(dados) if c.startswith("custom.")}
        if not dados.get("name"):
            erros.append({"row": numero, "message": "Falta o nome."})
            continue
        try:
            pessoa = DadosDoContato(**dados, legal_basis=base_legal)
            pessoa.source = conferir_origem(pessoa.source)
            validas.append((numero, pessoa, empresa, valores_da_linha(personalizados, textos)))
        except ValidationError as erro:
            erros.append({"row": numero, "message": _motivo(erro)})
        except ErroDeCampo as erro:
            erros.append({"row": numero, "message": f"{erro.mensagem}."})

    bloqueados = optout.blocked_hashes(db, [
        (tipo, valor) for _, d, *_ in validas
        for tipo, valor in (("email", d.email), ("phone", d.phone)) if valor])

    conhecidas = set()
    if pular_repetidos:
        existentes = (db.query(Contact.name, Contact.email,
                               Contact.phone_e164.label("phone"), Contact.cpf)
                      .filter(Contact.org_id == membro.org_id).yield_per(1000))
        for contato in existentes:
            conhecidas |= chaves_de_duplicado(contato._asdict())

    novos, pulados = [], 0
    for numero, dados, empresa, custom in validas:
        if any(valor and optout.hash_value(tipo, valor) in bloqueados
               for tipo, valor in (("email", dados.email), ("phone", dados.phone))):
            erros.append({"row": numero, "message": AVISO_BLOQUEIO})
            continue
        if pular_repetidos:
            if _chaves_da_linha(dados) & conhecidas:
                pulados += 1
                continue
            conhecidas |= chaves_de_duplicado(dados.model_dump())
        lead_id = empresas.get(_chave_da_empresa(empresa)) if empresa else None
        sem_empresa += bool(empresa and lead_id is None)
        novo = novo_contato(membro, dados, lead_id)
        novo.custom = custom
        novos.append(novo)

    db.add_all(novos)
    db.flush()
    if novos:
        registrar(db, membro, "contact", arquivo, {"contact": novos})
    db.commit()
    return {"created": len(novos), "skipped": pulados, "company_not_found": sem_empresa,
            "errors": sorted(erros, key=lambda e: e["row"])}
