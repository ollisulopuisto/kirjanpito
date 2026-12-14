import json
import os
import re
import zipfile
from pathlib import Path

import pytest

from archive import create_compliance_archive


def test_create_compliance_archive(tmp_path):
    # Setup directories
    root_dir = tmp_path / "root"
    year_dir = root_dir / "2025"
    os.makedirs(root_dir, exist_ok=True)
    os.makedirs(year_dir, exist_ok=True)

    # 1. Setup config files
    config_data = {
        "company_name": "Testiyritys Oy",
        "business_id": "9876543-2",
        "kotipaikka": "Tampere",
        "company_form": "oy",
    }
    with open(root_dir / "rebuild_config.json", "w", encoding="utf-8") as f:
        json.dump(config_data, f)

    with open(root_dir / "rebuild_overrides.json", "w", encoding="utf-8") as f:
        json.dump({"overrides": []}, f)

    # 2. Setup dummy clean ledger files
    clean_files = [
        "päiväkirja_cleaned.csv",
        "pääkirja_cleaned.csv",
        "tase_cleaned.csv",
        "tuloslaskelma_cleaned.csv",
        "alv_cleaned.csv",
        "budjettivertailu_cleaned.csv",
        "tilinpaatos.txt",
        "tilinpaatos.pdf",
        "statement_2025_wise.csv",
    ]
    for filename in clean_files:
        with open(year_dir / filename, "w", encoding="utf-8") as f:
            f.write(f"Dummy content for {filename}")

    # 2.5 Setup dummy tositteet folder with files
    tositteet_folder = year_dir / "tositteet"
    os.makedirs(tositteet_folder, exist_ok=True)
    with open(tositteet_folder / "receipt_001.pdf", "w", encoding="utf-8") as f:
        f.write("Receipt 1 PDF content")
    with open(tositteet_folder / "invoice_abc.png", "w", encoding="utf-8") as f:
        f.write("Invoice ABC PNG content")

    # 2.6 Setup dummy liitteet folder with files
    liitteet_folder = year_dir / "liitteet"
    os.makedirs(liitteet_folder, exist_ok=True)
    with open(liitteet_folder / "tax_decision.pdf", "w", encoding="utf-8") as f:
        f.write("Tax Decision PDF content")

    # 3. Create the compliance archive
    zip_path = create_compliance_archive(str(year_dir), "2025", str(root_dir))

    assert os.path.exists(zip_path)
    assert zip_path.endswith(".zip")
    assert re.search(r"tilikausiarkisto_Testiyritys_Oy-[0-9a-f]{8}_2025\.zip$", zip_path)

    # 4. Verify ZIP contents
    with zipfile.ZipFile(zip_path, "r") as zipf:
        namelist = zipf.namelist()

        # Verify required metadata files
        assert "luettelo_aineistoista.txt" in namelist
        assert "checksums.sha256" in namelist

        # Verify target accounting files are packed
        for filename in clean_files:
            assert filename in namelist
        assert "rebuild_config.json" in namelist
        assert "rebuild_overrides.json" in namelist

        # Verify content of luettelo_aineistoista
        index_txt = zipf.read("luettelo_aineistoista.txt").decode("utf-8")
        assert "Testiyritys Oy" in index_txt
        assert "9876543-2" in index_txt
        assert "Tampere" in index_txt
        assert "tilinpaatos.pdf" in index_txt

        # Verify content of checksums
        checksums_txt = zipf.read("checksums.sha256").decode("utf-8")
        assert "päiväkirja_cleaned.csv" in checksums_txt
        assert "rebuild_config.json" in checksums_txt

        # Verify subdirectory files are packed and listed
        assert "tositteet/receipt_001.pdf" in namelist
        assert "tositteet/invoice_abc.png" in namelist
        assert "tositteet/receipt_001.pdf" in checksums_txt
        assert "tositteet/invoice_abc.png" in checksums_txt

        assert "liitteet/tax_decision.pdf" in namelist
        assert "liitteet/tax_decision.pdf" in checksums_txt


def _setup_minimal_archive_dir(tmp_path, config_data):
    root_dir = tmp_path / "root"
    year_dir = root_dir / "2025"
    os.makedirs(year_dir, exist_ok=True)
    with open(root_dir / "rebuild_config.json", "w", encoding="utf-8") as f:
        json.dump(config_data, f)
    with open(year_dir / "päiväkirja_cleaned.csv", "w", encoding="utf-8") as f:
        f.write("dummy")
    return str(year_dir), str(root_dir)


