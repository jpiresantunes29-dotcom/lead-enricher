"""
Base de empresas ativas do Brasil (dados abertos do CNPJ), lida direto dos
arquivos que scripts/base_cnpj.py monta. Só leitura e sem banco do CRM.

BASE_EMPRESAS_URL diz onde eles estão: uma pasta ou s3://balde/pasta, um balde
privado do Cloudflare R2 aberto com BASE_EMPRESAS_CONTA, _CHAVE e _SEGREDO.
Endereço https aberto só serve para testar: os arquivos têm nome de sócio.

O duckdb só é importado na primeira consulta: pesa na memória e a maioria das
requisições não passa por aqui.
"""
import logging
import os
import re
import tempfile
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

from services.contatos import validar_cpf

logger = logging.getLogger(__name__)

PRAZO = 20          # segundos por consulta
MEMORIA = "400MB"
#: Até onde dá para paginar: ordenar mais que isso não cabe na memória do servidor.
ALCANCE = 10_000

ESTADOS = {
    "AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia", "CE": "Ceará",
    "DF": "Distrito Federal", "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão",
    "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais", "PA": "Pará",
    "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco", "PI": "Piauí", "RJ": "Rio de Janeiro",
    "RN": "Rio Grande do Norte", "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima",
    "SC": "Santa Catarina", "SP": "São Paulo", "SE": "Sergipe", "TO": "Tocantins",
}


class BaseIndisponivel(Exception):
    """Sem configuração ou fora do ar. `motivo` é para o administrador."""

    def __init__(self, mensagem: str, motivo: Optional[str] = None):
        super().__init__(mensagem)
        self.motivo = motivo


class BaseDemorou(Exception):
    pass


# ── Endereço ─────────────────────────────────────────────────────────────────
_BALDE = re.compile(r"(?:s3|r2)://([a-z0-9][a-z0-9-]{1,61}[a-z0-9](?:/[\w.-]+)*)", re.ASCII)
_CREDENCIAIS = {
    "BASE_EMPRESAS_CONTA": r"[A-Za-z0-9.-]+", "BASE_EMPRESAS_CHAVE": r"[A-Za-z0-9_-]+",
    "BASE_EMPRESAS_SEGREDO": r"[A-Za-z0-9_+/=-]+"}


def _desligada(motivo: str) -> BaseIndisponivel:
    return BaseIndisponivel("A base de empresas ainda não foi ligada neste sistema.", motivo)


def _credenciais() -> list[str]:
    valores = [os.environ.get(nome, "").strip() for nome in _CREDENCIAIS]
    ruins = [nome for (nome, formato), valor in zip(_CREDENCIAIS.items(), valores)
             if not re.fullmatch(formato, valor)]
    if ruins:
        raise _desligada(f"Falta preencher ou está com formato errado: {', '.join(ruins)}.")
    return valores


def endereco() -> str:
    """Pasta, r2:// ou https://, sem barra no fim. Recusa o que não pode ser usado."""
    valor = os.environ.get("BASE_EMPRESAS_URL", "").strip().rstrip("/\\")
    if not valor:
        raise _desligada("BASE_EMPRESAS_URL está vazia.")
    if balde := _BALDE.fullmatch(valor):
        _credenciais()
        return f"r2://{balde[1]}"
    if valor.lower().startswith("https://"):
        if os.environ.get("APP_ENV", "").strip().lower() == "production":
            raise _desligada("O endereço da base é aberto na internet e foi recusado. Use um "
                             "balde privado do R2: s3://balde/pasta, com conta, chave e segredo.")
        return valor
    if "://" in valor or not Path(valor).is_dir():
        raise _desligada("BASE_EMPRESAS_URL não é uma pasta que exista nem um endereço "
                         "s3://balde/pasta.")
    return Path(valor).resolve().as_posix()


# ── Conexão ──────────────────────────────────────────────────────────────────
_trava = threading.Lock()
_conexoes: dict = {}


