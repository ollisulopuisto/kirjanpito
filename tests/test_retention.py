"""Saapuneiden verkkolaskujen säilytys.

Maventa ei sitoudu säilyttämään välitettyjä asiakirjoja mitään
vähimmäisaikaa (integraatiosopimus, kohta 6), kirjanpitolaki vaatii
tositteet kuudeksi vuodeksi. Tosite on siis otettava talteen noudettaessa,
tai se voi olla myöhemmin poissa kaikkialta.
"""

import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import retention

META = {
    "id": "abc-123",
    "number": "LAS-9001",
    "date": "2025-12-30",
    "sender": {"name": "DNA Oyj", "bid": "0592509-6"},
    "status": "RECEIVED",
}


def test_retention_runs_from_the_end_of_the_year_not_the_invoice_date():
    """Kuusi vuotta lasketaan kalenterivuoden lopusta.

    Tammikuun ja joulukuun tositteella on sama säilytysaika.
    """
    assert retention.retention_until(2025) == datetime.date(2031, 12, 31)
    assert retention.retention_until("2025") == datetime.date(2031, 12, 31)
    assert retention.retention_until(2025, retention.BOOK_RETENTION_YEARS) == datetime.date(
        2035, 12, 31
    )


def test_invoice_is_filed_under_its_own_fiscal_year(tmp_path):
    """Joulukuun lasku kuuluu joulukuun tilikaudelle, vaikka se noudetaan
    tammikuussa."""
    result = retention.store_invoice(
        str(tmp_path),
        META,
        xml_bytes=b"<Finvoice/>",
        invoice_date=datetime.date(2025, 12, 30),
        fetched_at=datetime.datetime(2026, 1, 15, tzinfo=datetime.UTC),
    )
    assert result["year"] == "2025"
    assert os.path.exists(result["xml_path"])
    assert "2025" in result["xml_path"]


def test_stored_under_tositteet_so_the_year_end_archive_picks_it_up(tmp_path):
    """archive.py kävelee tositteet-hakemiston rekursiivisesti.

    Jos polku muuttuu, laskut katoavat tilikausiarkistosta hiljaa - siksi
    sijainti on testattu eikä pelkkä vakio.
    """
    result = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice/>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    rel = os.path.relpath(result["xml_path"], str(tmp_path))
    assert rel.startswith(os.path.join("2025", "tositteet")), rel


def test_sidecar_records_provenance_and_retention(tmp_path):
    """Tosite on todistusvoimainen vain jos tiedetään mistä ja milloin."""
    result = retention.store_invoice(
        str(tmp_path),
        META,
        xml_bytes=b"<Finvoice/>",
        invoice_date=datetime.date(2025, 12, 30),
        fetched_at=datetime.datetime(2026, 1, 15, 12, 0, tzinfo=datetime.UTC),
    )
    with open(result["sidecar_path"], encoding="utf-8") as f:
        sidecar = json.load(f)

    assert sidecar["invoice_id"] == "abc-123"
    assert sidecar["invoice_number"] == "LAS-9001"
    assert sidecar["sender"] == "DNA Oyj"
    assert sidecar["source"] == "maventa"
    assert sidecar["fetched_at"].startswith("2026-01-15")
    assert sidecar["retention_until"] == "2031-12-31"
    # Maventan alkuperäinen metadata säilyy sellaisenaan.
    assert sidecar["maventa_metadata"]["status"] == "RECEIVED"


def test_checksum_is_taken_at_download_time(tmp_path):
    """archive.py laskee summat vasta paketoitaessa.

    Se todistaa, ettei tiedosto ole muuttunut paketoinnin jälkeen - ei sitä,
    että se on se sama tiedosto jonka Maventa lähetti.
    """
    payload = b"<Finvoice>alkuperainen</Finvoice>"
    result = retention.store_invoice(
        str(tmp_path), META, xml_bytes=payload, invoice_date=datetime.date(2025, 3, 1)
    )
    assert result["sidecar"]["sha256"] == {
        os.path.basename(result["xml_path"]): retention.sha256_bytes(payload)
    }


def test_verify_detects_a_tampered_voucher(tmp_path):
    result = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice/>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    assert retention.verify_stored(str(tmp_path), "2025") == []

    with open(result["xml_path"], "wb") as f:
        f.write(b"<Finvoice>muutettu</Finvoice>")

    problems = retention.verify_stored(str(tmp_path), "2025")
    assert len(problems) == 1
    assert problems[0]["problem"] == "tarkistussumma ei täsmää"


def test_verify_detects_a_missing_voucher(tmp_path):
    result = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice/>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    os.remove(result["xml_path"])
    problems = retention.verify_stored(str(tmp_path), "2025")
    assert [p["problem"] for p in problems] == ["tosite puuttuu"]


