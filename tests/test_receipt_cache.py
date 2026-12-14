"""Kuittien jäsennysvälimuisti.

Välimuistin ainoa vaara on väärä osuma: se näyttäisi vanhan tiedon
uudesta tiedostosta, eikä virhe näkyisi virheenä vaan vääränä lukuna
kuittilistassa. Siksi testit painottuvat siihen, milloin osuma EI kelpaa.
"""

import datetime
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import receipt_cache


class FakeInvoice:
    def __init__(self, **kwargs):
        for field in receipt_cache.INVOICE_FIELDS:
            setattr(self, field, kwargs.get(field))


def write(tmp_path, name="kuitti.pdf", text="sisalto"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


# -- osuma ja ohitus --------------------------------------------------------


def test_an_unchanged_file_hits_the_cache(tmp_path):
    path = write(tmp_path)
    entries = {}
    receipt_cache.put(entries, path, {"supplier_name": "Hetzner"})

    assert receipt_cache.get(entries, path) == {"supplier_name": "Hetzner"}


def test_a_rewritten_file_misses_the_cache(tmp_path):
    """Muuttunut tiedosto on jäsennettävä uudelleen, tai luvut ovat vanhat."""
    path = write(tmp_path, text="vanha")
    entries = {}
    receipt_cache.put(entries, path, {"supplier_name": "Hetzner"})

    os.utime(path, ns=(0, 0))

    assert receipt_cache.get(entries, path) is None


def test_a_file_of_different_length_misses_the_cache(tmp_path):
    path = write(tmp_path, text="lyhyt")
    entries = {}
    receipt_cache.put(entries, path, {"supplier_name": "Hetzner"})
    key = entries[path]["key"]

    with open(path, "w", encoding="utf-8") as f:
        f.write("selvästi pidempi sisältö")
    os.utime(path, ns=(key[0], key[0]))  # sama aikaleima, eri koko

    assert receipt_cache.get(entries, path) is None


def test_an_unknown_file_is_a_miss(tmp_path):
    assert receipt_cache.get({}, str(tmp_path / "ei-ole.pdf")) is None


def test_a_missing_file_is_not_stored(tmp_path):
    entries = {}
    receipt_cache.put(entries, str(tmp_path / "ei-ole.pdf"), {"a": 1})

    assert entries == {}


# -- siivous ----------------------------------------------------------------


def test_a_vanished_file_is_pruned(tmp_path):
    path = write(tmp_path)
    entries = {}
    receipt_cache.put(entries, path, {"a": 1})

    receipt_cache.prune(entries, set(), str(tmp_path))

    assert entries == {}


def test_pruning_one_folder_leaves_another_alone(tmp_path):
    """Kuittikansio voi olla tilikausikohtainen.

    Koko välimuistin siivoaminen yhden kansion perusteella hävittäisi
    toisen tilikauden rivit joka vaihdolla - juuri siinä tilanteessa,
    jota varten välimuisti tehtiin.
    """
    a = tmp_path / "2025"
    b = tmp_path / "2026"
    a.mkdir()
    b.mkdir()
    in_a = write(a)
    in_b = write(b)
    entries = {}
    receipt_cache.put(entries, in_a, {"a": 1})
    receipt_cache.put(entries, in_b, {"b": 2})

    receipt_cache.prune(entries, set(), str(a))

    assert list(entries) == [in_b]


# -- laskun kentät ----------------------------------------------------------


def test_the_invoice_survives_the_round_trip():
    invoice = FakeInvoice(
        invoice_date=datetime.date(2026, 3, 4),
        supplier_name="Hetzner Online GmbH",
        total_amount=Decimal("44.30"),
        vat_amount=Decimal("8.57"),
        invoice_number="R0012345",
    )

    back = receipt_cache.CachedInvoice(receipt_cache.invoice_to_data(invoice))

    assert back.invoice_date == datetime.date(2026, 3, 4)
    assert back.supplier_name == "Hetzner Online GmbH"
    assert back.total_amount == Decimal("44.30")
    assert back.vat_amount == Decimal("8.57")
    assert back.invoice_number == "R0012345"


def test_the_cents_are_not_rounded():
    """Summat kulkevat merkkijonoina: float pyöristäisi sentit."""
    invoice = FakeInvoice(total_amount=Decimal("0.38"), vat_amount=Decimal("0.07"))

    back = receipt_cache.CachedInvoice(receipt_cache.invoice_to_data(invoice))

    assert back.total_amount == Decimal("0.38")
    assert str(back.total_amount) == "0.38"


def test_an_empty_invoice_round_trips_as_empty():
    back = receipt_cache.CachedInvoice(receipt_cache.invoice_to_data(FakeInvoice()))

    assert back.invoice_date is None
    assert back.total_amount is None
    assert back.supplier_name is None


def test_a_corrupt_stored_value_does_not_raise():
    """Rikki mennyt rivi on tyhjä rivi, ei kaatuminen."""
    back = receipt_cache.CachedInvoice(
        {"invoice_date": "ei-paivays", "total_amount": "ei-summa"}
    )

    assert back.invoice_date is None
    assert back.total_amount is None


# -- levylle ja takaisin ----------------------------------------------------


def test_the_cache_round_trips_through_the_file(tmp_path):
    path = write(tmp_path)
    store = str(tmp_path / "valimuisti.json")
    entries = {}
    receipt_cache.put(entries, path, {"supplier_name": "Hetzner"})
    receipt_cache.save(entries, store)

    assert receipt_cache.get(receipt_cache.load(store), path) == {
        "supplier_name": "Hetzner"
    }


def test_a_broken_cache_file_reads_as_empty(tmp_path):
    store = tmp_path / "valimuisti.json"
    store.write_text("{ ei json", encoding="utf-8")

    assert receipt_cache.load(str(store)) == {}


def test_a_missing_cache_file_reads_as_empty(tmp_path):
    assert receipt_cache.load(str(tmp_path / "ei-ole.json")) == {}
