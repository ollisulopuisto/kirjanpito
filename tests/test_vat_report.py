from decimal import Decimal

from vat_report import calculate_vat

# Minimal config for VAT test cases
TEST_CONFIG = {
    "outgoing_rules": [
        {
            "keywords": ["Hetzner", "Google"],
            "account": "7660 Atk-ohjelmistot, päivitykset ja ylläpito",
            "vat_type": "standard",
            "is_reverse_charge": True,
            "vat_category": "eu_service",
        },
        {
            "keywords": ["Transistor"],
            "account": "7660 Atk-ohjelmistot, päivitykset ja ylläpito",
            "vat_type": "standard",
            "is_reverse_charge": True,
            "vat_category": "noneu_service",
        },
        {
            "keywords": ["Proshop"],
            "account": "7680 Atk-laitehankinnat (< 3v. kalusto)",
            "vat_type": "standard",
            "is_reverse_charge": True,
            "vat_category": "eu_goods",
        },
    ],
}


def test_vat_domestic_sales():
    # Voucher with domestic sales (standard rate 25.5%)
    journal_rows = [
        {
            "Pvm": "10.10.2025",
            "Tosite": "ML1/25",
            "Tili": "1910 Pankkitili 1",
            "Selite": "Myynti asiakkaalle",
            "Debet": Decimal("125.50"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "10.10.2025",
            "Tosite": "ML1/25",
            "Tili": "3000 Myynti",
            "Selite": "Myynti asiakkaalle",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
        },
        {
            "Pvm": "10.10.2025",
            "Tosite": "ML1/25",
            "Tili": "2939 Arvonlisäverovelka",
            "Selite": "Myynti asiakkaalle",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("25.50"),
        },
    ]
    report = calculate_vat(journal_rows, TEST_CONFIG)
    assert report["301"] == Decimal("25.50")
    assert report["305"] == Decimal("0.00")
    assert report["306"] == Decimal("0.00")
    assert report["307"] == Decimal("0.00")
    assert report["308"] == Decimal("25.50")
    assert report["313"] == Decimal("0.00")
    assert report["314"] == Decimal("0.00")


def test_vat_opening_balance_ignored():
    # Opening balance vouchers (AS1/26) should NOT count as 2026 tax transactions
    journal_rows = [
        {
            "Pvm": "01.01.2026",
            "Tosite": "AS1/26",
            "Tili": "2939 Arvonlisäverovelka",
            "Selite": "Alkusaldot 2026",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("6687.70"),
        },
        {
            "Pvm": "01.01.2026",
            "Tosite": "AS1/26",
            "Tili": "1763 Arvonlisäverosaamiset",
            "Selite": "Alkusaldot 2026",
            "Debet": Decimal("1383.75"),
            "Kredit": Decimal("0.00"),
        },
    ]
    report = calculate_vat(journal_rows, TEST_CONFIG)
    assert report["301"] == Decimal("0.00")
    assert report["301_standard"] == Decimal("0.00")
    assert report["307"] == Decimal("0.00")
    assert report["308"] == Decimal("0.00")



def test_vat_eu_service_purchase():
    # Voucher with EU service purchase (reverse charge)
    journal_rows = [
        {
            "Pvm": "12.10.2025",
            "Tosite": "OL1/25",
            "Tili": "7660 Atk-ohjelmistot",
            "Selite": "Hetzner palvelin",
            "Debet": Decimal("100.00"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "12.10.2025",
            "Tosite": "OL1/25",
            "Tili": "2871 Ostovelat",
            "Selite": "Hetzner palvelin",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
        },
        {
            "Pvm": "12.10.2025",
            "Tosite": "OL1/25",
            "Tili": "1763 Arvonlisäverosaamiset",
            "Selite": "Hetzner palvelin",
            "Debet": Decimal("25.50"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "12.10.2025",
            "Tosite": "OL1/25",
            "Tili": "2939 Arvonlisäverovelka",
            "Selite": "Hetzner palvelin",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("25.50"),
        },
    ]
    report = calculate_vat(journal_rows, TEST_CONFIG)
    assert report["301"] == Decimal("0.00")
    assert report["305"] == Decimal("0.00")
    assert report["306"] == Decimal("25.50")
    assert report["307"] == Decimal("25.50")
    assert report["308"] == Decimal("0.00")
    assert report["313"] == Decimal("0.00")
    assert report["314"] == Decimal("100.00")


def test_vat_noneu_service_purchase():
    # Voucher with non-EU service purchase (reverse charge)
    journal_rows = [
        {
            "Pvm": "15.10.2025",
            "Tosite": "OL2/25",
            "Tili": "7660 Atk-ohjelmistot",
            "Selite": "Transistor podcast",
            "Debet": Decimal("100.00"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "15.10.2025",
            "Tosite": "OL2/25",
            "Tili": "2871 Ostovelat",
            "Selite": "Transistor podcast",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
        },
        {
            "Pvm": "15.10.2025",
            "Tosite": "OL2/25",
            "Tili": "1763 Arvonlisäverosaamiset",
            "Selite": "Transistor podcast",
            "Debet": Decimal("25.50"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "15.10.2025",
            "Tosite": "OL2/25",
            "Tili": "2939 Arvonlisäverovelka",
            "Selite": "Transistor podcast",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("25.50"),
        },
    ]
    report = calculate_vat(journal_rows, TEST_CONFIG)
    assert report["301"] == Decimal("25.50")  # Non-EU service VAT goes to 301
    assert report["305"] == Decimal("0.00")
    assert report["306"] == Decimal("0.00")
    assert report["307"] == Decimal("25.50")
    assert report["308"] == Decimal("0.00")
    assert report["313"] == Decimal("0.00")
    assert report["314"] == Decimal("0.00")


def test_vat_eu_goods_purchase():
    # Voucher with EU goods purchase (reverse charge)
    journal_rows = [
        {
            "Pvm": "18.10.2025",
            "Tosite": "OL3/25",
            "Tili": "7680 Atk-laitehankinnat",
            "Selite": "Proshop näyttö",
            "Debet": Decimal("100.00"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "18.10.2025",
            "Tosite": "OL3/25",
            "Tili": "2871 Ostovelat",
            "Selite": "Proshop näyttö",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
        },
        {
            "Pvm": "18.10.2025",
            "Tosite": "OL3/25",
            "Tili": "1763 Arvonlisäverosaamiset",
            "Selite": "Proshop näyttö",
            "Debet": Decimal("25.50"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "18.10.2025",
            "Tosite": "OL3/25",
            "Tili": "2939 Arvonlisäverovelka",
            "Selite": "Proshop näyttö",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("25.50"),
        },
    ]
    report = calculate_vat(journal_rows, TEST_CONFIG)
    assert report["301"] == Decimal("0.00")
    assert report["305"] == Decimal("25.50")  # EU goods VAT goes to 305
    assert report["306"] == Decimal("0.00")
    assert report["307"] == Decimal("25.50")
    assert report["308"] == Decimal("0.00")
    assert report["313"] == Decimal("100.00")  # EU goods base goes to 313
    assert report["314"] == Decimal("0.00")


def test_vat_domestic_purchase():
    # Voucher with domestic purchase (input VAT 25.5% deductible)
    journal_rows = [
        {
            "Pvm": "20.10.2025",
            "Tosite": "OL4/25",
            "Tili": "7660 Atk-ohjelmistot",
            "Selite": "Kitsas lisenssi",
            "Debet": Decimal("80.00"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "20.10.2025",
            "Tosite": "OL4/25",
            "Tili": "1763 Arvonlisäverosaamiset",
            "Selite": "Kitsas lisenssi",
            "Debet": Decimal("20.40"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "20.10.2025",
            "Tosite": "OL4/25",
            "Tili": "1910 Pankkitili 1",
            "Selite": "Kitsas lisenssi",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.40"),
        },
    ]
    report = calculate_vat(journal_rows, TEST_CONFIG)
    assert report["307"] == Decimal("20.40")
    assert report["308"] == Decimal("-20.40")


def test_generate_vat_report_pdf(tmp_path):
    from vat_report import generate_vat_report_pdf

    pdf_path = tmp_path / "alv.pdf"
    report = {
        "301": Decimal("100.00"),
        "304": Decimal("0.00"),
        "305": Decimal("50.00"),
        "306": Decimal("25.00"),
        "307": Decimal("120.00"),
        "308": Decimal("55.00"),
        "313": Decimal("200.00"),
        "314": Decimal("100.00"),
        "315": Decimal("0.00"),
    }

    generate_vat_report_pdf(
        report,
        str(pdf_path),
        "2025",
        "Malli Yritys Oy",
        "1234567-8",
    )

    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 1000


def test_generate_vat_report_csv(tmp_path):
    from vat_report import generate_vat_report_csv

    csv_path_2025 = tmp_path / "alv_2025.csv"
    csv_path_2024 = tmp_path / "alv_2024.csv"
    report = {
        "301_standard": Decimal("100.00"),
        "301_14": Decimal("10.00"),
        "308": Decimal("90.00"),
    }

    generate_vat_report_csv(report, str(csv_path_2025), "2025")
    generate_vat_report_csv(report, str(csv_path_2024), "2024")

    assert csv_path_2025.exists()
    assert csv_path_2024.exists()

    with open(csv_path_2025, mode="r", encoding="utf-8") as f:
        content_2025 = f.read()
    with open(csv_path_2024, mode="r", encoding="utf-8") as f:
        content_2024 = f.read()

    assert "25,5 %:n vero" in content_2025
    assert "14 %:n vero" in content_2025
    assert "24 %:n vero" in content_2024
    assert "14 %:n vero" in content_2024

    csv_path_2026 = tmp_path / "alv_2026.csv"
    generate_vat_report_csv(report, str(csv_path_2026), "2026")
    content_2026 = csv_path_2026.read_text(encoding="utf-8")
    assert "25,5 %:n vero" in content_2026
    assert "13,5 %:n vero" in content_2026
    assert "14 %:n vero" not in content_2026


def test_vat_domestic_sales_reduced_13_5_and_10_boundaries():
    # 1) Exact 13.5% sale (100.00 net + 13.50 VAT)
    # 2) Small rounded 13.5% sale (0.25 net * 0.135 = 0.03375 -> 0.03 VAT, ratio = 0.12)
    # 3) Rounded 10% sale (0.35 net * 0.10 = 0.035 -> 0.04 VAT, ratio = 0.1143 -> stays 301_10)
    journal_rows = [
        {"Pvm": "10.03.2026", "Tosite": "ML1/26", "Tili": "1910 Pankkitili 1", "Selite": "Kirjamyynti", "Debet": Decimal("113.50"), "Kredit": Decimal("0.00")},
        {"Pvm": "10.03.2026", "Tosite": "ML1/26", "Tili": "3000 Myynti", "Selite": "Kirjamyynti", "Debet": Decimal("0.00"), "Kredit": Decimal("100.00")},
        {"Pvm": "10.03.2026", "Tosite": "ML1/26", "Tili": "2939 Arvonlisäverovelka", "Selite": "Kirjamyynti", "Debet": Decimal("0.00"), "Kredit": Decimal("13.50")},
        {"Pvm": "11.03.2026", "Tosite": "ML2/26", "Tili": "1910 Pankkitili 1", "Selite": "Pikkumyynti 13,5 %", "Debet": Decimal("0.28"), "Kredit": Decimal("0.00")},
        {"Pvm": "11.03.2026", "Tosite": "ML2/26", "Tili": "3000 Myynti", "Selite": "Pikkumyynti 13,5 %", "Debet": Decimal("0.00"), "Kredit": Decimal("0.25")},
        {"Pvm": "11.03.2026", "Tosite": "ML2/26", "Tili": "2939 Arvonlisäverovelka", "Selite": "Pikkumyynti 13,5 %", "Debet": Decimal("0.00"), "Kredit": Decimal("0.03")},
        {"Pvm": "12.03.2026", "Tosite": "ML3/26", "Tili": "1910 Pankkitili 1", "Selite": "Lehtimyynti 10 %", "Debet": Decimal("0.39"), "Kredit": Decimal("0.00")},
        {"Pvm": "12.03.2026", "Tosite": "ML3/26", "Tili": "3000 Myynti", "Selite": "Lehtimyynti 10 %", "Debet": Decimal("0.00"), "Kredit": Decimal("0.35")},
        {"Pvm": "12.03.2026", "Tosite": "ML3/26", "Tili": "2939 Arvonlisäverovelka", "Selite": "Lehtimyynti 10 %", "Debet": Decimal("0.00"), "Kredit": Decimal("0.04")},
        # 4) Rounded 10% sale (0.17 net * 0.10 = 0.017 -> 0.02 VAT, ratio = 0.1176 -> stays 301_10)
        {"Pvm": "13.03.2026", "Tosite": "ML4/26", "Tili": "1910 Pankkitili 1", "Selite": "Lehtimyynti 10 %", "Debet": Decimal("0.19"), "Kredit": Decimal("0.00")},
        {"Pvm": "13.03.2026", "Tosite": "ML4/26", "Tili": "3000 Myynti", "Selite": "Lehtimyynti 10 %", "Debet": Decimal("0.00"), "Kredit": Decimal("0.17")},
        {"Pvm": "13.03.2026", "Tosite": "ML4/26", "Tili": "2939 Arvonlisäverovelka", "Selite": "Lehtimyynti 10 %", "Debet": Decimal("0.00"), "Kredit": Decimal("0.02")},
    ]
    report = calculate_vat(journal_rows, TEST_CONFIG)
    assert report["301_standard"] == Decimal("0.00")
    assert report["301_14"] == Decimal("13.53")
    assert report["301_10"] == Decimal("0.06")
    assert report["301"] == Decimal("13.59")


def test_generate_vat_report_pdf_uses_2026_reduced_rate_label(tmp_path):
    from pypdf import PdfReader

    from vat_report import generate_vat_report_pdf, reduced_14_vat_rate_label

    pdf_2025 = tmp_path / "alv_2025.pdf"
    pdf_2026 = tmp_path / "alv_2026.pdf"
    report = {"301_14": Decimal("13.50"), "301": Decimal("13.50"), "308": Decimal("13.50")}

    generate_vat_report_pdf(report, str(pdf_2025), "2025", "Malli Yritys Oy", "1234567-8")
    generate_vat_report_pdf(report, str(pdf_2026), 2026, "Malli Yritys Oy", "1234567-8")

    text_2025 = "\n".join(p.extract_text() for p in PdfReader(str(pdf_2025)).pages)
    text_2026 = "\n".join(p.extract_text() for p in PdfReader(str(pdf_2026)).pages)

    assert "14 %:n vero" in text_2025
    assert "13,5 %:n vero" in text_2026
    assert "14 %:n vero" not in text_2026
    assert reduced_14_vat_rate_label(2025) == "14 %:n vero"
    assert reduced_14_vat_rate_label(2026) == "13,5 %:n vero"
    assert reduced_14_vat_rate_label("2026-03") == "13,5 %:n vero"


def test_generate_vat_report_csv_formula_injection_prevention(tmp_path, monkeypatch):
    import csv_safety
    from vat_report import generate_vat_report_csv

    csv_path = tmp_path / "alv_injection.csv"
    report = {
        "301_standard": Decimal("100.00"),
    }

    escaped_calls = []
    orig_escape_row = csv_safety.escape_row

    def tracking_escape_row(row):
        escaped_calls.append(row)
        return orig_escape_row(row)

    monkeypatch.setattr("vat_report.escape_row", tracking_escape_row)

    generate_vat_report_csv(report, str(csv_path), "2025")
    assert len(escaped_calls) > 0
    # Every written row must have passed through escape_row
    assert any(row[0] == "Koodi" for row in escaped_calls)
    assert any(row[0] == "301_standard" for row in escaped_calls)

    content = csv_path.read_text(encoding="utf-8")
    for line in content.splitlines():
        cells = line.split(";")
        for cell in cells:
            # No cell in output should evaluate as unescaped formula
            assert not cell.startswith(("=", "@", "\t"))
