import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from models import Pankkitapahtuma

MINIMAL_FINVOICE = """<?xml version="1.0" encoding="UTF-8"?>
<Finvoice Version="3.0">
  <SellerPartyDetails>
    <SellerOrganisationName>{seller}</SellerOrganisationName>
  </SellerPartyDetails>
  <InvoiceDetails>
    <InvoiceNumber>{inv_num}</InvoiceNumber>
    <InvoiceDate Format="CCYYMMDD">{inv_date}</InvoiceDate>
    <InvoiceTotalVatIncludedAmount AmountCurrencyIdentifier="EUR">{total}</InvoiceTotalVatIncludedAmount>
    <PaymentTermsDetails>
      <InvoiceDueDate Format="CCYYMMDD">{due_date}</InvoiceDueDate>
    </PaymentTermsDetails>
  </InvoiceDetails>
  <EpiDetails>
    <EpiPartyDetails>
      <EpiBeneficiaryPartyDetails>
        <EpiAccountID IdentificationSchemeName="IBAN">{iban}</EpiAccountID>
      </EpiBeneficiaryPartyDetails>
    </EpiPartyDetails>
    <EpiPaymentInstructionDetails>
      <EpiRemittanceInfoIdentifier IdentificationSchemeName="SPY">{ref}</EpiRemittanceInfoIdentifier>
      <EpiInstructedAmount AmountCurrencyIdentifier="EUR">{total}</EpiInstructedAmount>
    </EpiPaymentInstructionDetails>
  </EpiDetails>
</Finvoice>
"""


def test_find_unpaid_purchase_invoices_uses_real_reference_and_sorts(tmp_path):
    from dashboard import find_unpaid_purchase_invoices

    verkkolaskut = tmp_path / "tositteet" / "verkkolaskut"
    verkkolaskut.mkdir(parents=True)

    # 1. Overdue unpaid invoice
    (verkkolaskut / "101_Varma.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Varma",
            inv_num="101",
            inv_date="20261101",
            due_date="20261125",
            total="203.38",
            iban="FI1721853800011006",
            ref="230552875882124",
        ),
        encoding="utf-8",
    )
    # 2. Due soon unpaid invoice
    (verkkolaskut / "102_Inexchange.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Inexchange Oy",
            inv_num="102",
            inv_date="20261130",
            due_date="20261205",
            total="5.27",
            iban="FI8380000710184188",
            ref="765090537970",
        ),
        encoding="utf-8",
    )
    # 3. Paid via real Pankkitapahtuma.reference (not in description!)
    (verkkolaskut / "103_DNA.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="DNA Oyj",
            inv_num="103",
            inv_date="20261101",
            due_date="20261118",
            total="19.99",
            iban="FI0000000000000000",
            ref="12614281145040907072",
        ),
        encoding="utf-8",
    )
    # 4. Credit note (negative amount) should not appear as payable
    (verkkolaskut / "104_Credit.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Hyvittäjä Oy",
            inv_num="104",
            inv_date="20261110",
            due_date="20261120",
            total="-50.00",
            iban="FI0000000000000000",
            ref="999999",
        ),
        encoding="utf-8",
    )

    wise_txs = [
        Pankkitapahtuma(
            id="TX1",
            date=date(2026, 11, 18),
            amount=Decimal("-19.99"),
            currency="EUR",
            description="Transfer",
            payee_name="DNA Oyj",
            reference="12614281145040907072",
        )
    ]

    unpaid = find_unpaid_purchase_invoices(
        str(tmp_path), wise_txs, today=date(2026, 12, 2)
    )
    assert len(unpaid) == 2
    assert unpaid[0]["supplier"] == "Varma"
    assert unpaid[0]["status"] == "MYÖHÄSSÄ"
    assert unpaid[1]["supplier"] == "Inexchange Oy"
    assert unpaid[1]["status"] == "ERÄÄNTYY PIAN"


