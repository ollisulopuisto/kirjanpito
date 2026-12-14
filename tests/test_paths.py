import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import paths

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_project_root_defaults_to_user_config_not_repo_dir(monkeypatch, tmp_path):
    monkeypatch.delenv(paths.ENV_ROOT, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert paths.project_root() == str(tmp_path / "kirjanpito")
    assert paths.project_root() != REPO_DIR


def test_project_root_is_independent_of_cwd(monkeypatch, tmp_path):
    monkeypatch.delenv(paths.ENV_ROOT, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.chdir(tmp_path)
    assert paths.project_root() == str(tmp_path / "cfg" / "kirjanpito")


def test_shipped_templates_are_read_from_the_code_when_the_data_root_has_none(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.ENV_ROOT, str(tmp_path))
    assert paths.tilikartta_path() == paths.normalize_path(os.path.join(REPO_DIR, "tilikartta.csv"))
    (tmp_path / "tilikartta.csv").write_text("1910;Pankki\n", encoding="utf-8")
    assert paths.tilikartta_path() == str(tmp_path / "tilikartta.csv")


def test_project_root_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.ENV_ROOT, str(tmp_path))
    assert paths.project_root() == str(tmp_path)


def test_project_root_env_override_expands_user(monkeypatch):
    monkeypatch.setenv(paths.ENV_ROOT, "~/kirjanpito-data")
    assert paths.project_root() == os.path.join(
        os.path.expanduser("~"), "kirjanpito-data"
    )


def test_root_for_data_dir_handles_relative_path(monkeypatch, tmp_path):
    """Regression: os.path.dirname("v6") is "", silently rooting the project
    at the current working directory instead of the year folder's parent."""
    (tmp_path / "v6").mkdir()
    monkeypatch.chdir(tmp_path)

    assert paths.root_for_data_dir("v6") == str(tmp_path)


def test_root_for_data_dir_handles_absolute_path(tmp_path):
    year_dir = tmp_path / "2025"
    year_dir.mkdir()

    assert paths.root_for_data_dir(str(year_dir)) == str(tmp_path)


def test_derived_paths_follow_root(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.ENV_ROOT, str(tmp_path))

    assert paths.db_path() == str(tmp_path / "accounting.db")
    (tmp_path / "tilikartta.csv").write_text("", encoding="utf-8")
    assert paths.tilikartta_path() == str(tmp_path / "tilikartta.csv")
    assert paths.rebuild_config_path() == str(tmp_path / "rebuild_config.json")
    assert paths.data_dir("2025") == str(tmp_path / "2025")


def test_normalize_path_prefers_form_that_exists(tmp_path):
    # "pääkirja" differs byte-wise between macOS (NFD) and Linux (NFC).
    target = tmp_path / "pääkirja_cleaned.csv"
    target.write_text("x", encoding="utf-8")

    resolved = paths.normalize_path(str(target))
    assert os.path.exists(resolved)


def test_normalize_path_returns_nfc_when_missing(tmp_path):
    missing = str(tmp_path / "ei-ole.csv")
    assert paths.normalize_path(missing) == missing


def test_modules_share_one_normalize_path_implementation():
    """Four copies of normalize_path had drifted across the codebase."""
    import main
    import rebuild_accounting

    assert main.normalize_path is paths.normalize_path
    assert rebuild_accounting.normalize_path is paths.normalize_path


def test_no_hardcoded_home_directories_in_source():
    # Rakennettu osissa, ettei tämä tiedosto osu omaan tarkistukseensa.
    needles = ("/" + "Users/", "/" + "home/")
    offenders = []
    for dirpath, dirnames, filenames in os.walk(REPO_DIR):
        dirnames[:] = [
            d
            for d in dirnames
            if d not in {".venv", ".git", "__pycache__", "graphify-out", ".ruff_cache"}
        ]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            full = os.path.join(dirpath, name)
            with open(full, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, 1):
                    if any(needle in line for needle in needles):
                        offenders.append(f"{os.path.relpath(full, REPO_DIR)}:{lineno}")

    assert offenders == [], f"hardcoded absolute paths: {offenders}"


# --- kuittikansio ------------------------------------------------------


def test_the_receipt_folder_defaults_to_the_fiscal_year(monkeypatch):
    monkeypatch.delenv(paths.ENV_RECEIPTS, raising=False)
    monkeypatch.setattr(paths, "normalize_path", lambda p: p)
    monkeypatch.setattr("config.load_dotenv", lambda *a, **k: {})

    assert paths.receipt_inbox(2026).endswith(os.path.join("2026", "kuitit"))


def test_the_environment_beats_the_fiscal_year(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.ENV_RECEIPTS, str(tmp_path))
    assert paths.receipt_inbox(2026) == str(tmp_path)


def test_a_dotenv_value_is_used_when_the_environment_is_silent(monkeypatch, tmp_path):
    """Kuittikansiota ei jaksa antaa joka käynnistyksellä uudelleen."""
    monkeypatch.delenv(paths.ENV_RECEIPTS, raising=False)
    monkeypatch.setattr(
        "config.load_dotenv", lambda *a, **k: {paths.ENV_RECEIPTS: str(tmp_path)}
    )

    assert paths.receipt_inbox(2026) == str(tmp_path)


def test_the_environment_beats_the_dotenv(monkeypatch, tmp_path):
    real = tmp_path / "ymparistosta"
    real.mkdir()
    monkeypatch.setenv(paths.ENV_RECEIPTS, str(real))
    monkeypatch.setattr(
        "config.load_dotenv", lambda *a, **k: {paths.ENV_RECEIPTS: "/aivan/muualla"}
    )

    assert paths.receipt_inbox(2026) == str(real)


def test_an_empty_value_is_not_a_folder(monkeypatch):
    """Tyhjä KIRJANPITO_KUITIT= .env-tiedostossa tarkoittaa "ei asetettu"."""
    monkeypatch.delenv(paths.ENV_RECEIPTS, raising=False)
    monkeypatch.setattr(paths, "normalize_path", lambda p: p)
    monkeypatch.setattr("config.load_dotenv", lambda *a, **k: {paths.ENV_RECEIPTS: "  "})

    assert paths.receipt_inbox(2026).endswith(os.path.join("2026", "kuitit"))


# -- tiliotteiden löytäminen ------------------------------------------------


def _statement(directory, account_id, currency="EUR", end="2026-09-20"):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"statement_{account_id}_{currency}_2026-01-01_{end}.csv"
    path.write_text("TransferWise ID,Date,Amount\n", encoding="utf-8")
    return path


def test_statements_are_found_under_ajantasaiset(tmp_path):
    """Tiliotteet eivät ole tilikauden juuressa vaan ajantasaisissa.

    Pelkkä juuren listaus antoi tyhjän pankkiaineiston, jolloin
    täsmäytysnäkymä ei raportoinut yhtään poikkeamaa - ei siksi että
    kaikki täsmäsi, vaan siksi ettei mitään ollut tarkastettavana.
    """
    year = tmp_path / "2026"
    wanted = _statement(year / "tiliotteet" / "ajantasaiset", "100000002")
    year.mkdir(parents=True, exist_ok=True)

    assert paths.find_statements(str(year)) == {"100000002": str(wanted)}


def test_the_same_account_is_not_read_twice(tmp_path):
    """Vanha kopio juuressa ja tuore ajantasaisissa kahdentaisi tapahtumat."""
    year = tmp_path / "2026"
    fresh = _statement(year / "tiliotteet" / "ajantasaiset", "100000002",
                       end="2026-09-20")
    _statement(year, "100000002", end="2026-08-10")

    found = paths.find_statements(str(year))

    assert list(found) == ["100000002"]
    assert found["100000002"] == str(fresh)


def test_every_account_gets_its_own_statement(tmp_path):
    year = tmp_path / "2026"
    d = year / "tiliotteet" / "ajantasaiset"
    _statement(d, "100000002", "EUR")
    _statement(d, "100000004", "EUR")
    _statement(d, "100000001", "USD")

    assert sorted(paths.find_statements(str(year))) == [
        "100000001", "100000002", "100000004",
    ]


def test_a_year_without_statements_is_empty_not_an_error(tmp_path):
    (tmp_path / "2026").mkdir()
    assert paths.find_statements(str(tmp_path / "2026")) == {}
    assert paths.find_statements(str(tmp_path / "ei-ole")) == {}


def test_one_account_can_be_asked_by_id(tmp_path):
    year = tmp_path / "2026"
    wanted = _statement(year / "tiliotteet" / "ajantasaiset", "100000002")

    assert paths.find_statement_file(str(year), "100000002") == str(wanted)
    assert paths.find_statement_file(str(year), "999") is None