def _sem_credencial(texto) -> str:
    """A mensagem de erro do duckdb pode repetir o comando ou o endereço."""
    texto = str(texto)
    for nome in _CREDENCIAIS:
        if valor := os.environ.get(nome, "").strip():
            texto = texto.replace(valor, "***")
    return texto


def _abrir(tipo: str):
    """`tipo`: "pasta", "https" ou "r2"."""
    import duckdb

    # No Vercel, só a pasta temporária aceita gravação.
    pasta = Path(tempfile.gettempdir()) / "base_empresas"
    pasta.mkdir(exist_ok=True)
    con = duckdb.connect(config={
        "memory_limit": MEMORIA, "threads": 2, "max_temp_directory_size": "300MB",
        "temp_directory": (pasta / "sobra").as_posix(), "home_directory": pasta.as_posix(),
        "extension_directory": (pasta / "extensoes").as_posix(),
        "autoinstall_known_extensions": False, "autoload_known_extensions": False,
        "allow_community_extensions": False, "allow_persistent_secrets": False,
    })
    if tipo != "pasta":
        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")
        con.execute("SET http_timeout = 15")
        con.execute("SET enable_http_metadata_cache = true")
    if tipo == "r2":
        # O CREATE SECRET não aceita parâmetro; o formato já foi conferido.
        conta, chave, segredo = _credenciais()
        con.execute(f"CREATE SECRET base_empresas (TYPE r2, KEY_ID '{chave}', "
                    f"SECRET '{segredo}', ACCOUNT_ID '{conta}')")
    con.execute("SET lock_configuration = true")
    return con


def _cursor(base: str):
    tipo = base.split("://")[0].lower() if "://" in base else "pasta"
    with _trava:
        if tipo not in _conexoes:
            _conexoes[tipo] = _abrir(tipo)
        return _conexoes[tipo].cursor()


def _consultar(base: str, sql: str, parametros: Optional[dict] = None) -> list[dict]:
    try:
        import duckdb
    except ImportError:
        logger.error("BASE_EMPRESAS_URL definida, mas o duckdb não está instalado")
        raise _desligada("O duckdb não está instalado no servidor.") from None
    try:
        cursor = _cursor(base)
        alarme = threading.Timer(PRAZO, cursor.interrupt)
        alarme.daemon = True
        alarme.start()
        try:
            cursor.execute(sql, parametros or {})
            colunas = [c[0] for c in cursor.description]
            return [dict(zip(colunas, linha)) for linha in cursor.fetchall()]
        finally:
            alarme.cancel()
            cursor.close()
    except (duckdb.InterruptException, duckdb.OutOfMemoryException) as erro:
        logger.warning("Consulta à base de empresas parou: %s", type(erro).__name__)
        raise BaseDemorou("A busca ficou grande demais. Escolha uma cidade ou uma atividade "
                          "e tente de novo.") from None
    except (duckdb.Error, OSError) as erro:
        logger.error("Base de empresas falhou: %s: %.300s", type(erro).__name__,
                     _sem_credencial(erro))
        raise BaseIndisponivel(
            "A base de empresas está fora do ar. Tente de novo em instantes.",
            "Não deu para ler os arquivos da base. Confira se o envio terminou e se a chave tem "
            "permissão de leitura no balde.") from None


_EMPRESAS = "read_parquet($arquivo, file_row_number = true)"


def _arquivo(base: str, uf: str, tipo: str = "empresas") -> str:
    return f"{base}/{tipo}-{uf}.parquet"


# ── Texto ────────────────────────────────────────────────────────────────────
#: MEI antigo traz o CPF do titular no nome: ele nunca sai daqui, nem em parte.
_CPF = re.compile(r"(?<!\d)\d{3}[. ]?\d{3}[. ]?\d{3}[- ]?\d{2}(?!\d)")
_CPF_SQL = r"(^|[^0-9])[0-9]{3}[. ]?[0-9]{3}[. ]?[0-9]{3}[- ]?[0-9]{2}($|[^0-9])"
#: MEI novo traz a raiz do CNPJ antes do nome.
_RAIZ = r"^[0-9]{2}\.[0-9]{3}\.[0-9]{3} "


