from decimal import Decimal

from tax_report import (
    calculate_tax_report,
    generate_tax_report_csv,
    generate_tax_report_pdf,
)


def test_calculate_tax_report():
    pl_data = {
        "groups": {
            "LIIKEVAIHTO": Decimal("10000.00"),
            "MATERIAALIT JA PALVELUT": Decimal("2000.00"),
            "HENKILÖSTÖKULUT": Decimal("3000.00"),
            "LIIKETOIMINNAN MUUT KULUT": Decimal("1000.00"),
            "RAHOITUSTUOTOT": Decimal("100.00"),
        },
        "accounts": {
            "3000": (Decimal("10000.00"), "Myynti"),
            "4000": (Decimal("2000.00"), "Ostot"),
            "5000": (Decimal("2500.00"), "Työntekijäpalkat"),
            "5800": (Decimal("500.00"), "Osakkaan palkka"),
            "7660": (Decimal("1000.00"), "Atk-kulut"),
            "9220": (Decimal("60.00"), "Korkotuotot"),
            "9260": (Decimal("40.00"), "Valuuttakurssivoitot"),
        },
    }

    bs_data = {
        "assets": {
            "1701": (Decimal("500.00"), "Myyntisaamiset"),
            "1755": (Decimal("300.00"), "Osakaslainat"),
            "1763": (Decimal("200.00"), "ALV-saamiset"),
            "1819": (Decimal("150.00"), "Siirtosaamiset"),
            "1910": (Decimal("1000.00"), "Pankkitili"),
        },
        "liabilities": {
            "2871": (Decimal("150.00"), "Ostovelat"),
            "2979": (Decimal("50.00"), "Siirtovelat"),
            "2939": (Decimal("400.00"), "ALV-velka"),
            "2941": (Decimal("200.00"), "Velat osakkaille"),
        },
        "total_assets": Decimal("2150.00"),
        "total_liabilities": Decimal("800.00"),
    }

    report = calculate_tax_report(pl_data, bs_data)

    assert report["liikevaihto"] == Decimal("10000.00")
    assert report["korkotuotot"] == Decimal("60.00")
    assert report["muut_rahoitustuotot"] == Decimal("40.00")
    assert report["tuotot_yhteensa"] == Decimal("10100.00")

    assert report["materiaalit_palvelut"] == Decimal("2000.00")
    assert report["palkat_palkkiot"] == Decimal("3000.00")
    assert report["elakekulut"] == Decimal("0.00")
    assert report["toiminnan_muut_kulut"] == Decimal("1000.00")
    assert report["kulut_yhteensa"] == Decimal("6000.00")

    assert report["tulos"] == Decimal("4100.00")
    assert report["verotettava_tulos"] == Decimal("4100.00")
    assert report["verotuksessa_vahvistettava_tappio"] == Decimal("0.00")

    assert report["myyntisaamiset"] == Decimal("500.00")
    assert report["siirtosaamiset"] == Decimal("150.00")
    assert report["pankkisaamiset"] == Decimal("1000.00")
    assert report["muut_saamiset"] == Decimal("200.00")
    assert report["osakaslainat"] == Decimal("300.00")
    assert report["varat_yhteensa"] == Decimal("2150.00")

    assert report["ostovelat"] == Decimal("150.00")
    assert report["siirtovelat"] == Decimal("50.00")
    assert report["muut_velat"] == Decimal("400.00")
    assert report["velat_osakkaille_6b"] == Decimal("200.00")
    assert report["velat_yhteensa"] == Decimal("800.00")

    # Test scanning logic
    mock_journal = [
        {"Selite": "Osingonjako vuodelta 2024", "Tili": "2960", "Debet": 100, "Kredit": 0},
        {"Selite": "Ostettu omat osakkeet takaisin", "Tili": "2020", "Debet": 50, "Kredit": 0},
        {"Selite": "Osakepääoman korotus", "Tili": "2000", "Debet": 0, "Kredit": 200},
    ]
    report_scanned = calculate_tax_report(pl_data, bs_data, mock_journal)
    assert report_scanned["osingonjako_havaittu"] is True
    assert "Osingonjako" in report_scanned["osingonjako_selite"]
    assert report_scanned["omat_osakkeet_havaittu"] is True
    assert "omat osakkeet" in report_scanned["omat_osakkeet_selite"]
    assert report_scanned["osakepaaoman_muutos_havaittu"] is True


