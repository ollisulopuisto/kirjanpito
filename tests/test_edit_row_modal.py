"""Tilinvalintadialogin ehdotuslista.

Lista täytetään uudelleen jokaisella näppäimenpainalluksella, joten se
törmää samaan Textualin sudenkuoppaan kuin tarkistuslista: ListView.clear
palauttaa AwaitRemoven eikä poista mitään heti. Vika oli aiemmin kierretty
antamalla riveille satunnainen uuid-pääte id:hen - se esti kaatumisen mutta
jätti vanhat ehdotukset listaan.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from textual.app import App
from textual.widgets import Input, ListView

import app as A

CHART = {
    "1910": "Pankkitili 1",
    "2871": "Ostovelat",
    "2941": "Siirtovelat",
    "8510": "Matkapuhelinkulut",
}


class Host(App):
    """Pelkkä alusta dialogille: dialogi tarvitsee isäntäsovelluksen."""

    def __init__(self):
        super().__init__()
        self.result = None

    def on_mount(self) -> None:
        self.push_screen(
            A.EditRowModal("T001/26", 0, "1910", "Selite", CHART),
            callback=lambda r: setattr(self, "result", r),
        )


def suggestion_ids(pilot):
    # Dialogi on oma ruutunsa, joten haku tehdään siitä eikä sovelluksesta.
    listing = pilot.app.screen.query_one("#suggestions-list", ListView)
    return [item.id for item in listing.children]


@pytest.mark.asyncio
async def test_the_first_suggestions_are_the_whole_chart():
    async with Host().run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        assert suggestion_ids(pilot) == ["acc-1910", "acc-2871", "acc-2941", "acc-8510"]


@pytest.mark.asyncio
async def test_typing_replaces_the_suggestions_instead_of_adding_to_them():
    """Vanhat ehdotukset eivät saa jäädä listaan uusien perään."""
    async with Host().run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pilot.app.screen.query_one("#acc-input", Input).value = "28"
        await pilot.pause()

        assert suggestion_ids(pilot) == ["acc-2871"]


@pytest.mark.asyncio
async def test_the_list_survives_repeated_typing():
    """Jokainen painallus täyttää listan uudelleen; id:t ovat kiinteät.

    Ilman tyhjennyksen odottamista tämä kaatuu DuplicateIdsiin - tai,
    uuid-kiertotien kanssa, kerää ehdotukset päällekkäin.
    """
    async with Host().run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        field = pilot.app.screen.query_one("#acc-input", Input)

        for value in ("2", "29", "294", "29", "2", ""):
            field.value = value
            await pilot.pause()

        assert suggestion_ids(pilot) == [
            "acc-1910", "acc-2871", "acc-2941", "acc-8510",
        ]


@pytest.mark.asyncio
async def test_the_account_number_is_readable_from_the_id():
    """Valinta lukee tilinumeron id:stä, joten sen on oltava siinä sellaisenaan."""
    async with Host().run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        for item_id in suggestion_ids(pilot):
            assert item_id.split("-")[1] in CHART
