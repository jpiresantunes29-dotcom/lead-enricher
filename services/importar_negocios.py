"""Importação de negócios por CSV ou XLSX, sem guardar o arquivo."""
import csv
import io
import re
from collections import Counter
from datetime import date
from typing import Dict, List, Optional

from openpyxl import Workbook
from openpyxl.styles import Font
from pydantic import ValidationError
from sqlalchemy.orm import Session

from models.database import (
    HIDDEN_LEAD_STATUSES, Contact, Deal, DealEvent, Lead, Member, Pipeline, Stage, Tag,
    deal_tags,
)
from services.cadastros import conferidor
from services.campos import ErroDeCampo, valores_da_linha
from services.contatos import AVISO_BLOQUEIO, DadosDoContato, nome_comparavel, novo_contato
from services.empresas import da_organizacao, nova_empresa
from services.entrada import texto
from services.equipe import membros_da_organizacao, nome_do_membro
from services.historico_importacoes import registrar
from services.importar_contatos import _chave_da_empresa
# Leitura do arquivo, limite de linhas e formato de dinheiro já são os do catálogo.
from services.importar_produtos import centavos, como_texto, ler_planilha  # noqa: F401
from services.importer import _normalize_header, looks_like_domain
from services._utils import normalize_domain
from services.notificacoes import avisar
from services.people import optout
from services.permissoes import condicao, condicao_de_empresas, pode

APELIDOS = {
    "title": ("titulo", "negocio", "nome do negocio", "titulo do negocio", "oportunidade",
              "nome", "title", "deal"),
    "value": ("valor", "valor r", "valor do negocio", "preco", "value", "amount"),
    "pipeline": ("funil", "pipeline"),
    "stage": ("etapa", "fase", "etapa do funil", "stage"),
    "company": ("empresa", "nome da empresa", "organizacao", "cliente", "company"),
    "contact": ("pessoa", "contato", "nome do contato", "nome da pessoa", "contact"),
    "contact_email": ("email", "e mail", "email da pessoa", "e mail da pessoa",
                      "email do contato", "e mail do contato"),
    "contact_phone": ("telefone", "celular", "whatsapp", "telefone da pessoa",
                      "telefone do contato", "phone"),
    "owner": ("responsavel", "vendedor", "dono", "owner"),
    "expected_close": ("previsao", "previsao de fechamento", "fechamento", "data prevista",
                       "expected close"),
    "source": ("origem", "source"),
    "tags": ("etiquetas", "etiqueta", "tags", "tag"),
}
CAMPOS_IMPORTADOS = tuple(APELIDOS)
AMOSTRA = 20
LIMITE_DE_ETIQUETAS_NA_LINHA = 20


# ── Modelo para baixar ───────────────────────────────────────────────────────
MODELO = (
    ("Título", "Valor", "Funil", "Etapa", "Empresa", "Pessoa", "E-mail da pessoa",
     "Telefone da pessoa", "Responsável", "Previsão de fechamento", "Origem", "Etiquetas"),
    ("Plano anual", "2.500,00", "", "", "Empresa Exemplo", "Pessoa Exemplo",
     "pessoa@exemplo.com.br", "", "", "31/12/2030", "", ""),
)


def modelo_csv() -> bytes:
    saida = io.StringIO()
    csv.writer(saida, delimiter=";").writerows(MODELO)
    return saida.getvalue().encode("utf-8-sig")


def modelo_xlsx() -> bytes:
    livro = Workbook()
    aba = livro.active
    aba.title = "Negócios"
    for linha in MODELO:
        aba.append(linha)
    for celula in aba[1]:
        celula.font = Font(bold=True)
        aba.column_dimensions[celula.column_letter].width = 24
    aba.freeze_panes = "A2"
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


# ── Colunas ──────────────────────────────────────────────────────────────────
def sugerir_colunas(colunas: list) -> dict:
    nomes, escolhidas = [_normalize_header(c) for c in colunas], {}
    # Nome igual vale mais que nome parecido, por isso são duas passadas.
    for exato in (True, False):
        for campo, apelidos in APELIDOS.items():
            if campo in escolhidas:
                continue
            for i, nome in enumerate(nomes):
                if i in escolhidas.values():
                    continue
                if nome in apelidos if exato else any(nome.startswith(a + " ") for a in apelidos):
                    escolhidas[campo] = i
                    break
    return escolhidas


# ── Conferência ──────────────────────────────────────────────────────────────
class _Recusa(ValueError):
    pass