def sem_acento(valor) -> str:
    decomposto = unicodedata.normalize("NFKD", str(valor or ""))
    return " ".join("".join(c for c in decomposto if not unicodedata.combining(c)).upper().split())


def limpo(valor) -> Optional[str]:
    """Sem CPF e sem a raiz do CNPJ na frente."""
    return " ".join(re.sub(_RAIZ, "", _CPF.sub(" ", str(valor or ""))).split()).strip(" -") or None


#: DDD + número. Fica de fora o que foi digitado só para preencher: 0000-0000, 9999-9999.
_REPETIDO = "|".join(f"{d}{{8,9}}" for d in range(2, 10))
_FONE = "^[1-9][1-9][2-9][0-9]{7,8}$"
_FONE_FALSO = rf"^..({_REPETIDO})$"


def _telefone(valor: Optional[str]) -> Optional[str]:
    return valor if re.match(_FONE, valor or "") and not re.match(_FONE_FALSO, valor) else None


def _email_sem_cpf(email: Optional[str]) -> Optional[str]:
    for numero in re.findall(r"(?<!\d)\d{11}(?!\d)", email or ""):
        try:
            validar_cpf(numero)
            return None
        except ValueError:
            pass            # é um celular
    return email


# ── Tabelas pequenas ─────────────────────────────────────────────────────────
@lru_cache(maxsize=8)
def _tabela(base: str, nome: str) -> dict:
    return {l["codigo"]: l["nome"] for l in _consultar(
        base, "SELECT codigo, nome FROM read_parquet($arquivo)",
        {"arquivo": f"{base}/{nome}.parquet"})}


@lru_cache(maxsize=2)
def _em_uso(base: str) -> dict:
    """Atividades que alguma empresa usa. De dois códigos com o mesmo nome, fica o mais usado."""
    return {l["codigo"]: l["nome"] for l in _consultar(
        base, """SELECT codigo, nome FROM read_parquet($arquivo) WHERE empresas > 0
                 QUALIFY row_number() OVER (PARTITION BY nome ORDER BY empresas DESC) = 1
                 ORDER BY codigo""", {"arquivo": f"{base}/cnaes.parquet"})}


def _codigo(codigo: Optional[str], tabela: str = "cnaes") -> Optional[dict]:
    return {"code": codigo, "name": _tabela(endereco(), tabela).get(codigo)} if codigo else None


@lru_cache(maxsize=4)
def _situacao(base: str) -> dict:
    try:
        resumo = _consultar(base, "SELECT mes, total FROM read_parquet($arquivo)",
                            {"arquivo": f"{base}/resumo.parquet"})[0]
        mes, total = resumo["mes"], resumo["total"]
    except BaseIndisponivel:
        # Base montada antes de existir o resumo: soma o que cada arquivo declara.
        total = _consultar(base, "SELECT sum(num_rows)::BIGINT AS n FROM parquet_file_metadata($arquivos)",
                           {"arquivos": [_arquivo(base, uf) for uf in ESTADOS]})[0]["n"]
        achado = re.findall(r"20\d{2}-(?:0[1-9]|1[0-2])", base)
        mes = achado[-1] if achado else None
    return {"available": True, "reference": f"{mes[5:]}/{mes[:4]}" if mes else None, "total": total}


def situacao(para_admin: bool = False) -> dict:
    try:
        return _situacao(endereco())
    except (BaseIndisponivel, BaseDemorou) as erro:
        fora = {"available": False, "reference": None, "total": 0}
        if para_admin:
            fora["reason"] = getattr(erro, "motivo", None) or str(erro)
        return fora


@lru_cache(maxsize=64)
def cidades(base: str, uf: str) -> tuple:
    return tuple(l["cidade"] for l in _consultar(
        base, f"SELECT DISTINCT cidade FROM {_EMPRESAS} WHERE cidade IS NOT NULL ORDER BY 1",
        {"arquivo": _arquivo(base, uf)}))


_BAIRRO = "upper(strip_accents(trim(bairro)))"


