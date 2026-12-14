"""Kuitin kirjaaminen käyttöliittymästä.

Ruutu on se osa, jossa poiminnan arvaukset korjataan ennen kuin mitään
päätyy kirjanpitoon, joten testit ajavat oikean modaalin oikealla
Textualin pilotilla - eivät pelkkiä apufunktioita sen ympäriltä.
"""

import os
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from textual.app import App, ComposeResult
from textual.widgets import Input, Select, Static

import invoice_booking as ib
from app import BookReceiptModal
from models import IncomingInvoice

CONFIG = {
    "outgoing_rules": [
        {
            "keywords": ["Maventa"],
            "account": "8380 Taloushallintopalvelut",
            "vat_type": "standard",
        },
    ],
    "default_outgoing_account": "8560 Rahaliikenteen kulut",
    "vat_rates": {
        "before_2024_09_01": {"standard": 0.24, "none": 0.0},
        "after_2024_09_01": {"standard": 0.255, "none": 0.0},
    },
}

CHART = {"7660": "Atk-ohjelmistot, päivitykset ja ylläpito", "8380": "Taloushallintopalvelut"}


class Host(App):
    """Tyhjä sovellus, jonka päälle modaali avataan."""

    def compose(self) -> ComposeResult:
        yield Static()


@pytest.fixture(autouse=True)
def isolated_receipt_history(tmp_path, monkeypatch):
    """Ei oikeaa kirjanpitoa eikä kuittirekisteriä: testikuitti on oikea
    elokuun iCloud-kuitti (ML37/26), joka muuten estyisi kaksoiskirjauksena."""
    import receipt_ledger

    monkeypatch.setattr(receipt_ledger, "load_ledger_entries", lambda db_path=None: [])
    monkeypatch.setattr(receipt_ledger, "booked_path", lambda: str(tmp_path / "kuitit_kirjatut.json"))


def an_invoice(**kwargs):
    base = {
        "supplier_name": "Apple Distribution International Ltd",
        "invoice_number": "784172208729",
        "invoice_date": __import__("datetime").date(2026, 8, 6),
        "total_amount": Decimal("9.99"),
        "net_amount": Decimal("7.96"),
        "vat_amount": Decimal("2.03"),
        "vat_rate": Decimal("0.255"),
        "text_source": "text",
    }
    base.update(kwargs)
    return IncomingInvoice(**base)


def a_receipt_file(tmp_path):
    pdf = tmp_path / "kuitti.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    return str(pdf)


def a_journal(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    return str(journal)


async def open_modal(pilot, tmp_path, invoice=None, taken=()):
    modal = BookReceiptModal(
        a_receipt_file(tmp_path),
        invoice if invoice is not None else an_invoice(),
        CONFIG,
        "2026",
        a_journal(tmp_path),
        CHART,
        taken,
    )
    pilot.app.push_screen(modal)
    await pilot.pause()
    return modal


@pytest.mark.asyncio
async def test_the_read_fields_appear_as_they_were_read(tmp_path):
    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)

        assert modal.query_one("#f-date", Input).value == "06.08.2026"
        assert modal.query_one("#f-total", Input).value == "9,99"
        # Kanta on kentässä prosentteina, vaikka se kulkee osuutena.
        assert modal.query_one("#f-rate", Input).value == "25,5"


@pytest.mark.asyncio
async def test_the_proposal_uses_the_breakdown_read_from_the_invoice(tmp_path):
    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)

        rows = {r["Tili"][:4]: r for r in modal.proposal.rows}
        assert rows["1763"]["Debet €"] == Decimal("2.03")
        assert rows["2871"]["Kredit €"] == Decimal("9.99")
        assert modal.proposal.balances


@pytest.mark.asyncio
async def test_editing_the_total_rebuilds_the_proposal(tmp_path):
    """Rivien on näytettävä siltä, miltä ne kirjautuvat - ei siltä, miltä
    ne olisivat kirjautuneet ennen korjausta."""
    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)

        modal.query_one("#f-total", Input).value = "19,98"
        await pilot.pause()

        assert modal.proposal.total == Decimal("19.98")
        rows = {r["Tili"][:4]: r for r in modal.proposal.rows}
        assert rows["2871"]["Kredit €"] == Decimal("19.98")
        # Laskulta luettu erittely koski vanhaa summaa, joten se on hylättävä
        # eikä käytettävä sellaisenaan.
        assert rows["1763"]["Debet €"] == Decimal("4.06")


@pytest.mark.asyncio
async def test_the_shareholder_option_changes_both_the_creditor_and_the_series(tmp_path):
    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)
        assert modal.query_one("#f-tosite", Input).value == "OL1/26"

        modal.query_one("#f-liability", Select).value = "2941 Velat osakkaille"
        await pilot.pause()

        assert modal.query_one("#f-tosite", Input).value == "ML1/26"
        rows = {r["Tili"][:4]: r for r in modal.proposal.rows}
        assert rows["2941"]["Kredit €"] == Decimal("9.99")
        assert "2871" not in rows


