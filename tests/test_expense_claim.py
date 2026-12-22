"""Kululasku: lomakkeesta PDF-tosite ja kirjausikkuna valmiiksi 2941:lle."""

import datetime as dt
import os
from decimal import Decimal

import pytest
from pypdf import PdfReader, PdfWriter
from textual.app import App, ComposeResult
from textual.widgets import Input, Select, Static

import expense_claim as ec


def a_claim(**kwargs):
    base = {
        "day": dt.date(2026, 12, 15),
        "seller": "Matti Myyjä (Tori.fi)",
        "description": "Käytetty kannettava & laturi <ThinkPad>",
        "amount": Decimal("75.00"),
        "claimant": "Osakas",
        "company": "Yhtiö Oy",
    }
    base.update(kwargs)
    return ec.ExpenseClaim(**base)


def _png(path):
    from PIL import Image

    Image.new("RGB", (40, 20), "white").save(path)
    return str(path)


def _pdf(path):
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    with open(path, "wb") as f:
        w.write(f)
    return str(path)


def test_pdf_has_the_details_and_attachments_as_pages(tmp_path):
    claim = a_claim(attachments=[_png(tmp_path / "ilmoitus.png"), _pdf(tmp_path / "viestit.pdf")])
    path = ec.build_pdf(ec.target_path(str(tmp_path), claim), claim)

    reader = PdfReader(path)
    assert len(reader.pages) == 3  # tosite, kuva, PDF-liite
    text = reader.pages[0].extract_text()
    for expected in ("Kululasku", "15.12.2026", "Matti Myyjä", "<ThinkPad>", "75,00 €", "Käteinen", "7690", "2941"):
        assert expected in text
    assert os.path.basename(path) == "2026-12-15_kululasku_matti_myyjä_tori_fi.pdf"


def test_target_path_does_not_overwrite(tmp_path):
    claim = a_claim()
    first = ec.target_path(str(tmp_path), claim)
    open(first, "wb").close()
    assert ec.target_path(str(tmp_path), claim) == first[:-4] + "_2.pdf"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"seller": " "}, "Myyjä"),
        ({"description": ""}, "mitä ostettiin"),
        ({"amount": Decimal(0)}, "suurempi"),
        ({"attachments": ["/ei/ole.png"]}, "Liitettä ei löydy"),
    ],
)
def test_invalid_claims_are_refused(kwargs, message):
    with pytest.raises(ec.ExpenseClaimError, match=message):
        a_claim(**kwargs).validate()


def test_dragged_paths_with_escaped_spaces(tmp_path):
    assert ec.parse_attachments(r"/a/kuva\ 1.png; '/b/c d.pdf'") == ["/a/kuva 1.png", "/b/c d.pdf"]
    assert ec.parse_attachments("  ") == []


def test_invoice_for_booking_window():
    inv = ec.to_invoice(a_claim(vat_rate=Decimal("0.255"), amount=Decimal("125.50")), "/x.pdf")
    assert inv.suggested_credit_account == 2941
    assert inv.vat_amount == Decimal("25.50") and inv.net_amount == Decimal("100.00")
    assert ec.to_invoice(a_claim(), "/x.pdf").vat_amount == Decimal("0.00")


class Host(App):
    def compose(self) -> ComposeResult:
        yield Static()


@pytest.mark.asyncio
async def test_form_returns_a_claim():
    from app import ExpenseClaimModal

    results = []
    async with Host().run_test() as pilot:
        pilot.app.push_screen(ExpenseClaimModal("Osakas", "Yhtiö Oy"), results.append)
        await pilot.pause()
        modal = pilot.app.screen
        modal.query_one("#expense-seller", Input).value = "Matti"
        modal.query_one("#expense-description", Input).value = "Käytetty kannettava"
        modal.query_one("#expense-amount", Input).value = "75,00"
        modal.action_create()
        await pilot.pause()
    claim = results[0]
    assert (claim.seller, claim.amount, claim.vat_rate, claim.account) == ("Matti", Decimal("75.00"), 0, "7690")
    assert claim.claimant == "Osakas"