class _Ref:
    """Empresa ou pessoa da linha: já cadastrada (com id) ou a cadastrar (com `criar`)."""

    def __init__(self, nome: str, id_: Optional[int] = None, empresa=None, criar=None,
                 visivel: bool = True):
        self.nome, self.id, self.empresa, self.criar = nome, id_, empresa, criar
        self.visivel = visivel


def _celula(valor) -> str:
    escrito = como_texto(valor)
    # A exportação põe um apóstrofo antes de sinais de fórmula; aqui ele sai.
    return escrito[1:] if re.match(r"'[=+\-@]", escrito) else escrito


def _limpo(rotulo: str, valor: str, tamanho: int) -> str:
    try:
        valor = texto(valor)
    except ValueError as erro:
        raise _Recusa(f"{rotulo}: {erro}.")
    if len(valor) > tamanho:
        raise _Recusa(f"{rotulo}: texto longo demais.")
    return valor


def _data(valor: str) -> Optional[date]:
    if not valor:
        return None
    if br := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", valor):
        partes = br[3], br[2], br[1]
    elif iso := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[ T].*)?", valor):
        partes = iso.groups()
    else:
        raise _Recusa("Previsão: data inválida. Use o formato 31/12/2030.")
    try:
        dia = date(*map(int, partes))
    except ValueError:
        raise _Recusa("Previsão: data inválida. Use o formato 31/12/2030.")
    if not 1900 <= dia.year <= 2200:
        raise _Recusa("Previsão: data fora do intervalo aceito.")
    return dia


def _motivo_da_pessoa(erro: ValidationError) -> str:
    primeiro = erro.errors()[0]
    rotulo = {"name": "Pessoa", "email": "E-mail da pessoa",
              "phone": "Telefone da pessoa"}.get(primeiro["loc"][0], "Pessoa")
    if primeiro["type"] == "string_too_long":
        return f"{rotulo}: texto longo demais."
    return f"{rotulo}: {primeiro['msg'].removeprefix('Value error, ')}."