@pytest.mark.asyncio
async def test_a_voucher_number_from_the_database_is_not_reused(tmp_path):
    """Jälleenrakennus generoi omat tositteensa, eivätkä ne näy päiväkirjassa.

    Ilman tätä päiväkirjaan kirjoitettu ML34/26 törmäisi generoituun.
    """
    async with Host().run_test() as pilot:
        modal = await open_modal(
            pilot, tmp_path, taken=("ML34/26", "ML35/26", "ML36/26")
        )
        modal.query_one("#f-liability", Select).value = "2941 Velat osakkaille"
        await pilot.pause()

        assert modal.query_one("#f-tosite", Input).value == "ML37/26"


@pytest.mark.asyncio
async def test_a_hand_written_voucher_number_is_kept(tmp_path):
    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)

        modal.query_one("#f-tosite", Input).value = "OL99/26"
        await pilot.pause()
        modal.query_one("#f-liability", Select).value = "2941 Velat osakkaille"
        await pilot.pause()

        assert modal.query_one("#f-tosite", Input).value == "OL99/26"


@pytest.mark.asyncio
async def test_the_expense_account_can_be_overridden_by_hand(tmp_path):
    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)

        modal.query_one("#f-account", Input).value = "7660"
        await pilot.pause()

        # Tili saa nimensä tilikartasta, kuten päiväkirjassa muutenkin.
        assert modal.proposal.rows[0]["Tili"] == (
            "7660 Atk-ohjelmistot, päivitykset ja ylläpito"
        )


@pytest.mark.asyncio
async def test_an_account_that_cannot_be_a_purchase_is_refused(tmp_path):
    """Velkatili veloituspuolella tuottaisi tositteen, joka ei tarkoita mitään."""
    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)

        modal.query_one("#f-account", Input).value = "2871"
        await pilot.pause()

        assert modal.proposal is None
        assert "ei kelpaa" in modal.preview_text


@pytest.mark.asyncio
async def test_booking_writes_the_journal_and_files_the_receipt(tmp_path, monkeypatch):
    import paths

    monkeypatch.setattr(paths, "vouchers_dir", lambda year: str(tmp_path / "tositteet"))

    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)
        journal_path = modal.journal_path

        modal.action_book()
        await pilot.pause()

        rows = ib.read_journal(journal_path)
        assert [r["Tosite"] for r in rows] == ["OL1/26"] * 3
        assert os.path.exists(tmp_path / "tositteet" / "OL1_26.pdf")


@pytest.mark.asyncio
async def test_the_same_receipt_is_not_booked_twice(tmp_path, monkeypatch):
    import paths

    monkeypatch.setattr(paths, "vouchers_dir", lambda year: str(tmp_path / "tositteet"))

    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)
        journal_path = modal.journal_path
        modal.action_book()
        await pilot.pause()

        again = BookReceiptModal(
            a_receipt_file(tmp_path), an_invoice(), CONFIG, "2026",
            journal_path, CHART, (),
        )
        pilot.app.push_screen(again)
        await pilot.pause()
        again.action_book()
        await pilot.pause()

        assert len(ib.read_journal(journal_path)) == 3


@pytest.mark.asyncio
async def test_a_certain_ledger_match_blocks_until_confirmed(tmp_path, monkeypatch):
    import paths
    import receipt_ledger
    from app import ConfirmSendModal

    monkeypatch.setattr(paths, "vouchers_dir", lambda year: str(tmp_path / "tositteet"))
    monkeypatch.setattr(receipt_ledger, "find_ledger_matches", lambda *a, **k: ["ML37/26"])

    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)
        assert modal.duplicate_of == ["ML37/26"]
        modal.action_book()
        await pilot.pause()
        assert ib.read_journal(modal.journal_path) == []
        assert isinstance(pilot.app.screen, ConfirmSendModal)

        pilot.app.screen.dismiss(True)  # "Kirjaa silti"
        await pilot.pause()
        assert len(ib.read_journal(modal.journal_path)) == 3


@pytest.mark.asyncio
async def test_booking_registers_the_receipt_for_later_copies(tmp_path, monkeypatch):
    import paths
    import receipt_ledger

    monkeypatch.setattr(paths, "vouchers_dir", lambda year: str(tmp_path / "tositteet"))

    async with Host().run_test() as pilot:
        modal = await open_modal(pilot, tmp_path)
        modal.action_book()
        await pilot.pause()

    records = receipt_ledger.load_booked()
    assert [r["tosite"] for r in records] == ["OL1/26"]
    assert records[0]["summa"] == "9.99"