def test_matching_rules_one_tx_per_invoice_dates_currency_and_short_ref(tmp_path):
    from dashboard import find_unpaid_purchase_invoices

    verkkolaskut = tmp_path / "tositteet" / "verkkolaskut"
    verkkolaskut.mkdir(parents=True)

    # Two identical-amount invoices from same supplier; only 1 payment -> 1 remains unpaid
    for idx in (1, 2):
        (verkkolaskut / f"20{idx}_A.xml").write_text(
            MINIMAL_FINVOICE.format(
                seller="Oy Acme Ab",
                inv_num=f"20{idx}",
                inv_date="20261110",
                due_date="20261120",
                total="24.80",
                iban="FI11",
                ref=f"10000000{idx}",
            ),
            encoding="utf-8",
        )
    # Short reference "1" must not match description "TX1" and payment before invoice_date must not match
    (verkkolaskut / "203_B.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Suomen Testi Oy",
            inv_num="203",
            inv_date="20261115",
            due_date="20261125",
            total="10.00",
            iban="FI22",
            ref="1",
        ),
        encoding="utf-8",
    )
    # USD payment converted via amount_eur settles EUR invoice
    (verkkolaskut / "204_USD.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="CloudVendor",
            inv_num="204",
            inv_date="20261110",
            due_date="20261120",
            total="50.00",
            iban="FI33",
            ref="555666777",
        ),
        encoding="utf-8",
    )

    wise_txs = [
        # Settles only one of the two 24.80 invoices
        Pankkitapahtuma(
            id="T1",
            date=date(2026, 11, 15),
            amount=Decimal("-24.80"),
            currency="EUR",
            description="Payment",
            payee_name="Oy Acme Ab",
            reference="100000001",
        ),
        # Earlier date than invoice_date 2026-11-15 -> must NOT settle 203_B
        Pankkitapahtuma(
            id="T2",
            date=date(2026, 11, 1),
            amount=Decimal("-10.00"),
            currency="EUR",
            description="TX1 Suomen Testi",
            payee_name="Suomen Testi Oy",
        ),
        # Unrelated tx with "1" in description and different payee
        Pankkitapahtuma(
            id="T3",
            date=date(2026, 11, 20),
            amount=Decimal("-10.00"),
            currency="EUR",
            description="Order 1",
            payee_name="Other Vendor",
        ),
        # USD transaction with amount_eur == -50.00
        Pankkitapahtuma(
            id="T4",
            date=date(2026, 11, 12),
            amount=Decimal("-55.00"),
            currency="USD",
            amount_eur=Decimal("-50.00"),
            description="Card",
            payee_name="CloudVendor",
        ),
    ]

    unpaid = find_unpaid_purchase_invoices(
        str(tmp_path), wise_txs, today=date(2026, 12, 2)
    )
    nums = [u["invoice_number"] for u in unpaid]
    assert nums == ["202", "203"]


def test_find_unpaid_sales_invoices_filters_paid_and_non_dict_json(tmp_path):
    from dashboard import find_unpaid_sales_invoices

    sales_dir = tmp_path / "tositteet" / "myyntilaskut"
    sales_dir.mkdir(parents=True)

    (sales_dir / "broken.json").write_text("[]", encoding="utf-8")
    (sales_dir / "2026001_Demos.json").write_text(
        json.dumps(
            {
                "invoice_number": "2026001",
                "invoice_date": "2026-11-16",
                "due_date": "2026-11-30",
                "buyer": "Demos Helsinki Oy",
                "total": "627.50",
                "reference_number": "20260011",
            }
        ),
        encoding="utf-8",
    )
    (sales_dir / "2026002_Asiakas.json").write_text(
        json.dumps(
            {
                "invoice_number": "2026002",
                "invoice_date": "2026-11-20",
                "due_date": "2026-12-01",
                "buyer": "Testi [bold]Oy[/bold]",
                "total": "125.50",
                "reference_number": "20260024",
            }
        ),
        encoding="utf-8",
    )

    wise_txs = [
        Pankkitapahtuma(
            id="TX2",
            date=date(2026, 12, 1),
            amount=Decimal("627.50"),
            currency="EUR",
            description="Deposit",
            reference="20260011",
        )
    ]

    unpaid = find_unpaid_sales_invoices(
        str(tmp_path), wise_txs, today=date(2026, 12, 2)
    )
    assert len(unpaid) == 1
    assert unpaid[0]["buyer"] == "Testi [bold]Oy[/bold]"
    assert unpaid[0]["status"] == "MYÖHÄSSÄ"


def test_build_home_overview_totals():
    from dashboard import build_home_overview

    overview = build_home_overview(
        ledger_balance_1910=Decimal("1663.25"),
        unpaid_purchases=[
            {"amount": Decimal("203.38"), "status": "MYÖHÄSSÄ"},
            {"amount": Decimal("5.27"), "status": "ERÄÄNTYY PIAN"},
        ],
        unpaid_sales=[{"amount": Decimal("125.50"), "status": "AVOIN"}],
    )
    assert overview["ledger_balance_1910"] == Decimal("1663.25")
    assert overview["unpaid_purchase_count"] == 2
    assert overview["unpaid_purchase_total"] == Decimal("208.65")
    assert overview["overdue_purchase_count"] == 1
    assert overview["unpaid_sales_count"] == 1
    assert overview["unpaid_sales_total"] == Decimal("125.50")