class _Conferencia:
    """Lê uma vez o que a organização já tem e confere linha por linha."""

    def __init__(self, db: Session, membro: Member, colunas: dict, etapa_padrao_id: int,
                 base_legal: str, personalizados: list):
        self.db, self.membro, self.colunas = db, membro, colunas
        self.base_legal, self.personalizados = base_legal, personalizados
        self.cria_empresa = pode(membro, "companies.create")
        self.cria_pessoa = pode(membro, "contacts.create")
        self.conferir_origem = conferidor(db, membro.org_id, "source")

        funis = (db.query(Pipeline).filter(Pipeline.org_id == membro.org_id)
                 .order_by(Pipeline.id).all())
        self.funis = {nome_comparavel(f.name): f for f in funis}
        self.funil_padrao, self.etapa_padrao = next(
            ((f, e) for f in funis for e in f.stages if e.id == etapa_padrao_id), (None, None))

        self.equipe = membros_da_organizacao(db, membro.org_id, so_ativos=False)
        self.etiquetas = {t.key: t for t in db.query(Tag).filter(Tag.org_id == membro.org_id)}

        self.empresas: Dict[str, _Ref] = {}
        self.por_id: Dict[int, _Ref] = {}
        for id_, nome, dominio, visivel in (
            db.query(Lead.id, Lead.company_name, Lead.domain, condicao_de_empresas(membro))
            .filter(da_organizacao(membro.user_id), Lead.status.notin_(HIDDEN_LEAD_STATUSES))
            .order_by(Lead.id)
        ):
            self.por_id[id_] = ref = _Ref(nome or dominio, id_, visivel=bool(visivel))
            for chave in (nome, dominio):
                if chave:
                    self.empresas.setdefault(nome_comparavel(chave), ref)

        self.por_email: Dict[str, _Ref] = {}
        self.por_fone: Dict[str, _Ref] = {}
        self.por_nome: Dict[str, List[_Ref]] = {}
        for id_, nome, email, fone, lead_id, visivel in (
            db.query(Contact.id, Contact.name, Contact.email, Contact.phone_e164, Contact.lead_id,
                     condicao(membro, "contacts.view", Contact.owner_id))
            .filter(Contact.org_id == membro.org_id).order_by(Contact.id)
        ):
            self._indexar(_Ref(nome, id_, self.por_id.get(lead_id), visivel=bool(visivel)),
                          nome, email, fone)

    def _indexar(self, ref: _Ref, nome: str, email: Optional[str], fone: Optional[str]) -> None:
        if email:
            self.por_email.setdefault(email, ref)
        if fone:
            self.por_fone.setdefault(fone, ref)
        self.por_nome.setdefault(nome_comparavel(nome), []).append(ref)

    # Cada um destes confere uma célula e recusa com a frase que vai para a tela.
    def _etapa(self, funil: str, etapa: str):
        escolhido = self.funis.get(nome_comparavel(funil)) if funil else self.funil_padrao
        if escolhido is None:
            raise _Recusa(f"Funil: “{funil[:60]}” não existe.")
        if etapa:
            achada = next((e for e in escolhido.stages
                           if nome_comparavel(e.name) == nome_comparavel(etapa)), None)
            if achada is None:
                raise _Recusa(f"Etapa: “{etapa[:60]}” não existe no funil {escolhido.name}.")
            return escolhido, achada
        return escolhido, (self.etapa_padrao if escolhido is self.funil_padrao
                           else escolhido.stages[0])

    def _responsavel(self, valor: str) -> Member:
        if not valor:
            return self.membro
        alvo = nome_comparavel(valor)
        achados = [m for m in self.equipe if (m.email or "").lower() == valor.lower()] or [
            m for m in self.equipe if nome_comparavel(nome_do_membro(m)) == alvo]
        ativos = [m for m in achados if m.active]
        if len(ativos) == 1:
            return ativos[0]
        if len(ativos) > 1:
            raise _Recusa(f"Responsável: há mais de uma pessoa chamada “{valor[:60]}”. Use o e-mail.")
        raise _Recusa(f"Responsável: “{valor[:60]}” está desativado na equipe." if achados
                      else f"Responsável: “{valor[:60]}” não está na equipe.")

    def _etiquetas(self, valor: str) -> list:
        inteira = self.etiquetas.get(nome_comparavel(valor))
        if inteira:
            return [inteira]
        achadas = {}
        for nome in re.split(r"[;,|]", valor):
            if not nome.strip():
                continue
            etiqueta = self.etiquetas.get(nome_comparavel(nome))
            if etiqueta is None:
                raise _Recusa(f"Etiquetas: “{nome.strip()[:40]}” não existe.")
            achadas[etiqueta.id] = etiqueta
        if len(achadas) > LIMITE_DE_ETIQUETAS_NA_LINHA:
            raise _Recusa(f"Etiquetas: use até {LIMITE_DE_ETIQUETAS_NA_LINHA} por negócio.")
        return list(achadas.values())

    def _empresa(self, valor: str) -> Optional[_Ref]:
        if not valor:
            return None
        nome = _limpo("Empresa", valor, 200)
        achada = self.empresas.get(_chave_da_empresa(nome)) or self.empresas.get(
            nome_comparavel(nome))
        if achada:
            if not achada.visivel:
                raise _Recusa(f"Empresa: “{nome[:60]}” já existe com outro responsável. "
                              "Fale com um administrador.")
            return achada
        if not self.cria_empresa:
            raise _Recusa(f"Empresa: “{nome[:60]}” não existe e seu acesso não inclui cadastrar.")
        dominio = normalize_domain(nome) if " " not in nome and looks_like_domain(nome) else None
        return _Ref(dominio or nome, criar={"nome": dominio or nome, "dominio": dominio})

    def _pessoa(self, nome: str, email: str, fone: str, empresa: Optional[_Ref]) -> Optional[_Ref]:
        if not (nome or email or fone):
            return None
        try:
            dados = DadosDoContato(name=nome or "-", email=email, phone=fone, source="Importação",
                                   legal_basis=self.base_legal)
        except ValidationError as erro:
            raise _Recusa(_motivo_da_pessoa(erro))
        achada = self.por_email.get(dados.email) or self.por_fone.get(dados.phone)
        if achada:
            if not achada.visivel:
                raise _Recusa("Pessoa: já existe com outro responsável. Fale com um administrador.")
            return achada
        if not nome:
            raise _Recusa("Pessoa: falta o nome para cadastrar.")
        if not (dados.email or dados.phone):
            iguais = [p for p in self.por_nome.get(nome_comparavel(dados.name), []) if p.visivel]
            # Homônimo de outra empresa não é a mesma pessoa.
            certos = [p for p in iguais if empresa and p.empresa is empresa] or [
                p for p in iguais if empresa is None or p.empresa is None]
            if len(certos) == 1:
                return certos[0]
            if certos:
                raise _Recusa(f"Pessoa: há mais de uma chamada “{dados.name[:60]}”. "
                              "Informe o e-mail ou o telefone.")
        if not self.cria_pessoa:
            raise _Recusa(f"Pessoa: “{dados.name[:60]}” não existe e seu acesso não inclui cadastrar.")
        return _Ref(dados.name, empresa=empresa, criar=dados)

    def linha(self, valores: list) -> dict:
        bruto = {campo: valores[i] for campo, i in self.colunas.items()}
        c = {campo: _celula(v) for campo, v in bruto.items()}
        if not c.get("title"):
            raise _Recusa("Falta o título do negócio.")
        titulo = _limpo("Título", c["title"], 200)
        valor = centavos(bruto["value"]) if c.get("value") else 0
        if valor is None:
            raise _Recusa("Valor: formato inválido. Use 2.500,00.")
        funil, etapa = self._etapa(c.get("pipeline", ""), c.get("stage", ""))
        dono = self._responsavel(c.get("owner", ""))
        previsao = _data(c.get("expected_close", ""))
        origem = None
        if c.get("source"):
            origem = self.conferir_origem(_limpo("Origem", c["source"], 60))
        etiquetas = self._etiquetas(c.get("tags", ""))
        custom = valores_da_linha(self.personalizados, {
            k.removeprefix("custom."): v for k, v in c.items() if k.startswith("custom.")})
        empresa = self._empresa(c.get("company", ""))
        pessoa = self._pessoa(c.get("contact", ""), c.get("contact_email", ""),
                              c.get("contact_phone", ""), empresa)
        return {"title": titulo, "value_cents": valor, "pipeline": funil, "stage": etapa,
                "owner": dono, "expected_close": previsao, "source": origem, "tags": etiquetas,
                "custom": custom, "company": empresa, "contact": pessoa}

    def aceitar(self, linha: dict) -> None:
        """A empresa e a pessoa novas passam a valer para as próximas linhas."""
        empresa, pessoa = linha["company"], linha["contact"]
        if empresa and empresa.criar:
            for chave in (empresa.criar["nome"], empresa.criar["dominio"]):
                if chave:
                    self.empresas.setdefault(nome_comparavel(chave), empresa)
        if pessoa and pessoa.criar and pessoa not in self.por_nome.get(
                nome_comparavel(pessoa.nome), []):
            self._indexar(pessoa, pessoa.nome, pessoa.criar.email, pessoa.criar.phone)


