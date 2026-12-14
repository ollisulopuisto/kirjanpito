import csv
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reports import export_reports


def test_export_reports(tmp_path):
    pl_filepath = tmp_path / "tuloslaskelma_cleaned.csv"
    bs_filepath = tmp_path / "tase_cleaned.csv"

    # Dummy ledger rows (can be empty for this test since pl_data and bs_data are passed)
    ledger_rows = []

    pl_data = {
        "groups": {
            "LIIKEVAIHTO": Decimal("1500.00"),
            "MATERIAALIT JA PALVELUT": Decimal("400.00"),
            "HENKILÖSTÖKULUT": Decimal("0.00"),
            "LIIKETOIMINNAN MUUT KULUT": Decimal("100.00"),
            "RAHOITUSTUOTOT": Decimal("50.00"),
        },
        "accounts": {
            "3000": (Decimal("1500.00"), "Myynti 25.5%"),
            "4000": (Decimal("400.00"), "Ostot standardikanta"),
            "7660": (Decimal("100.00"), "ATK-ohjelmistot"),
            "9220": (Decimal("50.00"), "Korkotuotot"),
        },
        "liikevoitto": Decimal("1000.00"),
        "tulos": Decimal("1050.00"),
    }

    bs_data = {
        "assets": {
            "1910": (Decimal("1200.00"), "Pankkitili 1"),
            "1701": (Decimal("300.00"), "Myyntisaamiset"),
        },
        "liabilities": {
            "2061": (Decimal("400.00"), "SVOP-rahasto"),
            "2871": (Decimal("50.00"), "Ostovelat"),
        },
        "total_assets": Decimal("1500.00"),
        "total_liabilities": Decimal("450.00"),
        "net_profit": Decimal("1050.00"),
    }

    export_reports(ledger_rows, pl_data, bs_data, str(pl_filepath), str(bs_filepath))

    assert pl_filepath.exists()
    assert bs_filepath.exists()

    # Verify PL contents
    with open(pl_filepath, mode="r", encoding="utf-8") as f:
        reader = list(csv.reader(f, delimiter=";"))
        row_dict = {}
        for row in reader:
            if len(row) >= 2:
                row_dict[row[0].strip()] = row[1].strip()
            elif len(row) == 1:
                row_dict[row[0].strip()] = ""

        assert "LIIKEVAIHTO" in row_dict
        assert row_dict["LIIKEVAIHTO"] == "1500,00"
        assert "3000 Myynti 25.5%" in row_dict
        assert row_dict["3000 Myynti 25.5%"] == "1500,00"
        assert "TILIKAUDEN VOITTO (-TAPPIO)" in row_dict
        assert row_dict["TILIKAUDEN VOITTO (-TAPPIO)"] == "1050,00"

    # Verify BS contents
    with open(bs_filepath, mode="r", encoding="utf-8") as f:
        reader = list(csv.reader(f, delimiter=";"))
        row_dict = {}
        for row in reader:
            if len(row) >= 2:
                row_dict[row[0].strip()] = row[1].strip()
            elif len(row) == 1:
                row_dict[row[0].strip()] = ""

        assert "VASTAAVAA" in row_dict
        assert "1910 Pankkitili 1" in row_dict
        assert row_dict["1910 Pankkitili 1"] == "1200,00"
        assert "Vastaavaa yhteensä" in row_dict
        assert row_dict["Vastaavaa yhteensä"] == "1500,00"
        assert "VASTATTAVAA" in row_dict
        assert "2871 Ostovelat" in row_dict
        assert row_dict["2871 Ostovelat"] == "50,00"
        assert "2371 Tilikauden voitto/tappio" in row_dict
        assert row_dict["2371 Tilikauden voitto/tappio"] == "1050,00"
        assert "Vastattavaa yhteensä" in row_dict
        assert row_dict["Vastattavaa yhteensä"] == "1500,00"