def test_app_refresh_home_dashboard_escapes_markup_and_copy_uses_comma(tmp_path):
    import app

    v_dir = tmp_path / "tositteet" / "verkkolaskut"
    v_dir.mkdir(parents=True)
    (v_dir / "1_Markup.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Vendor [/foo]",
            inv_num="1",
            inv_date="20261101",
            due_date="20261110",
            total="203.38",
            iban="FI17",
            ref="123456",
        ),
        encoding="utf-8",
    )

    added_rows = []
    copied = []
    notified = []

    class FakeTable:
        cursor_row = 0

        def clear(self, columns=True):
            pass

        def add_columns(self, *cols):
            pass

        def add_row(self, *cols, **kwargs):
            added_rows.append(cols)

    fake_static = SimpleNamespace(updated=[])
    fake_static.update = lambda txt: fake_static.updated.append(txt)
    fake_table = FakeTable()

    cards = {}

    def query_one(sel, cls=None):
        if sel.startswith("#home-card"):
            card = SimpleNamespace()
            card.update = lambda txt: cards.__setitem__(sel, txt)
            return card
        if sel in ("#home_overview_text",):
            return fake_static
        if sel in ("#home-sales-empty", "#home-sales-toolbar", "#home-purchases-empty",
                   "#home-purchases-toolbar", "#home-purchases"):
            return SimpleNamespace(display=True)
        return fake_table

    fake_app = SimpleNamespace(
        query_one=query_one,
        copy_to_clipboard=lambda txt: copied.append(txt),
        notify=lambda msg, **kw: notified.append(msg),
    )
    fake_app._update_home_cards = lambda *a: app.BookkeepingApp._update_home_cards(fake_app, *a)
    fake_app.refresh_sales_invoices = lambda: None
    fake_app._update_home_taxes = lambda: None
    fake_app._update_home_wise_drafts = lambda: None
    fake_app._update_home_reimbursements = lambda: None
    fake_app._update_home_jars = lambda: None
    fake_app._update_home_cashflow = lambda *a: None
    fake_app.refresh_purchase_invoices = lambda *a: None
    fake_app.call_after_refresh = lambda *a, **k: None

    app.BookkeepingApp.refresh_home_dashboard(fake_app, str(tmp_path), [], Decimal("100.00"))
    assert any(r"Vendor \[/foo]" in str(col) for row in added_rows for col in row)
    assert not fake_static.updated or "epäonnistui" not in fake_static.updated[0]
    assert "100,00 €" in cards["#home-card-cash"]
    assert "203,38 €" in cards["#home-card-payables"] and "myöhässä" in cards["#home-card-payables"]

    app.BookkeepingApp.on_copy_payment(fake_app)
    assert len(copied) == 1
    assert "Summa: 203,38 EUR" in copied[0]


def test_koe_a_two_pass_prevents_greedy_name_steal(tmp_path):
    """Koe A: kaksi saman toimittajan 100 € laskua; viitteellinen maksu kuittaa viitteellisen laskun."""
    from dashboard import find_unpaid_purchase_invoices

    v_dir = tmp_path / "tositteet" / "verkkolaskut"
    v_dir.mkdir(parents=True)
    (v_dir / "a.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Alpha Consulting Oy",
            inv_num="1",
            inv_date="20261101",
            due_date="20261120",
            total="100.00",
            iban="FI11",
            ref="",
        ),
        encoding="utf-8",
    )
    (v_dir / "b.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Alpha Consulting Oy",
            inv_num="2",
            inv_date="20261101",
            due_date="20261120",
            total="100.00",
            iban="FI11",
            ref="1234561",
        ),
        encoding="utf-8",
    )
    txs = [
        Pankkitapahtuma(
            id="TXA",
            date=date(2026, 11, 10),
            amount=Decimal("-100.00"),
            currency="EUR",
            description="Maksu",
            payee_name="Alpha Consulting Oy",
            reference="1234561",
        )
    ]
    unpaid = find_unpaid_purchase_invoices(str(tmp_path), txs, today=date(2026, 12, 2))
    assert [u["invoice_number"] for u in unpaid] == ["1"]


