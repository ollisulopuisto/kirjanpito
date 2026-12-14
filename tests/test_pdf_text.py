"""Tekstikerroksen ja OCR:n valinta.

OCR-moottoria ei ladata testeissä: mallit ovat kymmeniä megatavuja ja
valinnan logiikka on se, mitä tässä testataan.
"""

import os
import sys
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import pdf_text

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def a_text_pdf():
    for root in ("2026", "2025"):
        base = os.path.join(REPO, root, "raportit")
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if name.endswith(".pdf"):
                return os.path.join(base, name)
    return None


def test_missing_file_is_reported_clearly():
    with pytest.raises(FileNotFoundError):
        pdf_text.page_text(os.path.join(REPO, "ei-ole-olemassa.pdf"))


def test_a_pdf_with_text_is_not_sent_to_ocr(monkeypatch):
    """OCR maksaa sekunteja sivulta; sitä ei saa ajaa turhaan."""
    path = a_text_pdf()
    if not path:
        pytest.skip("no generated PDF available")

    called = []
    monkeypatch.setattr(pdf_text, "ocr_text", lambda *a, **k: called.append(1) or "")

    text, source = pdf_text.page_text(path)
    assert source == "text"
    assert len(text) >= pdf_text.MIN_TEXT_CHARS
    assert called == []


def test_an_image_only_pdf_falls_back_to_ocr(monkeypatch, tmp_path):
    """Skannattu kuitti on pelkkä kuva eikä siinä ole tekstikerrosta."""
    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(pdf_text, "ocr_text", lambda p, **k: "KUITTI 14,90")

    fake = tmp_path / "scanned.pdf"
    fake.write_bytes(b"%PDF-1.4\n")

    text, source = pdf_text.page_text(str(fake))
    assert source == "ocr"
    assert "14,90" in text


def test_ocr_can_be_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(
        pdf_text, "ocr_text", lambda p, **k: pytest.fail("OCR should not run")
    )

    fake = tmp_path / "scanned.pdf"
    fake.write_bytes(b"%PDF-1.4\n")

    text, source = pdf_text.page_text(str(fake), allow_ocr=False)
    assert source == "text"
    assert text == ""


def test_ocr_path_keeps_word_positions(monkeypatch, tmp_path):
    """Skannatustakin kuitista pitää saada sijainnit, ei pelkkää tekstiä.

    Suomalaisella laskulla arvo on tyypillisesti otsikon ALLA olevassa
    solussa. Litteä teksti ei ilmaise sitä suhdetta, joten pelkkään tekstiin
    nojaava OCR-polku löysi eräpäivän ja viitteen 0/6 tapauksessa; sijaintien
    kanssa 4/6 ja 3/6.
    """
    import pdf_parser

    def fake_ocr_words(path, **kwargs):
        # "Eräpäivä" ja sen alla oleva arvo, kuten tilisiirtolomakkeessa.
        return [
            {"text": "Eräpäivä", "x0": 50.0, "x1": 90.0, "top": 100.0,
             "bottom": 110.0, "page": 1, "width": 595.0, "height": 842.0},
            {"text": "3.4.2025", "x0": 51.0, "x1": 91.0, "top": 114.0,
             "bottom": 124.0, "page": 1, "width": 595.0, "height": 842.0},
        ]

    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(pdf_text, "ocr_words", fake_ocr_words)
    monkeypatch.setattr(pdf_text, "ocr_text", lambda p, **k: "")

    fake = tmp_path / "scanned.pdf"
    fake.write_bytes(b"%PDF-1.4\n")

    invoice = pdf_parser.parse_pdf_invoice(str(fake))
    assert invoice.text_source == "ocr"
    assert invoice.due_date == date(2025, 4, 3)


def test_a_barcode_broken_by_ocr_spacing_is_still_read(monkeypatch, tmp_path):
    """OCR pudottaa ja lisää välilyöntejä keskelle numerosarjaa."""
    import pdf_parser

    code = "4" + "3759845120006232" + "000396" + "25" + "000" + "671820135665".zfill(20) + "250403"
    assert len(code) == 54
    spaced = code[:20] + " " + code[20:40] + " " + code[40:]

    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(pdf_text, "ocr_words", lambda p, **k: [])
    monkeypatch.setattr(pdf_text, "ocr_text", lambda p, **k: spaced)

    fake = tmp_path / "scanned.pdf"
    fake.write_bytes(b"%PDF-1.4\n")

    invoice = pdf_parser.parse_pdf_invoice(str(fake))
    assert invoice.reference_number == "671820135665"
    assert invoice.total_amount == Decimal("396.25")
