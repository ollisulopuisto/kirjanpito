"""Tarkistusten kokoaminen yhdeksi näkymäksi.

Seitsemän tarkistusta oli seitsemänä välilehtenä viidentoista joukossa, ja
niiden tila selvisi vain avaamalla ne yksitellen - useimmiten todetakseen,
ettei missään ole mitään.

Testit tarkistavat rakenteen eivätkä lukuja: luvut tulevat oikeasta
kirjanpidosta ja muuttuvat aina kun jotain kirjataan.
"""

import asyncio
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from textual.widgets import ContentSwitcher, ListView, TabbedContent

import app as A
import rebuild_accounting

CHECKS = [
    "check-unmatched",
    "check-duplicates",
    "check-internal",
    "check-gap",
    "check-account",
    "check-neg",
    "check-missing-pdf",
]


# Raskaat kansiot jäävät kopioimatta: kuitit on 18 Mt PDF:iä, joita ei
# tässä lueta lainkaan, ja tositteet 3 Mt samaa.
SANDBOX_SKIP = shutil.ignore_patterns("kuitit", "tositteet")

REAL_ROOT = A.dir_path


@pytest.fixture(autouse=True)
def no_receipt_scan(monkeypatch):
    """Kuittikansion luku pois: se avaa kymmeniä PDF:iä eikä liity tähän."""
    monkeypatch.setattr(A, "scan_receipt_folder", lambda *a, **k: [])


@pytest.fixture(autouse=True)
def sandbox_root(tmp_path, monkeypatch):
    """Sovellus ajetaan kopioon, ei oikeaan kirjanpitoon.

    Sovellus kirjoittaa accounting.db:hen jo avatessaan tilikauden, joten
    pelkkä rakenteen lukeminen muutti oikeaa tietokantaa joka testiajolla.
    Luvut halutaan silti oikeasta kirjanpidosta - rakenne riippuu siitä,
    mitä tarkistuksia aineistosta syntyy - joten kopio eikä keksitty
    aineisto.
    """
    year = A.default_selected_year
    source_year = os.path.join(REAL_ROOT, year)
    if not os.path.isdir(source_year):
        return  # needs_books() ohittaa testin.

    root = tmp_path / "kirjanpito"
    root.mkdir()
    shutil.copytree(source_year, root / year, ignore=SANDBOX_SKIP, symlinks=True)
    for name in ("tilikartta.csv", "rebuild_config.json", "accounting.db"):
        src = os.path.join(REAL_ROOT, name)
        if os.path.exists(src):
            shutil.copy(src, root / name)

    # dir_path ja root_dir on laskettu moduulitasolla, joten pelkkä
    # KIRJANPITO_ROOT ei riitä: ne on paikattava erikseen.
    monkeypatch.setenv("KIRJANPITO_ROOT", str(root))
    monkeypatch.setattr(A, "dir_path", str(root))
    monkeypatch.setattr(rebuild_accounting, "root_dir", str(root))


async def ready(pilot):
    """Odottaa aineiston latauksen.

    Käyttöliittymä piirretään ennen latausta, joten pelkkä pause palaisi
    tyhjään näkymään.
    """
    await pilot.app.initial_load_complete.wait()
    await pilot.pause()


def needs_books():
    year_dir = os.path.join(REAL_ROOT, A.default_selected_year)
    if not os.path.isdir(year_dir):
        pytest.skip("tilikauden kansiota ei ole")


@pytest.mark.asyncio
async def test_the_top_menu_is_no_longer_fifteen_tabs():
    needs_books()
    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)
        tabs = pilot.app.query_one("#main_tabs", TabbedContent)
        ids = [pane.id for pane in tabs.query("#main_tabs > ContentSwitcher > TabPane")]

    assert "checks_tab" in ids
    assert len(ids) <= 10
    # Tarkistukset eivät ole enää omia välilehtiään.
    for gone in ("unmatched_tab", "duplicates_tab", "gap_tab", "missing_pdf_tab"):
        assert gone not in ids