def test_koe_b_missing_amount_not_dropped_and_non_eur_not_auto_matched(tmp_path):
    """Koe B: puuttuva/n/a summa näkyy 'SUMMA PUUTTUU', eikä USD-lasku kuittaannu EUR-maksulla."""
    from dashboard import (
        build_home_overview,
        find_unpaid_purchase_invoices,
        find_unpaid_sales_invoices,
    )

    v_dir = tmp_path / "tositteet" / "verkkolaskut"
    v_dir.mkdir(parents=True)
    (v_dir / "na.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Puuttuva Oy",
            inv_num="10",
            inv_date="20261101",
            due_date="20261120",
            total="n/a",
            iban="FI11",
            ref="999888",
        ),
        encoding="utf-8",
    )
    (v_dir / "usd.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="US Vendor",
            inv_num="11",
            inv_date="20261101",
            due_date="20261120",
            total="100.00",
            iban="US11",
            ref="777666",
        ).replace('AmountCurrencyIdentifier="EUR"', 'AmountCurrencyIdentifier="USD"'),
        encoding="utf-8",
    )

    s_dir = tmp_path / "tositteet" / "myyntilaskut"
    s_dir.mkdir(parents=True)
    (s_dir / "bad_total.json").write_text(
        json.dumps({"invoice_number": "S1", "buyer": "Ostaja", "total": "n/a"}),
        encoding="utf-8",
    )

    txs = [
        Pankkitapahtuma(
            id="TX_EUR",
            date=date(2026, 11, 10),
            amount=Decimal("-100.00"),
            currency="EUR",
            description="US Vendor",
            reference="777666",
        )
    ]
    unpaid_p = find_unpaid_purchase_invoices(str(tmp_path), txs, today=date(2026, 12, 2))
    unpaid_s = find_unpaid_sales_invoices(str(tmp_path), txs, today=date(2026, 12, 2))
    assert len(unpaid_p) == 2
    na_inv = next(x for x in unpaid_p if x["invoice_number"] == "10")
    assert na_inv["amount_missing"] is True
    assert na_inv["status"] == "SUMMA PUUTTUU"
    assert any(x["invoice_number"] == "11" and x["currency"] == "USD" for x in unpaid_p)
    assert len(unpaid_s) == 1
    assert unpaid_s[0]["status"] == "SUMMA PUUTTUU"

    ov = build_home_overview(Decimal(0), unpaid_p, unpaid_s)
    assert ov["missing_amount_count"] == 2
    assert ov["unpaid_purchase_total"] == Decimal(0)
    assert ov["other_currency_count"] == 1


def test_koe_c_word_boundary_prevents_substring_match_and_diff_refs(tmp_path):
    """Koe C: 'Bar Oy' ei osu 'Barcelona hotel'iin, ja eri viitteet kuittaavat oikean laskun."""
    from dashboard import find_unpaid_purchase_invoices

    v_dir = tmp_path / "tositteet" / "verkkolaskut"
    v_dir.mkdir(parents=True)
    (v_dir / "bar.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Bar Oy",
            inv_num="20",
            inv_date="20261101",
            due_date="20261120",
            total="50.00",
            iban="FI11",
            ref="111111",
        ),
        encoding="utf-8",
    )
    (v_dir / "same1.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Sama Toimittaja Oy",
            inv_num="21",
            inv_date="20261101",
            due_date="20261120",
            total="30.00",
            iban="FI11",
            ref="222222",
        ),
        encoding="utf-8",
    )
    (v_dir / "same2.xml").write_text(
        MINIMAL_FINVOICE.format(
            seller="Sama Toimittaja Oy",
            inv_num="22",
            inv_date="20261101",
            due_date="20261120",
            total="30.00",
            iban="FI11",
            ref="333333",
        ),
        encoding="utf-8",
    )
    txs = [
        Pankkitapahtuma(
            id="TXC",
            date=date(2026, 11, 10),
            amount=Decimal("-50.00"),
            currency="EUR",
            description="Barcelona hotel",
        ),
        Pankkitapahtuma(
            id="TXD",
            date=date(2026, 11, 10),
            amount=Decimal("-30.00"),
            currency="EUR",
            description="Maksu",
            payee_name="Sama Toimittaja Oy",
            reference="333333",
        ),
    ]
    unpaid = find_unpaid_purchase_invoices(str(tmp_path), txs, today=date(2026, 12, 2))
    assert [u["invoice_number"] for u in unpaid] == ["20", "21"]


def test_matching_is_independent_of_transaction_order(tmp_path):
    from dashboard import find_unpaid_purchase_invoices

    v_dir = tmp_path / "tositteet" / "verkkolaskut"
    v_dir.mkdir(parents=True)
    for num, inv_d, due_d in [("1", "20260101", "20260115"), ("2", "20261201", "20261215")]:
        (v_dir / f"inv_{num}.xml").write_text(
            MINIMAL_FINVOICE.format(
                seller="Toistuva Palvelu Oy",
                inv_num=num,
                inv_date=inv_d,
                due_date=due_d,
                total="49.90",
                iban="FI11",
                ref="",
            ),
            encoding="utf-8",
        )
    jan_tx = Pankkitapahtuma(
        id="TX-JAN",
        date=date(2026, 1, 5),
        amount=Decimal("-49.90"),
        currency="EUR",
        description="Toistuva Palvelu Oy",
    )
    dec_tx = Pankkitapahtuma(
        id="TX-DEC",
        date=date(2026, 12, 5),
        amount=Decimal("-49.90"),
        currency="EUR",
        description="Toistuva Palvelu Oy",
    )
    assert find_unpaid_purchase_invoices(str(tmp_path), [jan_tx, dec_tx], today=date(2026, 12, 10)) == []
    assert find_unpaid_purchase_invoices(str(tmp_path), [dec_tx, jan_tx], today=date(2026, 12, 10)) == []


