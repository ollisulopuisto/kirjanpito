from decimal import Decimal

from financial_statement import generate_statement


def test_generate_statement_basic_metadata():
    template = "Company: {{company_name}}, Business ID: {{business_id}}, Year: {{year}}"
    ledger = []
    config = {}

    result = generate_statement(
        ledger_rows=ledger,
        template_text=template,
        config=config,
        year="2025",
        company_name="Testiyritys Oy",
        business_id="1234567-8",
    )

    assert result == "Company: Testiyritys Oy, Business ID: 1234567-8, Year: 2025"


def test_generate_statement_with_balances():
    template = (
        "Assets: {{e1000..1999}}\n"
        "Liabilities: {{e2000..2999}}\n"
        "Revenue: {{t3000..3999}}\n"
        "Expenses: {{t4000..8999}}"
    )

    # Let's create dummy ledger rows. We should support both dicts and objects.
    ledger = [
        # Asset: 1910 Pankki (1000 - 200 = 800)
        {
            "Tili": "1910 Pankki",
            "Debet": Decimal("1000.00"),
            "Kredit": Decimal("200.00"),
        },
        # Liability: 2871 Ostovelat (300 - 100 = 200)
        {
            "Tili": "2871 Ostovelat",
            "Debet": Decimal("100.00"),
            "Kredit": Decimal("300.00"),
        },
        # Revenue: 3000 Myynti (Kredit - Debet = 1500)
        {"Tili": "3000 Myynti", "Debet": Decimal("0.00"), "Kredit": Decimal("1500.00")},
        # Expense: 4000 Ostot (Debet - Kredit = 400)
        {"Tili": "4000 Ostot", "Debet": Decimal("450.00"), "Kredit": Decimal("50.00")},
        # Expense: 7000 Matkakulut (Debet - Kredit = 100)
        {
            "Tili": "7000 Matkakulut",
            "Debet": Decimal("100.00"),
            "Kredit": Decimal("0.00"),
        },
    ]

    # Standard format: dot separator
    config_dot = {"decimal_separator": "."}
    result_dot = generate_statement(
        ledger_rows=ledger,
        template_text=template,
        config=config_dot,
        year="2025",
        company_name="Test Oy",
        business_id="1234567-8",
    )

    expected_dot = (
        "Assets: 800.00\nLiabilities: 200.00\nRevenue: 1500.00\nExpenses: 500.00"
    )
    assert result_dot == expected_dot

    # Standard format: comma separator
    config_comma = {"decimal_separator": ","}
    result_comma = generate_statement(
        ledger_rows=ledger,
        template_text=template,
        config=config_comma,
        year="2025",
        company_name="Test Oy",
        business_id="1234567-8",
    )

    expected_comma = (
        "Assets: 800,00\nLiabilities: 200,00\nRevenue: 1500,00\nExpenses: 500,00"
    )
    assert result_comma == expected_comma


def test_generate_statement_with_object_rows():
    # Helper class to mock Paakirjavienti objects
    class MockRow:
        def __init__(self, account_number, debit, credit):
            self.account_number = account_number
            self.debit = debit
            self.credit = credit

    ledger = [
        MockRow(1910, Decimal("500.00"), Decimal("100.00")),  # Asset: 400
        MockRow(2871, Decimal("50.00"), Decimal("150.00")),  # Liability: 100
        MockRow(3000, Decimal("0.00"), Decimal("600.00")),  # Revenue: 600
        MockRow(
            9000, Decimal("10.00"), Decimal("110.00")
        ),  # Revenue/Financial starts with 9: 100
        MockRow(
            5000, Decimal("150.00"), Decimal("20.00")
        ),  # Expense starts with 5: 130
    ]

    template = "Assets: {{e1000..1999}}, Liab: {{e2000..2999}}, Rev: {{t3000..3999}}, Fin: {{t9000..9999}}, Exp: {{t4000..8999}}"

    result = generate_statement(
        ledger_rows=ledger,
        template_text=template,
        config={"decimal_separator": "."},
        year="2025",
        company_name="Test Oy",
        business_id="1234567-8",
    )

    assert (
        result == "Assets: 400.00, Liab: 100.00, Rev: 600.00, Fin: 100.00, Exp: 130.00"
    )


def test_generate_statement_missing_or_empty_values():
    # If no matching rows, balance is 0.00
    template = "Assets: {{e1000..1999}}"
    result = generate_statement(
        ledger_rows=[],
        template_text=template,
        config={"decimal_separator": ","},
        year="2025",
        company_name="Test Oy",
        business_id="1234567-8",
    )
    assert result == "Assets: 0,00"


def test_export_statement_pdf(tmp_path):
    from financial_statement import export_statement_pdf

    pdf_path = tmp_path / "tilinpaatos.pdf"
    statement_text = (
        "TILINPÄÄTÖS 2025\n"
        "Yritys: Malli Yritys Oy\n"
        "Y-tunnus: 1234567-8\n\n"
        "Tuloslaskelman ja taseen tiivistelmä:\n"
        "Vastaavaa: 1200,00\n"
        "Vastattavaa: 1200,00\n"
        "Liikevaihto: 3000,00\n"
    )

    export_statement_pdf(
        statement_text,
        str(pdf_path),
        "2025",
        "Malli Yritys Oy",
        "1234567-8",
    )

    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 1000