def test_verify_is_quiet_when_nothing_has_been_archived(tmp_path):
    assert retention.verify_stored(str(tmp_path), "2025") == []


def test_an_archived_voucher_is_not_overwritten(tmp_path):
    """Kertaalleen arkistoitu tosite ei saa muuttua myöhemmällä ajolla."""
    retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>alkuperainen</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    again = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>uusi</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    with open(again["xml_path"], "rb") as f:
        assert f.read() == b"<Finvoice>alkuperainen</Finvoice>"


def test_skipped_write_checksums_the_file_on_disk_not_the_offered_bytes(tmp_path):
    """Kuvailutiedon on kuvattava sitä tiedostoa, joka levyllä on.

    Ohitettaessa summa laskettiin noudetuista tavuista, joita ei
    tallennettu. verify_stored ilmoitti tämän jälkeen eheästä arkistosta
    virheen - eheystarkistus, joka huutaa sutta, on pahempi kuin ei mitään.
    """
    retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>alkuperainen</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>eri</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    assert retention.verify_stored(str(tmp_path), "2025") == []


def test_the_original_fetch_time_survives_a_later_run(tmp_path):
    """Noutohetki todistaa milloin tosite otettiin haltuun.

    Myöhempi ajo ei saa korvata sitä omalla kellonajallaan.
    """
    retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice/>",
        invoice_date=datetime.date(2025, 3, 1),
        fetched_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
    )
    again = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice/>",
        invoice_date=datetime.date(2025, 3, 1),
        fetched_at=datetime.datetime(2026, 6, 1, tzinfo=datetime.UTC),
    )
    assert again["sidecar"]["fetched_at"].startswith("2026-01-01")
    assert again["sidecar"]["last_seen_at"].startswith("2026-06-01")


def test_a_differing_later_copy_is_recorded_without_touching_the_voucher(tmp_path):
    """Jos välittäjä tarjoaa myöhemmin eri tavut, se on tieto lähteestä.

    Arkistoitua tositetta ei muuteta, mutta havainto kirjataan - muuten se
    katoaisi kokonaan.
    """
    retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>alkuperainen</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    again = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>eri</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1),
        fetched_at=datetime.datetime(2026, 6, 1, tzinfo=datetime.UTC),
    )

    noted = again["sidecar"]["later_fetch_differed"]
    assert len(noted) == 1
    assert noted[0]["sha256_archived"] == retention.sha256_bytes(
        b"<Finvoice>alkuperainen</Finvoice>"
    )
    assert noted[0]["sha256_offered"] == retention.sha256_bytes(b"<Finvoice>eri</Finvoice>")
    with open(again["xml_path"], "rb") as f:
        assert f.read() == b"<Finvoice>alkuperainen</Finvoice>"


def test_an_identical_refetch_records_no_divergence(tmp_path):
    """Sama tosite uudelleen ei ole poikkeama."""
    for _ in range(2):
        result = retention.store_invoice(
            str(tmp_path), META, xml_bytes=b"<Finvoice/>",
            invoice_date=datetime.date(2025, 3, 1),
        )
    assert "later_fetch_differed" not in result["sidecar"]


def test_overwrite_is_possible_when_asked_for(tmp_path):
    retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>alkuperainen</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1),
    )
    again = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice>uusi</Finvoice>",
        invoice_date=datetime.date(2025, 3, 1), overwrite=True,
    )
    with open(again["xml_path"], "rb") as f:
        assert f.read() == b"<Finvoice>uusi</Finvoice>"


def test_pdf_alone_is_enough_to_archive(tmp_path):
    """Osa laskuista tulee vain kuvallisena. Ne on silti säilytettävä."""
    result = retention.store_invoice(
        str(tmp_path), META, pdf_bytes=b"%PDF-1.4",
        invoice_date=datetime.date(2025, 3, 1),
    )
    assert result["pdf_path"] and result["xml_path"] is None


def test_a_voucher_without_any_file_is_refused(tmp_path):
    with pytest.raises(ValueError):
        retention.store_invoice(
            str(tmp_path), META, invoice_date=datetime.date(2025, 3, 1)
        )


def test_a_voucher_without_a_date_needs_a_fallback_year(tmp_path):
    with pytest.raises(ValueError):
        retention.store_invoice(str(tmp_path), META, xml_bytes=b"x")

    result = retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"x", fallback_year="2026"
    )
    assert result["year"] == "2026"