def test_copy_payment_uses_currency_and_refuses_missing_amount():
    import app as app_module

    copied = []
    notices = []
    fake_table = SimpleNamespace(cursor_row=0)
    fake = SimpleNamespace(
        _home_unpaid_purchases=[
            {
                "supplier": "US Vendor",
                "iban": "US123",
                "reference": "999",
                "amount": Decimal("100.00"),
                "currency": "USD",
                "amount_missing": False,
            },
            {
                "supplier": "Missing Vendor",
                "iban": "FI11",
                "reference": "888",
                "amount": Decimal("0.00"),
                "currency": "EUR",
                "amount_missing": True,
            },
        ],
        query_one=lambda *a, **kw: fake_table,
        copy_to_clipboard=copied.append,
        notify=lambda msg, **kw: notices.append(msg),
    )

    app_module.BookkeepingApp.on_copy_payment(fake)
    assert len(copied) == 1
    assert "Summa: 100,00 USD" in copied[0]

    fake_table.cursor_row = 1
    app_module.BookkeepingApp.on_copy_payment(fake)
    assert len(copied) == 1
    assert "Summa puuttuu" in notices[-1]


def test_build_home_overview_sums_only_eur_and_counts_other_currencies():
    from dashboard import build_home_overview

    purchases = [
        {"amount": Decimal("50.00"), "currency": "EUR", "status": "AVOIN", "amount_missing": False},
        {"amount": Decimal("100.00"), "currency": "USD", "status": "AVOIN", "amount_missing": False},
    ]
    sales = [
        {"amount": Decimal("25.00"), "currency": "EUR", "status": "AVOIN", "amount_missing": False},
        {"amount": Decimal("0.00"), "currency": "EUR", "status": "SUMMA PUUTTUU", "amount_missing": True},
    ]
    ov = build_home_overview(Decimal("1000.00"), purchases, sales)
    assert ov["unpaid_purchase_total"] == Decimal("50.00")
    assert ov["unpaid_sales_total"] == Decimal("25.00")
    assert ov["other_currency_count"] == 1


WISE_HEADER = (
    '"TransferWise ID",Date,"Date Time",Amount,Currency,Description,"Payment Reference",'
    '"Running Balance","Exchange From","Exchange To","Exchange Rate","Payer Name",'
    '"Payee Name","Payee Account Number",Merchant,"Card Last Four Digits",'
    '"Card Holder Full Name",Attachment,Note,"Total fees","Exchange To Amount",'
    '"Transaction Type","Transaction Details Type"\n'
)


def _write_purchase(year_dir, name, seller, inv_date, due, total, ref):
    v_dir = year_dir / "tositteet" / "verkkolaskut"
    v_dir.mkdir(parents=True, exist_ok=True)
    (v_dir / name).write_text(
        MINIMAL_FINVOICE.format(
            seller=seller, inv_num=name.split(".")[0], inv_date=inv_date,
            due_date=due, total=total, iban="FI17", ref=ref,
        ),
        encoding="utf-8",
    )


def test_previous_year_unpaid_invoice_carries_over(tmp_path):
    """Joulukuun maksamaton lasku näkyy uuden vuoden Etusivulla."""
    from dashboard import find_unpaid_purchase_invoices

    _write_purchase(tmp_path / "2025", "dec.xml", "Vuokranantaja", "20251215", "20260110", "500.00", "11112")
    (tmp_path / "2026").mkdir()

    unpaid = find_unpaid_purchase_invoices(str(tmp_path / "2026"), [], today=date(2026, 1, 5))
    assert [u["invoice_number"] for u in unpaid] == ["dec"]
    assert unpaid[0]["source_dir"] == str(tmp_path / "2025")

    assert find_unpaid_purchase_invoices(
        str(tmp_path / "2026"), [], today=date(2026, 1, 5), include_previous_year=False
    ) == []


def test_payment_in_next_year_statement_clears_invoice(tmp_path):
    """Tammikuussa maksettu joulukuun lasku ei jää vanhan vuoden näkymään."""
    from dashboard import find_unpaid_purchase_invoices, load_adjacent_bank_txs

    _write_purchase(tmp_path / "2025", "dec.xml", "Vuokranantaja", "20251215", "20260110", "500.00", "11112")
    stmt_dir = tmp_path / "2026" / "tiliotteet" / "ajantasaiset"
    stmt_dir.mkdir(parents=True)
    (stmt_dir / "statement_123_EUR_2026-01-01_2026-01-31.csv").write_text(
        WISE_HEADER
        + 'TRANSFER-1,08-01-2026,"08-01-2026 10:00:00.000",-500.00,EUR,"Sent money",11112,'
        '0.00,,,,,Vuokranantaja,,,,,,,0.00,,DEBIT,TRANSFER\n',
        encoding="utf-8",
    )

    adjacent = load_adjacent_bank_txs(str(tmp_path / "2025"))
    assert len(adjacent) == 1 and adjacent[0].amount_eur == Decimal("-500.00")
    assert find_unpaid_purchase_invoices(str(tmp_path / "2025"), adjacent, today=date(2026, 2, 1)) == []


