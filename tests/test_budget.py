from decimal import Decimal

from budget import calculate_budget_comparison, export_budget_report


def test_calculate_budget_comparison():
    budget_config = {
        "LIIKEVAIHTO": 3000.0,
        "MATERIAALIT JA PALVELUT": 500.0,
        "HENKILÖSTÖKULUT": 1000.0,
        "LIIKETOIMINNAN MUUT KULUT": 800.0,
    }

    # Dummy ledger rows
    ledger_rows = [
        # January 2025
        {
            "Tilin numero": "3000",
            "Tilin nimi": "Myynti 25.5%",
            "Pvm": "01.01.2025",
            "Tosite": "KL01/25",
            "Selite": "Sales",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("2000.00"),
        },
        {
            "Tilin numero": "4000",
            "Tilin nimi": "Ostot",
            "Pvm": "10.01.2025",
            "Tosite": "KL02/25",
            "Selite": "Materials purchased",
            "Debet": Decimal("600.00"),
            "Kredit": Decimal("100.00"),
        },
        {
            "Tilin numero": "5000",
            "Tilin nimi": "Palkat",
            "Pvm": "20.01.2025",
            "Tosite": "KL03/25",
            "Selite": "Salaries",
            "Debet": Decimal("1200.00"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Tilin numero": "7000",
            "Tilin nimi": "Vuokrat",
            "Pvm": "25.01.2025",
            "Tosite": "KL04/25",
            "Selite": "Rent",
            "Debet": Decimal("800.00"),
            "Kredit": Decimal("0.00"),
        },
        # February 2025
        {
            "Tilin numero": "3000",
            "Tilin nimi": "Myynti 25.5%",
            "Pvm": "15.02.2025",
            "Tosite": "KL05/25",
            "Selite": "Sales",
            "Debet": Decimal("1000.00"),
            "Kredit": Decimal("4000.00"),
        },
        {
            "Tilin numero": "7000",
            "Tilin nimi": "Vuokrat",
            "Pvm": "25.02.2025",
            "Tosite": "KL06/25",
            "Selite": "Rent",
            "Debet": Decimal("1000.00"),
            "Kredit": Decimal("0.00"),
        },
    ]

    results = calculate_budget_comparison(ledger_rows, budget_config)

    # Let's index the results by (Kuukausi, Kategoria) for easy testing
    indexed = {(r["Kuukausi"], r["Kategoria"]): r for r in results}

    # Verify January (2025-01)
    jan_liikevaihto = indexed[("2025-01", "LIIKEVAIHTO")]
    assert jan_liikevaihto["Toteutunut"] == Decimal("2000.00")
    assert jan_liikevaihto["Budjetti"] == Decimal("3000.00")
    assert jan_liikevaihto["Ero"] == Decimal("-1000.00")
    assert jan_liikevaihto["Ero %"] == Decimal("-33.33")

    jan_mat = indexed[("2025-01", "MATERIAALIT JA PALVELUT")]
    assert jan_mat["Toteutunut"] == Decimal("500.00")
    assert jan_mat["Budjetti"] == Decimal("500.00")
    assert jan_mat["Ero"] == Decimal("0.00")
    assert jan_mat["Ero %"] == Decimal("0.00")

    jan_henk = indexed[("2025-01", "HENKILÖSTÖKULUT")]
    assert jan_henk["Toteutunut"] == Decimal("1200.00")
    assert jan_henk["Budjetti"] == Decimal("1000.00")
    assert jan_henk["Ero"] == Decimal("200.00")
    assert jan_henk["Ero %"] == Decimal("20.00")

    jan_muut = indexed[("2025-01", "LIIKETOIMINNAN MUUT KULUT")]
    assert jan_muut["Toteutunut"] == Decimal("800.00")
    assert jan_muut["Budjetti"] == Decimal("800.00")
    assert jan_muut["Ero"] == Decimal("0.00")
    assert jan_muut["Ero %"] == Decimal("0.00")

    # Verify February (2025-02)
    feb_liikevaihto = indexed[("2025-02", "LIIKEVAIHTO")]
    assert feb_liikevaihto["Toteutunut"] == Decimal("3000.00")
    assert feb_liikevaihto["Budjetti"] == Decimal("3000.00")
    assert feb_liikevaihto["Ero"] == Decimal("0.00")
    assert feb_liikevaihto["Ero %"] == Decimal("0.00")

    feb_mat = indexed[("2025-02", "MATERIAALIT JA PALVELUT")]
    assert feb_mat["Toteutunut"] == Decimal("0.00")
    assert feb_mat["Budjetti"] == Decimal("500.00")
    assert feb_mat["Ero"] == Decimal("-500.00")
    assert feb_mat["Ero %"] == Decimal("-100.00")

    feb_henk = indexed[("2025-02", "HENKILÖSTÖKULUT")]
    assert feb_henk["Toteutunut"] == Decimal("0.00")
    assert feb_henk["Budjetti"] == Decimal("1000.00")
    assert feb_henk["Ero"] == Decimal("-1000.00")
    assert feb_henk["Ero %"] == Decimal("-100.00")

    feb_muut = indexed[("2025-02", "LIIKETOIMINNAN MUUT KULUT")]
    assert feb_muut["Toteutunut"] == Decimal("1000.00")
    assert feb_muut["Budjetti"] == Decimal("800.00")
    assert feb_muut["Ero"] == Decimal("200.00")
    assert feb_muut["Ero %"] == Decimal("25.00")


def test_export_budget_report(tmp_path):
    filepath = tmp_path / "budjettivertailu_cleaned.csv"
    comparison_results = [
        {
            "Kuukausi": "2025-01",
            "Kategoria": "LIIKEVAIHTO",
            "Toteutunut": Decimal("2000.00"),
            "Budjetti": Decimal("3000.00"),
            "Ero": Decimal("-1000.00"),
            "Ero %": Decimal("-33.33"),
        }
    ]
    export_budget_report(comparison_results, str(filepath))

    assert filepath.exists()
    import csv

    with open(filepath, mode="r", encoding="utf-8") as f:
        reader = list(csv.reader(f, delimiter=";"))
        assert len(reader) == 2
        assert reader[0] == [
            "Kuukausi",
            "Kategoria",
            "Toteutunut",
            "Budjetti",
            "Ero",
            "Ero %",
        ]
        assert reader[1] == [
            "2025-01",
            "LIIKEVAIHTO",
            "2000,00",
            "3000,00",
            "-1000,00",
            "-33,33",
        ]


def test_export_budget_report_formula_injection_escaped(tmp_path):
    filepath = tmp_path / "budjetti_injection.csv"
    comparison_results = [
        {
            "Kuukausi": "=1+1",
            "Kategoria": "=cmd|' /c calc'!A1",
            "Toteutunut": Decimal("100.00"),
            "Budjetti": Decimal("100.00"),
            "Ero": Decimal("0.00"),
            "Ero %": Decimal("0.00"),
        }
    ]
    export_budget_report(comparison_results, str(filepath))

    content = filepath.read_text(encoding="utf-8")
    assert "'=1+1" in content
    assert "'=cmd" in content
    assert "\n=1+1;" not in content
    assert ";=cmd" not in content


def test_app_on_budget_edit_completed(tmp_path):
    import json
    from unittest.mock import patch

    from app import BookkeepingApp

    temp_config = tmp_path / "rebuild_config.json"
    initial_config = {
        "sallitut_vastatilit": [1701],
        "budget": {
            "LIIKEVAIHTO": 3000.0,
            "MATERIAALIT JA PALVELUT": 500.0,
            "HENKILÖSTÖKULUT": 1000.0,
            "LIIKETOIMINNAN MUUT KULUT": 800.0,
        },
    }
    with open(temp_config, "w", encoding="utf-8") as f:
        json.dump(initial_config, f)

    with (
        patch("app.dir_path", str(tmp_path)),
        patch.object(BookkeepingApp, "run_rebuild") as mock_rebuild,
    ):
        app_inst = BookkeepingApp()
        app_inst.on_budget_edit_completed(
            {
                "LIIKEVAIHTO": 4500.0,
                "MATERIAALIT JA PALVELUT": 700.0,
                "HENKILÖSTÖKULUT": 1200.0,
                "LIIKETOIMINNAN MUUT KULUT": 950.0,
            }
        )

        with open(temp_config, "r", encoding="utf-8") as f:
            updated_cfg = json.load(f)

        assert updated_cfg["budget"]["LIIKEVAIHTO"] == 4500.0
        assert updated_cfg["budget"]["MATERIAALIT JA PALVELUT"] == 700.0
        assert updated_cfg["budget"]["HENKILÖSTÖKULUT"] == 1200.0
        assert updated_cfg["budget"]["LIIKETOIMINNAN MUUT KULUT"] == 950.0
        assert updated_cfg["sallitut_vastatilit"] == [1701]

        mock_rebuild.assert_called_once()


def test_app_action_print_reports():
    from unittest.mock import patch

    from app import BookkeepingApp

    with (
        patch.object(BookkeepingApp, "run_worker") as mock_run_worker,
        patch.object(BookkeepingApp, "notify") as mock_notify,
    ):
        app_inst = BookkeepingApp()
        app_inst.selected_year = "2025"
        app_inst.action_print_reports()

        mock_notify.assert_any_call(
            "Tulostetaan PDF-raportteja...", title="Tulostus käynnistetty"
        )
        mock_run_worker.assert_called_once()
        # Clean up the coroutine to avoid RuntimeWarning
        coro = mock_run_worker.call_args[0][0]
        coro.close()


def test_app_action_edit_company(tmp_path):
    import json
    from unittest.mock import patch

    from app import BookkeepingApp

    temp_config = tmp_path / "rebuild_config.json"
    initial_config = {
        "company_name": "Initial OY",
        "business_id": "111-1",
        "company_form": "oy",
        "kotipaikka": "Helsinki",
    }
    with open(temp_config, "w", encoding="utf-8") as f:
        json.dump(initial_config, f)

    with (
        patch("app.dir_path", str(tmp_path)),
        patch.object(BookkeepingApp, "push_screen") as mock_push_screen,
    ):
        app_inst = BookkeepingApp()
        app_inst.edit_company()

        mock_push_screen.assert_called_once()
        callback = mock_push_screen.call_args[0][1]

        # Test callback updates config
        with patch.object(app_inst, "run_rebuild") as mock_rebuild:
            callback(
                {
                    "company_name": "New Name OY",
                    "business_id": "222-2",
                    "company_form": "oy",
                    "kotipaikka": "Tampere",
                }
            )

            with open(temp_config, "r", encoding="utf-8") as f:
                updated_cfg = json.load(f)

            assert updated_cfg["company_name"] == "New Name OY"
            assert updated_cfg["business_id"] == "222-2"
            assert updated_cfg["company_form"] == "oy"
            assert updated_cfg["kotipaikka"] == "Tampere"
            mock_rebuild.assert_called_once()


def test_calculate_suggested_class():
    from app import BookkeepingApp

    app_inst = BookkeepingApp()

    # 1. Test MIKRO (all under limits)
    app_inst.account_rows = {
        "3000": [{"Debet €": "0.00", "Kredit €": "100000.00"}],  # Turnover = 100 000
        "1000": [{"Debet €": "50000.00", "Kredit €": "0.00"}],  # Assets = 50 000
    }
    suggestion, turnover, assets = app_inst.calculate_suggested_class(
        personnel_average=5
    )
    assert suggestion == "MIKRO"
    assert turnover == 100000.0
    assert assets == 50000.0

    # 2. Test PIEN (exceeds two micro limits: net turnover 1M > 900k, assets 500k > 450k)
    app_inst.account_rows = {
        "3000": [{"Debet €": "0.00", "Kredit €": "1000000.00"}],  # Turnover = 1M
        "1000": [{"Debet €": "500000.00", "Kredit €": "0.00"}],  # Assets = 500k
    }
    suggestion, turnover, assets = app_inst.calculate_suggested_class(
        personnel_average=2
    )
    assert suggestion == "PIEN"
    assert turnover == 1000000.0
    assert assets == 500000.0

    # 3. Test ISO (exceeds two small limits: net turnover 16M > 15M, assets 8M > 7.5M)
    app_inst.account_rows = {
        "3000": [{"Debet €": "0.00", "Kredit €": "16000000.00"}],  # Turnover = 16M
        "1000": [{"Debet €": "8000000.00", "Kredit €": "0.00"}],  # Assets = 8M
    }
    suggestion, turnover, assets = app_inst.calculate_suggested_class(
        personnel_average=60
    )
    assert suggestion == "ISO"
    assert turnover == 16000000.0
    assert assets == 8000000.0