def test_export_pdf_reports(tmp_path):
    from reports import export_pdf_reports

    pl_pdf_path = tmp_path / "tuloslaskelma.pdf"
    bs_pdf_path = tmp_path / "tase.pdf"

    pl_data = {
        "groups": {
            "LIIKEVAIHTO": Decimal("1500.00"),
            "MATERIAALIT JA PALVELUT": Decimal("400.00"),
            "HENKILÖSTÖKULUT": Decimal("0.00"),
            "LIIKETOIMINNAN MUUT KULUT": Decimal("100.00"),
            "RAHOITUSTUOTOT": Decimal("50.00"),
        },
        "accounts": {
            "3000": (Decimal("1500.00"), "Myynti 25.5%"),
            "4000": (Decimal("400.00"), "Ostot standardikanta"),
            "7660": (Decimal("100.00"), "ATK-ohjelmistot"),
            "9220": (Decimal("50.00"), "Korkotuotot"),
        },
        "liikevoitto": Decimal("1000.00"),
        "tulos": Decimal("1050.00"),
    }

    bs_data = {
        "assets": {
            "1910": (Decimal("1200.00"), "Pankkitili 1"),
            "1701": (Decimal("300.00"), "Myyntisaamiset"),
        },
        "liabilities": {
            "2061": (Decimal("400.00"), "SVOP-rahasto"),
            "2871": (Decimal("50.00"), "Ostovelat"),
        },
        "total_assets": Decimal("1500.00"),
        "total_liabilities": Decimal("450.00"),
        "net_profit": Decimal("1050.00"),
    }

    export_pdf_reports(
        pl_data,
        bs_data,
        str(pl_pdf_path),
        str(bs_pdf_path),
        "2025",
        "Malli Yritys Oy",
        "1234567-8",
    )

    assert pl_pdf_path.exists()
    assert bs_pdf_path.exists()
    assert pl_pdf_path.stat().st_size > 1000
    assert bs_pdf_path.stat().st_size > 1000


def test_export_missing_receipts_report(tmp_path):
    from reports import export_missing_receipts_report

    missing_items = [
        ("T003/26", "01.01.2026", Decimal("102.35"), "7660 Atk-ohjelmistot", "Readwise READWISE.IO"),
        ("T015/26", "12.01.2026", Decimal("55.60"), "8460 Lehdet", "Lehtitalo Oy"),
    ]

    csv_path = tmp_path / "puuttuvat_kuitit.csv"
    pdf_path = tmp_path / "puuttuvat_kuitit.pdf"

    export_missing_receipts_report(missing_items, str(csv_path), str(pdf_path), "2026")

    assert csv_path.exists()
    assert pdf_path.exists()
    assert csv_path.stat().st_size > 50
    assert pdf_path.stat().st_size > 1000