@pytest.mark.asyncio
async def test_form_shows_error_without_amount():
    from app import ExpenseClaimModal

    async with Host().run_test() as pilot:
        pilot.app.push_screen(ExpenseClaimModal())
        await pilot.pause()
        modal = pilot.app.screen
        modal.query_one("#expense-seller", Input).value = "Matti"
        modal.query_one("#expense-description", Input).value = "Kone"
        modal.action_create()
        await pilot.pause()
        assert "summa" in str(modal.query_one("#expense-status", Static).render()).lower()
        assert pilot.app.screen is modal


@pytest.mark.asyncio
async def test_booking_window_defaults_to_owner_payable_and_given_account(tmp_path, monkeypatch):
    import receipt_ledger
    from app import BookReceiptModal

    monkeypatch.setattr(receipt_ledger, "load_ledger_entries", lambda db_path=None: [])
    monkeypatch.setattr(receipt_ledger, "booked_path", lambda: str(tmp_path / "kuitit_kirjatut.json"))
    claim = a_claim()
    pdf = ec.build_pdf(str(tmp_path / "k.pdf"), claim)
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    config = {
        "default_outgoing_account": "8560 Rahaliikenteen kulut",
        "vat_rates": {"after_2024_09_01": {"standard": 0.255, "none": 0.0}},
    }
    async with Host().run_test() as pilot:
        modal = BookReceiptModal(
            pdf, ec.to_invoice(claim, pdf), config, "2026", str(journal),
            {"7690": "Atk-laitteiden pienhankinnat"}, expense_account="7690",
        )
        pilot.app.push_screen(modal)
        await pilot.pause()
        assert modal.query_one("#f-liability", Select).value == "2941 Velat osakkaille"
        assert modal.query_one("#f-account", Input).value == "7690"
        assert modal.query_one("#f-tosite", Input).value.startswith("ML")
        rows = {r["Tili"][:4]: r for r in modal.proposal.rows}
        assert rows["7690"]["Debet €"] == Decimal("75.00")
        assert rows["2941"]["Kredit €"] == Decimal("75.00")
        assert "1763" not in rows


def test_palette_lists_app_actions_once(monkeypatch):
    from textual.app import App as TextualApp

    from app import BookkeepingApp

    monkeypatch.setattr(TextualApp, "get_system_commands", lambda self, screen: iter(()))
    titles = [c.title for c in BookkeepingApp().get_system_commands(None)]
    assert "Uusi kululasku" in titles and "Kulukorvaukset" in titles
    assert titles.count("Saapuneet kuitit") == 1


def test_claim_is_read_back_from_its_pdf(tmp_path):
    """Listasta myöhemmin avattu kululasku saa lomakkeen tiedot, ei arvauksia."""
    claim = a_claim(vat_rate=Decimal("0.255"), amount=Decimal("125.50"), account="7680")
    path = ec.build_pdf(ec.target_path(str(tmp_path), claim), claim)
    inv, account = ec.read_back(path)
    assert (inv.supplier_name, inv.invoice_date, inv.total_amount) == ("Matti Myyjä (Tori.fi)", claim.day, Decimal("125.50"))
    assert inv.vat_rate == Decimal("0.255") and inv.vat_amount == Decimal("25.50")
    assert (inv.suggested_credit_account, account) == (2941, "7680")


def test_other_pdfs_are_not_claims(tmp_path):
    assert ec.read_back(_pdf(tmp_path / "2026-12-16_kululasku_x.pdf")) is None
    assert ec.read_back(_pdf(tmp_path / "kuitti.pdf")) is None


def test_voucher_text_says_what_was_bought():
    import invoice_booking as ib

    inv = ec.to_invoice(a_claim(seller="Rasmus", description="Asus Chromebook"), "/x.pdf")
    assert ib._selite(inv) == "Rasmus - Asus Chromebook (kululasku)"
    assert ib._selite(inv.model_copy(update={"description": None})) == "Rasmus"