@pytest.mark.asyncio
async def test_every_check_is_listed_with_its_own_table():
    needs_books()
    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)
        pilot.app.query_one("#main_tabs", TabbedContent).active = "checks_tab"
        await pilot.pause()
        listing = pilot.app.query_one("#checks-list", ListView)
        ids = [item.id for item in listing.children]

    assert ids == CHECKS


@pytest.mark.asyncio
async def test_moving_in_the_list_changes_the_table():
    """Nuolinäppäin riittää; valintaa ei tarvitse vahvistaa erikseen."""
    needs_books()
    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)
        pilot.app.query_one("#main_tabs", TabbedContent).active = "checks_tab"
        await pilot.pause()

        listing = pilot.app.query_one("#checks-list", ListView)
        switcher = pilot.app.query_one("#checks-switcher", ContentSwitcher)

        listing.index = CHECKS.index("check-missing-pdf")
        await pilot.pause()
        assert switcher.current == "check-missing-pdf"

        listing.index = CHECKS.index("check-gap")
        await pilot.pause()
        assert switcher.current == "check-gap"


@pytest.mark.asyncio
async def test_the_list_survives_being_filled_twice():
    """Tilikauden vaihto täyttää listan uudelleen.

    ListView.clear palauttaa AwaitRemoven eikä poista mitään heti.
    Odottamatta jätettynä vanhat rivit olivat yhä paikallaan kun uudet
    lisättiin, ja koska rivien id:t ovat kiinteät, toinen täyttö kaatoi
    sovelluksen DuplicateIdsiin. Ensimmäinen täyttö ei paljasta sitä.
    """
    needs_books()
    rows = [(target, target, 0) for target in CHECKS]

    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)
        pilot.app.query_one("#main_tabs", TabbedContent).active = "checks_tab"
        await pilot.pause()

        await pilot.app.populate_checks(rows)
        await pilot.pause()
        await pilot.app.populate_checks(rows)
        await pilot.pause()

        ids = [item.id for item in pilot.app.query_one("#checks-list", ListView).children]

    assert ids == CHECKS, f"rivit kahdentuivat: {ids}"


@pytest.mark.asyncio
async def test_overlapping_refreshes_do_not_collide():
    """Tilikauden vaihto kesken edellisen päivityksen kaatoi sovelluksen.

    Päivitys odottaa välillä, ja juuri se odotus päästi toisen ajon
    lomittain ensimmäisen kanssa. Kumpikin lisäsi tarkistusrivit kiinteillä
    id:illä, joten jälkimmäinen törmäsi ensimmäiseen DuplicateIdsiin.
    Tyhjennyksen odottaminen ei yksin riitä.
    """
    needs_books()
    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)

        await asyncio.gather(
            pilot.app.refresh_all_data(),
            pilot.app.refresh_all_data(),
            pilot.app.refresh_all_data(),
        )
        await pilot.pause()

        ids = [item.id for item in pilot.app.query_one("#checks-list", ListView).children]

    assert ids == CHECKS, f"rivit kahdentuivat: {ids}"


@pytest.mark.asyncio
async def test_a_refresh_arriving_mid_run_is_not_queued_five_times():
    """Viidesti painettu vuodenvaihto ei saa ajaa päivitystä viidesti.

    Vain viimeinen tilikausi on se, joka halutaan näkyviin, joten kesken
    tullut pyyntö korvaa edellisen odottavan sen sijaan että jonottaisi.
    """
    needs_books()
    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)

        runs = []
        original = pilot.app._refresh_all_data_once

        async def counting(stdout=""):
            runs.append(stdout)
            await original(stdout)

        pilot.app._refresh_all_data_once = counting
        await asyncio.gather(*(pilot.app.refresh_all_data() for _ in range(5)))

    # Yksi ajo käynnissä + yksi yhdistetty jälkiajo, ei viittä.
    assert len(runs) == 2, f"ajoja {len(runs)}"