def test_paid_mark_hides_invoice_and_can_be_removed(tmp_path):
    from dashboard import (
        PAID_MARKS_FILE,
        find_unpaid_purchase_invoices,
        find_unpaid_sales_invoices,
        load_paid_marks,
        set_paid_mark,
    )

    year = tmp_path / "2026"
    _write_purchase(year, "a.xml", "Toimittaja", "20261101", "20261130", "80.00", "")
    s_dir = year / "tositteet" / "myyntilaskut"
    s_dir.mkdir(parents=True)
    (s_dir / "1.json").write_text(
        json.dumps({"invoice_number": "1", "buyer": "Asiakas", "total": "100", "due_date": "2026-11-30"}),
        encoding="utf-8",
    )

    set_paid_mark(str(year), "osto", "a.xml", today=date(2026, 12, 4))
    set_paid_mark(str(year), "myynti", "1.json", today=date(2026, 12, 4))
    assert load_paid_marks(str(year))["osto"] == {"a.xml": "2026-12-04"}
    assert find_unpaid_purchase_invoices(str(year), [], today=date(2026, 12, 4)) == []
    assert find_unpaid_sales_invoices(str(year), [], today=date(2026, 12, 4)) == []

    set_paid_mark(str(year), "osto", "a.xml", paid=False)
    assert len(find_unpaid_purchase_invoices(str(year), [], today=date(2026, 12, 4))) == 1

    (year / PAID_MARKS_FILE).write_text("[]", encoding="utf-8")
    import pytest

    with pytest.raises(TypeError):
        load_paid_marks(str(year))


def test_app_mark_paid_button_writes_mark_and_refreshes(tmp_path):
    import app
    from dashboard import load_paid_marks

    year = tmp_path / "2026"
    _write_purchase(year, "a.xml", "Toimittaja", "20261101", "20261130", "80.00", "")
    refreshed = []
    notified = []
    fake_app = SimpleNamespace(
        _home_unpaid_purchases=[
            {"source_dir": str(year), "kind": "osto", "file": "a.xml",
             "supplier": "Toimittaja", "invoice_number": "a"}
        ],
        _home_refresh_args=(str(year), [], Decimal(0)),
        query_one=lambda sel, cls=None: SimpleNamespace(cursor_row=0),
        notify=lambda msg, **kw: notified.append(msg),
        refresh_home_dashboard=lambda *a: refreshed.append(a),
    )
    app.BookkeepingApp._mark_home_invoice_paid(
        fake_app, "#home_unpaid_purchases_table", "_home_unpaid_purchases", "supplier"
    )
    assert "a.xml" in load_paid_marks(str(year))["osto"]
    assert refreshed and "Merkitty maksetuksi" in notified[0]


def test_credit_note_with_same_reference_cancels_invoice(tmp_path):
    """Hyvityslasku samalla viitteellä kumoaa laskun (If 129,99 €)."""
    from dashboard import find_unpaid_purchase_invoices

    _write_purchase(tmp_path / "2026", "inv.xml", "If", "20251122", "20260102", "129.99", "81019440049")
    _write_purchase(tmp_path / "2026", "credit.xml", "If", "20251124", "20260102", "-129.99", "81019440049")
    _write_purchase(tmp_path / "2026", "other.xml", "If", "20251201", "20260102", "129.99", "81019440049")

    unpaid = find_unpaid_purchase_invoices(str(tmp_path / "2026"), [], today=date(2026, 1, 5))
    # Yksi hyvitys kumoaa yhden laskun, ei molempia samansuuruisia.
    assert [u["invoice_number"] for u in unpaid] == ["other"]


def test_reference_payment_with_adjusted_amount_clears_invoice(tmp_path):
    """Varma: 610,15 € laskutettu, 257,66 € maksettu viitteellä eräpäivänä."""
    from dashboard import find_unpaid_purchase_invoices

    _write_purchase(tmp_path / "2026", "may.xml", "Varma", "20260504", "20260520", "610.15", "230552875882124")
    _write_purchase(tmp_path / "2026", "dec.xml", "Varma", "20261201", "20261220", "203.38", "230552875882124")
    tx = Pankkitapahtuma(
        id="t1", date=date(2026, 5, 20), amount=Decimal("-257.66"), currency="EUR",
        description="Sent money to Varma", reference="23055 28758 82124",
        payee_name="Varma",
    )
    unpaid = find_unpaid_purchase_invoices(str(tmp_path / "2026"), [tx], today=date(2026, 12, 4))
    # Joulukuun laskun aikaikkuna ei kata toukokuun maksua.
    assert [u["invoice_number"] for u in unpaid] == ["dec"]