def test_generate_tax_report_files(tmp_path):
    csv_path = tmp_path / "veroilmoitus_6b.csv"
    pdf_path = tmp_path / "veroilmoitus_6b.pdf"

    report = {
        "liikevaihto": Decimal("10000.00"),
        "korkotuotot": Decimal("60.00"),
        "muut_rahoitustuotot": Decimal("40.00"),
        "tuotot_yhteensa": Decimal("10100.00"),
        "materiaalit_palvelut": Decimal("2000.00"),
        "palkat_palkkiot": Decimal("3000.00"),
        "elakekulut": Decimal("0.00"),
        "muut_henkilosivukulut": Decimal("0.00"),
        "poistot": Decimal("0.00"),
        "toiminnan_muut_kulut": Decimal("1000.00"),
        "rahoituskulut": Decimal("0.00"),
        "kulut_yhteensa": Decimal("6000.00"),
        "tulos": Decimal("4100.00"),
        "verotettava_tulos": Decimal("4100.00"),
        "verotuksessa_vahvistettava_tappio": Decimal("0.00"),
        "myyntisaamiset": Decimal("500.00"),
        "siirtosaamiset": Decimal("150.00"),
        "pankkisaamiset": Decimal("1000.00"),
        "muut_saamiset": Decimal("200.00"),
        "osakaslainat": Decimal("300.00"),
        "varat_yhteensa": Decimal("2150.00"),
        "muu_oma_paaoma": Decimal("0.00"),
        "tilikauden_tappio": Decimal("0.00"),
        "tilikauden_voitto": Decimal("4100.00"),
        "edellisten_tilikausien_voitto": Decimal("0.00"),
        "edellisten_tilikausien_tappio": Decimal("0.00"),
        "oma_paaoma_yhteensa": Decimal("4100.00"),
        "ostovelat": Decimal("150.00"),
        "siirtovelat": Decimal("50.00"),
        "muut_velat": Decimal("600.00"),
        "velat_yhteensa": Decimal("800.00"),
    }

    generate_tax_report_csv(report, str(csv_path))
    generate_tax_report_pdf(report, str(pdf_path), "2025", "Testiyritys Oy", "1234567-8")

    assert csv_path.exists()
    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 1000

    with open(csv_path, mode="r", encoding="utf-8") as f:
        content = f.read()
    assert "Liikevaihto;10000.00" in content
    assert "Korkotuotot;60.00" in content


def test_generate_tax_report_csv_formula_injection_prevention(tmp_path):
    csv_path = tmp_path / "tax_report_safe.csv"
    report = {
        "liikevaihto": Decimal("0.00"),
        "korkotuotot": Decimal("0.00"),
        "muut_rahoitustuotot": Decimal("0.00"),
        "tuotot_yhteensa": Decimal("0.00"),
        "materiaalit_palvelut": Decimal("0.00"),
        "palkat_palkkiot": Decimal("0.00"),
        "elakekulut": Decimal("0.00"),
        "muut_henkilosivukulut": Decimal("0.00"),
        "poistot": Decimal("0.00"),
        "toiminnan_muut_kulut": Decimal("0.00"),
        "rahoituskulut": Decimal("0.00"),
        "kulut_yhteensa": Decimal("0.00"),
        "tulos": Decimal("0.00"),
        "verotettava_tulos": Decimal("0.00"),
        "verotuksessa_vahvistettava_tappio": Decimal("0.00"),
        "myyntisaamiset": Decimal("0.00"),
        "siirtosaamiset": Decimal("0.00"),
        "pankkisaamiset": Decimal("0.00"),
        "muut_saamiset": Decimal("0.00"),
        "osakaslainat": Decimal("0.00"),
        "varat_yhteensa": Decimal("0.00"),
        "muu_oma_paaoma": Decimal("0.00"),
        "tilikauden_tappio": Decimal("0.00"),
        "tilikauden_voitto": Decimal("0.00"),
        "oma_paaoma_yhteensa": Decimal("0.00"),
        "ostovelat": Decimal("0.00"),
        "siirtovelat": Decimal("0.00"),
        "muut_velat": Decimal("0.00"),
        "velat_yhteensa": Decimal("0.00"),
        "omistusmuutos_selite": "=cmd|' /c calc'!A1",
        "osingonjako_selite": "+SUM(A1:A5)",
        "omat_osakkeet_selite": "@dangerous_call()",
        "osakepaaoman_muutos_selite": "\t=1+1",
        "rahoituslaitos_selite": "   -2+3*A1",
        "muu_toiminta_selite": "Ei",
    }

    generate_tax_report_csv(report, str(csv_path))
    content = csv_path.read_text(encoding="utf-8")

    # Formula characters must be neutralized with leading single quote
    assert ";'=cmd" in content
    assert ";'+SUM" in content
    assert ";'@dangerous_call" in content
    assert ";'\t=1+1" in content
    assert ";'   -2+3*A1" in content
    assert ";=cmd" not in content
    assert ";+SUM" not in content


