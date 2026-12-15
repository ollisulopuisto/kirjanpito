"""Myyntilaskun tekeminen JSON-kuvauksesta PDF:ksi ja Finvoiceksi.

Palikat olivat ennestään olemassa, mutta laskua ei voinut tehdä muuten kuin
kirjoittamalla Pythonia. Nämä testit koskevat sitä päätä: numerointi, viite,
tiedostot ja se, että PDF ja verkkolasku kertovat saman.
"""

import datetime
import json
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import sales_invoice as si
from fi_validate import is_valid_reference
from finvoice_parser import parse_finvoice

CONFIG = {
    "company_name": "Esimerkki Oy",
    "business_id": "1234567-1",
    "kotipaikka": "Helsinki",
    "laskuttaja": {
        "iban": "FI21 1234 5600 0007 85",
        "bic": "NDEAFIHH",
        "ovt": "003712345671",
        "katuosoite": "Esimerkkikatu 2 A",
        "postinumero": "00100",
        "maksuehto": "14 pv netto",
    },
}

DATA = {
    "asiakas": {
        "nimi": "Asiakas Oy",
        "y_tunnus": "1234560-4",
        "ovt": "003712345678",
        "katuosoite": "Esimerkkikatu 1",
        "postinumero": "00100",
        "postitoimipaikka": "Helsinki",
    },
    "paiva": "2026-09-08",
    "rivit": [
        {"kuvaus": "Konsultointi", "maara": 10, "yksikko": "h", "hinta": "100.00"},
        {"kuvaus": "Kirja", "maara": 1, "hinta": "29.00", "alv": "14"},
    ],
}


def build(root, data=None, **kwargs):
    return si.build_invoice(data or DATA, config=CONFIG, root_dir=str(root), **kwargs)


# --------------------------------------------------------------------------
# Numero ja viite
# --------------------------------------------------------------------------


def test_reference_check_digit_is_valid():
    for base in ("2026001", "1", "13", "99999"):
        assert is_valid_reference(si.reference_number(base))


def test_reference_is_stable_for_the_same_number():
    assert si.reference_number("2026001") == si.reference_number("2026001")


def test_reference_needs_digits():
    with pytest.raises(si.SalesInvoiceError):
        si.reference_number("ei-numeroita")


def test_numbering_starts_from_the_fiscal_year(tmp_path):
    assert si.next_invoice_number(str(tmp_path), "2026") == "2026001"


def test_numbering_continues_from_saved_invoices(tmp_path):
    invoice = build(tmp_path)
    si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)
    assert si.next_invoice_number(str(tmp_path), "2026") == "2026002"


# --------------------------------------------------------------------------
# Laskun muodostus
# --------------------------------------------------------------------------


def test_seller_comes_from_the_config(tmp_path):
    invoice = build(tmp_path)
    assert invoice.seller_name == "Esimerkki Oy"
    assert invoice.seller_y_tunnus == "1234567-1"
    # Välilyönnit pois: IBAN kirjoitetaan laskulle yhtenä jonona.
    assert invoice.seller_iban == "FI2112345600000785"


def test_due_date_follows_the_payment_period(tmp_path):
    invoice = build(tmp_path)
    assert invoice.invoice_date == datetime.date(2026, 9, 8)
    assert invoice.due_date == datetime.date(2026, 9, 22)


def test_row_rate_overrides_the_default(tmp_path):
    invoice = build(tmp_path)
    assert invoice.rows[0].vat_rate == Decimal("25.5")
    assert invoice.rows[1].vat_rate == Decimal(14)
    assert invoice.net_total == Decimal("1029.00")
    assert invoice.total == Decimal("1288.06")


def test_rate_given_as_a_fraction_is_read_as_a_percentage(tmp_path):
    data = dict(DATA, alv="0.255", rivit=[{"kuvaus": "Työ", "hinta": "100.00"}])
    invoice = build(tmp_path, data)
    assert invoice.rows[0].vat_rate == Decimal("25.5")


def test_missing_seller_bank_details_are_reported(tmp_path):
    with pytest.raises(si.SalesInvoiceError) as e:
        si.build_invoice(DATA, config={"company_name": "X"}, root_dir=str(tmp_path))
    assert "laskuttaja" in str(e.value)