# -- katselu ei rakenna -----------------------------------------------------


def _count_rebuilds(monkeypatch):
    """Laskee rebuild_accounting.py:n aliprosessikutsut."""
    calls = []
    real_run = A.subprocess.run

    def run(cmd, *args, **kwargs):
        if any("rebuild_accounting" in str(part) for part in cmd):
            calls.append(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(A.subprocess, "run", run)
    return calls


def _write_saved_checks(newer_than_ledger):
    """Tallennettu tarkistustuloste hiekkalaatikkoon, pääkirjaa uudempi tai vanhempi."""
    year_dir = os.path.join(A.dir_path, A.default_selected_year)
    ledger = os.path.join(year_dir, "pääkirja_cleaned.csv")
    saved = os.path.join(year_dir, "raportit", "tarkistukset.txt")
    os.makedirs(os.path.dirname(saved), exist_ok=True)
    with open(saved, "w", encoding="utf-8") as f:
        f.write("================ VERIFICATION CHECKS ================\n")
    ledger_time = os.path.getmtime(ledger)
    offset = 60 if newer_than_ledger else -60
    os.utime(saved, (ledger_time + offset, ledger_time + offset))


@pytest.mark.asyncio
async def test_viewing_a_year_does_not_rebuild_the_books(monkeypatch):
    """Katselu lukee tallennetun tarkistustulosteen eikä rakenna uudelleen.

    Aiemmin jokainen päivitys - käynnistys ja jokainen tilikauden vaihto -
    ajoi koko jälleenrakennuksen aliprosessina vain lukeakseen sen
    tulosteen. Se maksoi viisi sekuntia joka kerta ja kirjoitti pääkirjan
    uusiksi pelkän katsomisen takia.
    """
    needs_books()
    _write_saved_checks(newer_than_ledger=True)
    rebuilds = _count_rebuilds(monkeypatch)

    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)

    assert rebuilds == [], f"katselu rakensi kirjanpidon: {rebuilds}"


@pytest.mark.asyncio
async def test_a_stale_saved_result_is_not_trusted(monkeypatch):
    """Komentoriviltä ajettu rakennus kirjoittaa pääkirjan mutta ei tulostetta.

    Silloin tallennettu tuloste kuvaa edellistä kirjanpitoa, eikä sitä saa
    näyttää nykyisen tilana.
    """
    needs_books()
    _write_saved_checks(newer_than_ledger=False)
    rebuilds = _count_rebuilds(monkeypatch)

    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)

    assert rebuilds, "vanhentunut tuloste näytettiin nykyisen tilana"


@pytest.mark.asyncio
async def test_switching_to_a_locked_year_does_not_rebuild(monkeypatch):
    """Lukitusruudun ohjelmallinen asetus ei saa näyttää klikkaukselta.

    Päivitys asettaa ruudun tilikauden lukituksen mukaan. Aiemmin se tehtiin
    lipun suojassa, mutta Textual toimittaa Checkbox.Changedin viestinä
    vasta lipun nollauksen jälkeen - käsittelijä luuli käyttäjän
    klikanneen ja käynnisti jälleenrakennuksen, lukitulle vuodelle
    --finalize-lipulla.
    """
    needs_books()
    rebuilds = []
    monkeypatch.setattr(
        A.BookkeepingApp, "run_rebuild", lambda self: rebuilds.append(self.selected_year)
    )
    # Hiekkalaatikon tilikausi lukituksi, jotta ruutu vaihtaa tilaa.
    year = A.default_selected_year
    await asyncio.to_thread(Path(A.dir_path, year, "locked").write_text, "testi")

    async with A.BookkeepingApp().run_test(size=(200, 50)) as pilot:
        await ready(pilot)
        await pilot.app.refresh_all_data()
        await pilot.pause()

    assert rebuilds == [], f"tilikauden avaus käynnisti rakennuksen: {rebuilds}"