def _minimal_bs(osakaslaina="4426.08", velka="0.00"):
    return {
        "assets": {"1755": (Decimal(osakaslaina), "Saamiset osakkailta")},
        "liabilities": {"2941": (Decimal(velka), "Velat osakkaille")},
        "total_assets": Decimal(osakaslaina),
        "total_liabilities": Decimal(velka),
    }


def _minimal_pl():
    return {"groups": {}, "accounts": {}}


def test_osakastiedot_single_shareholder_gets_loan():
    from tax_report import shareholder_lines

    shareholders = [{"name": "Osakas Testinen", "shares": 1000000, "ownership": 100}]
    report = calculate_tax_report(_minimal_pl(), _minimal_bs(velka="12.50"), shareholders=shareholders)

    [row] = report["osakastiedot"]
    assert row["name"] == "Osakas Testinen"
    assert row["osakaslainat"] == Decimal("4426.08")
    assert row["velat_osakkaalle"] == Decimal("12.50")

    lines = dict(shareholder_lines(report))
    assert lines["  Osakaslainat 31.12. (1755 + ylinosto 2941)"] == "4426.08"
    assert "7851" in "".join(lines)


def test_osakastiedot_multiple_shareholders_not_split_automatically():
    shareholders = [
        {"name": "A", "shares": 60, "ownership": 60},
        {"name": "B", "shares": 35, "ownership": 35},
        {"name": "C", "shares": 5, "ownership": 5},
    ]
    report = calculate_tax_report(_minimal_pl(), _minimal_bs(), shareholders=shareholders)

    assert [r["name"] for r in report["osakastiedot"]] == ["A", "B"]
    assert all(r["osakaslainat"] is None for r in report["osakastiedot"])


def test_osakastiedot_in_csv_and_missing_config_warns(tmp_path):
    report = calculate_tax_report(
        _minimal_pl(), _minimal_bs(), shareholders=[{"name": "Osakas Testinen", "shares": 10, "ownership": 100}]
    )
    path = tmp_path / "6b.csv"
    generate_tax_report_csv(report, str(path))
    content = path.read_text(encoding="utf-8")
    assert "OSAKASTIEDOT" in content
    assert "Osakaslainat 31.12. (1755 + ylinosto 2941);4426.08" in content

    bare = calculate_tax_report(_minimal_pl(), _minimal_bs())
    generate_tax_report_csv(bare, str(path))
    assert "Osakastiedot puuttuvat" in path.read_text(encoding="utf-8")


def test_osakastiedot_overdraft_on_2941_counts_as_loan():
    shareholders = [{"name": "Osakas Testinen", "shares": 1, "ownership": 100}]
    report = calculate_tax_report(_minimal_pl(), _minimal_bs(velka="-245.75"), shareholders=shareholders)

    [row] = report["osakastiedot"]
    assert row["osakaslainat"] == Decimal("4671.83")
    assert row["velat_osakkaalle"] == Decimal("0.00")


def test_non_deductible_costs_do_not_reduce_taxable_income():
    pl = {
        "groups": {"LIIKEVAIHTO": Decimal(1000), "LIIKETOIMINNAN MUUT KULUT": Decimal(900)},
        "accounts": {
            "3000": (Decimal(1000), "Myynti"),
            "7660": (Decimal(600), "Atk-kulut"),
            "8770": (Decimal(300), "Veronkorotukset, vähennyskelvottomat"),
            "9540": (Decimal(150), "Verojen viivästysseuraamukset"),
        },
    }
    bs = {"assets": {}, "liabilities": {}, "total_assets": Decimal(0), "total_liabilities": Decimal(0)}
    report = calculate_tax_report(pl, bs)
    assert report["tulos"] == Decimal(-50)
    assert report["tilikauden_tappio"] == Decimal(50)
    assert report["vahennyskelvottomat_kulut"] == Decimal(450)
    assert report["toiminnan_muut_kulut"] == Decimal(600)
    assert report["rahoituskulut"] == 0
    assert report["verotettava_tulos"] == Decimal(400)
    assert report["verotuksessa_vahvistettava_tappio"] == 0