def _chave_do_negocio(titulo: str, empresa, pessoa) -> tuple:
    return nome_comparavel(titulo), empresa, None if empresa else pessoa


def conferir(db: Session, membro: Member, linhas: list, colunas: dict, etapa_padrao_id: int,
             base_legal: str, pular_repetidos: bool, personalizados: list = ()) -> dict:
    """Tudo o que a importação faria, sem gravar: {"rows", "errors", "skipped"}."""
    conferencia = _Conferencia(db, membro, colunas, etapa_padrao_id, base_legal,
                               list(personalizados))
    if conferencia.etapa_padrao is None:
        raise ErroDeCampo([("stage_id", "etapa inválida")])

    abertos, vistas = set(), set()
    if pular_repetidos:
        abertos = {_chave_do_negocio(*n) for n in
                   db.query(Deal.title, Deal.lead_id, Deal.contact_id)
                   .filter(Deal.org_id == membro.org_id, Deal.status == "open")}
    prontas, erros, pulados = [], [], 0
    for numero, valores in linhas:
        try:
            linha = conferencia.linha(valores)
        except _Recusa as erro:
            erros.append({"row": numero, "message": str(erro)})
            continue
        except ErroDeCampo as erro:
            erros.append({"row": numero, "message": f"{erro.mensagem}."})
            continue
        if pular_repetidos:
            empresa, pessoa = linha["company"], linha["contact"]
            nova = bool((empresa and not empresa.id) or (not empresa and pessoa and not pessoa.id))
            identica = tuple(_celula(valores[i]) for i in colunas.values())
            if identica in vistas or (not nova and _chave_do_negocio(
                    linha["title"], empresa and empresa.id, pessoa and pessoa.id) in abertos):
                pulados += 1
                continue
            vistas.add(identica)
        conferencia.aceitar(linha)
        prontas.append({"row": numero, **linha})
    prontas, recusadas = _separar_bloqueados(db, prontas)
    erros += [{"row": n["row"], "message": AVISO_BLOQUEIO} for n in recusadas]
    return {"rows": prontas, "skipped": pulados, "errors": sorted(erros, key=lambda e: e["row"])}


def _separar_bloqueados(db: Session, linhas: list) -> tuple:
    """Quem pediu remoção não volta ao cadastro por uma planilha."""
    def pares(linha):
        nova = linha["contact"].criar if linha["contact"] else None
        return [(tipo, valor) for tipo, valor in (
            ("email", nova.email), ("phone", nova.phone)) if valor] if nova else []

    bloqueados = optout.blocked_hashes(db, [par for n in linhas for par in pares(n)])
    livres, recusadas = [], []
    for linha in linhas:
        barrada = any(optout.hash_value(*par) in bloqueados for par in pares(linha))
        (recusadas if barrada else livres).append(linha)
    return livres, recusadas


