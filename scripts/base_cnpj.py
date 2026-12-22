"""Monta a base de empresas ativas do Brasil com os dados abertos do CNPJ (Receita Federal).

Uso (pip install duckdb requests):
    python scripts/base_cnpj.py baixar 2026-12     # um arquivo por vez; pode parar e retomar
    python scripts/base_cnpj.py montar 2026-12     # junta tudo em arquivos por estado

Trabalha com pouco disco: cada .zip é lido em pedaços, convertido e apagado.
O CPF mascarado e a faixa etária dos sócios não são guardados.
"""
import shutil
import sys
import time
import zipfile
from pathlib import Path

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
    con.execute("SET memory_limit = '4GB'")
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
def etapa_montar(mes: str) -> None:
    pasta, final = PASTA / mes / "partes", PASTA / mes / "final"
    faltam = [n for n in ARQUIVOS if not (pasta / f"{n}.ok").exists()]
    if faltam:
        raise SystemExit("Faltam arquivos: " + ", ".join(faltam))
    final.mkdir(exist_ok=True)
    con, p = banco(PASTA / mes / "provisorio"), pasta.as_posix()
    ufs = [u for (u,) in con.execute(
        f"SELECT DISTINCT uf FROM '{p}/Estabelecimentos*.parquet' WHERE uf IS NOT NULL ORDER BY 1").fetchall()]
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
            LEFT JOIN (SELECT * FROM '{p}/Empresas*.parquet' SEMI JOIN raizes USING (raiz)) emp USING (raiz)
            LEFT JOIN (SELECT * FROM '{p}/Simples*.parquet' SEMI JOIN raizes USING (raiz)) s USING (raiz)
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
        print(uf, con.execute("SELECT count(*) FROM est").fetchone()[0], flush=True)
    for nome in ("Cnaes", "Naturezas"):
        con.execute(f"""COPY (SELECT * FROM '{p}/{nome}-*.parquet' ORDER BY codigo)
            TO '{(final / f"{nome.lower()}.parquet").as_posix()}' (FORMAT parquet, COMPRESSION zstd)""")
    print("MONTADO", flush=True)


if __name__ == "__main__":
    {"baixar": etapa_baixar, "montar": etapa_montar}[sys.argv[1]](sys.argv[2])
