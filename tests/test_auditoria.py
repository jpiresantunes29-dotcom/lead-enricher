"""Falhas achadas na auditoria de segurança de 22/12."""
import io
import zipfile

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models.database import Base, OptOut
from services import importer
from services.people import optout
from services.scraper import _usable_linkedin


@pytest.fixture
def db():
    motor = create_engine("sqlite://")
    Base.metadata.create_all(motor)
    with sessionmaker(motor)() as sessao:
        yield sessao


def test_pedido_de_remocao_so_vale_depois_de_confirmado(db):
    par = ("email", "ana@exemplo.com.br")
    pedido = OptOut(kind="email", value_hash=optout.hash_value(*par), status="pending")
    db.add(pedido)
    db.commit()
    assert optout.blocked_hashes(db, [par]) == set()
    pedido.status = optout.STATUS_CONFIRMED
    db.commit()
    assert len(optout.blocked_hashes(db, [par])) == 1


@pytest.mark.parametrize("slug", ["acme%22onmouseover%3Dalert(1)", "acme%3Cscript%3E", "acme%27x"])
def test_link_de_site_com_codigo_escondido_e_recusado(slug):
    assert _usable_linkedin(f"https://www.linkedin.com/company/{slug}") is None


def test_link_normal_continua_valendo():
    assert _usable_linkedin("https://br.linkedin.com/company/Padaria-S%C3%A3o-Jo%C3%A3o/?trk=x")


def test_planilha_que_abre_gigante_e_recusada():
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as pacote:
        pacote.writestr("xl/worksheets/sheet1.xml", b"0" * (importer.MAX_ABERTO + 1))
    with pytest.raises(importer.SpreadsheetError, match="grande demais"):
        importer._read_xlsx_sheets(saida.getvalue())
