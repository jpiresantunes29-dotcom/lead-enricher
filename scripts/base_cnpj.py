"""Monta a base de empresas ativas do Brasil com os dados abertos do CNPJ (Receita Federal).

Uso (pip install duckdb requests):
    python scripts/base_cnpj.py baixar 2026-12     # um arquivo por vez; pode parar e retomar
    python scripts/base_cnpj.py montar 2026-12     # junta tudo em arquivos por estado
    python scripts/base_cnpj.py montar 2026-12 SP  # refaz só os estados citados
    python scripts/base_cnpj.py enviar 2026-12     # manda ao balde privado do R2; pode parar e retomar

O envio lê do ambiente ou do .env: BASE_EMPRESAS_URL=s3://balde/pasta, BASE_EMPRESAS_CONTA,
BASE_EMPRESAS_CHAVE e BASE_EMPRESAS_SEGREDO.

Trabalha com pouco disco: cada .zip é lido em pedaços, convertido e apagado.
O CPF mascarado e a faixa etária dos sócios não são guardados.
"""
import hashlib
import hmac
import json
import os
import re
import shutil
import sys
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

import duckdb
import requests

# ══════ FONTE ══════
# Pasta pública da Receita; o código do compartilhamento é o usuário, sem senha.
FONTE = "https://arquivos.receitafederal.gov.br/public.php/webdav"
ACESSO = ("YggdBLfdninEJX9", "")
PASTA = Path(__file__).resolve().parent.parent / "dados" / "cnpj"
ESPACO_MINIMO = 5 * 1024**3
PEDACO = 192 * 1024**2

PEQUENAS = ["Cnaes", "Municipios", "Naturezas", "Qualificacoes"]
ARQUIVOS = (PEQUENAS + ["Simples"] + [f"Socios{i}" for i in range(10)]
            + [f"Empresas{i}" for i in range(10)] + [f"Estabelecimentos{i}" for i in range(10)])

# ══════ COLUNAS ══════
COLUNAS = {
    "Empresas": "raiz razao natureza qualificacao capital porte ente",
    "Estabelecimentos": (
        "raiz ordem dv matriz fantasia situacao situacao_data motivo cidade_exterior pais abertura "
        "cnae cnaes_secundarios tipo_logradouro logradouro numero complemento bairro cep uf "
        "municipio ddd1 fone1 ddd2 fone2 ddd_fax fax email especial especial_data"),
    "Socios": ("raiz tipo nome documento qualificacao entrada pais representante "
               "representante_nome representante_qualificacao faixa_etaria"),
    "Simples": "raiz simples simples_desde simples_ate mei mei_desde mei_ate",
}
DATA = "try_strptime({0}, '%Y%m%d')::DATE AS {0}"
FONE = "nullif(regexp_replace(concat({0}, {1}), '[^0-9]', '', 'g'), '') AS {2}"
CONSULTA = {
    "Empresas": """SELECT raiz, trim(razao) AS razao, natureza, porte,
        try_cast(replace(capital, ',', '.') AS DOUBLE) AS capital FROM bruto""",
    "Estabelecimentos": f"""SELECT raiz, raiz || ordem || dv AS cnpj, matriz = '1' AS matriz,
        nullif(trim(fantasia), '') AS fantasia, {DATA.format('abertura')}, cnae,
        nullif(cnaes_secundarios, '') AS cnaes_secundarios,
        nullif(trim(concat_ws(' ', tipo_logradouro, logradouro)), '') AS logradouro,
        nullif(trim(numero), '') AS numero, nullif(trim(complemento), '') AS complemento,
        nullif(trim(bairro), '') AS bairro, cep, uf, municipio,
        {FONE.format('ddd1', 'fone1', 'telefone')}, {FONE.format('ddd2', 'fone2', 'telefone2')},
        nullif(lower(trim(email)), '') AS email
        FROM bruto WHERE situacao = '02' AND uf <> 'EX'""",
    "Socios": f"""SELECT raiz, tipo, trim(nome) AS nome, qualificacao, {DATA.format('entrada')}
        FROM bruto WHERE nullif(trim(nome), '') IS NOT NULL""",
    "Simples": "SELECT raiz, simples = 'S' AS simples, mei = 'S' AS mei FROM bruto WHERE simples = 'S' OR mei = 'S'",
    "Tabela": "SELECT codigo, trim(nome) AS nome FROM bruto",
}