def test_archive_filename_cannot_escape_year_dir_via_company_name(tmp_path):
    """Yrityksen nimi tulee konfiguraatiosta eikä se saa siirtää
    arkistoa year_dir-hakemiston ulkopuolelle polkunerottimilla."""
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "../../paha_yritys"}
    )
    zip_path = create_compliance_archive(year_dir, "2025", root_dir)
    assert os.path.exists(zip_path)
    year_dir_real = os.path.realpath(year_dir)
    assert os.path.realpath(zip_path).startswith(year_dir_real + os.sep)
    assert "/" not in os.path.basename(zip_path)[:-4]


def test_archive_filename_cannot_escape_year_dir_via_year(tmp_path):
    """Tilikausivuosi on myös tiedostonimen osa eikä saa sisältää polkuja."""
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "Testiyritys Oy"}
    )
    zip_path = create_compliance_archive(year_dir, "../../2024", root_dir)
    assert os.path.exists(zip_path)
    year_dir_real = os.path.realpath(year_dir)
    assert os.path.realpath(zip_path).startswith(year_dir_real + os.sep)


def test_archive_filename_keeps_finnish_letters_and_spaces_as_underscores(tmp_path):
    """Tavallinen suomalainen yritysnimi säilyy luettavana tiedostonimessä."""
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "Äijälän Konepaja Oy"}
    )
    zip_path = create_compliance_archive(year_dir, "2025", root_dir)
    assert re.fullmatch(
        r"tilikausiarkisto_Äijälän_Konepaja_Oy-[0-9a-f]{8}_2025\.zip",
        os.path.basename(zip_path),
    )


def test_traversal_regression_reaches_the_escape_path(tmp_path):
    """Nimi '/../../x' tekee polusta 'tilikausiarkisto_/../../x_2025.zip', joka
    pakenee year_dir-hakemistosta vasta kun välihakemisto 'tilikausiarkisto_'
    on olemassa. Ilman sitä vanha koodi kaatuu FileNotFoundErroriin eikä
    koskaan kirjoita ulos, joten testi ei todistaisi mitään. Luodaan
    välihakemisto, jotta vanha toteutus todella pakenisi."""
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "/../../paha_yritys"}
    )
    os.makedirs(os.path.join(year_dir, "tilikausiarkisto_"), exist_ok=True)
    zip_path = create_compliance_archive(year_dir, "2025", root_dir)
    assert os.path.dirname(os.path.realpath(zip_path)) == os.path.realpath(year_dir)
    escaped = [n for n in os.listdir(root_dir) if n.endswith(".zip")]
    assert escaped == []


def test_distinct_company_names_get_distinct_archives(tmp_path):
    """'A+B Oy' ja 'A B Oy' siistiytyvät samaan nimeen; toisen pakkauksen ei
    pidä typistää toisen tilikausiarkistoa (ZipFile 'w' tyhjentää tiedoston)."""
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "A+B Oy"}
    )
    first = create_compliance_archive(year_dir, "2025", root_dir)
    with open(first, "rb") as f:
        first_bytes = f.read()

    with open(os.path.join(root_dir, "rebuild_config.json"), "w", encoding="utf-8") as f:
        json.dump({"company_name": "A B Oy"}, f)
    second = create_compliance_archive(year_dir, "2025", root_dir)

    assert first != second
    with open(first, "rb") as f:
        assert f.read() == first_bytes
    with zipfile.ZipFile(first) as z:
        assert "A+B Oy" in z.read("luettelo_aineistoista.txt").decode("utf-8")
    with zipfile.ZipFile(second) as z:
        assert "A B Oy" in z.read("luettelo_aineistoista.txt").decode("utf-8")


def test_same_company_regenerates_same_archive_path(tmp_path):
    """Sama yritys ja vuosi antavat aina saman tiedostonimen (uudelleenajo
    korvaa oman vanhan arkistonsa)."""
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "A+B Oy"}
    )
    assert create_compliance_archive(year_dir, "2025", root_dir) == (
        create_compliance_archive(year_dir, "2025", root_dir)
    )


def test_plain_name_that_looks_like_a_digested_name_does_not_collide(tmp_path):
    """'A+B Oy' saa tiivisteen; kirjaimellinen nimi 'A B Oy-<sama tiiviste>'
    siistiytyisi samaksi, ellei tiivistettä liitetä kaikkiin nimiin."""
    from archive import _sanitize_filename_component

    suffix = _sanitize_filename_component("A+B Oy").rsplit("-", 1)[1]
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "A+B Oy"}
    )
    first = create_compliance_archive(year_dir, "2025", root_dir)
    with open(first, "rb") as f:
        first_bytes = f.read()

    with open(os.path.join(root_dir, "rebuild_config.json"), "w", encoding="utf-8") as f:
        json.dump({"company_name": f"A B Oy-{suffix}"}, f)
    second = create_compliance_archive(year_dir, "2025", root_dir)

    assert first != second
    with open(first, "rb") as f:
        assert f.read() == first_bytes


