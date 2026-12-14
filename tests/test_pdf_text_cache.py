"""Tositteiden PDF-tekstin välimuisti.

Puuttuvien tositteiden tarkistus purki jokaisen tositteen tekstin joka
päivityksellä, vaikka tositteet eivät muutu kirjaamisen jälkeen. Sama
työ toistui joka käynnistyksellä ja joka tilikauden vaihdolla.
"""

import os
import sys
from typing import ClassVar

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logic


class CountingReader:
    """pypdf.PdfReaderin korvike, joka laskee avaukset."""

    opened: ClassVar[list[str]] = []

    def __init__(self, path):
        CountingReader.opened.append(path)
        self.pages = [type("P", (), {"extract_text": lambda self: "hetzner 44,30"})()]


@pytest.fixture
def year_with_one_voucher(tmp_path, monkeypatch):
    # Välimuisti hiekkalaatikkoon, ei oikean projektin juureen.
    monkeypatch.setenv("KIRJANPITO_ROOT", str(tmp_path))
    CountingReader.opened = []
    import pypdf

    monkeypatch.setattr(pypdf, "PdfReader", CountingReader)

    year_dir = tmp_path / "2026"
    (year_dir / "tositteet").mkdir(parents=True)
    (year_dir / "tositteet" / "lasku.pdf").write_bytes(b"%PDF-1.4 testi")
    return str(year_dir)


def test_the_second_check_reads_no_pdfs(year_with_one_voucher):
    t = logic.Tasmauttaja([], [], [])

    t.etsi_puuttuvat_pdf_tositteet(year_with_one_voucher)
    first = len(CountingReader.opened)
    t.etsi_puuttuvat_pdf_tositteet(year_with_one_voucher)

    assert first == 1
    assert len(CountingReader.opened) == first, "sama PDF purettiin uudelleen"


def test_a_changed_voucher_is_read_again(year_with_one_voucher):
    """Muuttunut tiedosto on luettava uudelleen, tai teksti on vanha."""
    t = logic.Tasmauttaja([], [], [])
    t.etsi_puuttuvat_pdf_tositteet(year_with_one_voucher)

    pdf = os.path.join(year_with_one_voucher, "tositteet", "lasku.pdf")
    with open(pdf, "wb") as f:
        f.write(b"%PDF-1.4 toinen ja pidempi sisalto")
    t.etsi_puuttuvat_pdf_tositteet(year_with_one_voucher)

    assert len(CountingReader.opened) == 2


def test_an_unreadable_pdf_is_not_cached_as_empty(tmp_path, monkeypatch):
    """Lukuvirhe voi olla ohimenevä: tyhjä teksti ei saa jäädä voimaan."""
    monkeypatch.setenv("KIRJANPITO_ROOT", str(tmp_path))
    calls = []

    def broken(path):
        calls.append(path)
        raise ValueError("rikki")

    import pypdf

    monkeypatch.setattr(pypdf, "PdfReader", broken)
    year_dir = tmp_path / "2026"
    (year_dir / "tositteet").mkdir(parents=True)
    (year_dir / "tositteet" / "rikki.pdf").write_bytes(b"ei pdf")

    t = logic.Tasmauttaja([], [], [])
    t.etsi_puuttuvat_pdf_tositteet(str(year_dir))
    t.etsi_puuttuvat_pdf_tositteet(str(year_dir))

    assert len(calls) == 2, "lukukelvoton tallennettiin välimuistiin"


# -- eläkemaksujen luokittelu jälleenrakennuksessa --------------------------


def _pension_year(tmp_path, monkeypatch, text):
    monkeypatch.setenv("KIRJANPITO_ROOT", str(tmp_path))
    opened: ClassVar[list[str]] = []

    class Reader:
        def __init__(self, path):
            opened.append(path)
            self.pages = [type("P", (), {"extract_text": lambda self: text})()]

    import pypdf

    monkeypatch.setattr(pypdf, "PdfReader", Reader)
    year_dir = tmp_path / "2026"
    (year_dir / "tositteet").mkdir(parents=True)
    (year_dir / "tositteet" / "varma.pdf").write_bytes(b"%PDF-1.4")
    return str(year_dir), opened