@lru_cache(maxsize=256)
def bairros(base: str, uf: str, cidade: str) -> tuple:
    """Os mil mais comuns: o resto é quase todo erro de digitação do cadastro."""
    return tuple(sorted(l["bairro"] for l in _consultar(
        base, f"""SELECT {_BAIRRO} AS bairro FROM {_EMPRESAS}
                  WHERE cidade = $cidade AND bairro IS NOT NULL
                  GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1000""",
        {"arquivo": _arquivo(base, uf), "cidade": cidade})))


#: Como as pessoas chamam a atividade -> começo do código na Receita, que usa outras palavras.
_POPULARES = {
    "SOFTWARE": "62015 62023 62031 62040 62091", "SISTEMAS": "62015 62023 62031",
    "TI": "62040 62091 62015 62023 62031", "INFORMATICA": "62040 62091 4751201 95118",
    "ACADEMIA": "9313100", "FARMACIA": "47717", "DROGARIA": "47717",
    "DENTISTA": "8630504", "ADVOGADO": "6911701", "ADVOCACIA": "6911701",
    "CONTADOR": "6920601", "OFICINA": "4520001", "MECANICO": "4520001", "SALAO": "9602501",
    "BARBEARIA": "9602501", "ESTETICA": "9602502", "IMOBILIARIA": "68218 68226",
    "PET": "4789004 9609208 75001", "ROUPA": "4781400", "POSTO": "4731800",
    "TRANSPORTADORA": "49302", "CONSTRUTORA": "4120400", "CLINICA": "86305", "MEDICO": "86305",
    "ESCOLA": "8511 8512 8513 8520", "MARKETING": "73114 73190", "AGENCIA": "73114 79112",
    "GRAFICA": "1811 1812 1813", "AUTOPECAS": "4530", "CONCESSIONARIA": "4511",
    "PROVEDOR": "6190601 6110803", "HOTEL": "5510801", "POUSADA": "5590601",
    "BAR": "5611204 5611205", "MOVEIS": "4754701 3101200", "ELETRICISTA": "4321500",
    "MERCADO": "4711302 4711301 4712100",
}


def _populares(palavras: list[str], todas: dict) -> list[str]:
    if len(palavras) != 1:
        return []
    inicios = _POPULARES.get(palavras[0]) or _POPULARES.get(palavras[0].removesuffix("S")) or ""
    return [c for inicio in inicios.split() for c in sorted(todas) if c.startswith(inicio)]


def atividades(termo: str, limite: int = 50) -> list[dict]:
    """Por código (com ou sem pontuação), pelo nome popular ou por palavras do nome oficial."""
    todas = _em_uso(endereco())
    codigo = re.sub(r"[.\-/\s]", "", termo)
    if codigo.isdigit():
        achadas = [c for c in todas if c.startswith(codigo)]
    else:
        palavras = sem_acento(termo).split()
        achadas = [c for c, nome in todas.items() if all(p in sem_acento(nome) for p in palavras)]
        if palavras:
            achadas.sort(key=lambda c: not sem_acento(todas[c]).startswith(palavras[0]))
        achadas = list(dict.fromkeys(_populares(palavras, todas) + achadas))
    return [{"code": c, "name": todas[c]} for c in achadas[:limite]]


# ── Filtros ──────────────────────────────────────────────────────────────────
#: Nome de verdade tem ao menos duas letras ou números: a Receita tem fantasia que é só um sinal.
_TEM_NOME = "[A-Za-zÀ-ÿ0-9].*[A-Za-zÀ-ÿ0-9]"
#: Mesmo nome que a tela mostra: o fantasia e, sem ele, a razão social.
_NOME = (f"regexp_replace(CASE WHEN regexp_matches(fantasia, '{_TEM_NOME}') THEN fantasia "
         f"ELSE razao END, '{_RAIZ}', '')")
_ORDENS = {
    # Sinal no começo ("! ACHA") não conta, senão essas abririam toda lista.
    "": "", "name": f"ORDER BY regexp_replace({_NOME}, '^[^A-Za-zÀ-ÿ0-9]+', ''), cnpj",
    "opened": "ORDER BY abertura DESC NULLS LAST, cnpj",
    "capital": "ORDER BY capital DESC NULLS LAST, cnpj",
}