def _write_legacy_archive(year_dir, filename, company_name):
    path = os.path.join(year_dir, filename)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("luettelo_aineistoista.txt", f"- Yrityksen nimi: {company_name}\n")
    return path


def test_stale_pre_digest_archive_of_the_same_company_is_set_aside(tmp_path):
    """Päivityksen jälkeen vanhan nimen arkisto ei jää uuden viereen
    kelvolliselta näyttävänä: sama yritys -> vanha siirtyy .korvattu-päätteelle
    (ei poisteta)."""
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "A+B Oy"}
    )
    legacy = _write_legacy_archive(year_dir, "tilikausiarkisto_A_B_Oy_2025.zip", "A+B Oy")
    new = create_compliance_archive(year_dir, "2025", root_dir)
    assert os.path.exists(new)
    assert not os.path.exists(legacy)
    assert os.path.exists(legacy + ".korvattu")


def test_pre_digest_archive_of_another_company_is_left_alone(tmp_path):
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "A+B Oy"}
    )
    legacy = _write_legacy_archive(year_dir, "tilikausiarkisto_A_B_Oy_2025.zip", "A B Oy")
    create_compliance_archive(year_dir, "2025", root_dir)
    assert os.path.exists(legacy)
    assert not os.path.exists(legacy + ".korvattu")


def test_unreadable_pre_digest_archive_is_left_alone(tmp_path):
    year_dir, root_dir = _setup_minimal_archive_dir(
        tmp_path, {"company_name": "Testiyritys Oy"}
    )
    legacy = os.path.join(year_dir, "tilikausiarkisto_Testiyritys_Oy_2025.zip")
    with open(legacy, "wb") as f:
        f.write(b"not a zip")
    create_compliance_archive(year_dir, "2025", root_dir)
    assert os.path.exists(legacy)


def test_new_archive_never_overwrites_another_companys_archive(tmp_path):
    import hashlib

    digest = hashlib.sha256(b"A+B Oy").hexdigest()[:8]
    other = f"A B Oy-{digest}"
    year_dir, root_dir = _setup_minimal_archive_dir(tmp_path, {"company_name": "A+B Oy"})
    victim = _write_legacy_archive(
        year_dir, f"tilikausiarkisto_A_B_Oy-{digest}_2025.zip", other
    )
    before = Path(victim).read_bytes()
    with pytest.raises(FileExistsError):
        create_compliance_archive(year_dir, "2025", root_dir)
    assert Path(victim).read_bytes() == before


def test_repeated_set_aside_keeps_the_earlier_korvattu_copy(tmp_path):
    year_dir, root_dir = _setup_minimal_archive_dir(tmp_path, {"company_name": "A+B Oy"})
    legacy = _write_legacy_archive(year_dir, "tilikausiarkisto_A_B_Oy_2025.zip", "A+B Oy")
    create_compliance_archive(year_dir, "2025", root_dir)
    first = Path(legacy + ".korvattu").read_bytes()
    # The legacy ZIP comes back (restored from a backup), then we regenerate.
    legacy = _write_legacy_archive(year_dir, "tilikausiarkisto_A_B_Oy_2025.zip", "A+B Oy")
    restored = Path(legacy).read_bytes()
    create_compliance_archive(year_dir, "2025", root_dir)
    assert Path(legacy + ".korvattu").read_bytes() == first
    assert Path(legacy + ".korvattu.1").read_bytes() == restored


def test_stale_archive_with_a_digested_custom_year_is_set_aside(tmp_path):
    from archive import _master_sanitize

    year_dir, root_dir = _setup_minimal_archive_dir(tmp_path, {"company_name": "Test Oy"})
    name = f"tilikausiarkisto_{_master_sanitize('Test Oy')}_{_master_sanitize('2024_2025')}.zip"
    assert "-" in name.rsplit("_", 1)[1]  # the year component carries a digest
    legacy = _write_legacy_archive(year_dir, name, "Test Oy")
    create_compliance_archive(year_dir, "2024_2025", root_dir)
    assert not os.path.exists(legacy)
    assert os.path.exists(legacy + ".korvattu")