def test_a_yel_invoice_is_classified_as_yel(tmp_path, monkeypatch):
    import rebuild_accounting as R

    year_dir, _ = _pension_year(tmp_path, monkeypatch, "VARMA YEL-vakuutus 450,00")

    assert R.check_pension_pdf_type(None, 450, "Varma", year_dir) == "6100 YEL-maksut"


def test_a_tyel_invoice_is_classified_as_tyel(tmp_path, monkeypatch):
    """Isoilla kirjaimilla kirjoitettu lasku luokitellaan kuten ennenkin.

    Teksti on välimuistissa pienillä kirjaimilla, joten kirjainkoon ei saa
    vaikuttaa tulokseen.
    """
    import rebuild_accounting as R

    year_dir, _ = _pension_year(tmp_path, monkeypatch, "ILMARINEN TYEL 1200,00")

    assert R.check_pension_pdf_type(None, 1200, "Ilmarinen", year_dir) == "6130 TyEL-maksut"


def test_the_pension_check_does_not_reread_every_pdf(tmp_path, monkeypatch):
    """Jokainen kutsu purki aiemmin jokaisen PDF:n alusta.

    Se oli kolme neljäsosaa koko jälleenrakennuksen ajasta, vaikka kutsuja
    oli vain kuusi.
    """
    import rebuild_accounting as R

    year_dir, opened = _pension_year(tmp_path, monkeypatch, "varma yel 99,00")

    for _ in range(6):
        R.check_pension_pdf_type(None, 99, "Varma", year_dir)

    assert len(opened) == 1, f"PDF purettiin {len(opened)} kertaa"


# -- eläkeyhtiön nimi kokonaisena sanana ------------------------------------


def test_elokuu_is_not_the_pension_insurer_elo():
    """ "elo" alimerkkijonona osui sanaan "elokuu".

    Elokuussa päivätty lasku riitti käynnistämään eläkeluokittelun ja
    kelpuutti PDF:n eläkeyhtiön laskuksi.
    """
    import rebuild_accounting as R

    assert not R.PENSION_INSURERS.search("lasku elokuu 2026")
    assert not R.PENSION_INSURERS.search("elokuvalippu")
    assert R.PENSION_INSURERS.search("työeläkevakuutusyhtiö elo")


def test_varmasti_is_not_the_pension_insurer_varma():
    import rebuild_accounting as R

    assert not R.PENSION_INSURERS.search("toimitamme varmasti")
    assert R.PENSION_INSURERS.search("keskinäinen työeläkevakuutusyhtiö varma")


def test_every_real_pension_payment_is_still_recognised():
    """Tiliotteen oikeat eläkemaksut: sanaraja ei saa pudottaa yhtäkään."""
    import rebuild_accounting as R

    for desc in (
        "sent money to keskinäinen työeläkevakuutusyhtiö varma ref: 23055 28758",
        "sent money to keskinainen tyoelakevakuutusyhtio varma",
        "received money from keskinainen elakevakuutusyhtio ilmarinen",
    ):
        assert R.PENSION_INSURERS.search(desc), desc


def test_an_august_invoice_is_not_taken_for_a_pension_invoice(tmp_path, monkeypatch):
    """Tilitoimiston elokuun lasku, jossa mainitaan YEL-ilmoitus.

    Siinä on sama summa ja sana YEL, mutta ei eläkeyhtiötä. Alimerkkijonona
    "elo" osui sanaan "elokuu", joten lasku kelpasi eläkeyhtiön laskuksi ja
    maksu luokiteltiin YEL-maksuksi.
    """
    import rebuild_accounting as R

    year_dir, _ = _pension_year(
        tmp_path, monkeypatch, "Tilitoimisto, elokuu 2026: YEL-ilmoitus 99,00"
    )

    assert R.check_pension_pdf_type(None, 99, "Varma", year_dir) is None


def test_internal_pdf_cache_error_is_not_unreadable_pdf(tmp_path, monkeypatch):
    import pypdf

    import pdf_text_cache
    path = tmp_path / 'synthetic.pdf'
    path.write_bytes(b'%PDF synthetic')
    def broken(path):
        raise RuntimeError('internal reader bug')
    monkeypatch.setattr(pypdf, 'PdfReader', broken)
    with pytest.raises(RuntimeError, match='internal reader bug'):
        pdf_text_cache.text_of(str(path), {})