def _onde(f: dict) -> tuple[str, dict]:
    partes, p = ["true"], {}

    def exige(sql: str, **valores) -> None:
        partes.append(f"({sql})")
        p.update(valores)

    if f.get("city"):
        exige("cidade = $cidade", cidade=sem_acento(f["city"]))
    if f.get("district"):
        exige(f"{_BAIRRO} = $bairro", bairro=sem_acento(f["district"]))
    if f.get("activity"):
        ou = []
        for i, codigo in enumerate(f["activity"]):
            # Faixa em vez de "começa com": deixa pular pedaços do arquivo.
            ou.append(f"cnae BETWEEN $de{i} AND $ate{i}")
            p.update({f"de{i}": codigo.ljust(7, "0"), f"ate{i}": codigo.ljust(7, "9")})
        if f.get("secondary"):
            ou.append("regexp_matches(cnaes_secundarios, $secundarias)")
            p["secundarias"] = f"(^|,)({'|'.join(f['activity'])})"
        exige(" OR ".join(ou))
    if f.get("size"):
        exige("porte IN (SELECT unnest($portes))", portes=list(f["size"]))
    for campo, sql in (("opened_from", "abertura >= $abre_de"), ("opened_to", "abertura <= $abre_ate"),
                       ("capital_min", "capital >= $cap_de"), ("capital_max", "capital <= $cap_ate")):
        if f.get(campo) is not None:
            exige(sql, **{sql.split("$")[1]: f[campo]})
    for campo in ("mei", "simples"):
        if f.get(campo):
            exige(campo if f[campo] == "yes" else f"NOT {campo}")
    if f.get("only_headquarters"):
        exige("matriz")
    if f.get("with_phone"):
        exige(" OR ".join(f"(regexp_matches({c}, '{_FONE}') AND NOT regexp_matches({c}, '{_FONE_FALSO}'))"
                          for c in ("telefone", "telefone2")))
    if f.get("with_email"):
        exige("email IS NOT NULL")
    if palavras := sem_acento(f.get("q")).split()[:8]:
        nome, ou = "concat_ws(' ', razao, fantasia)", []
        contem = " AND ".join(f"contains({{0}}, $q{i})" for i in range(len(palavras)))
        p.update({f"q{i}": palavra for i, palavra in enumerate(palavras)})
        ou.append(contem.format(nome))
        if any(c.isdigit() for c in "".join(palavras)):
            # Ninguém descobre a empresa de uma pessoa digitando o CPF dela.
            ou[0] += " AND " + contem.format(
                f"regexp_replace({nome}, '{_CPF_SQL}', '\\1 \\2', 'g')")
        cnpj = re.sub(r"[.\-/\s]", "", "".join(palavras))
        if re.fullmatch(r"(?=.*\d)[0-9A-Z]{8,14}", cnpj):
            ou.append("starts_with(cnpj, $cnpj)")
            p["cnpj"] = cnpj
        exige(" OR ".join(f"({x})" for x in ou))
    return " AND ".join(partes), p


@lru_cache(maxsize=512)
def _contar(base: str, uf: str, onde: str, chave: tuple) -> int:
    parametros = {k: list(v) if isinstance(v, tuple) else v for k, v in chave}
    return _consultar(base, f"SELECT count(*) AS n FROM {_EMPRESAS} WHERE {onde}",
                      {"arquivo": _arquivo(base, uf), **parametros})[0]["n"]


def contar(uf: str, filtros: dict) -> int:
    onde, p = _onde(filtros)
    return _contar(endereco(), uf, onde,
                   tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in p.items()))


# ── Empresas ─────────────────────────────────────────────────────────────────
def _pelas_linhas(base: str, uf: str, numeros: list) -> list[dict]:
    """
    A busca acha só o número da linha e aqui vem o resto. Ordenar com todas as
    colunas juntas leria o arquivo do estado inteiro.
    """
    if not numeros:
        return []
    linhas = {l["file_row_number"]: l for l in _consultar(
        base, f"SELECT * FROM {_EMPRESAS} WHERE file_row_number IN (SELECT unnest($linhas))",
        {"arquivo": _arquivo(base, uf), "linhas": numeros})}
    return [linhas[n] for n in numeros if n in linhas]