def test_export_journal_pdf(tmp_path):
    from reports import export_journal_pdf

    pdf_path = tmp_path / "paivaikirja.pdf"
    journal_entries = [
        {
            "Pvm": "10.01.2025",
            "Tosite": "ML1/25",
            "Tili": "1910 Pankkitili 1",
            "Selite": "Myynti",
            "Debet": Decimal("124.00"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "10.01.2025",
            "Tosite": "ML1/25",
            "Tili": "3000 Myynti",
            "Selite": "Myynti",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
        },
        {
            "Pvm": "10.01.2025",
            "Tosite": "ML1/25",
            "Tili": "2939 ALV-velka",
            "Selite": "Myynti",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("24.00"),
        },
    ]

    export_journal_pdf(
        journal_entries,
        str(pdf_path),
        "2025",
        "Malli Yritys Oy",
        "1234567-8",
    )

    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 1000


def test_export_ledger_pdf(tmp_path):
    from reports import export_ledger_pdf

    pdf_path = tmp_path / "paakirja.pdf"
    ledger_rows = [
        {
            "Tilin numero": "1910",
            "Tilin nimi": "Pankkitili 1",
            "Pvm": "10.01.2025",
            "Tosite": "ML1/25",
            "Selite": "Myynti",
            "Debet": Decimal("124.00"),
            "Kredit": Decimal("0.00"),
            "Saldo": Decimal("124.00"),
        },
        {
            "Tilin numero": "3000",
            "Tilin nimi": "Myynti",
            "Pvm": "10.01.2025",
            "Tosite": "ML1/25",
            "Selite": "Myynti",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
            "Saldo": Decimal("100.00"),
        },
    ]

    export_ledger_pdf(
        ledger_rows,
        str(pdf_path),
        "2025",
        "Malli Yritys Oy",
        "1234567-8",
    )

    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 1000


def test_export_reports_formula_injection_escaped(tmp_path):
    pl_filepath = tmp_path / "tuloslaskelma_cleaned.csv"
    bs_filepath = tmp_path / "tase_cleaned.csv"

    pl_data = {
        "groups": {
            "LIIKEVAIHTO": Decimal("100.00"),
            "MATERIAALIT JA PALVELUT": Decimal("0.00"),
            "HENKILÖSTÖKULUT": Decimal("0.00"),
            "LIIKETOIMINNAN MUUT KULUT": Decimal("0.00"),
            "RAHOITUSTUOTOT": Decimal("0.00"),
        },
        "accounts": {
            "3000": (Decimal("100.00"), "=cmd|' /c calc'!A1"),
        },
        "liikevoitto": Decimal("100.00"),
        "tulos": Decimal("100.00"),
    }
    bs_data = {
        "assets": {
            "1910": (Decimal("100.00"), "@SUM(1+1)"),
        },
        "liabilities": {
            "2871": (Decimal("100.00"), "+calc"),
        },
        "total_assets": Decimal("100.00"),
        "total_liabilities": Decimal("100.00"),
        "net_profit": Decimal("0.00"),
    }

    export_reports([], pl_data, bs_data, str(pl_filepath), str(bs_filepath))

    pl_text = pl_filepath.read_text(encoding="utf-8")
    assert "'  3000 =cmd" in pl_text or "  3000 '=cmd" in pl_text
    assert ";  3000 =cmd" not in pl_text

    bs_text = bs_filepath.read_text(encoding="utf-8")
    assert ";  1910 @SUM" not in bs_text
    assert ";  2871 +calc" not in bs_text


def test_export_reports_three_column_comparison(tmp_path):
    pl_filepath = tmp_path / "tuloslaskelma_cleaned.csv"
    bs_filepath = tmp_path / "tase_cleaned.csv"

    pl_data = {
        "groups": {
            "LIIKEVAIHTO": Decimal("5298.00"),
            "MATERIAALIT JA PALVELUT": Decimal("500.00"),
            "HENKILÖSTÖKULUT": Decimal("1000.00"),
            "LIIKETOIMINNAN MUUT KULUT": Decimal("800.00"),
            "RAHOITUSTUOTOT": Decimal("0.00"),
        },
        "accounts": {
            "3000": (Decimal("5298.00"), "Myynti 25.5%"),
        },
        "liikevoitto": Decimal("2998.00"),
        "tulos": Decimal("2998.00"),
        "header_cur": "01.01.2026 - 03.08.2026",
        "header_prev_ytd": "01.01.2025 - 03.08.2025",
        "header_prev_full": "01.01.2025 - 31.12.2025",
        "prev_ytd": {
            "groups": {
                "LIIKEVAIHTO": Decimal("2000.00"),
                "MATERIAALIT JA PALVELUT": Decimal("200.00"),
                "HENKILÖSTÖKULUT": Decimal("500.00"),
                "LIIKETOIMINNAN MUUT KULUT": Decimal("300.00"),
                "RAHOITUSTUOTOT": Decimal("0.00"),
            },
            "accounts": {"3000": (Decimal("2000.00"), "Myynti 25.5%")},
            "liikevoitto": Decimal("1000.00"),
            "tulos": Decimal("1000.00"),
        },
        "prev_full": {
            "groups": {
                "LIIKEVAIHTO": Decimal("12500.00"),
                "MATERIAALIT JA PALVELUT": Decimal("1000.00"),
                "HENKILÖSTÖKULUT": Decimal("3000.00"),
                "LIIKETOIMINNAN MUUT KULUT": Decimal("2000.00"),
                "RAHOITUSTUOTOT": Decimal("0.00"),
            },
            "accounts": {"3000": (Decimal("12500.00"), "Myynti 25.5%")},
            "liikevoitto": Decimal("6500.00"),
            "tulos": Decimal("6500.00"),
        },
    }

    bs_data = {
        "assets": {},
        "liabilities": {},
        "total_assets": Decimal("0.00"),
        "total_liabilities": Decimal("0.00"),
        "net_profit": Decimal("0.00"),
    }

    export_reports([], pl_data, bs_data, str(pl_filepath), str(bs_filepath))

    with open(pl_filepath, "r", encoding="utf-8") as f:
        content = f.read()
        assert "01.01.2026 - 03.08.2026" in content
        assert "01.01.2025 - 03.08.2025" in content
        assert "01.01.2025 - 31.12.2025" in content
        assert "5298,00" in content
        assert "2000,00" in content
        assert "12500,00" in content

