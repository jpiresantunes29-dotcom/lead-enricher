"""Modelos de página, com a versão dos arquivos aplicada em todos."""
from fastapi.templating import Jinja2Templates

from middleware.estaticos import VersaoDosArquivos

templates = Jinja2Templates(directory="templates")
templates.env.add_extension(VersaoDosArquivos)