def buscar(uf: str, filtros: dict, ordem: str, limite: int, inicio: int = 0) -> list[dict]:
    base = endereco()
    onde, p = _onde(filtros)
    achadas = _consultar(base, f"""SELECT file_row_number AS n FROM {_EMPRESAS} WHERE {onde}
                                   {_ORDENS[ordem]} LIMIT $limite OFFSET $inicio""",
                         {"arquivo": _arquivo(base, uf), "limite": limite, "inicio": inicio, **p})
    return _pelas_linhas(base, uf, [l["n"] for l in achadas])


def por_cnpj(uf: str, cnpjs: Iterable[str], cidade: str = "") -> dict:
    """
    {cnpj: linha} das que existem no estado. O arquivo é ordenado por cidade:
    com ela, só uma parte dele é lida. Cidade errada não esconde a empresa.
    """
    base = endereco()
    p, onde = {"arquivo": _arquivo(base, uf), "cnpjs": list(cnpjs)}, "cnpj IN (SELECT unnest($cnpjs))"
    achadas = _consultar(base, f"SELECT file_row_number AS n FROM {_EMPRESAS} "
                               f"WHERE cidade = $cidade AND {onde}",
                         {**p, "cidade": sem_acento(cidade)}) if cidade else []
    if not achadas:
        achadas = _consultar(base, f"SELECT file_row_number AS n FROM {_EMPRESAS} WHERE {onde}", p)
    return {l["cnpj"]: l for l in _pelas_linhas(base, uf, [l["n"] for l in achadas])}


def socios(uf: str, raizes: Iterable[str]) -> dict:
    """{raiz: [sócios]}. A base não guarda CPF; o nome passa pela mesma limpeza."""
    base, saida = endereco(), {}
    for l in _consultar(base, """SELECT DISTINCT raiz, tipo, nome, qualificacao, entrada
                                 FROM read_parquet($arquivo) WHERE raiz IN (SELECT unnest($raizes))
                                 ORDER BY raiz, entrada, nome""",
                        {"arquivo": _arquivo(base, uf, "socios"), "raizes": list(set(raizes))}):
        if nome := limpo(l["nome"]):
            saida.setdefault(l["raiz"], []).append({**l, "nome": nome})
    return saida


# ── Saída ────────────────────────────────────────────────────────────────────
def item(l: dict) -> dict:
    """Uma linha da busca."""
    fantasia = limpo(l["fantasia"])
    if fantasia and not re.search(_TEM_NOME, fantasia):
        fantasia = None
    return {
        "cnpj": l["cnpj"], "name": limpo(l["razao"]) or fantasia, "trade_name": fantasia,
        "activity": _codigo(l["cnae"]), "city": l["cidade"], "district": l["bairro"], "uf": l["uf"],
        "size": l["porte"], "opened": l["abertura"].isoformat() if l["abertura"] else None,
        "capital": l["capital"], "mei": l["mei"], "simples": l["simples"],
        "phone": _telefone(l["telefone"]), "phone2": _telefone(l["telefone2"]), "email": _email_sem_cpf(l["email"]),
    }


def ficha(l: dict, quadro: list[dict]) -> dict:
    return {
        **item(l), "headquarters": l["matriz"],
        "address": {"street": limpo(l["logradouro"]), "number": l["numero"],
                    "complement": limpo(l["complemento"]), "zip": l["cep"]},
        "secondary_activities": [_codigo(c) for c in (l["cnaes_secundarios"] or "").split(",") if c],
        "legal_nature": (_codigo(l["natureza"], "naturezas") or {}).get("name"),
        "partners": [{"name": s["nome"], "role": s["qualificacao"],
                      "since": s["entrada"].isoformat() if s["entrada"] else None} for s in quadro],
    }
