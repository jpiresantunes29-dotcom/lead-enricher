"""Arquivos do negócio: o que é aceito, conferido pelo conteúdo, e os limites de espaço."""
import io
import re
import unicodedata
import zipfile
from typing import Optional
from urllib.parse import quote

TAMANHO_MAXIMO = 4 * 1024 * 1024
LIMITE_POR_NEGOCIO = 20
LIMITE_DA_ORGANIZACAO = 200 * 1024 * 1024
NOME_MAXIMO = 200

_OFFICE = "application/vnd.openxmlformats-officedocument."
_ODF = "application/vnd.oasis.opendocument."
TIPOS = {
    "pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp",
    "docx": _OFFICE + "wordprocessingml.document", "xlsx": _OFFICE + "spreadsheetml.sheet",
    "pptx": _OFFICE + "presentationml.presentation",
    "odt": _ODF + "text", "ods": _ODF + "spreadsheet", "odp": _ODF + "presentation",
    "txt": "text/plain", "csv": "text/csv",
}
ACEITOS = "PDF, imagem (PNG, JPG, GIF ou WebP), Word, Excel, PowerPoint, OpenDocument, TXT ou CSV"
_PASTA_DO_OFFICE = {"docx": "word/", "xlsx": "xl/", "pptx": "ppt/"}


class ArquivoRecusado(ValueError):
    """A mensagem vai para a tela."""


# ── Nome ─────────────────────────────────────────────────────────────────────
def limpar_nome(bruto: Optional[str]) -> tuple[str, str]:
    """(nome limpo, extensão). Sem pasta, sem caractere invisível e sem inversão de texto."""
    nome = re.split(r"[/\\]", unicodedata.normalize("NFC", bruto or ""))[-1]
    nome = "".join(c for c in nome if unicodedata.category(c)[0] != "C")
    nome = " ".join(re.sub(r'[<>:"|?*]', "_", nome).split()).strip(" .")
    base, ponto, extensao = nome.rpartition(".")
    extensao = extensao.lower()
    if not ponto or extensao not in TIPOS:
        raise ArquivoRecusado(f"Tipo de arquivo não aceito. Envie {ACEITOS}.")
    base = base.strip(" .")[:NOME_MAXIMO - len(extensao) - 1].rstrip(" .") or "arquivo"
    return f"{base}.{extensao}", extensao


def cabecalho_de_anexo(nome: str) -> str:
    simples = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode()
    simples = re.sub(r"[^A-Za-z0-9 ._()-]", "_", simples).strip(" .") or "arquivo"
    return f"attachment; filename=\"{simples}\"; filename*=UTF-8''{quote(nome, safe='')}"


# ── Conteúdo ─────────────────────────────────────────────────────────────────
def _e_texto(conteudo: bytes) -> bool:
    return not re.search(rb"[\x00-\x08\x0e-\x1a\x1c-\x1f\x7f]", conteudo)


def _e_documento(conteudo: bytes, extensao: str) -> bool:
    """Só lê o índice do pacote: nada é descompactado, fora a etiqueta de tipo."""
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
            nomes = [n.lower() for n in pacote.namelist()]
            if any(n.endswith("vbaproject.bin") for n in nomes):
                raise ArquivoRecusado("Arquivo com macro não é aceito.")
            if extensao in _PASTA_DO_OFFICE:
                return ("[content_types].xml" in nomes
                        and any(n.startswith(_PASTA_DO_OFFICE[extensao]) for n in nomes))
            etiqueta = pacote.getinfo("mimetype")
            return (etiqueta.file_size <= 100
                    and pacote.read(etiqueta).strip() == TIPOS[extensao].encode())
    except ArquivoRecusado:
        raise
    except Exception:
        return False


def _combina(conteudo: bytes, extensao: str) -> bool:
    if extensao == "pdf":
        return conteudo.startswith(b"%PDF-")
    if extensao == "png":
        return conteudo.startswith(b"\x89PNG\r\n\x1a\n")
    if extensao in ("jpg", "jpeg"):
        return conteudo.startswith(b"\xff\xd8\xff")
    if extensao == "gif":
        return conteudo.startswith((b"GIF87a", b"GIF89a"))
    if extensao == "webp":
        return conteudo[:4] == b"RIFF" and conteudo[8:12] == b"WEBP"
    if extensao in ("txt", "csv"):
        return _e_texto(conteudo)
    return _e_documento(conteudo, extensao)


def conferir(nome_enviado: Optional[str], conteudo: bytes) -> tuple[str, str]:
    """(nome limpo, tipo). O tipo que o navegador declara não é usado para nada."""
    nome, extensao = limpar_nome(nome_enviado)
    if not conteudo:
        raise ArquivoRecusado("O arquivo está vazio.")
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ArquivoRecusado("O arquivo passa de 4 MB.")
    if not _combina(conteudo, extensao):
        raise ArquivoRecusado(f"O conteúdo não é de um arquivo .{extensao}. "
                              "Confira se ele abre no seu computador.")
    return nome, TIPOS[extensao]