def test_sales_tab_shows_paid_when_payment_matches(tmp_path):
    """Myyntilaskut-välilehti: lähetetty ja Wisessä maksettu lasku on Maksettu."""
    import app

    s_dir = tmp_path / "2026" / "tositteet" / "myyntilaskut"
    s_dir.mkdir(parents=True)
    for num, ref in (("2026001", "20260011"), ("2026002", "20260024")):
        (s_dir / f"{num}.json").write_text(json.dumps({
            "invoice_number": num, "invoice_date": "2026-11-16", "due_date": "2026-11-30",
            "buyer": "Demos Helsinki Oy", "total": "627.50", "reference_number": ref,
            "sent": {"via": "email"},
        }), encoding="utf-8")
    tx = Pankkitapahtuma(
        id="t1", date=date(2026, 12, 1), amount=Decimal("627.50"), currency="EUR",
        description="Received money from DEMOS HELSINKI OY with reference 20260011/9000",
        reference="20260011/9000",
    )
    fake = SimpleNamespace(_home_refresh_args=(str(tmp_path / "2026"), [tx], Decimal(0)))
    unpaid, marked = app.BookkeepingApp._sales_payment_state(fake, str(s_dir))
    assert unpaid == {"2026002.json"} and marked == set()


def test_tax_position_nets_vat_against_tax_account_payments():
    from dashboard import tax_position

    def e(acc, debit="0", credit="0"):
        return SimpleNamespace(account_number=acc, debit=Decimal(debit), credit=Decimal(credit))

    entries = [
        e(2939, credit="9747.27"),
        e(1763, debit="2170.74"),
        e(2920, debit="5564.59"),
        e(3000, credit="10000"),
        e(7000, debit="4000"),
    ]
    pos = tax_position(entries)
    assert pos["vat"] == Decimal("7576.53")
    assert pos["payable"] == Decimal("2011.94")
    assert pos["income_tax_estimate"] == Decimal("1200.00")
    assert tax_position(entries + [e(9900, debit="1")])["income_tax_estimate"] == 0


def test_list_purchase_invoices_statuses(tmp_path):
    from dashboard import list_purchase_invoices

    year = tmp_path / "2026"
    _write_purchase(year, "open.xml", "DNA Oyj", "20261201", "20261218", "19.99", "12615757446")
    _write_purchase(year, "paid.xml", "Varma", "20261101", "20261120", "203.38", "230552875882124")
    _write_purchase(year, "inv.xml", "If", "20261001", "20261020", "129.99", "81019440049")
    _write_purchase(year, "credit.xml", "If", "20261002", "20261020", "-129.99", "81019440049")
    tx = Pankkitapahtuma(id="t", date=date(2026, 11, 20), amount=Decimal("-203.38"), currency="EUR",
                         description="Sent money to Varma", reference="23055 28758 82124", payee_name="Varma")
    items = {i["file"]: i for i in list_purchase_invoices(str(year), [tx], today=date(2026, 12, 4))}
    assert items["open.xml"]["status"] == "AVOIN"
    assert items["open.xml"]["reference"] == "12615757446"
    assert items["paid.xml"]["status"] == "MAKSETTU"
    assert items["inv.xml"]["status"] == "HYVITETTY"
    assert items["credit.xml"]["status"] == "HYVITYS"


def test_scheduled_invoice_status_and_auto_clear(tmp_path):
    from dashboard import (
        build_home_overview,
        find_unpaid_purchase_invoices,
        set_scheduled,
    )

    year = tmp_path / "2026"
    _write_purchase(year, "dna.xml", "DNA Oyj", "20261204", "20261218", "19.99", "12615757446")
    _write_purchase(year, "varma.xml", "Varma", "20261201", "20261220", "203.38", "230552875882124")
    set_scheduled(str(year), "varma.xml", date(2026, 12, 20), today=date(2026, 12, 4))

    unpaid = {u["file"]: u for u in find_unpaid_purchase_invoices(str(year), [], today=date(2026, 12, 4))}
    assert unpaid["varma.xml"]["status"] == "AJASTETTU"
    assert unpaid["dna.xml"]["status"] == "AVOIN"
    ov = build_home_overview(Decimal(0), list(unpaid.values()), [])
    assert ov["unpaid_purchase_total"] == Decimal("19.99")
    assert ov["scheduled_purchase_total"] == Decimal("203.38")

    # Ajastettu päivä + 3 pv ohi eikä maksua näy: hälytys.
    late = {u["file"]: u for u in find_unpaid_purchase_invoices(str(year), [], today=date(2026, 12, 24))}
    assert late["varma.xml"]["status"] == "EI NÄY TILILLÄ"

    # Maksu näkyy tilillä: lasku poistuu maksamattomista ajastuksesta huolimatta.
    tx = Pankkitapahtuma(id="t", date=date(2026, 12, 20), amount=Decimal("-203.38"), currency="EUR",
                         description="Sent money to Varma", reference="23055 28758 82124", payee_name="Varma")
    paid = find_unpaid_purchase_invoices(str(year), [tx], today=date(2026, 12, 24))
    assert [u["file"] for u in paid] == ["dna.xml"]

    set_scheduled(str(year), "varma.xml", None)
    again = {u["file"]: u for u in find_unpaid_purchase_invoices(str(year), [], today=date(2026, 12, 4))}
    assert again["varma.xml"]["status"] == "AVOIN"