def tipo_de(nome: str) -> str:
    return "Tabela" if nome in PEQUENAS else nome.rstrip("0123456789")


def banco(temporaria: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{os.environ.get('BASE_MEMORIA', '4GB')}'")
    con.execute(f"SET threads = {int(os.environ.get('BASE_TAREFAS', '4'))}")
    con.execute("SET preserve_insertion_order = false")
    con.execute(f"SET temp_directory = '{temporaria.as_posix()}'")
    return con


# ══════ BAIXAR ══════
def baixar(mes: str, nome: str, destino: Path) -> None:
    """Continua de onde parou e tenta de novo se a conexão cair."""
    for tentativa in range(12):
        ja = destino.stat().st_size if destino.exists() else 0
        try:
            with requests.get(f"{FONTE}/{mes}/{nome}.zip", auth=ACESSO, stream=True,
                              timeout=(20, 90), allow_redirects=False,
                              headers={"Range": f"bytes={ja}-"} if ja else {}) as r:
                if r.status_code == 416:
                    return
                r.raise_for_status()
                if r.status_code != 206:
                    ja = 0
                total = ja + int(r.headers["Content-Length"])
                with destino.open("ab" if ja else "wb") as saida:
                    for bloco in r.iter_content(1024**2):
                        saida.write(bloco)
            if destino.stat().st_size == total:
                return
        except requests.RequestException as erro:
            print(f"  {nome}: {type(erro).__name__}, tentando de novo", flush=True)
        time.sleep(min(60, 5 * (tentativa + 1)))
    raise SystemExit(f"Não consegui baixar {nome}.zip. Rode de novo para continuar.")


# ══════ CONVERTER ══════
def pedacos(arquivo: Path):
    """Partes do CSV em UTF-8, sempre cortadas no fim de uma linha."""
    with zipfile.ZipFile(arquivo) as pacote, pacote.open(pacote.infolist()[0]) as fluxo:
        resto = b""
        while lido := fluxo.read(PEDACO):
            lido = (resto + lido).replace(b"\0", b"").replace(b"\r\n", b"\n")
            corte = lido.rfind(b'"\n"') + 2
            if corte < 2:
                resto = lido
                continue
            resto = lido[corte:]
            yield lido[:corte].decode("latin-1").encode("utf-8")
        if resto:
            yield resto.decode("latin-1").encode("utf-8")


def converter(con, zip_: Path, nome: str, pasta: Path, provisoria: Path) -> tuple[int, int]:
    tipo = tipo_de(nome)
    colunas = COLUNAS.get(tipo, "codigo nome").split()
    campos = "{" + ", ".join(f"'{c}': 'VARCHAR'" for c in colunas) + "}"
    csv, linhas, guardadas = provisoria / "pedaco.csv", 0, 0
    for i, parte in enumerate(pedacos(zip_)):
        csv.write_bytes(parte)
        con.execute(f"""CREATE OR REPLACE TEMP VIEW bruto AS SELECT * FROM read_csv(
            '{csv.as_posix()}', delim=';', quote='"', escape='"', header=false, auto_detect=false,
            columns={campos}, ignore_errors=true, null_padding=true, parallel=false)""")
        destino = pasta / f"{nome}-{i:03d}.parquet"
        con.execute(f"COPY ({CONSULTA[tipo]}) TO '{destino.as_posix()}' (FORMAT parquet, COMPRESSION zstd)")
        linhas += parte.count(b'"\n')
        guardadas += con.execute(f"SELECT count(*) FROM '{destino.as_posix()}'").fetchone()[0]
    csv.unlink(missing_ok=True)
    return linhas, guardadas


def etapa_baixar(mes: str) -> None:
    pasta, provisoria = PASTA / mes / "partes", PASTA / mes / "provisorio"
    pasta.mkdir(parents=True, exist_ok=True)
    provisoria.mkdir(exist_ok=True)
    con = banco(provisoria)
    for nome in ARQUIVOS:
        pronto = pasta / f"{nome}.ok"
        if pronto.exists():
            continue
        if shutil.disk_usage(PASTA).free < ESPACO_MINIMO:
            raise SystemExit("Pouco espaço em disco. Libere espaço e rode de novo.")
        inicio, zip_ = time.time(), provisoria / f"{nome}.zip"
        baixar(mes, nome, zip_)
        baixado = time.time() - inicio
        linhas, guardadas = converter(con, zip_, nome, pasta, provisoria)
        pronto.write_text(f"{linhas} {guardadas}")
        zip_.unlink()
        print(f"{nome}: {linhas} linhas, {guardadas} guardadas, {baixado:.0f}s baixando, "
              f"{time.time() - inicio - baixado:.0f}s convertendo", flush=True)
    print("BAIXADO", flush=True)


# ══════ MONTAR ══════
def sem_repetir(origem: str) -> str:
    """
    Uma linha por raiz, só das empresas do estado. A Receita às vezes manda a mesma
    raiz duas vezes (uma completa e uma vazia, com natureza 0000), e a junção
    repetiria cada estabelecimento dela.
    """
    return f"""(SELECT * FROM '{origem}' SEMI JOIN raizes USING (raiz)
        QUALIFY row_number() OVER (PARTITION BY raiz ORDER BY {{ordem}}) = 1)"""


def etapa_montar(mes: str, *so: str) -> None:
    pasta, final = PASTA / mes / "partes", PASTA / mes / "final"
    faltam = [n for n in ARQUIVOS if not (pasta / f"{n}.ok").exists()]
    if faltam:
        raise SystemExit("Faltam arquivos: " + ", ".join(faltam))
    final.mkdir(exist_ok=True)
    con, p = banco(PASTA / mes / "provisorio"), pasta.as_posix()
    ufs = [u for (u,) in con.execute(
        f"SELECT DISTINCT uf FROM '{p}/Estabelecimentos*.parquet' WHERE uf IS NOT NULL ORDER BY 1").fetchall()]
    ufs = [u for u in ufs if not so or u in so]
    empresas = sem_repetir(f"{p}/Empresas*.parquet").format(
        ordem="natureza = '0000', porte IS NULL, razao DESC NULLS LAST")
    simples = sem_repetir(f"{p}/Simples*.parquet").format(ordem="simples DESC, mei DESC")
    for uf in ufs:
        con.execute(f"""CREATE OR REPLACE TEMP TABLE est AS
            SELECT * FROM '{p}/Estabelecimentos*.parquet' WHERE uf = '{uf}'""")
        con.execute("CREATE OR REPLACE TEMP TABLE raizes AS SELECT DISTINCT raiz FROM est")
        # Ordem das buscas mais comuns: cidade e atividade ficam juntas no arquivo.
        con.execute(f"""COPY (
            SELECT e.cnpj, e.raiz, e.matriz, emp.razao, e.fantasia, e.abertura, emp.porte,
                   emp.natureza, emp.capital, coalesce(s.simples, false) AS simples,
                   coalesce(s.mei, false) AS mei, e.cnae, e.cnaes_secundarios, e.logradouro,
                   e.numero, e.complemento, e.bairro, e.cep, e.uf, m.nome AS cidade,
                   e.telefone, e.telefone2, e.email
            FROM est e
            LEFT JOIN {empresas} emp USING (raiz)
            LEFT JOIN {simples} s USING (raiz)
            LEFT JOIN '{p}/Municipios-*.parquet' m ON m.codigo = e.municipio
            ORDER BY cidade, e.cnae, e.cnpj
        ) TO '{(final / f"empresas-{uf}.parquet").as_posix()}'
          (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 50000)""")
        con.execute(f"""COPY (
            SELECT s.raiz, s.tipo, s.nome, q.nome AS qualificacao, s.entrada
            FROM (SELECT * FROM '{p}/Socios*.parquet' SEMI JOIN raizes USING (raiz)) s
            LEFT JOIN '{p}/Qualificacoes-*.parquet' q ON q.codigo = s.qualificacao
            ORDER BY s.raiz
        ) TO '{(final / f"socios-{uf}.parquet").as_posix()}'
          (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 50000)""")
        esperadas, gravadas = con.execute(f"""SELECT (SELECT count(*) FROM est),
            (SELECT count(*) FROM '{(final / f"empresas-{uf}.parquet").as_posix()}')""").fetchone()
        if esperadas != gravadas:
            raise SystemExit(f"{uf}: {gravadas} linhas gravadas, mas são {esperadas}.")
        print(uf, gravadas, flush=True)
    con.execute(f"""COPY (SELECT * FROM '{p}/Naturezas-*.parquet' ORDER BY codigo)
        TO '{(final / "naturezas.parquet").as_posix()}' (FORMAT parquet, COMPRESSION zstd)""")
    # Com quantas empresas usam cada código: a tabela da Receita traz também os extintos.
    con.execute(f"""COPY (
        SELECT c.codigo, c.nome, coalesce(u.empresas, 0) AS empresas FROM '{p}/Cnaes-*.parquet' c
        LEFT JOIN (SELECT cnae AS codigo, count(*) AS empresas
                   FROM '{final.as_posix()}/empresas-*.parquet' GROUP BY 1) u USING (codigo)
        ORDER BY c.codigo
    ) TO '{(final / "cnaes.parquet").as_posix()}' (FORMAT parquet, COMPRESSION zstd)""")
    con.execute(f"""COPY (SELECT '{mes}' AS mes, count(*) AS total
        FROM '{final.as_posix()}/empresas-*.parquet')
        TO '{(final / "resumo.parquet").as_posix()}' (FORMAT parquet)""")
    print("MONTADO", flush=True)


# ══════ ENVIAR ══════
PARTE = 32 * 1024**2


def assinar(metodo: str, host: str, caminho: str, params: dict, cabecalhos: dict, corpo: bytes,
            chave: str, segredo: str, agora: datetime, regiao: str = "auto") -> tuple[str, dict]:
    """Assinatura SigV4 da API S3. Devolve o endereço e os cabeçalhos prontos."""
    quando, resumo = agora.strftime("%Y%m%dT%H%M%SZ"), hashlib.sha256(corpo).hexdigest()
    assinados = {k.lower(): v for k, v in cabecalhos.items()}
    assinados |= {"host": host, "x-amz-date": quando, "x-amz-content-sha256": resumo}
    nomes = ";".join(sorted(assinados))
    caminho = quote(caminho, safe="/-_.~")
    busca = "&".join(f"{quote(k, safe='-_.~')}={quote(str(v), safe='-_.~')}"
                     for k, v in sorted(params.items()))
    pedido = "\n".join([metodo, caminho, busca,
                        *(f"{k}:{assinados[k]}" for k in sorted(assinados)), "", nomes, resumo])
    escopo = f"{quando[:8]}/{regiao}/s3/aws4_request"
    texto = "\n".join(["AWS4-HMAC-SHA256", quando, escopo,
                       hashlib.sha256(pedido.encode()).hexdigest()])
    chave_do_dia = f"AWS4{segredo}".encode()
    for pedaco in escopo.split("/"):
        chave_do_dia = hmac.new(chave_do_dia, pedaco.encode(), hashlib.sha256).digest()
    assinatura = hmac.new(chave_do_dia, texto.encode(), hashlib.sha256).hexdigest()
    assinados.pop("host")
    assinados["authorization"] = (f"AWS4-HMAC-SHA256 Credential={chave}/{escopo},"
                                  f"SignedHeaders={nomes},Signature={assinatura}")
    return f"https://{host}{caminho}" + (f"?{busca}" if busca else ""), assinados


class Balde:
    """O pedaço da API S3 que o envio usa."""

    def __init__(self, conta: str, chave: str, segredo: str, nome: str):
        self.host, self.nome = f"{conta}.r2.cloudflarestorage.com", nome
        self._chave, self._segredo = chave, segredo

    def pedir(self, metodo: str, arquivo: str, params: dict | None = None, corpo: bytes = b"",
              cabecalhos: dict | None = None, aceita: tuple = (200,)):
        erro = ""
        for tentativa in range(6):
            if tentativa:
                print(f"  {erro}, tentando de novo", flush=True)
                time.sleep(min(60, 3 * 2**tentativa))
            url, prontos = assinar(metodo, self.host, f"/{self.nome}/{arquivo}", params or {},
                                   cabecalhos or {}, corpo, self._chave, self._segredo,
                                   datetime.now(UTC))
            try:
                # O `auth` vazio impede o requests de trocar a assinatura pela do .netrc.
                r = requests.request(metodo, url, data=corpo, timeout=(20, 300),
                                     headers={**prontos, "accept-encoding": "identity"},
                                     auth=lambda pedido: pedido, allow_redirects=False)
            except requests.RequestException as falha:
                erro = type(falha).__name__
                continue
            codigo = re.search(r"<Error>.*?<Code>(\w+)</Code>", r.text or "", re.S)
            if r.status_code in aceita and not codigo:
                return r
            erro = f"resposta {r.status_code}{' ' + codigo[1] if codigo else ''}"
            if r.status_code < 500 and r.status_code not in (200, 408, 429):
                break
        raise SystemExit(f"O R2 não aceitou o envio ({erro}). Confira o balde e a permissão da "
                         "chave e rode de novo: continua de onde parou.")

    def guardado(self, arquivo: str) -> tuple[int, str] | None:
        """(tamanho, sha256) do que está lá."""
        r = self.pedir("HEAD", arquivo, aceita=(200, 404))
        return None if r.status_code == 404 else (
            int(r.headers["Content-Length"]), r.headers.get("x-amz-meta-sha256", ""))


def enviar_em_partes(balde: Balde, origem: Path, destino: str, sha: str, anotacoes: Path) -> None:
    """O número do envio e o recibo de cada parte ficam anotados no disco e conferidos no R2."""
    abertos = json.loads(anotacoes.read_text("utf-8")) if anotacoes.exists() else {}
    aberto, prontas = abertos.get(destino), {}

    def anotar(envio: dict | None) -> None:
        abertos.pop(destino, None)
        nova = anotacoes.with_suffix(".novo")
        nova.write_text(json.dumps({**abertos, **({destino: envio} if envio else {})}), "utf-8")
        nova.replace(anotacoes)

    if aberto and (aberto["sha"], aberto["parte"]) == (sha, PARTE):
        r = balde.pedir("GET", destino, {"uploadId": aberto["id"]}, aceita=(200, 404))
        if r.status_code == 200:
            for parte in re.findall(r"<Part>(.*?)</Part>", r.text, re.S):
                campos = dict(re.findall(r"<(PartNumber|ETag)>(.*?)</", parte))
                prontas[campos["PartNumber"]] = re.sub(r"&quot;|&#34;|\"", "", campos["ETag"])
        else:
            aberto = None
    elif aberto:
        balde.pedir("DELETE", destino, {"uploadId": aberto["id"]}, aceita=(204, 404))
        aberto = None
    if aberto is None:
        r = balde.pedir("POST", destino, {"uploads": ""}, cabecalhos={"x-amz-meta-sha256": sha})
        aberto = {"id": re.search(r"<UploadId>(.*?)</UploadId>", r.text)[1], "sha": sha,
                  "parte": PARTE, "recibos": {}}
        anotar(aberto)
    recibos, total = aberto["recibos"], -(-origem.stat().st_size // PARTE)
    with origem.open("rb") as arquivo:
        for numero in range(1, total + 1):
            n = str(numero)
            if n in recibos and recibos[n] == prontas.get(n):
                continue
            arquivo.seek((numero - 1) * PARTE)
            r = balde.pedir("PUT", destino, {"partNumber": n, "uploadId": aberto["id"]},
                            arquivo.read(PARTE))
            recibos[n] = r.headers["ETag"].strip('"')
            anotar(aberto)
            print(f"  {origem.name}: parte {numero} de {total}", flush=True)
    balde.pedir("POST", destino, {"uploadId": aberto["id"]}, (
        "<CompleteMultipartUpload>" + "".join(
            f"<Part><PartNumber>{n}</PartNumber><ETag>&quot;{escape(recibos[str(n)])}&quot;</ETag></Part>"
            for n in range(1, total + 1)) + "</CompleteMultipartUpload>").encode())
    anotar(None)


def etapa_enviar(mes: str) -> None:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    conta, chave, segredo = (os.environ.get(f"BASE_EMPRESAS_{n}", "").strip()
                             for n in ("CONTA", "CHAVE", "SEGREDO"))
    destino = re.fullmatch(r"(?:s3|r2)://([a-z0-9-]{3,63})((?:/[\w.-]+)*)/?",
                           os.environ.get("BASE_EMPRESAS_URL", "").strip())
    if not (conta and chave and segredo and destino):
        raise SystemExit("Preencha BASE_EMPRESAS_URL (s3://balde/pasta), BASE_EMPRESAS_CONTA, "
                         "BASE_EMPRESAS_CHAVE e BASE_EMPRESAS_SEGREDO.")
    if (outro := re.search(r"20\d{2}-\d{2}", destino[2])) and outro[0] != mes:
        raise SystemExit(f"BASE_EMPRESAS_URL aponta para {outro[0]}, mas o envio é de {mes}.")
    final = PASTA / mes / "final"
    arquivos = sorted(final.glob("*.parquet"), key=lambda a: (a.name == "resumo.parquet", a.name))
    nomes = {a.name for a in arquivos}
    # O resumo é o último a ser gravado: sem ele, a montagem não terminou. Sobra "tmp_" é montagem em curso.
    if (not {"resumo.parquet", "cnaes.parquet", "naturezas.parquet"} <= nomes
            or any(n.startswith("tmp_") for n in nomes)
            or len([n for n in nomes if n.startswith("empresas-")]) != 27
            or len([n for n in nomes if n.startswith("socios-")]) != 27):
        raise SystemExit(f"A base de {mes} não está completa. Rode antes: montar {mes}")
    balde, pasta = Balde(conta, chave, segredo, destino[1]), destino[2].strip("/")
    for arquivo in arquivos:
        lugar = f"{pasta}/{arquivo.name}".lstrip("/")
        with arquivo.open("rb") as aberto:
            sha = hashlib.file_digest(aberto, "sha256").hexdigest()
        tamanho = arquivo.stat().st_size
        if balde.guardado(lugar) == (tamanho, sha):
            print(f"{arquivo.name}: já estava lá", flush=True)
            continue
        if tamanho > PARTE:
            enviar_em_partes(balde, arquivo, lugar, sha, PASTA / mes / "envio.json")
        else:
            balde.pedir("PUT", lugar, corpo=arquivo.read_bytes(),
                        cabecalhos={"x-amz-meta-sha256": sha})
        if balde.guardado(lugar) != (tamanho, sha):
            raise SystemExit(f"{arquivo.name} chegou diferente do original. Rode de novo.")
        print(f"{arquivo.name}: {tamanho / 1e6:.1f} MB enviados", flush=True)
    print("ENVIADO", flush=True)


if __name__ == "__main__":
    {"baixar": etapa_baixar, "montar": etapa_montar, "enviar": etapa_enviar}[sys.argv[1]](*sys.argv[2:])