def test_an_invoice_without_rows_is_refused(tmp_path):
    with pytest.raises(si.SalesInvoiceError):
        build(tmp_path, dict(DATA, rivit=[]))


def test_a_broken_date_is_reported_by_field(tmp_path):
    with pytest.raises(si.SalesInvoiceError) as e:
        build(tmp_path, dict(DATA, paiva="8.9.2026"))
    assert "paiva" in str(e.value)


def test_validation_notices_a_broken_iban(tmp_path):
    config = json.loads(json.dumps(CONFIG))
    config["laskuttaja"]["iban"] = "FI0000000000000000"
    invoice = si.build_invoice(DATA, config=config, root_dir=str(tmp_path))
    assert any("IBAN" in w for w in si.validate(invoice))


# --------------------------------------------------------------------------
# Tallennus
# --------------------------------------------------------------------------


def test_saving_writes_pdf_xml_and_sidecar(tmp_path):
    result = si.save_invoice(build(tmp_path), root_dir=str(tmp_path), config=CONFIG)

    assert os.path.exists(result["pdf_path"])
    assert os.path.exists(result["xml_path"])
    assert result["pdf_path"].endswith(".pdf")
    with open(result["pdf_path"], "rb") as f:
        assert f.read(5) == b"%PDF-"


def test_saved_files_land_under_tositteet_for_the_archive(tmp_path):
    """archive.py kävelee tositteet/-puun läpi, joten sijainti riittää."""
    result = si.save_invoice(build(tmp_path), root_dir=str(tmp_path), config=CONFIG)
    assert os.path.join("2026", "tositteet", "myyntilaskut") in result["pdf_path"]


def test_sidecar_records_totals_and_checksums(tmp_path):
    result = si.save_invoice(build(tmp_path), root_dir=str(tmp_path), config=CONFIG)
    with open(result["sidecar_path"], encoding="utf-8") as f:
        sidecar = json.load(f)

    assert sidecar["invoice_number"] == "2026001"
    assert sidecar["total"] == "1288.06"
    assert sidecar["reference_number"] == si.reference_number("2026001")
    assert len(sidecar["sha256"]) == 2
    for digest in sidecar["sha256"].values():
        assert len(digest) == 64


def test_an_existing_invoice_is_not_overwritten(tmp_path):
    invoice = build(tmp_path)
    si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)
    with pytest.raises(si.SalesInvoiceError):
        si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)


def test_pdf_only_when_asked(tmp_path):
    result = si.save_invoice(
        build(tmp_path), root_dir=str(tmp_path), config=CONFIG, xml=False
    )
    assert result["xml_path"] is None
    assert os.path.exists(result["pdf_path"])


def test_the_finvoice_says_the_same_as_the_pdf(tmp_path):
    """Verkkolasku ja paperi ovat samasta laskusta; ne eivät saa erota."""
    invoice = build(tmp_path)
    result = si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)
    with open(result["xml_path"], encoding="utf-8") as f:
        parsed = parse_finvoice(f.read())

    assert parsed.invoice_number == invoice.invoice_number
    assert parsed.total_amount == invoice.total
    assert parsed.reference_number == invoice.reference_number
    assert parsed.iban == invoice.seller_iban


def test_awkward_names_do_not_break_the_pdf(tmp_path):
    """& ja < ovat reportlabin merkkausta; ne on suojattava."""
    data = dict(DATA, asiakas=dict(DATA["asiakas"], nimi="Autio & Kumpp. <Oy>"))
    result = si.save_invoice(build(tmp_path, data), root_dir=str(tmp_path), config=CONFIG)
    assert os.path.getsize(result["pdf_path"]) > 1000


# --------------------------------------------------------------------------
# Komentorivi
# --------------------------------------------------------------------------