def _write_reminder_pair(tmp_path):
    v_dir = tmp_path / "tositteet" / "verkkolaskut"
    v_dir.mkdir(parents=True, exist_ok=True)
    common = {"seller": "Maventa Oy", "inv_num": "14029969", "inv_date": "20260630", "total": "10.56", "iban": "FI11", "ref": "765090355136"}
    (v_dir / "orig.xml").write_text(MINIMAL_FINVOICE.format(due_date="20260714", **common), encoding="utf-8")
    (v_dir / "reminder.xml").write_text(MINIMAL_FINVOICE.format(due_date="20260727", **common), encoding="utf-8")


def test_reminder_with_same_number_is_one_invoice(tmp_path):
    """Huomautuslasku samalla numerolla: yksi maksu kuittaa molemmat XML:t."""
    from dashboard import find_unpaid_purchase_invoices, list_purchase_invoices

    _write_reminder_pair(tmp_path)
    txs = [
        Pankkitapahtuma(
            id="TX1", date=date(2026, 7, 20), amount=Decimal("-10.56"), currency="EUR",
            description="Sent money to Maventa Oy", payee_name="Maventa Oy", reference="765090355136",
        )
    ]
    assert find_unpaid_purchase_invoices(str(tmp_path), txs, today=date(2026, 12, 16)) == []
    statuses = {i["file"]: i["status"] for i in list_purchase_invoices(str(tmp_path), txs, today=date(2026, 12, 16))}
    assert statuses == {"orig.xml": "MAKSETTU", "reminder.xml": "MAKSETTU"}


def test_unpaid_reminder_shows_once_with_latest_due_date(tmp_path):
    from dashboard import find_unpaid_purchase_invoices, list_purchase_invoices

    _write_reminder_pair(tmp_path)
    unpaid = find_unpaid_purchase_invoices(str(tmp_path), [], today=date(2026, 12, 16))
    assert [(u["file"], u["due_date"]) for u in unpaid] == [("reminder.xml", date(2026, 7, 27))]
    statuses = {i["file"]: i["status"] for i in list_purchase_invoices(str(tmp_path), [], today=date(2026, 12, 16))}
    assert statuses["orig.xml"] == statuses["reminder.xml"] == unpaid[0]["status"]


def test_marking_original_paid_settles_reminder(tmp_path):
    from dashboard import (
        PAID_MARKS_FILE,
        find_unpaid_purchase_invoices,
        list_purchase_invoices,
    )

    _write_reminder_pair(tmp_path)
    (tmp_path / PAID_MARKS_FILE).write_text(json.dumps({"osto": {"orig.xml": "2026-07-20"}}), encoding="utf-8")
    assert find_unpaid_purchase_invoices(str(tmp_path), [], today=date(2026, 12, 16)) == []
    statuses = {i["file"]: i["status"] for i in list_purchase_invoices(str(tmp_path), [], today=date(2026, 12, 16))}
    assert statuses == {"orig.xml": "KUITATTU", "reminder.xml": "KUITATTU"}


def test_income_tax_estimate_adds_back_non_deductible_costs():
    from types import SimpleNamespace

    from dashboard import tax_position

    entries = [
        SimpleNamespace(account_number=3000, credit=Decimal(1000), debit=0),
        SimpleNamespace(account_number=7660, credit=0, debit=Decimal(1000)),
        SimpleNamespace(account_number=8770, credit=0, debit=Decimal(300)),
        SimpleNamespace(account_number=9540, credit=0, debit=Decimal(200)),
    ]
    pos = tax_position(entries)
    assert pos["profit"] == Decimal(-500)
    assert pos["income_tax_estimate"] == 0
    entries[0].credit = Decimal(1500)
    assert tax_position(entries)["income_tax_estimate"] == Decimal("100.00")