def _novos(linhas: list, campo: str) -> List[_Ref]:
    return list({id(n[campo]): n[campo] for n in linhas if n[campo] and n[campo].criar}.values())


def resumo(plano: dict) -> dict:
    """O plano como a tela mostra antes de confirmar."""
    linhas = plano["rows"]
    return {
        "ready": len(linhas), "skipped": plano["skipped"], "errors": plano["errors"],
        "value_cents": sum(n["value_cents"] for n in linhas),
        "new_companies": len(_novos(linhas, "company")),
        "new_contacts": len(_novos(linhas, "contact")),
        "rows": [{
            "row": n["row"], "title": n["title"], "value_cents": n["value_cents"],
            "pipeline": n["pipeline"].name, "stage": n["stage"].name,
            "owner": nome_do_membro(n["owner"]), "expected_close": n["expected_close"],
            "company": n["company"].nome if n["company"] else None,
            "company_new": bool(n["company"] and n["company"].criar),
            "contact": n["contact"].nome if n["contact"] else None,
            "contact_new": bool(n["contact"] and n["contact"].criar),
            "tags": [t.name for t in n["tags"]]} for n in linhas[:AMOSTRA]],
    }


# ── Gravação ─────────────────────────────────────────────────────────────────
def segurar_cadastros(db: Session, org_id: str) -> None:
    """Etapa, etiqueta e pessoa da equipe não somem entre a conferência e a gravação."""
    funis = db.query(Pipeline.id).filter(Pipeline.org_id == org_id)
    for modelo, condicao in ((Stage, Stage.pipeline_id.in_(funis)), (Tag, Tag.org_id == org_id),
                             (Member, Member.org_id == org_id)):
        db.query(modelo).filter(condicao).populate_existing().with_for_update(
            read=True, key_share=True).all()


def importar(db: Session, membro: Member, plano: dict, arquivo: str) -> dict:
    """Quem chama já travou a organização e conferiu as linhas."""
    linhas = plano["rows"]
    resposta = {"created": len(linhas), "skipped": plano["skipped"], "errors": plano["errors"],
                "new_companies": 0, "new_contacts": 0, "batch_id": None}
    if not linhas:
        return resposta

    novas_empresas = _novos(linhas, "company")
    empresas = [nova_empresa(membro.user_id, r.criar["nome"], r.criar["dominio"])
                for r in novas_empresas]
    db.add_all(empresas)
    db.flush()
    for ref, empresa in zip(novas_empresas, empresas):
        ref.id = empresa.id

    novas_pessoas = _novos(linhas, "contact")
    pessoas = [novo_contato(membro, r.criar, r.empresa.id if r.empresa else None)
               for r in novas_pessoas]
    db.add_all(pessoas)
    db.flush()
    for ref, pessoa in zip(novas_pessoas, pessoas):
        ref.id = pessoa.id

    negocios = [Deal(
        org_id=membro.org_id, owner_id=n["owner"].user_id, stage_id=n["stage"].id,
        lead_id=n["company"].id if n["company"] else None,
        contact_id=n["contact"].id if n["contact"] else None, title=n["title"],
        value_cents=n["value_cents"], custom=n["custom"], expected_close=n["expected_close"],
        source=n["source"]) for n in linhas]
    db.add_all(negocios)
    db.flush()
    etiquetas = {}
    for negocio, n in zip(negocios, linhas):
        etiquetas[negocio.id] = [t.id for t in n["tags"]]
        db.add(DealEvent(deal_id=negocio.id, user_id=membro.user_id, kind="created",
                         detail={"stage": n["stage"].name, "import": True}))
    ligacoes = [{"deal_id": i, "tag_id": t} for i, ids in etiquetas.items() for t in ids]
    if ligacoes:
        db.execute(deal_tags.insert(), ligacoes)

    for user_id, qtd in Counter(n.owner_id for n in negocios).items():
        if user_id != membro.user_id:
            avisar(db, membro.org_id, user_id, "deal_assigned",
                   f"Você recebeu {qtd} negócio{'s' if qtd > 1 else ''} de uma planilha", "negocios")
    lote = registrar(db, membro, "deal", arquivo,
                     {"deal": negocios, "contact": pessoas, "company": empresas}, etiquetas)
    db.commit()
    return {**resposta, "new_companies": len(empresas), "new_contacts": len(pessoas),
            "batch_id": lote.id}