def test_cli_writes_the_invoice(tmp_path, capsys):
    with open(tmp_path / "rebuild_config.json", "w", encoding="utf-8") as f:
        json.dump(CONFIG, f)
    source = tmp_path / "lasku.json"
    with open(source, "w", encoding="utf-8") as f:
        json.dump(DATA, f)

    assert si.main([str(source), "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "2026001" in out
    assert os.path.exists(
        tmp_path / "2026" / "tositteet" / "myyntilaskut" / "2026001_Asiakas_Oy.pdf"
    )


def test_cli_example_is_valid_input(tmp_path, capsys):
    assert si.main(["--esimerkki"]) == 0
    data = json.loads(capsys.readouterr().out)
    invoice = si.build_invoice(data, config=CONFIG, root_dir=str(tmp_path))
    assert invoice.total > Decimal(0)


def test_mark_invoice_sent(tmp_path):
    res = si.save_invoice(build(tmp_path, DATA), root_dir=str(tmp_path), config=CONFIG)
    sidecar_path = res["sidecar_path"]
    assert si.mark_invoice_sent(sidecar_path, "2026-11-16 (email)") is True
    with open(sidecar_path, encoding="utf-8") as f:
        meta = json.load(f)
    assert meta["sent"] == "2026-11-16 (email)"



def test_retention_failure_prevents_partial_invoice_artifacts(tmp_path, monkeypatch):
    import retention

    invoice = build(tmp_path)

    def broken(year):
        raise RuntimeError('synthetic retention bug')

    monkeypatch.setattr(retention, 'retention_until', broken)
    with pytest.raises(RuntimeError, match='synthetic retention bug'):
        si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)
    assert list(tmp_path.iterdir()) == []


# -- kaatumisen kesto -------------------------------------------------------


def test_orphans_from_interrupted_save_do_not_block_the_number(tmp_path):
    """PDF ilman kuvailutiedostoa on katkenneen tallennuksen jäänne. Numero
    luetaan kuvailutiedostoista, joten sama numero tarjotaan uudelleen."""
    invoice = build(tmp_path)
    result = si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)
    directory = os.path.dirname(result["pdf_path"])
    os.remove(result["sidecar_path"])  # kaatuminen ennen kuvailutiedostoa

    again = build(tmp_path)
    assert again.invoice_number == invoice.invoice_number
    si.save_invoice(again, root_dir=str(tmp_path), config=CONFIG)

    names = os.listdir(directory)
    assert os.path.basename(result["sidecar_path"]) in names
    set_aside = [n for n in names if ".keskeytynyt-" in n]
    assert len(set_aside) == 2  # PDF ja XML sivuun, ei poistettu


def test_saved_invoice_still_refuses_overwrite(tmp_path):
    si.save_invoice(build(tmp_path), root_dir=str(tmp_path), config=CONFIG)
    invoice = build(tmp_path, data={**DATA, "laskun_numero": "2026001"})
    with pytest.raises(si.SalesInvoiceError, match="on jo olemassa"):
        si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)


def test_failed_pdf_render_leaves_no_partial_files(tmp_path, monkeypatch):
    import sales_invoice_pdf

    def broken(invoice, path, **kwargs):
        with open(path, "wb") as f:
            f.write(b"%PDF-puolikas")
        raise OSError("levy täynnä")

    monkeypatch.setattr(sales_invoice_pdf, "render_invoice_pdf", broken)
    invoice = build(tmp_path)
    with pytest.raises(OSError):
        si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)
    directory = si.invoice_dir(str(tmp_path), "2026", create=False)
    assert os.listdir(directory) == []


# --------------------------------------------------------------------------
# Kopiointi uuden laskun pohjaksi
# --------------------------------------------------------------------------

def test_template_reads_buyer_and_rows_back_from_the_finvoice(tmp_path):
    result = si.save_invoice(build(tmp_path), root_dir=str(tmp_path), config=CONFIG,
                             notes="Kiitos!")

    template = si.invoice_template(result["sidecar_path"])

    assert template["asiakas"] == DATA["asiakas"]
    assert [(r["kuvaus"], Decimal(r["maara"]), r["yksikko"], Decimal(r["hinta"]), Decimal(r["alv"]))
            for r in template["rivit"]] == [
        ("Konsultointi", Decimal(10), "h", Decimal("100.00"), Decimal("25.5")),
        ("Kirja", Decimal(1), "kpl", Decimal("29.00"), Decimal(14)),
    ]
    assert template["maksuaika_paivia"] == 14
    assert template["huomautus"] == "Kiitos!"
    # Pohjasta rakennettu lasku saa uuden numeron eikä peri vanhaa.
    copy = build(tmp_path, data={k: v for k, v in template.items() if k != "laskun_numero"})
    assert copy.invoice_number != result["sidecar"]["invoice_number"]
    assert copy.total == build(tmp_path).total