class FakeClient:
    """Riittävä osa MaventaClientin pinnasta, ei verkkoa."""

    def __init__(self, invoices, xml=None, pdf=None, fail_xml=(), fail_pdf=()):
        self.invoices = invoices
        self.xml = xml if xml is not None else b"<Finvoice/>"
        self.pdf = pdf
        self.fail_xml = set(fail_xml)
        self.fail_pdf = set(fail_pdf)

    def list_incoming_invoices(self, **params):
        return self.invoices

    def download_finvoice(self, invoice_id, invoice=None):
        from maventa_client import MaventaError

        if invoice_id in self.fail_xml:
            raise MaventaError("ei XML-tiedostoa")
        return self.xml

    def download_pdf(self, invoice_id, invoice=None):
        from maventa_client import MaventaError

        if invoice_id in self.fail_pdf:
            raise MaventaError("ei PDF-tiedostoa")
        return self.pdf


def test_archive_incoming_files_each_invoice_by_its_own_year(tmp_path):
    invoices = [
        dict(META, id="a", number="1", date="2025-12-30"),
        dict(META, id="b", number="2", date="2026-01-02"),
    ]
    results = retention.archive_incoming(
        FakeClient(invoices), str(tmp_path), fallback_year="2026"
    )
    assert sorted(r["year"] for r in results) == ["2025", "2026"]


def test_one_bad_invoice_does_not_stop_the_others(tmp_path):
    """Laskut voi noutaa uudelleen vain niin kauan kuin ne ovat Maventassa."""
    invoices = [
        dict(META, id="good", number="1", date="2025-03-01"),
        dict(META, id="bad", number="2", date="2025-03-02"),
    ]
    results = retention.archive_incoming(
        FakeClient(invoices, pdf=None, fail_xml={"bad"}, fail_pdf={"bad"}),
        str(tmp_path),
    )
    by_id = {r.get("id"): r for r in results}
    assert by_id["good"]["xml_path"]
    assert "error" in by_id["bad"]


def test_archived_invoices_reach_the_year_end_compliance_archive(tmp_path):
    """Säilytys on tehty vasta kun tosite on tilikausiarkistossa.

    Kytkös retentionin ja archive.py:n välillä on pelkkä hakemistopolku,
    joten se voi katketa hiljaa: laskut jäisivät levylle mutta puuttuisivat
    paketista, ja puute näkyisi vasta kun aineistoa pyydetään.
    """
    import zipfile

    from archive import create_compliance_archive

    retention.store_invoice(
        str(tmp_path), META, xml_bytes=b"<Finvoice/>", pdf_bytes=b"%PDF-1.4",
        invoice_date=datetime.date(2025, 3, 1),
    )
    zip_path = create_compliance_archive(
        os.path.join(str(tmp_path), "2025"), "2025", str(tmp_path)
    )

    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        checksums = z.read("checksums.sha256").decode()

    carried = sorted(n for n in names if "verkkolaskut" in n)
    assert carried == [
        "tositteet/verkkolaskut/LAS-9001_DNA_Oyj.json",
        "tositteet/verkkolaskut/LAS-9001_DNA_Oyj.pdf",
        "tositteet/verkkolaskut/LAS-9001_DNA_Oyj.xml",
    ]
    # Jokaisesta on myös tarkistussumma, ei pelkkä tiedosto paketissa.
    for name in carried:
        assert name in checksums


def test_a_missing_pdf_is_not_an_error(tmp_path):
    """XML on tosite; PDF on kuvallinen liite."""
    invoices = [dict(META, id="a", number="1", date="2025-03-01")]
    results = retention.archive_incoming(
        FakeClient(invoices, fail_pdf={"a"}), str(tmp_path)
    )
    assert results[0]["xml_path"]
    assert "error" not in results[0]
    assert results[0]["warnings"] == ["PDF: ei PDF-tiedostoa"]


class CountingClient(FakeClient):
    def __init__(self, invoices):
        super().__init__(invoices)
        self.downloads = []

    def download_finvoice(self, invoice_id, invoice=None):
        self.downloads.append(invoice_id)
        return f"<Finvoice>{invoice_id}</Finvoice>".encode()


def test_two_invoices_with_the_same_number_are_both_archived_once(tmp_path):
    """Sama lähettäjä, sama numero, eri lasku: kumpikin omaan tiedostoonsa."""
    invoices = [
        dict(META, id="39f7c227-aaaa", number="15429", date="2025-06-01"),
        dict(META, id="cbc0bfc3-bbbb", number="15429", date="2025-06-01"),
    ]
    client = CountingClient(invoices)

    first = retention.archive_incoming(client, str(tmp_path))
    second = retention.archive_incoming(client, str(tmp_path))

    paths = sorted(os.path.basename(r["xml_path"]) for r in first)
    assert paths == ["15429_DNA_Oyj.xml", "15429_DNA_Oyj_cbc0bfc3.xml"]
    for r in first:
        with open(r["xml_path"], "rb") as f:
            assert f.read() == f"<Finvoice>{r['id']}</Finvoice>".encode()
        assert "later_fetch_differed" not in r["sidecar"]
    assert all(r.get("skipped") for r in second)
    assert client.downloads == ["39f7c227-aaaa", "cbc0bfc3-bbbb"]