def test_template_without_finvoice_keeps_the_buyer_only(tmp_path):
    sidecar = tmp_path / "24.json"
    sidecar.write_text(json.dumps({
        "buyer": "Yksityinen Henkilö", "buyer_email": "h@example.com",
        "invoice_date": "2026-02-26", "due_date": "2026-03-12", "invoice_number": "24",
    }), encoding="utf-8")

    template = si.invoice_template(str(sidecar))

    assert template["asiakas"] == {"nimi": "Yksityinen Henkilö", "email": "h@example.com"}
    assert template["rivit"] == []


def test_vat_exemption_reason_survives_save_and_copy(tmp_path):
    data = {**DATA, "rivit": [{"kuvaus": "Tekijänoikeus", "hinta": "300", "alv": "0",
                               "alv_peruste": "AVL 45 §"}]}
    result = si.save_invoice(build(tmp_path, data=data), root_dir=str(tmp_path), config=CONFIG)

    (row,) = si.invoice_template(result["sidecar_path"])["rivit"]

    assert row["alv_peruste"] == "AVL 45 §" and Decimal(row["alv"]) == 0


def test_discount_and_note_survive_save_and_copy(tmp_path):
    data = {**DATA, "rivit": [
        {"kuvaus": "Juttu", "maara": "2", "hinta": "500", "ale_pros": "10", "selite": "Lehti 12/2026"},
        {"kuvaus": "Kuva", "maara": "3", "hinta": "100", "ale_hinta": "80,50"},
    ]}
    invoice = build(tmp_path, data=data)
    assert invoice.net_total == Decimal("1141.50")
    result = si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)

    first, second = si.invoice_template(result["sidecar_path"])["rivit"]

    assert first["selite"] == "Lehti 12/2026" and Decimal(first["ale_pros"]) == 10
    assert Decimal(second["ale_hinta"]) == Decimal("80.50") and "ale_pros" not in second


def test_buyer_reference_comes_from_invoice_or_customer_default(tmp_path):
    customer = dict(DATA["asiakas"], asiakkaan_viite="Oletusviite")
    assert build(tmp_path, dict(DATA, asiakas=customer)).buyer_reference == "Oletusviite"
    data = dict(DATA, asiakas=customer, asiakkaan_viite="Tämän laskun viite")
    assert build(tmp_path, data).buyer_reference == "Tämän laskun viite"
    assert build(tmp_path).buyer_reference is None


def test_buyer_reference_is_saved_and_carried_to_a_copy(tmp_path):
    from pypdf import PdfReader

    invoice = build(tmp_path, dict(DATA, asiakkaan_viite="Riikka Virranta / Suomen Lehdistö"))
    result = si.save_invoice(invoice, root_dir=str(tmp_path), config=CONFIG)
    text = " ".join(p.extract_text() for p in PdfReader(result["pdf_path"]).pages)
    assert "Asiakkaan viite" in text
    sidecar = os.path.splitext(result["pdf_path"])[0] + ".json"
    assert si.invoice_template(sidecar)["asiakkaan_viite"] == "Riikka Virranta / Suomen Lehdistö"


def test_zero_rate_row_needs_an_exemption_reason(tmp_path):
    data = {**DATA, "rivit": [{"kuvaus": "Artikkeli", "hinta": "500", "alv": "0"}]}
    with pytest.raises(si.SalesInvoiceError, match="verottomuuden peruste"):
        build(tmp_path, data)
    data["rivit"][0]["alv_peruste"] = "Veroton, AVL 45 §"
    assert build(tmp_path, data).rows[0].vat_exemption_reason == "Veroton, AVL 45 §"
