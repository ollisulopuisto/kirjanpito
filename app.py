import asyncio
import collections
import csv
import json
import os
import subprocess
import sys
import threading
from decimal import Decimal
from typing import Any, ClassVar

from pdfminer.psexceptions import PSException
from pdfplumber.utils.exceptions import PdfminerException
from pypdfium2 import PdfiumError
from rich.markup import escape
from textual import on, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    ContentSwitcher,
    DataTable,
    Footer,
    Input,
    Label,
    ListItem,
    ListView,
    Select,
    Static,
    TabbedContent,
    TabPane,
)
from textual.widgets.data_table import CellDoesNotExist

from journal_order import date_key, entry_key
from logic import Tasmauttaja
from main import load_all_data
from paths import ENV_RECEIPTS, normalize_path, project_root, template_path

dir_path = project_root()
# Datakansio voi olla muualla (KIRJANPITO_ROOT), skripti on aina koodin vieressä.
REBUILD_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rebuild_accounting.py")

# Etsitään saatavilla olevat tilikausihakemistot (4-numeroiset kansiot)
available_years = sorted(
    [
        d
        for d in os.listdir(dir_path)
        if os.path.isdir(os.path.join(dir_path, d)) and d.isdigit() and len(d) == 4
    ]
)
default_selected_year = available_years[-1] if available_years else "2025"

# Tarkistetaan komentoriviparametrit
for arg in sys.argv:
    if arg.startswith("--year="):
        default_selected_year = arg.split("=")[1]
    elif arg in ["-y", "--year"] and len(sys.argv) > sys.argv.index(arg) + 1:
        default_selected_year = sys.argv[sys.argv.index(arg) + 1]
    elif arg.startswith("--kuitit="):
        # Komentorivi voittaa sekä ympäristömuuttujan että .env-tiedoston,
        # joten se asetetaan suoraan eikä setdefaultilla.
        os.environ[ENV_RECEIPTS] = arg.split("=", 1)[1]
    elif arg == "--kuitit" and len(sys.argv) > sys.argv.index(arg) + 1:
        os.environ[ENV_RECEIPTS] = sys.argv[sys.argv.index(arg) + 1]


def load_chart_of_accounts():
    """Lataa tilikartan tilinumerot ja nimet."""
    accounts = {}
    tilikartta_path = template_path(dir_path, "tilikartta.csv")
    if not os.path.exists(tilikartta_path):
        return accounts
    with open(tilikartta_path, "r", encoding="utf-8") as f:
        first_line = f.readline()
        delimiter = ";" if ";" in first_line else ","
        f.seek(0)
        reader = csv.reader(f, delimiter=delimiter)
        for parts in reader:
            if len(parts) >= 2:
                num = parts[0].strip()
                name = parts[1].strip().strip('"')
                if num.isdigit():
                    accounts[num] = name
    return accounts


def format_money(val_str):
    if not val_str:
        return ""
    try:
        val = float(val_str.replace(",", ".").replace(" ", ""))
        return f"{val:.2f} €"
    except ValueError:
        return val_str


def get_account_color(acc_str: str) -> str:
    if not acc_str.isdigit():
        return "white"
    num = int(acc_str)
    if 1000 <= num < 2000:
        return "cyan"
    if 2000 <= num < 3000:
        return "magenta"
    if 3000 <= num < 4000:
        return "green"
    if 4000 <= num < 5000:
        return "yellow"
    if 5000 <= num < 6000:
        return "blue"
    if 6000 <= num < 9000:
        return "red"
    if 9000 <= num <= 9999:
        return "red"
    return "white"


def get_voucher_totals(rows):
    deb_sum = 0.0
    kred_sum = 0.0
    for r in rows:
        deb_str = r.get("Debet €", "").replace(",", ".").replace(" ", "")
        kred_str = r.get("Kredit €", "").replace(",", ".").replace(" ", "")
        try:
            deb_sum += float(deb_str) if deb_str else 0.0
        except ValueError:
            pass
        try:
            kred_sum += float(kred_str) if kred_str else 0.0
        except ValueError:
            pass
    return deb_sum, kred_sum


def get_tili_num(r):
    tili = r.get("Tili", "")
    if not tili:
        return ""
    parts = tili.split()
    return parts[0] if parts else ""


class EditRowModal(ModalScreen):
    """Dialogi vientirivin tilinumeron muokkaamiseksi."""

    CSS = """
    #custom-header {
        height: 1;
        dock: top;
        background: $primary;
        color: $text;
        content-align: center middle;
    }
    #app-main-title {
        text-style: bold;
    }
    #app-year-title {
        color: yellow;
        text-style: bold;
        margin-left: 2;
    }
    #app-wise-balance {
        color: $text-muted;
        margin-left: 3;
    }
    HeaderTitle {
        color: yellow;
        text-style: bold;
    }

    EditAccountModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }
    
    #modal-container {
        width: 70;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    
    #acc-input {
        margin: 1 0;
    }
    
    #suggestions-list {
        height: 10;
        border: round $primary-muted;
        margin-bottom: 1;
        background: $panel;
    }
    
    #btn-container {
        layout: horizontal;
        align: right middle;
        margin-top: 1;
    }
    
    .modal-btn {
        margin-left: 1;
    }
    """

    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(
        self,
        tosite: str,
        row_idx: int,
        current_tili: str,
        current_selite: str,
        chart: dict,
    ) -> None:
        super().__init__()
        self.tosite = tosite
        self.row_idx = row_idx
        self.current_tili = current_tili
        self.current_selite = current_selite
        self.chart = chart

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(
                f"[bold]Muokataan tositteen {self.tosite} riviä {self.row_idx}[/bold]"
            ),
            Label(f"Nykyinen tili: [cyan]{self.current_tili}[/cyan]"),
            Label(f"Nykyinen selite: [cyan]{self.current_selite}[/cyan]\n"),
            Label("Syötä uusi selite (tai jätä nykyinen):"),
            Input(value=self.current_selite, id="desc-input"),
            Label("Syötä uusi tilinumero tai valitse alta nuolilla ja paina Enter:"),
            Input(placeholder="Syötä uusi tilinumero (esim. 2871)...", id="acc-input"),
            Label("[bold]Ehdotukset:[/bold]", id="suggestions-title"),
            ListView(id="suggestions-list"),
            Horizontal(
                Button(
                    "Tallenna", variant="primary", id="btn-save", classes="modal-btn"
                ),
                Button(
                    "Peruuta", variant="error", id="btn-cancel", classes="modal-btn"
                ),
                id="btn-container",
            ),
            id="modal-container",
        )

    async def on_mount(self) -> None:
        self.query_one("#acc-input", Input).focus()
        await self.update_suggestions("")

    async def update_suggestions(self, val: str) -> None:
        """Ehdotukset hakusanan mukaan.

        Tyhjennystä on odotettava. ListView.clear palauttaa AwaitRemoven
        eikä poista mitään heti, joten odottamatta jätettynä vanhat rivit
        ovat yhä paikallaan kun uudet lisätään. Rivi sai aiemmin
        satunnaisen uuid-päätteen id:hen, jotta törmäystä ei tulisi - se
        kiersi vian mutta ei korjannut sitä: vanhat ehdotukset jäivät
        listaan ja id:stä tuli osoittamiskelvoton.
        """
        list_view = self.query_one("#suggestions-list", ListView)
        await list_view.clear()

        val = val.strip().lower()
        if not val:
            suggestions = list(self.chart.items())[:20]
        else:
            suggestions = [
                (num, name)
                for num, name in self.chart.items()
                if val in num or val in name.lower()
            ]

        for num, name in suggestions[:20]:
            list_view.append(
                ListItem(Label(f"[bold]{num:<5}[/bold] - {name}"), id=f"acc-{num}")
            )

    @on(Input.Changed, "#acc-input")
    async def on_input_changed(self, event: Input.Changed) -> None:
        await self.update_suggestions(event.value)

    @on(Input.Submitted, "#acc-input")
    def on_input_submitted(self, event: Input.Submitted) -> None:
        val = event.value.strip()
        desc = self.query_one("#desc-input", Input).value.strip()
        if val in self.chart or not val:
            self.dismiss((val, desc))
        else:
            list_view = self.query_one("#suggestions-list", ListView)
            if list_view.index is not None and list_view.index < len(
                list_view.children
            ):
                focused_item = list_view.children[list_view.index]
                num = focused_item.id.split("-")[1]
                self.dismiss((num, desc))
            elif len(list_view.children) > 0:
                num = list_view.children[0].id.split("-")[1]
                self.dismiss((num, desc))

    @on(ListView.Selected, "#suggestions-list")
    def on_list_selected(self, event: ListView.Selected) -> None:
        num = event.item.id.split("-")[1]
        desc = self.query_one("#desc-input", Input).value.strip()
        self.dismiss((num, desc))

    @on(Button.Pressed, "#btn-save")
    def on_save(self) -> None:
        val = self.query_one("#acc-input", Input).value.strip()
        desc = self.query_one("#desc-input", Input).value.strip()
        if val in self.chart or not val:
            self.dismiss((val, desc))

    @on(Button.Pressed, "#btn-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class EditCostCenterModal(ModalScreen):
    """Dialogi tositteen kustannuspaikan asettamiseen (tyhjä = poista)."""

    CSS = """
    EditCostCenterModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }
    #cc-container {
        width: 70;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #cc-input {
        margin: 1 0;
    }
    #cc-suggestions {
        height: 8;
        border: round $primary-muted;
        margin-bottom: 1;
        background: $panel;
    }
    #cc-buttons {
        layout: horizontal;
        align: right middle;
        margin-top: 1;
    }
    .cc-btn {
        margin-left: 2;
    }
    """

    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, tosite: str, current: str, known: list[str]):
        super().__init__()
        self.tosite = tosite
        self.current = current
        self.known = known

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(f"[bold]Tositteen {escape(self.tosite)} kustannuspaikka[/bold]"),
            Label(f"Nykyinen: [cyan]{escape(self.current) or '-'}[/cyan]"),
            Label("Kirjoita nimi tai valitse alta (tyhjä poistaa kohdistuksen):"),
            Input(value=self.current, id="cc-input"),
            ListView(id="cc-suggestions"),
            Horizontal(
                Button("Tallenna", variant="primary", id="cc-save", classes="cc-btn"),
                Button("Peruuta", variant="error", id="cc-cancel", classes="cc-btn"),
                id="cc-buttons",
            ),
            id="cc-container",
        )

    async def on_mount(self) -> None:
        self.query_one("#cc-input", Input).focus()
        await self.update_suggestions(self.current)

    async def update_suggestions(self, val: str) -> None:
        # clear() on odotettava, ks. EditRowModal.update_suggestions.
        list_view = self.query_one("#cc-suggestions", ListView)
        await list_view.clear()
        needle = val.strip().lower()
        matches = [k for k in self.known if not needle or needle in k.lower()]
        for idx, name in enumerate(matches[:20]):
            item = ListItem(Label(escape(name)), id=f"cc-{idx}")
            item.cc_name = name
            list_view.append(item)

    @on(Input.Changed, "#cc-input")
    async def on_input_changed(self, event: Input.Changed) -> None:
        await self.update_suggestions(event.value)

    @on(Input.Submitted, "#cc-input")
    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())

    @on(ListView.Selected, "#cc-suggestions")
    def on_list_selected(self, event: ListView.Selected) -> None:
        self.dismiss(event.item.cc_name)

    @on(Button.Pressed, "#cc-save")
    def on_save(self) -> None:
        self.dismiss(self.query_one("#cc-input", Input).value.strip())

    @on(Button.Pressed, "#cc-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class EditBudgetModal(ModalScreen):
    """Dialogi kuukausibudjetin muokkaamiseksi."""

    CSS = """
    EditBudgetModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }
    
    #budget-modal-container {
        width: 60;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    
    .budget-input-row {
        layout: horizontal;
        height: auto;
        align: left middle;
        margin-bottom: 1;
    }
    
    .budget-input-label {
        width: 30;
        text-align: right;
        margin-right: 2;
        content-align: right middle;
    }
    
    .budget-input-field {
        width: 20;
    }
    
    #budget-btn-container {
        layout: horizontal;
        align: right middle;
        margin-top: 2;
    }
    
    .modal-btn {
        margin-left: 1;
    }
    """

    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, current_budget: dict) -> None:
        super().__init__()
        self.current_budget = current_budget

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("[bold]Muokkaa kuukausibudjettia (EUR)[/bold]\n"),
            Horizontal(
                Label("Liikevaihto:", classes="budget-input-label"),
                Input(
                    value=str(self.current_budget.get("LIIKEVAIHTO", 0.0)),
                    id="input-liikevaihto",
                    classes="budget-input-field",
                ),
                classes="budget-input-row",
            ),
            Horizontal(
                Label("Materiaalit ja palvelut:", classes="budget-input-label"),
                Input(
                    value=str(self.current_budget.get("MATERIAALIT JA PALVELUT", 0.0)),
                    id="input-materiaalit",
                    classes="budget-input-field",
                ),
                classes="budget-input-row",
            ),
            Horizontal(
                Label("Henkilöstökulut:", classes="budget-input-label"),
                Input(
                    value=str(self.current_budget.get("HENKILÖSTÖKULUT", 0.0)),
                    id="input-henkilosto",
                    classes="budget-input-field",
                ),
                classes="budget-input-row",
            ),
            Horizontal(
                Label("Liiketoiminnan muut kulut:", classes="budget-input-label"),
                Input(
                    value=str(
                        self.current_budget.get("LIIKETOIMINNAN MUUT KULUT", 0.0)
                    ),
                    id="input-muut-kulut",
                    classes="budget-input-field",
                ),
                classes="budget-input-row",
            ),
            Horizontal(
                Button(
                    "Tallenna",
                    variant="primary",
                    id="btn-budget-save",
                    classes="modal-btn",
                ),
                Button(
                    "Peruuta",
                    variant="error",
                    id="btn-budget-cancel",
                    classes="modal-btn",
                ),
                id="budget-btn-container",
            ),
            id="budget-modal-container",
        )

    def on_mount(self) -> None:
        self.query_one("#input-liikevaihto", Input).focus()

    @on(Button.Pressed, "#btn-budget-save")
    def on_save(self) -> None:
        try:
            liikevaihto = float(
                self.query_one("#input-liikevaihto", Input).value.replace(",", ".")
            )
            materiaalit = float(
                self.query_one("#input-materiaalit", Input).value.replace(",", ".")
            )
            henkilosto = float(
                self.query_one("#input-henkilosto", Input).value.replace(",", ".")
            )
            muut = float(
                self.query_one("#input-muut-kulut", Input).value.replace(",", ".")
            )

            self.dismiss(
                {
                    "LIIKEVAIHTO": liikevaihto,
                    "MATERIAALIT JA PALVELUT": materiaalit,
                    "HENKILÖSTÖKULUT": henkilosto,
                    "LIIKETOIMINNAN MUUT KULUT": muut,
                }
            )
        except ValueError:
            pass

    @on(Button.Pressed, "#btn-budget-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class EditCompanyInfoModal(ModalScreen):
    """Dialogi yrityksen perustietojen ja asetusten muokkaamiseksi."""

    CSS = """
    EditCompanyInfoModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }
    
    #company-modal-container {
        width: 70;
        height: 45; /* Fixed height for scrolling */
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    
    #company-scroll-content {
        height: 1fr;
        padding-right: 1;
    }

    .section-title {
        text-style: bold;
        background: $primary-muted;
        color: $text;
        padding: 0 1;
        margin-top: 1;
        margin-bottom: 1;
    }

    .company-input-row {
        layout: horizontal;
        height: auto;
        align: left middle;
        margin-bottom: 1;
    }
    
    .company-input-label {
        width: 25;
        text-align: right;
        margin-right: 2;
        content-align: right middle;
    }
    
    .company-input-field {
        width: 35;
    }
    
    .company-checkbox-row {
        layout: horizontal;
        height: auto;
        align: left middle;
        margin-left: 5;
        margin-bottom: 1;
    }

    .company-checkbox-label {
        width: 45;
        content-align: left middle;
    }

    #company-btn-container {
        layout: horizontal;
        align: right middle;
        margin-top: 2;
    }
    
    .modal-btn {
        margin-left: 1;
    }
    """

    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, current_info: dict) -> None:
        super().__init__()
        self.current_info = current_info

    def compose(self) -> ComposeResult:
        tags = set(self.current_info.get("tilinpaatos_tags", []))

        def has_tag(tag):
            return tag in tags

        yield Vertical(
            Label("[bold]Muokkaa yrityksen tietoja ja asetuksia[/bold]\n"),
            VerticalScroll(
                # Section 1: Perustiedot
                Label("PERUSTIEDOT", classes="section-title"),
                Horizontal(
                    Label("Yrityksen nimi:", classes="company-input-label"),
                    Input(
                        value=str(self.current_info.get("company_name", "")),
                        id="input-company-name",
                        classes="company-input-field",
                    ),
                    classes="company-input-row",
                ),
                Horizontal(
                    Label("Y-tunnus:", classes="company-input-label"),
                    Input(
                        value=str(self.current_info.get("business_id", "")),
                        id="input-business-id",
                        classes="company-input-field",
                    ),
                    classes="company-input-row",
                ),
                Horizontal(
                    Label("Kotipaikka:", classes="company-input-label"),
                    Input(
                        value=str(self.current_info.get("kotipaikka", "Helsinki")),
                        id="input-kotipaikka",
                        classes="company-input-field",
                    ),
                    classes="company-input-row",
                ),
                Horizontal(
                    Label("Yhtiömuoto:", classes="company-input-label"),
                    Select(
                        options=[("Osakeyhtiö (Oy)", "oy"), ("Toiminimi (Tmi)", "tmi")],
                        value=self.current_info.get("company_form", "oy"),
                        id="select-company-form",
                        classes="company-input-field",
                    ),
                    classes="company-input-row",
                ),
                Horizontal(
                    Label("Henkilöstö (ka):", classes="company-input-label"),
                    Input(
                        value=str(self.current_info.get("personnel_average", 0)),
                        id="input-personnel-average",
                        classes="company-input-field",
                    ),
                    classes="company-input-row",
                ),
                # Section 2: Luokitus
                Label("YRITYKSEN LUOKITUS (PMA SÄÄNNÖSTÖ)", classes="section-title"),
                Horizontal(
                    Label("Yritysluokka:", classes="company-input-label"),
                    Select(
                        options=[
                            ("Mikroyritys (MIKRO)", "MIKRO"),
                            ("Pienyritys (PIEN)", "PIEN"),
                            ("Suuryritys (ISO)", "ISO"),
                        ],
                        value=self.current_info.get("company_class", "MIKRO"),
                        id="select-company-class",
                        classes="company-input-field",
                    ),
                    classes="company-input-row",
                ),
                Label(
                    f"  [dim]Laskettu kirjanpidosta: Liikevaihto {self.current_info.get('suggested_turnover', 0.0):,.2f} €, "
                    f"Tase {self.current_info.get('suggested_assets', 0.0):,.2f} €\n"
                    f"  Ehdotus kokorajojen perusteella: [bold green]{self.current_info.get('suggested_class', 'MIKRO')}[/bold green][/dim]\n",
                    id="label-company-class-suggestion",
                ),
                Horizontal(
                    Label("", classes="company-input-label"),
                    Button(
                        "Käytä ehdotusta",
                        id="btn-use-suggestion",
                        variant="success",
                    ),
                    classes="company-input-row",
                ),
                # Section 3: Liitetiedot & Valinnaiset osiot
                Label(
                    "TILINPÄÄTÖKSEN LIITETIEDOT / VALINNAISET TAGIT",
                    classes="section-title",
                ),
                Horizontal(
                    Checkbox(value=has_tag("sahko"), id="cb-tag-sahko"),
                    Label(
                        "Sähköinen arkistointi (sahko)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("laatija"), id="cb-tag-laatija"),
                    Label(
                        "Laatijan allekirjoitus (laatija)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(
                        value=has_tag("tilintarkastus"), id="cb-tag-tilintarkastus"
                    ),
                    Label(
                        "Tilintarkastusmerkintä (tilintarkastus)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(
                        value=has_tag("laatimisperuste"), id="cb-tag-laatimisperuste"
                    ),
                    Label(
                        "Valinnaiset laatimisperusteet (laatimisperuste)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("kvstand"), id="cb-tag-kvstand"),
                    Label(
                        "Kansainväliset standardit (kvstand)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("poik"), id="cb-tag-poik"),
                    Label(
                        "Poikkeukselliset erät (poik)", classes="company-checkbox-label"
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("jalkeen"), id="cb-tag-jalkeen"),
                    Label(
                        "Olennaiset tapahtumat jälkikäteen (jalkeen)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("arvonkorotus"), id="cb-tag-arvonkorotus"),
                    Label(
                        "Arvonkorotusrahasto (arvonkorotus)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("kaypa"), id="cb-tag-kaypa"),
                    Label(
                        "Käypään arvoon arvostus (kaypa)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("johdannaiset"), id="cb-tag-johdannaiset"),
                    Label(
                        "Rahoitusjohdannaiset (johdannaiset)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("pitkalaina"), id="cb-tag-pitkalaina"),
                    Label(
                        "Yli 5v päästä erääntyvät lainat (pitkalaina)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("vastuut"), id="cb-tag-vastuut"),
                    Label(
                        "Esineoikeudelliset vakuudet (vastuut)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("sitoumukset"), id="cb-tag-sitoumukset"),
                    Label(
                        "Taseen ulkopuoliset sitoumukset (sitoumukset)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("elake"), id="cb-tag-elake"),
                    Label("Eläkevastuut (elake)", classes="company-checkbox-label"),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("emoyritys"), id="cb-tag-emoyritys"),
                    Label(
                        "Emoyrityksen tiedot (emoyritys)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("lahilainat"), id="cb-tag-lahilainat"),
                    Label(
                        "Lainat/vakuudet hallintoelämille (lahilainat)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                Horizontal(
                    Checkbox(value=has_tag("intressi"), id="cb-tag-intressi"),
                    Label(
                        "Lähipiiriliiketoimet (intressi)",
                        classes="company-checkbox-label",
                    ),
                    classes="company-checkbox-row",
                ),
                id="company-scroll-content",
            ),
            Horizontal(
                Button(
                    "Tallenna",
                    variant="primary",
                    id="btn-company-save",
                    classes="modal-btn",
                ),
                Button(
                    "Peruuta",
                    variant="error",
                    id="btn-company-cancel",
                    classes="modal-btn",
                ),
                id="company-btn-container",
            ),
            id="company-modal-container",
        )

    def on_mount(self) -> None:
        self.query_one("#input-company-name", Input).focus()

    @on(Button.Pressed, "#btn-company-save")
    def on_save(self) -> None:
        name = self.query_one("#input-company-name", Input).value.strip()
        bid = self.query_one("#input-business-id", Input).value.strip()
        koti = self.query_one("#input-kotipaikka", Input).value.strip()

        form_select = self.query_one("#select-company-form", Select)
        form = str(form_select.value) if form_select.value is not None else "oy"

        class_select = self.query_one("#select-company-class", Select)
        comp_class = (
            str(class_select.value) if class_select.value is not None else "MIKRO"
        )

        try:
            pers = int(self.query_one("#input-personnel-average", Input).value.strip())
        except ValueError:
            pers = 0

        tags = []
        tags.append(comp_class)

        checkbox_tags = [
            ("sahko", "#cb-tag-sahko"),
            ("laatija", "#cb-tag-laatija"),
            ("tilintarkastus", "#cb-tag-tilintarkastus"),
            ("laatimisperuste", "#cb-tag-laatimisperuste"),
            ("kvstand", "#cb-tag-kvstand"),
            ("poik", "#cb-tag-poik"),
            ("jalkeen", "#cb-tag-jalkeen"),
            ("arvonkorotus", "#cb-tag-arvonkorotus"),
            ("kaypa", "#cb-tag-kaypa"),
            ("johdannaiset", "#cb-tag-johdannaiset"),
            ("pitkalaina", "#cb-tag-pitkalaina"),
            ("vastuut", "#cb-tag-vastuut"),
            ("sitoumukset", "#cb-tag-sitoumukset"),
            ("elake", "#cb-tag-elake"),
            ("emoyritys", "#cb-tag-emoyritys"),
            ("lahilainat", "#cb-tag-lahilainat"),
            ("intressi", "#cb-tag-intressi"),
        ]

        for tag_name, cb_id in checkbox_tags:
            if self.query_one(cb_id, Checkbox).value:
                tags.append(tag_name)

        tags.append("HENKILOSTO")
        if form == "oy":
            tags.extend(["oypaaoma", "jakokelpoinen", "ayeiosinko", "oyeiosinko"])
        else:
            tags.append("tmipaaoma")

        self.dismiss(
            {
                "company_name": name,
                "business_id": bid,
                "company_form": form,
                "kotipaikka": koti,
                "company_class": comp_class,
                "personnel_average": pers,
                "tilinpaatos_tags": tags,
            }
        )

    @on(Button.Pressed, "#btn-company-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Changed, "#input-personnel-average")
    def on_personnel_changed(self, event: Input.Changed) -> None:
        try:
            pers = int(event.value.strip())
        except ValueError:
            pers = 0

        total_assets = self.current_info.get("suggested_assets", 0.0)
        net_turnover = self.current_info.get("suggested_turnover", 0.0)

        exceeded_micro = 0
        if total_assets > 450000.0:
            exceeded_micro += 1
        if net_turnover > 900000.0:
            exceeded_micro += 1
        if pers > 10:
            exceeded_micro += 1

        exceeded_small = 0
        if total_assets > 7500000.0:
            exceeded_small += 1
        if net_turnover > 15000000.0:
            exceeded_small += 1
        if pers > 50:
            exceeded_small += 1

        if exceeded_micro <= 1:
            suggestion = "MIKRO"
        elif exceeded_small <= 1:
            suggestion = "PIEN"
        else:
            suggestion = "ISO"

        self.query_one("#label-company-class-suggestion", Label).update(
            f"  [dim]Laskettu kirjanpidosta: Liikevaihto {net_turnover:,.2f} €, "
            f"Tase {total_assets:,.2f} €\n"
            f"  Ehdotus kokorajojen perusteella: [bold green]{suggestion}[/bold green][/dim]\n"
        )

    @on(Button.Pressed, "#btn-use-suggestion")
    def on_use_suggestion(self) -> None:
        try:
            pers = int(self.query_one("#input-personnel-average", Input).value.strip())
        except ValueError:
            pers = 0

        total_assets = self.current_info.get("suggested_assets", 0.0)
        net_turnover = self.current_info.get("suggested_turnover", 0.0)

        exceeded_micro = 0
        if total_assets > 450000.0:
            exceeded_micro += 1
        if net_turnover > 900000.0:
            exceeded_micro += 1
        if pers > 10:
            exceeded_micro += 1

        exceeded_small = 0
        if total_assets > 7500000.0:
            exceeded_small += 1
        if net_turnover > 15000000.0:
            exceeded_small += 1
        if pers > 50:
            exceeded_small += 1

        if exceeded_micro <= 1:
            suggestion = "MIKRO"
        elif exceeded_small <= 1:
            suggestion = "PIEN"
        else:
            suggestion = "ISO"

        self.query_one("#select-company-class", Select).value = suggestion
        self.notify(f"Valittu ehdotettu luokka: {suggestion}", severity="information")


class ConfirmUnlockModal(ModalScreen):
    """Varmistusdialogi tilikauden lukituksen avaamiseksi."""

    CSS = """
    ConfirmUnlockModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }

    #confirm-container {
        width: 60;
        height: auto;
        border: thick $warning;
        background: $surface;
        padding: 1 2;
    }

    #btn-container {
        layout: horizontal;
        align: right middle;
        margin-top: 1;
    }

    .modal-btn {
        margin-left: 1;
    }
    """

    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, year: str) -> None:
        super().__init__()
        self.year = year

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(f"[bold red]VAROITUS: Avaa tilikauden {self.year} lukitus[/bold red]\n"),
            Label(
                f"Olet avaamassa tilikauden {self.year} lukituksen.\n"
                "Tämä palauttaa alkuperäiset tositenumerot ja poistaa juoksevan\n"
                "numeroinnin. Haluatko varmasti jatkaa?\n"
            ),
            Horizontal(
                Button("Kyllä, avaa lukitus", variant="warning", id="btn-confirm", classes="modal-btn"),
                Button("Peruuta", variant="default", id="btn-cancel", classes="modal-btn"),
                id="btn-container"
            ),
            id="confirm-container"
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-confirm":
            self.dismiss(True)
        else:
            self.dismiss(False)

    def action_cancel(self) -> None:
        self.dismiss(False)


class ConfirmSendModal(ModalScreen):
    """Varmistus ennen kuin jotain lähetetään viranomaiselle (tuotantoon)."""

    CSS = """
    ConfirmSendModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }
    #confirm-send {
        width: 72;
        height: auto;
        border: thick $warning;
        background: $surface;
        padding: 1 2;
    }
    #confirm-send-buttons {
        layout: horizontal;
        align: right middle;
        height: auto;
        margin-top: 1;
    }
    #confirm-send-buttons Button {
        margin-left: 1;
    }
    """

    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, title: str, body: str, confirm_label: str) -> None:
        super().__init__()
        self.title_text, self.body, self.confirm_label = title, body, confirm_label

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(f"[b]{escape(self.title_text)}[/b]\n"),
            Label(escape(self.body)),
            Horizontal(
                Button(self.confirm_label, variant="warning", id="btn-send-confirm"),
                Button("Peruuta", variant="default", id="btn-send-cancel"),
                id="confirm-send-buttons",
            ),
            id="confirm-send",
        )

    def on_mount(self) -> None:
        # Oletuksena kohdistus Peruuta-napissa: Enter ei lähetä vahingossa.
        self.query_one("#btn-send-cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "btn-send-confirm")

    def action_cancel(self) -> None:
        self.dismiss(False)


# Sisäkkäiset välilehdet: sisävälilehti -> ryhmä, jonka alla se on.
TAB_GROUPS = {
    "purchase_invoices_tab": "purchases_group",
    "receipts_tab": "purchases_group",
    "vouchers_tab": "ledger_group",
    "accounts_tab": "ledger_group",
    "deleted_tab": "ledger_group",
    "pl_tab": "reports_group",
    "bs_tab": "reports_group",
    "budget_tab": "reports_group",
}
TAB_GROUP_IDS = frozenset(TAB_GROUPS.values())


def _active_tab_of(app) -> str:
    """Sisin aktiivinen välilehti ryhmien läpi ("vouchers_tab", ei "ledger_group")."""
    outer = app.query_one("#main_tabs", TabbedContent).active
    if outer in TAB_GROUP_IDS:
        return app.query_one(f"#{outer}-tabs", TabbedContent).active
    return outer


_STATUS_COLOURS = {
    "MYÖHÄSSÄ": "red",
    "EI NÄY TILILLÄ": "red",
    "AVOIN": "yellow",
    "AJASTETTU": "cyan",
    "LUONNOS WISESSÄ": "magenta",
    "MAKSETTU": "green",
    "KUITATTU": "green",
}


UNPAID_STATUSES = ("AVOIN", "MYÖHÄSSÄ", "AJASTETTU", "EI NÄY TILILLÄ", "LUONNOS WISESSÄ")


def _mark_wise_drafts(items: list) -> None:
    """Maksamattomat laskut, joille on avoin luonnos Wisessä (wise_drafts)."""
    import wise_drafts

    index = wise_drafts.by_transaction_id(wise_drafts.load().get("drafts"))
    if not index:
        return
    for item in items:
        if item.get("status") not in UNPAID_STATUSES:
            continue
        draft = wise_drafts.draft_for_invoice(item, index)
        if draft:
            item["status"] = "LUONNOS WISESSÄ"
            item["wise_draft"] = draft


def _status_markup(item: dict) -> str:
    """Laskun tila värillä; ajastetulla mukana maksupäivä."""
    status = item.get("status", "")
    colour = _STATUS_COLOURS.get(status, "dim")
    text = status
    if item.get("scheduled") and status in ("AJASTETTU", "EI NÄY TILILLÄ"):
        text = f"{status} {item['scheduled']:%d.%m.}"
    return f"[{colour}]{escape(text)}[/]"


class PurchaseInvoiceModal(ModalScreen):
    """Ostolaskun tiedot maksamista varten: summat, tili, viite, eräpäivä."""

    CSS = """
    PurchaseInvoiceModal { align: center middle; }
    #pi-box {
        width: 90%; max-width: 84; height: auto; max-height: 90%;
        border: round $primary; border-title-style: bold;
        background: $surface; padding: 1 2;
    }
    #pi-fields { height: auto; }
    #pi-buttons { height: auto; margin-top: 1; }
    #pi-buttons Button { margin-right: 2; }
    """
    BINDINGS: ClassVar[list] = [
        ("escape", "close", "Sulje"),
        ("c", "copy_all", "Kopioi maksutiedot"),
        ("v", "copy('reference')", "Kopioi viite"),
        ("i", "copy('iban')", "Kopioi IBAN"),
        ("s", "copy('amount')", "Kopioi summa"),
        ("o", "open_pdf", "Avaa PDF"),
        ("a", "toggle_scheduled", "Ajastettu"),
        ("w", "wise_draft", "Maksuluonnos Wiseen"),
    ]

    def __init__(self, item: dict) -> None:
        super().__init__()
        self.item = item

    @staticmethod
    def _eur(value, currency="EUR") -> str:
        if value is None:
            return "-"
        return f"{value:,.2f} {currency}".replace(",", "\u202f").replace(".", ",")

    def _amount_text(self) -> str:
        return f"{self.item['amount']:.2f}".replace(".", ",")

    def compose(self) -> ComposeResult:
        it = self.item
        cur = it.get("currency") or "EUR"

        def d(value) -> str:
            return value.strftime("%d.%m.%Y") if value else "-"

        rate = f" ({it['vat_rate']:g} %)" if it.get("vat_rate") is not None else ""
        rows = [
            ("Tila", _status_markup(it)),
            ("Toimittaja", escape(it.get("supplier", ""))),
            ("Y-tunnus", escape(it.get("business_id", "") or "-")),
            ("Lasku", escape(it.get("invoice_number", "") or "-")),
            ("Laskupäivä", d(it.get("invoice_date"))),
            ("Eräpäivä", f"[b]{d(it.get('due_date'))}[/b]"),
            ("", ""),
            ("Summa", f"[b $accent]{self._eur(it.get('amount'), cur)}[/]"),
            ("  veroton", self._eur(it.get("net_amount"), cur)),
            (f"  ALV{rate}", self._eur(it.get("vat_amount"), cur)),
            ("", ""),
            ("Saajan tili", f"[b]{escape(it.get('iban', '') or '-')}[/b]"),
            ("BIC", escape(it.get("bic", "") or "-")),
            ("Viitenumero", f"[b]{escape(it.get('reference', '') or '-')}[/b]"),
        ]
        text = "\n".join(f"[dim]{k:<14}[/dim]{v}" if k else "" for k, v in rows)
        box = Vertical(id="pi-box")
        box.border_title = "Ostolasku"
        box.border_subtitle = "w Wiseen · c kopioi kaikki · v viite · i IBAN · s summa · a ajastettu · o PDF · Esc"
        with box:
            yield Static(text, id="pi-fields")
            with Horizontal(id="pi-buttons"):
                if self._payable():
                    label = "Avaa luonnos Wisessä (w)" if it.get("wise_draft") else "Maksuluonnos Wiseen (w)"
                    yield Button(label, id="pi-wise", variant="success", compact=True)
                yield Button("Kopioi maksutiedot (c)", id="pi-copy-all", variant="primary", compact=True)
                yield Button("Viite (v)", id="pi-copy-ref", compact=True)
                yield Button("IBAN (i)", id="pi-copy-iban", compact=True)
                yield Button("Avaa PDF (o)", id="pi-open-pdf", compact=True, disabled=not it.get("pdf"))
                if it.get("status") in UNPAID_STATUSES:
                    label = "Poista ajastus (a)" if it.get("scheduled") else "Ajastettu pankkiin (a)"
                    yield Button(label, id="pi-schedule", compact=True)

    def action_close(self) -> None:
        self.dismiss(None)

    def action_toggle_scheduled(self) -> None:
        """Merkitsee maksun ajastetuksi eräpäivälle (tai tänään, jos erä on mennyt)."""
        from dashboard import set_scheduled

        it = self.item
        if it.get("status") not in UNPAID_STATUSES:
            self.notify("Vain maksamattoman laskun voi merkitä ajastetuksi.", severity="warning")
            return
        if not it.get("source_dir") or not it.get("file"):
            self.notify("Laskun tiedostoa ei tunneta.", severity="error")
            return
        import datetime as _dt

        today = _dt.date.today()
        if it.get("scheduled"):
            when = None
        else:
            due = it.get("due_date")
            when = max(due, today) if due else today
        try:
            set_scheduled(it["source_dir"], it["file"], when)
        except (OSError, ValueError, TypeError) as exc:
            self.notify(f"Merkintä epäonnistui: {exc}", severity="error")
            return
        self.notify(
            f"Ajastettu {when:%d.%m.%Y}: {it.get('supplier', '')}. Muuttuu maksetuksi, kun maksu näkyy tilillä."
            if when else "Ajastus poistettu."
        )
        self.dismiss("changed")

    @on(Button.Pressed, "#pi-schedule")
    def _b_schedule(self) -> None:
        self.action_toggle_scheduled()

    def _payable(self) -> bool:
        it = self.item
        return (
            it.get("status") in UNPAID_STATUSES
            and bool(it.get("iban")) and (it.get("currency") or "EUR") == "EUR"
            and (it.get("amount") or 0) > 0
        )

    def action_wise_draft(self) -> None:
        """Maksuluonnos Wiseen: saaja, summa ja viite valmiina; maksu hyväksytään Wisessä."""
        if not self._payable():
            self.notify("Luonnoksen voi tehdä vain maksamattomasta EUR-laskusta, jolla on IBAN.", severity="warning")
            return
        it = self.item
        if it.get("wise_draft"):
            import webbrowser

            import wise_drafts

            webbrowser.open(wise_drafts.review_url(it["wise_draft"]))
            self.notify("Laskulle on jo luonnos Wisessä; avattiin se.")
            return
        import datetime as _dt

        import wise_schedule

        today = _dt.date.today()
        due = it.get("due_date")
        wise_on = wise_schedule.draft_day(due, today) if due else today
        details = (
            f"Saaja    {it.get('supplier', '')}\n"
            f"IBAN     {it.get('iban', '')}\n"
            f"Viite    {it.get('reference', '') or '-'}\n"
            f"Summa    {self._amount_text()} EUR\n"
            f"Eräpäivä {due.strftime('%d.%m.%Y') if due else '-'}\n\n"
        )
        if wise_on > today and it.get("source_dir") and it.get("file"):
            body = details + (
                f"Luonnos luodaan Wiseen {wise_on:%d.%m.%Y} (arkipäivä ennen eräpäivää), "
                "kun sovellus käynnistetään tai painat w. Hyväksyt sen silloin Wisessä.\n\n"
                "Wise ei osaa ajastaa API:lla luotua siirtoa: se maksetaan heti, kun "
                "hyväksyt sen. Siksi luonnosta ei tehdä vielä."
            )

            def on_schedule(ok: bool | None) -> None:
                if not ok:
                    return
                try:
                    wise_schedule.schedule(it["source_dir"], it["file"], due, wise_on)
                except (OSError, ValueError, TypeError) as exc:
                    self.notify(f"Ajastus epäonnistui: {exc}", severity="error")
                    return
                self.notify(f"Wise-luonnos ajastettu {wise_on:%d.%m.%Y}: {it.get('supplier', '')}.")
                self.dismiss("changed")

            self.app.push_screen(ConfirmSendModal("Ajasta Wise-maksu", body, "Ajasta"), on_schedule)
            return
        body = details + (
            "Wiseen luodaan siirto. Se näkyy Wisen etusivulla tehtävänä "
            "\"Waiting for you to pay\" ja maksetaan HETI, kun hyväksyt sen; "
            "päivää ei voi muuttaa. Maksamaton luonnos peruuntuu noin 14 päivässä."
        )

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._create_wise_draft()

        self.app.push_screen(ConfirmSendModal("Maksuluonnos Wiseen", body, "Luo luonnos"), on_confirm)

    @work(thread=True, exclusive=True, group="wise-draft")
    def _create_wise_draft(self) -> None:
        import webbrowser

        from config import MissingCredential
        from wise_client import WiseError
        from wise_payments import create_draft

        it = self.item
        try:
            plan = create_draft(
                it.get("supplier", ""), it.get("iban", ""), it.get("amount"),
                it.get("reference", ""), it.get("invoice_number", ""),
            )
        except (WiseError, MissingCredential, OSError, ValueError) as e:
            self.app.call_from_thread(self.notify, f"Wise-luonnos epäonnistui: {e}", severity="error", timeout=15)
            return
        import wise_drafts

        try:
            wise_drafts.remember(plan, it.get("supplier", ""))
        except OSError:
            pass  # näkyy seuraavassa haussa
        webbrowser.open(plan["review_url"])
        self.app.call_from_thread(self.dismiss, "changed")
        self.app.call_from_thread(
            self.notify,
            f"Luonnos {plan['transfer_id']} Wisessä. Hyväksy maksu Wisen etusivulta (Tasks → Review).",
            timeout=10,
        )

    @on(Button.Pressed, "#pi-wise")
    def _b_wise(self) -> None:
        self.action_wise_draft()

    def action_copy_all(self) -> None:
        it = self.item
        text = (
            f"Saaja: {it.get('supplier', '')}\n"
            f"IBAN: {it.get('iban', '')}\n"
            f"Viite: {it.get('reference', '')}\n"
            f"Summa: {self._amount_text()} {it.get('currency') or 'EUR'}\n"
            f"Eräpäivä: {it['due_date'].strftime('%d.%m.%Y') if it.get('due_date') else '-'}"
        )
        self.app.copy_to_clipboard(text)
        self.notify("Maksutiedot kopioitu.")

    def action_copy(self, field: str) -> None:
        value = self._amount_text() if field == "amount" else str(self.item.get(field) or "")
        if not value:
            self.notify("Tieto puuttuu laskulta.", severity="warning")
            return
        self.app.copy_to_clipboard(value)
        self.notify(f"Kopioitu: {value}")

    def action_open_pdf(self) -> None:
        pdf = self.item.get("pdf")
        if not pdf:
            self.notify("Laskulla ei ole PDF:ää.", severity="warning")
            return
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, pdf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @on(Button.Pressed, "#pi-copy-all")
    def _b_all(self) -> None:
        self.action_copy_all()

    @on(Button.Pressed, "#pi-copy-ref")
    def _b_ref(self) -> None:
        self.action_copy("reference")

    @on(Button.Pressed, "#pi-copy-iban")
    def _b_iban(self) -> None:
        self.action_copy("iban")

    @on(Button.Pressed, "#pi-open-pdf")
    def _b_pdf(self) -> None:
        self.action_open_pdf()


class SalesClientModal(ModalScreen):
    """Add a customer to the local sales invoice register, or edit one."""

    CSS = """
    SalesClientModal { align: center middle; }
    #sales-client-form {
        width: 90%; max-width: 76; height: auto; max-height: 90%;
        border: thick $primary; background: $surface; padding: 1 2;
    }
    #sales-client-form .sales-form-row { height: auto; }
    #sales-client-form .sales-form-row Input { width: 1fr; }
    #client-einvoice-select { display: none; }
    #client-einvoice-select.visible { display: block; }
    #sales-client-status { height: auto; min-height: 1; margin-top: 1; }
    #sales-client-buttons { height: 3; margin-top: 1; }
    """
    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    FIELDS = (
        ("client-name", "nimi", "Asiakkaan nimi *"),
        ("client-email", "email", "Sähköpostiosoite laskulle"),
        ("client-business-id", "y_tunnus", "Y-tunnus"),
        ("client-ovt", "ovt", "Verkkolaskuosoite (OVT)"),
        ("client-operator", "operaattori", "Operaattori (välittäjätunnus)"),
        ("client-street", "katuosoite", "Katuosoite"),
        ("client-postcode", "postinumero", "Postinumero"),
        ("client-city", "postitoimipaikka", "Postitoimipaikka"),
        ("client-buyer-ref", "asiakkaan_viite", "Asiakkaan viite laskulle (oletus)"),
    )

    def __init__(self, client: dict | None = None):
        super().__init__()
        self.client = client
        self.einvoice_addresses: list = []

    def _input(self, field_id: str) -> Input:
        _, key, placeholder = next(f for f in self.FIELDS if f[0] == field_id)
        value = str((self.client or {}).get(key) or "")
        return Input(value=value, placeholder=placeholder, id=field_id)

    def compose(self) -> ComposeResult:
        with Vertical(id="sales-client-form"):
            yield Label("Muokkaa asiakasta" if self.client else "Lisää asiakas rekisteriin")
            yield Horizontal(
                self._input("client-business-id"),
                Button("Hae Y-tunnuksella", id="btn-client-lookup"),
                classes="sales-form-row",
            )
            yield self._input("client-name")
            yield self._input("client-email")
            yield Select([], prompt="Verkkolaskuosoitteet", id="client-einvoice-select")
            yield Horizontal(
                self._input("client-ovt"),
                self._input("client-operator"),
                classes="sales-form-row",
            )
            yield self._input("client-street")
            yield Horizontal(
                self._input("client-postcode"),
                self._input("client-city"),
                classes="sales-form-row",
            )
            yield Static("", id="sales-client-status")
            yield Horizontal(
                Button("Tallenna asiakas", id="btn-client-save", variant="primary"),
                Button("Peruuta", id="btn-client-cancel"),
                id="sales-client-buttons",
            )

    @on(Button.Pressed, "#btn-client-lookup")
    def lookup_pressed(self) -> None:
        value = self.query_one("#client-business-id", Input).value
        self.query_one("#sales-client-status", Static).update("Haetaan YTJ:stä ja verkkolaskuosoitteistosta…")
        self.run_worker(lambda: self._lookup(value), thread=True, exclusive=True, group="client-lookup")

    def _lookup(self, value: str) -> None:
        import einvoice_lookup

        try:
            result = einvoice_lookup.lookup_client(value)
        except einvoice_lookup.ClientLookupError as exc:
            self.app.call_from_thread(
                self.query_one("#sales-client-status", Static).update, f"[red]{escape(str(exc))}[/red]"
            )
            return
        self.app.call_from_thread(self._apply_lookup, result)

    def _apply_lookup(self, result: dict) -> None:
        """Täyttää vain tyhjät kentät: käsin kirjoitettu ei katoa haulla."""
        keys = {key: field_id for field_id, key, _ in self.FIELDS}
        filled = []
        client = dict(result["asiakas"])
        addresses = result["verkkolaskuosoitteet"]
        if addresses:
            client.setdefault("ovt", addresses[0]["osoite"])
            client.setdefault("operaattori", addresses[0]["operaattori"])
        for key, value in client.items():
            field_id = keys.get(key)
            if not field_id or not value:
                continue
            widget = self.query_one(f"#{field_id}", Input)
            if key == "y_tunnus" or not widget.value.strip():
                widget.value = value
                filled.append(key)
        select = self.query_one("#client-einvoice-select", Select)
        self.einvoice_addresses = addresses
        if len(addresses) > 1:
            select.set_options([
                (f"{a['osoite']} / {a['operaattori']} — {a['nimi']}", str(i))
                for i, a in enumerate(addresses)
            ])
            select.add_class("visible")
        else:
            select.remove_class("visible")
        message = f"Täytetty: {', '.join(filled)}." if filled else "Ei uutta täytettävää."
        if not addresses:
            message += " Verkkolaskuosoitetta ei löytynyt."
        elif len(addresses) > 1:
            message += f" Verkkolaskuosoitteita on {len(addresses)}; valitse oikea listasta."
        if result.get("virheet"):
            message += " " + " ".join(result["virheet"])
        self.query_one("#sales-client-status", Static).update(escape(message))

    @on(Select.Changed, "#client-einvoice-select")
    def einvoice_selected(self, event: Select.Changed) -> None:
        if event.value is Select.BLANK:
            return
        address = self.einvoice_addresses[int(event.value)]
        self.query_one("#client-ovt", Input).value = address["osoite"]
        self.query_one("#client-operator", Input).value = address["operaattori"]

    def save_pressed(self) -> None:
        import sales_invoice_registry as registry

        fields = {key: self.query_one(f"#{field_id}", Input).value for field_id, key, _ in self.FIELDS}
        try:
            if self.client:
                client = registry.update_client(self.client["id"], fields, root_dir=dir_path)
            else:
                client = registry.add_client(fields, root_dir=dir_path)
        except (OSError, ValueError) as exc:
            self.query_one("#sales-client-status", Static).update(f"[red]{escape(str(exc))}[/red]")
            return
        self.dismiss(client)

    @on(Button.Pressed, "#btn-client-save")
    def on_save(self) -> None:
        self.save_pressed()

    @on(Button.Pressed, "#btn-client-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SalesCatalogItemModal(ModalScreen):
    """Add a product or service to the local catalogue, or edit one."""

    CSS = """
    SalesCatalogItemModal { align: center middle; }
    #sales-item-form {
        width: 90%; max-width: 76; height: auto; max-height: 90%;
        border: thick $primary; background: $surface; padding: 1 2;
    }
    #sales-item-form .sales-form-row { height: auto; }
    #sales-item-form .sales-form-row Input { width: 1fr; }
    #sales-item-status { height: auto; min-height: 1; margin-top: 1; }
    #sales-item-buttons { height: 3; margin-top: 1; }
    """
    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, item: dict | None = None):
        super().__init__()
        self.item = item

    def compose(self) -> ComposeResult:
        item = self.item or {}
        with Vertical(id="sales-item-form"):
            yield Label("Muokkaa tuotetta tai palvelua" if self.item else "Lisää tuote tai palvelu rekisteriin")
            yield Input(value=item.get("kuvaus", ""), placeholder="Nimi / kuvaus *", id="item-description")
            yield Horizontal(
                Input(placeholder="Yksikkö (kpl, h, kk…)", value=item.get("yksikko") or "kpl", id="item-unit"),
                Input(placeholder="Veroton yksikköhinta *", value=item.get("hinta", ""), id="item-price"),
                Input(placeholder="ALV %", value=item.get("alv") or "25.5", id="item-vat"),
                classes="sales-form-row",
            )
            yield Input(
                value=item.get("alv_peruste", ""),
                placeholder="Verottomuuden peruste, jos ALV 0 % (esim. AVL 45 §, tekijänoikeus)",
                id="item-vat-reason",
            )
            yield Static("Yksikkö, veroton yksikköhinta ja ALV %.", id="sales-item-status")
            yield Horizontal(
                Button("Tallenna tuote", id="btn-item-save", variant="primary"),
                Button("Peruuta", id="btn-item-cancel"),
                id="sales-item-buttons",
            )

    @on(Button.Pressed, "#btn-item-save")
    def on_save(self) -> None:
        from decimal import Decimal, InvalidOperation

        import sales_invoice_registry as registry

        status = self.query_one("#sales-item-status", Static)
        price = self.query_one("#item-price", Input).value.strip().replace(",", ".")
        vat = (self.query_one("#item-vat", Input).value.strip() or "25.5").replace(",", ".")
        if not price:
            status.update("[red]Veroton yksikköhinta puuttuu.[/red]")
            return
        try:
            price_value, vat_value = Decimal(price), Decimal(vat)
        except InvalidOperation:
            status.update("[red]Anna hinta ja ALV numeroina, esim. 120.00 ja 25.5.[/red]")
            return
        if not price_value.is_finite() or not vat_value.is_finite() or price_value < 0 \
                or not Decimal(0) <= vat_value <= Decimal(100):
            status.update("[red]Hinnan pitää olla nolla tai suurempi ja ALV 0–100 %.[/red]")
            return
        reason = self.query_one("#item-vat-reason", Input).value.strip()
        if vat_value == 0 and not reason:
            status.update("[red]Verottomalle tuotteelle tarvitaan peruste laskulle, esim. AVL 45 §.[/red]")
            return
        fields = {
            "kuvaus": self.query_one("#item-description", Input).value,
            "yksikko": self.query_one("#item-unit", Input).value or "kpl",
            "hinta": price,
            "alv": vat,
            "alv_peruste": reason if vat_value == 0 else "",
        }
        try:
            if self.item:
                item = registry.update_item(self.item["id"], fields, root_dir=dir_path)
            else:
                item = registry.add_item(fields, root_dir=dir_path)
        except (OSError, ValueError) as exc:
            status.update(f"[red]{escape(str(exc))}[/red]")
            return
        self.dismiss(item)

    @on(Button.Pressed, "#btn-item-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SalesInvoiceCreatedModal(ModalScreen):
    """Show saved invoice files and optionally open a prefilled email draft."""

    CSS = """
    SalesInvoiceCreatedModal { align: center middle; }
    #sales-invoice-created {
        width: 90%; max-width: 84; height: auto; max-height: 90%;
        border: thick $primary; background: $surface; padding: 1 2;
    }
    #sales-invoice-created-status { height: auto; min-height: 2; margin-top: 1; }
    #sales-invoice-created-buttons { height: 3; margin-top: 1; }
    """
    BINDINGS: ClassVar[list] = [("escape", "cancel", "Sulje")]

    def __init__(self, invoice, pdf_path):
        super().__init__()
        self.invoice = invoice
        self.pdf_path = pdf_path

    def compose(self) -> ComposeResult:
        with Vertical(id="sales-invoice-created"):
            yield Label(f"Myyntilasku {self.invoice.invoice_number} tallennettu.")
            yield Label(f"PDF-liite: {self.pdf_path}")
            yield Label("Finvoice XML tallennettiin samaan kansioon kuin PDF.")
            if self.invoice.buyer_email:
                yield Label(f"Vastaanottaja: {self.invoice.buyer_email}")
                yield Button(
                    "Avaa sähköpostiluonnos (mailto)",
                    id="btn-sales-open-mailto",
                    variant="primary",
                )
            else:
                yield Label(
                    "Asiakkaalle ei ole tallennettu sähköpostiosoitetta. "
                    "Lisää se Asiakkaat-rekisterissä, jos haluat avata sähköpostiluonnoksen."
                )
            yield Static("", id="sales-invoice-created-status")
            yield Button("Sulje", id="btn-sales-created-close")

    @on(Button.Pressed, "#btn-sales-open-mailto")
    def open_mailto(self) -> None:
        import webbrowser
        from urllib.parse import quote, urlencode

        invoice = self.invoice
        subject = f"Lasku {invoice.invoice_number} – {invoice.seller_name}"
        body = (
            f"Hei {invoice.buyer_name},\n\n"
            f"Liitteenä lasku {invoice.invoice_number}.\n"
            f"Summa: {invoice.total:.2f} {invoice.currency}\n"
            f"Eräpäivä: {invoice.due_date.strftime('%d.%m.%Y')}\n"
            f"Viite: {invoice.reference_number}\n\n"
            f"Liitä sähköpostiin PDF-tiedosto:\n{self.pdf_path}\n"
        )
        query = urlencode({"subject": subject, "body": body})
        url = f"mailto:{quote(invoice.buyer_email, safe='@.+-_')}?{query}"
        try:
            opened = webbrowser.open(url)
        except (OSError, webbrowser.Error) as exc:
            message = f"Sähköpostiluonnosta ei voitu avata: {exc}\n{url}"
        else:
            message = (
                "Sähköpostiluonnos avattiin. Liitä PDF ennen lähettämistä."
                if opened
                else f"Sähköpostiohjelmaa ei voitu avata. Mailto-linkki: {url}"
            )
        self.query_one("#sales-invoice-created-status", Static).update(escape(message))

    @on(Button.Pressed, "#btn-sales-created-close")
    def close_pressed(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


LINE_FIELDS = ("kuvaus", "selite", "maara", "yksikko", "hinta", "alv", "alv_peruste", "ale_pros", "ale_hinta")


def sales_line(row: dict, key: str) -> dict:
    """Laskulomakkeen rivi: syötteet tekstinä ja laskettu summa.

    Virheellinen luku tai alennus nostaa ValueErrorin (InvalidOperation tai
    pydanticin ValidationError), jolloin riviä ei lisätä eikä muuteta.
    """
    from decimal import Decimal

    from models import SalesInvoiceRow

    def number(value):
        return Decimal(str(value).strip().replace(",", "."))

    def optional(value):
        return number(value) if str(value or "").strip() else None

    if not str(row.get("kuvaus") or "").strip():
        raise ValueError("Rivin nimi puuttuu.")
    model = SalesInvoiceRow(
        description=str(row["kuvaus"]).strip(),
        quantity=number(row["maara"]),
        unit_price=number(row["hinta"]),
        unit=row.get("yksikko") or "kpl",
        vat_rate=number(row.get("alv") or "25.5"),
        discount_percent=optional(row.get("ale_pros")),
        discounted_price=optional(row.get("ale_hinta")),
        note=str(row.get("selite") or "").strip() or None,
    )
    if model.quantity <= 0:
        raise ValueError("Määrän täytyy olla suurempi kuin nolla.")
    line = {field: str(row.get(field) or "").strip() for field in LINE_FIELDS}
    line.update({
        "key": key,
        "kuvaus": model.description,
        "yksikko": model.unit,
        "alv": line["alv"] or "25.5",
        "yhteensa": model.total,
        "alennus": model.discount,
    })
    return line


def registry_sorted_clients(clients):
    import sales_invoice_registry as registry

    return registry.sort_clients(clients, dir_path)


def registry_sorted_items(items):
    import sales_invoice_registry as registry

    return registry.sort_items(items)


class SalesInvoiceModal(ModalScreen):
    """Create an invoice from saved customers and catalogue entries."""

    CSS = """
    SalesInvoiceModal { align: center middle; }
    #sales-invoice-container {
        width: 95%; max-width: 92; height: 90%; max-height: 42;
        border: thick $primary; background: $surface; padding: 1 2;
    }
    #sales-invoice-title { text-style: bold; margin-bottom: 1; }
    .sales-invoice-label { margin-top: 1; }
    #sales-invoice-lines { height: 1fr; min-height: 7; }
    #sales-invoice-status { height: auto; min-height: 2; margin-top: 1; }
    #sales-invoice-buttons { height: 3; margin-top: 1; }
    #sales-invoice-buttons Button { margin-right: 1; }
    .sales-invoice-row { height: auto; }
    .sales-invoice-row Select { width: 1fr; }
    .sales-invoice-row Input { width: 1fr; }
    .sales-invoice-row #sales-item-quantity { width: 12; }
    .sales-invoice-row Label { width: 1fr; padding: 1 2; }
    """
    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, year: str, template: dict | None = None):
        super().__init__()
        import datetime

        import sales_invoice_registry as registry

        self.year = str(year)
        self.template = template
        self.draft_id = (template or {}).get("id")
        # Lähettämättömän laskun muokkaus: sama numero ja viite, tiedostot korvataan.
        self.edit_number = (template or {}).get("muokkaa_numero")
        self.edit_reference = (template or {}).get("muokkaa_viite")
        self.edit_sidecar = (template or {}).get("muokkaa_tiedosto")
        self.template_client_id = None
        saved_ids = {c.get("id") for c in registry.load_registry(dir_path)["clients"]}
        if template and template.get("asiakas_id") in saved_ids:
            self.template_client_id = template["asiakas_id"]
        elif template and template.get("asiakas", {}).get("nimi"):
            try:
                self.template_client_id = registry.ensure_client(template["asiakas"], dir_path)["id"]
            except (OSError, ValueError):
                pass
        self.registry = registry.load_registry(dir_path)
        self.invoice_rows = []
        self.next_line_key = 1
        for row in (template or {}).get("rivit", []):
            try:
                self._append_line(row)
            except (KeyError, ValueError, ArithmeticError):
                continue
        today = datetime.date.today()
        try:
            date_value = today.replace(year=int(self.year))
        except ValueError:
            date_value = today.replace(year=int(self.year), day=28)
        self.invoice_date = (template or {}).get("paiva") or date_value.isoformat()

    def _append_line(self, row: dict) -> None:
        """Lisää rivin laskulle; virheellinen rivi nostaa ValueErrorin."""
        self.invoice_rows.append(sales_line(row, str(self.next_line_key)))
        self.next_line_key += 1

    @staticmethod
    def client_options(clients):
        return [
            (
                f"{client['nimi']} — {client.get('y_tunnus') or client.get('email') or client.get('postitoimipaikka') or ''}",
                client["id"],
            )
            for client in clients
        ]

    @staticmethod
    def item_options(items):
        return [
            (f"{item['kuvaus']} — {item['hinta']} € / {item.get('yksikko', 'kpl')}", item["id"])
            for item in items
        ]

    def compose(self) -> ComposeResult:
        from sales_invoice import load_config, seller_settings

        seller = seller_settings(load_config(dir_path))
        due_days = seller.get("maksuaika_paivia", 14)
        template = self.template or {}
        if template.get("maksuaika_paivia"):
            due_days = template["maksuaika_paivia"]
        title = "Uusi myyntilasku"
        if self.edit_number:
            title = f"Muokkaa laskua {self.edit_number} (lähettämätön)"
        elif self.draft_id:
            title += " (luonnos)"
        elif template.get("laskun_numero"):
            title += f" (pohjana lasku {template['laskun_numero']})"
        with VerticalScroll(id="sales-invoice-container"):
            yield Label(escape(title), id="sales-invoice-title")
            yield Label(
                f"Tilikausi {self.year}. Tallennus luo PDF:n, Finvoice-XML:n ja arkistokopion. Laskua ei lähetetä eikä kirjata automaattisesti."
            )
            yield Label("Asiakas", classes="sales-invoice-label")
            yield Horizontal(
                Select(
                    self.client_options(registry_sorted_clients(self.registry["clients"])),
                    prompt="Valitse asiakas",
                    allow_blank=True,
                    id="sales-client-select",
                ),
                Button("+ Asiakas", id="btn-sales-add-client"),
                classes="sales-invoice-row",
            )
            yield Label("Lisää tuote tai palvelu laskulle", classes="sales-invoice-label")
            yield Horizontal(
                Select(
                    self.item_options(registry_sorted_items(self.registry["items"])),
                    prompt="Valitse tuote tai palvelu",
                    allow_blank=True,
                    id="sales-item-select",
                ),
                Input(value="1", placeholder="Määrä", id="sales-item-quantity"),
                Button("Lisää rivi", id="btn-sales-add-line", variant="primary"),
                Button("+ Tuote / palvelu", id="btn-sales-add-item"),
                classes="sales-invoice-row",
            )
            yield DataTable(id="sales-invoice-lines", cursor_type="row")
            yield Horizontal(
                Button("Muokkaa riviä (Enter)", id="btn-sales-edit-line"),
                Button("Poista valittu rivi", id="btn-sales-remove-line"),
                Label("Yhteensä: 0,00 €", id="sales-invoice-total"),
                classes="sales-invoice-row",
            )
            yield Label("Päiväys ja maksuehto", classes="sales-invoice-label")
            yield Horizontal(
                Input(value=self.invoice_date, placeholder="Päiväys VVVV-KK-PP", id="sales-invoice-date"),
                Input(value=str(due_days), placeholder="Maksuaika päivinä", id="sales-invoice-due-days"),
                classes="sales-invoice-row",
            )
            yield Input(
                value=template.get("huomautus") or "",
                placeholder="Huomautus (valinnainen)",
                id="sales-invoice-note",
            )
            yield Input(
                value=template.get("asiakkaan_viite") or "",
                placeholder="Asiakkaan viite (tyhjä = asiakkaan oletus)",
                id="sales-invoice-buyer-ref",
            )
            yield Static("", id="sales-invoice-status")
            yield Horizontal(
                Button("Luo lasku", id="btn-sales-invoice-create", variant="primary"),
                Button("Tallenna luonnos", id="btn-sales-invoice-draft"),
                Button("Peruuta", id="btn-sales-invoice-cancel"),
                id="sales-invoice-buttons",
            )

    def on_mount(self) -> None:
        table = self.query_one("#sales-invoice-lines", DataTable)
        table.add_columns("Tuote / palvelu", "Määrä", "Yksikköhinta", "Alennus", "ALV", "Yhteensä")
        if self.template_client_id:
            self.query_one("#sales-client-select", Select).value = self.template_client_id
        if self.invoice_rows:
            self.refresh_invoice_lines()
        if self.template and self.template.get("laskun_numero") and not self.invoice_rows:
            self.query_one("#sales-invoice-status", Static).update(
                "Alkuperäisestä laskusta ei ole Finvoicea, joten rivit pitää lisätä itse."
            )

    @on(Button.Pressed, "#btn-sales-add-client")
    def add_client_pressed(self) -> None:
        def added(client):
            if not client:
                return
            self.registry["clients"].append(client)
            select = self.query_one("#sales-client-select", Select)
            select.set_options(self.client_options(registry_sorted_clients(self.registry["clients"])))
            select.value = client["id"]
            self.app.refresh_sales_registers()

        self.app.push_screen(SalesClientModal(), added)

    @on(Button.Pressed, "#btn-sales-add-item")
    def add_item_pressed(self) -> None:
        def added(item):
            if not item:
                return
            self.registry["items"].append(item)
            select = self.query_one("#sales-item-select", Select)
            select.set_options(self.item_options(registry_sorted_items(self.registry["items"])))
            select.value = item["id"]
            self.app.refresh_sales_registers()

        self.app.push_screen(SalesCatalogItemModal(), added)

    @on(Button.Pressed, "#btn-sales-add-line")
    def add_line_pressed(self) -> None:
        from decimal import Decimal, InvalidOperation

        from models import SalesInvoiceRow

        selected_id = self.query_one("#sales-item-select", Select).value
        item = next((row for row in self.registry["items"] if row["id"] == selected_id), None)
        if item is None:
            self.query_one("#sales-invoice-status", Static).update("Valitse ensin tuote tai palvelu.")
            return
        try:
            quantity = Decimal(self.query_one("#sales-item-quantity", Input).value.replace(",", "."))
            if quantity <= 0:
                raise ValueError("Määrän täytyy olla suurempi kuin nolla.")
            model = SalesInvoiceRow(
                description=item["kuvaus"],
                quantity=quantity,
                unit_price=Decimal(item["hinta"].replace(",", ".")),
                unit=item.get("yksikko") or "kpl",
                vat_rate=Decimal((item.get("alv") or "25.5").replace(",", ".")),
            )
            total = model.total
        except (ValueError, InvalidOperation) as exc:
            self.query_one("#sales-invoice-status", Static).update(f"[red]{escape(str(exc))}[/red]")
            return
        line = {
            "key": str(self.next_line_key),
            "kuvaus": item["kuvaus"],
            "maara": str(quantity),
            "yksikko": item.get("yksikko") or "kpl",
            "hinta": item["hinta"],
            "alv": item.get("alv") or "25.5",
            "alv_peruste": item.get("alv_peruste") or "",
            "yhteensa": total,
        }
        self.next_line_key += 1
        self.invoice_rows.append(line)
        self.refresh_invoice_lines()
        self.query_one("#sales-invoice-status", Static).update("")

    @on(Button.Pressed, "#btn-sales-edit-line")
    @on(DataTable.RowSelected, "#sales-invoice-lines")
    def edit_line_pressed(self) -> None:
        table = self.query_one("#sales-invoice-lines", DataTable)
        if not table.row_count:
            return
        row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        line = next((line for line in self.invoice_rows if line["key"] == row_key), None)
        if line is None:
            return

        def edited(updated: dict | None) -> None:
            if updated is None:
                return
            self.invoice_rows = [updated if row["key"] == row_key else row for row in self.invoice_rows]
            self.refresh_invoice_lines()

        self.app.push_screen(SalesInvoiceLineModal(line), edited)

    @on(Button.Pressed, "#btn-sales-remove-line")
    def remove_line_pressed(self) -> None:
        table = self.query_one("#sales-invoice-lines", DataTable)
        if table.cursor_row is None or not table.row_count:
            return
        row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        self.invoice_rows = [line for line in self.invoice_rows if line["key"] != row_key]
        self.refresh_invoice_lines()

    def refresh_invoice_lines(self) -> None:
        from decimal import Decimal

        table = self.query_one("#sales-invoice-lines", DataTable)
        table.clear()
        total = Decimal("0.00")
        for line in self.invoice_rows:
            total += line["yhteensa"]
            name = line["kuvaus"] + (f" — {line['selite']}" if line.get("selite") else "")
            if line.get("ale_hinta"):
                discount = f"{line['ale_hinta']} €"
            elif line.get("ale_pros"):
                discount = f"{line['ale_pros']} %"
            else:
                discount = ""
            table.add_row(
                name,
                f"{line['maara']} {line['yksikko']}",
                f"{line['hinta']} €",
                discount,
                f"{line['alv']} %",
                f"{line['yhteensa']:.2f} €",
                key=line["key"],
            )
        total_text = f"{total:.2f}".replace(".", ",")
        self.query_one("#sales-invoice-total", Label).update(f"Yhteensä: {total_text} €")

    @on(Button.Pressed, "#btn-sales-invoice-cancel")
    def cancel_pressed(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-sales-invoice-draft")
    def draft_pressed(self) -> None:
        import sales_invoice_drafts as drafts

        selected_id = self.query_one("#sales-client-select", Select).value
        client = next((row for row in self.registry["clients"] if row["id"] == selected_id), None)
        data = {
            "asiakas_id": client["id"] if client else None,
            "asiakas": {key: value for key, value in (client or {}).items() if key != "id"},
            "paiva": self.query_one("#sales-invoice-date", Input).value.strip(),
            "maksuaika_paivia": self.query_one("#sales-invoice-due-days", Input).value.strip(),
            "huomautus": self.query_one("#sales-invoice-note", Input).value.strip() or None,
            "asiakkaan_viite": (self.query_one("#sales-invoice-buyer-ref", Input).value or "").strip() or None,
            "rivit": [{key: line.get(key, "") for key in LINE_FIELDS} for line in self.invoice_rows],
        }
        try:
            draft = drafts.save_draft(data, draft_id=self.draft_id, root_dir=dir_path)
        except OSError as exc:
            self.query_one("#sales-invoice-status", Static).update(
                f"[red]Luonnoksen tallennus epäonnistui: {escape(str(exc))}[/red]"
            )
            return
        self.dismiss({"draft": draft})

    @on(Button.Pressed, "#btn-sales-invoice-create")
    def create_pressed(self) -> None:
        from decimal import InvalidOperation

        from sales_invoice import build_invoice, save_invoice, validate

        status = self.query_one("#sales-invoice-status", Static)
        selected_id = self.query_one("#sales-client-select", Select).value
        client = next((row for row in self.registry["clients"] if row["id"] == selected_id), None)
        if client is None:
            status.update("[red]Valitse asiakas tai lisää uusi asiakas.[/red]")
            return
        if not self.invoice_rows:
            status.update("[red]Lisää laskulle vähintään yksi tuote tai palvelu.[/red]")
            return
        try:
            due_days = int(self.query_one("#sales-invoice-due-days", Input).value or 14)
            data = {
                "asiakas": client,
                "paiva": self.query_one("#sales-invoice-date", Input).value.strip(),
                "maksuaika_paivia": due_days,
                "huomautus": self.query_one("#sales-invoice-note", Input).value.strip() or None,
                "asiakkaan_viite": (self.query_one("#sales-invoice-buyer-ref", Input).value or "").strip() or None,
                "rivit": [
                    {key: line.get(key, "") for key in LINE_FIELDS}
                    for line in self.invoice_rows
                ],
            }
            edit_number = getattr(self, "edit_number", None)
            if edit_number:
                data["laskun_numero"] = edit_number
                data["viite"] = self.edit_reference
            invoice = build_invoice(data, root_dir=dir_path)
            warnings = validate(invoice)
            result = save_invoice(
                invoice, root_dir=dir_path, notes=data["huomautus"], xml=True,
                overwrite=bool(edit_number),
            )
            if edit_number and self.edit_sidecar:
                _retire_replaced_invoice(self.edit_sidecar, result)
        except (OSError, ValueError, InvalidOperation) as exc:
            status.update(f"[red]Laskun luonti epäonnistui: {escape(str(exc))}[/red]")
            return
        if self.draft_id:
            import sales_invoice_drafts as drafts

            try:
                drafts.delete_draft(self.draft_id, dir_path)
            except OSError:
                warnings = [*warnings, "Luonnosta ei voitu poistaa; poista se Luonnokset-välilehdeltä."]
        self.dismiss({"invoice": invoice, "result": result, "warnings": warnings})

    def action_cancel(self) -> None:
        self.dismiss(None)


def _retire_replaced_invoice(old_sidecar: str, result: dict) -> None:
    """Muokatun laskun vanhat tiedostot pois, jos nimi vaihtui (esim. asiakas vaihtui).

    Saman nimiset tiedostot save_invoice on jo korvannut. Eri nimiset
    nimetään .korvattu-päätteisiksi, jottei samalla numerolla jää kahta laskua.
    """
    old_stem = os.path.splitext(old_sidecar)[0]
    if old_stem == os.path.splitext(result["pdf_path"])[0]:
        return
    for ext in (".json", ".pdf", ".xml"):
        path = old_stem + ext
        if os.path.exists(path):
            os.replace(path, path + ".korvattu")


class SalesInvoiceLineModal(ModalScreen):
    """Yhden laskurivin muokkaus: nimi, selite, määrä, hinta, ALV ja alennus.

    Muutos koskee vain tätä laskua; tuoterekisterin tuote pysyy ennallaan.
    """

    CSS = """
    SalesInvoiceLineModal { align: center middle; }
    #sales-line-form {
        width: 90%; max-width: 84; height: auto; max-height: 90%;
        border: thick $primary; background: $surface; padding: 1 2;
    }
    #sales-line-form .sales-form-row { height: auto; }
    #sales-line-form .sales-form-row Input { width: 1fr; }
    #sales-line-form Label { margin-top: 1; }
    #sales-line-status { height: auto; min-height: 1; margin-top: 1; }
    #sales-line-buttons { height: 3; margin-top: 1; }
    """
    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, line: dict):
        super().__init__()
        self.line = line

    def _input(self, key: str, placeholder: str) -> Input:
        return Input(value=str(self.line.get(key) or ""), placeholder=placeholder, id=f"line-{key}")

    def compose(self) -> ComposeResult:
        with Vertical(id="sales-line-form"):
            yield Label("Muokkaa laskuriviä (vain tällä laskulla)")
            yield self._input("kuvaus", "Nimi *")
            yield self._input("selite", "Selite rivillä (valinnainen)")
            yield Label("Määrä, yksikkö, veroton yksikköhinta ja ALV %")
            yield Horizontal(
                self._input("maara", "Määrä"),
                self._input("yksikko", "Yksikkö"),
                self._input("hinta", "Veroton hinta"),
                self._input("alv", "ALV %"),
                classes="sales-form-row",
            )
            yield self._input("alv_peruste", "Verottomuuden peruste, jos ALV 0 %")
            yield Label("Alennus: anna joko prosentti tai alennettu veroton yksikköhinta")
            yield Horizontal(
                self._input("ale_pros", "Alennus %"),
                self._input("ale_hinta", "Alennettu hinta"),
                classes="sales-form-row",
            )
            yield Static("", id="sales-line-status")
            yield Horizontal(
                Button("Tallenna rivi", id="btn-line-save", variant="primary"),
                Button("Peruuta", id="btn-line-cancel"),
                id="sales-line-buttons",
            )

    @on(Button.Pressed, "#btn-line-save")
    def save_pressed(self) -> None:
        from decimal import InvalidOperation

        status = self.query_one("#sales-line-status", Static)
        row = {key: self.query_one(f"#line-{key}", Input).value for key in LINE_FIELDS}
        if row["ale_pros"].strip() and row["ale_hinta"].strip():
            status.update("[red]Anna alennus joko prosenttina tai alennettuna hintana, ei molempia.[/red]")
            return
        try:
            from decimal import Decimal

            if Decimal(str(row["alv"] or "25.5").replace(",", ".")) == 0 and not row["alv_peruste"].strip():
                status.update("[red]Verottomalle riville tarvitaan peruste, esim. AVL 45 §.[/red]")
                return
            line = sales_line(row, self.line["key"])
        except (ValueError, InvalidOperation, KeyError) as exc:
            message = str(exc).splitlines()[-1] if str(exc) else "Tarkista luvut."
            status.update(f"[red]{escape(message)}[/red]")
            return
        self.dismiss(line)

    @on(Button.Pressed, "#btn-line-cancel")
    def cancel_pressed(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


def _file_date(path: str):
    """Tiedoston muutospäivä, tai kaukainen menneisyys jos sitä ei saada."""
    import datetime

    try:
        return datetime.date.fromtimestamp(os.path.getmtime(path))
    except OSError:
        return datetime.date.min


class SalesInvoiceSendError(Exception):
    """Error raised when a sales invoice cannot be sent via Maventa."""


class MaventaFetchError(Exception):
    """Error raised when incoming Maventa e-invoices cannot be fetched."""


# Lähetyksessä olevat laskut (realpath). Säiekohtainen worker ei pysähdy
# exclusive=True:lla, joten tuplaklikkaus ajaisi kaksi lähetystä rinnakkain:
# molemmat lukisivat sent=None ennen kuin kumpikaan ehtii merkitä.
_SENDING_INVOICES: set = set()
_SENDING_LOCK = threading.Lock()
_FETCH_LOCK = threading.Lock()


def _read_sales_sidecar(sidecar_path: str) -> dict:
    try:
        with open(sidecar_path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise SalesInvoiceSendError(f"Laskutietoja ei voitu lukea: {exc}") from exc
    if not isinstance(data, dict):
        raise SalesInvoiceSendError("Laskutiedosto ei ole JSON-olio.")
    return data


def send_sales_invoice_file(sidecar_path: str, client_factory=None) -> dict:
    """Send a saved sales invoice's Finvoice XML via Maventa and mark its sidecar sent."""
    key = os.path.realpath(sidecar_path)
    with _SENDING_LOCK:
        if key in _SENDING_INVOICES:
            raise SalesInvoiceSendError("Laskun lähetys on jo käynnissä.")
        _SENDING_INVOICES.add(key)
    try:
        return _send_sales_invoice_file(sidecar_path, client_factory)
    finally:
        with _SENDING_LOCK:
            _SENDING_INVOICES.discard(key)


def _send_sales_invoice_file(sidecar_path: str, client_factory) -> dict:
    import datetime

    from maventa_client import MaventaError, client_from_env
    from sales_invoice import mark_invoice_sent

    data = _read_sales_sidecar(sidecar_path)
    if data.get("sent"):
        raise SalesInvoiceSendError("Lasku on jo merkitty lähetetyksi.")

    xml_path = os.path.splitext(sidecar_path)[0] + ".xml"
    if not os.path.isfile(xml_path):
        raise SalesInvoiceSendError("Laskulta puuttuu Finvoice-XML-tiedosto.")

    try:
        with open(xml_path, encoding="utf-8") as handle:
            xml_text = handle.read()
    except (OSError, ValueError) as exc:
        raise SalesInvoiceSendError(f"Finvoice-XML:ää ei voitu lukea: {exc}") from exc

    factory = client_factory or client_from_env
    try:
        client = factory()
    except (MaventaError, OSError, ValueError) as exc:
        raise SalesInvoiceSendError(f"Maventa-yhteyttä ei voitu muodostaa: {exc}") from exc
    try:
        with client:
            resp = client.send_invoice(xml_text, filename=os.path.basename(xml_path))
    except MaventaError as exc:
        raise SalesInvoiceSendError(str(exc)) from exc

    # Tästä eteenpäin Maventa on hyväksynyt laskun. Odottamatonkaan vastaus ei
    # saa estää merkintää, muuten seuraava painallus lähettäisi sen uudelleen.
    resp = resp if isinstance(resp, dict) else {}
    maventa_id = resp.get("id")
    sent_info = {
        "via": "maventa",
        "maventa_id": maventa_id,
        "status": resp.get("status"),
        "sent_at": datetime.datetime.now(datetime.UTC).isoformat(),
    }
    if not mark_invoice_sent(sidecar_path, sent_info=sent_info):
        raise SalesInvoiceSendError(
            f"Lasku LÄHETETTIIN Maventaan (id: {maventa_id or 'tuntematon'}), mutta "
            f"lähetysmerkintää ei voitu tallentaa tiedostoon {sidecar_path}. "
            "Älä lähetä uudelleen; merkitse lähetetyksi käsin."
        )
    return resp


def mark_sales_invoice_sent_manually(sidecar_path: str) -> None:
    """Merkitsee laskun lähetetyksi käsin, mutta ei korvaa aiempaa merkintää.

    Maventan kautta lähetetyn laskun merkinnässä on toimitustunniste, joka on
    ainoa todiste lähetyksestä. Käsimerkintä aikaleimalla hävittäisi sen.
    """
    from sales_invoice import mark_invoice_sent

    data = _read_sales_sidecar(sidecar_path)
    if data.get("sent"):
        raise SalesInvoiceSendError("Lasku on jo merkitty lähetetyksi.")
    if not mark_invoice_sent(sidecar_path):
        raise SalesInvoiceSendError("Lähetysmerkintää ei voitu tallentaa.")


def fetch_maventa_invoices_for_root(
    root_dir: str, fallback_year: str | None = None, client_factory=None
) -> dict:
    """Fetch incoming Maventa e-invoices and archive them into tositteet/verkkolaskut."""
    from maventa_client import MaventaError, client_from_env
    from retention import archive_incoming

    if not _FETCH_LOCK.acquire(blocking=False):
        raise MaventaFetchError("Verkkolaskujen haku on jo käynnissä.")
    try:
        factory = client_factory or client_from_env
        try:
            with factory() as client:
                results = archive_incoming(client, root_dir, fallback_year=fallback_year)
        except (MaventaError, OSError, ValueError) as exc:
            raise MaventaFetchError(str(exc)) from exc
    finally:
        _FETCH_LOCK.release()

    archived = 0
    skipped = 0
    errors = []
    for item in results:
        if item.get("error"):
            errors.append(str(item["error"]))
        elif item.get("skipped"):
            skipped += 1
        else:
            archived += 1
            # Osittain onnistunut nouto (esim. liite puuttuu) arkistoituu,
            # mutta puute näytetään; lasku noudetaan uudelleen seuraavalla kerralla.
            for warning in item.get("warnings") or []:
                errors.append(f"{item.get('id')}: {warning}")
    return {"archived": archived, "skipped": skipped, "errors": errors, "results": results}


def _iter_receipt_files(scan_dir: str, is_einvoice: bool):
    """Yield (path, name, is_xml) for receipt or e-invoice files in scan_dir."""
    if not os.path.isdir(scan_dir):
        return
    from receipt_ledger import BOOKED_SUBDIR
    from retention import ATTACHMENT_DIR

    for root, dirs, files in os.walk(scan_dir):
        if not is_einvoice:
            # Kirjatut siirretään saapuneista alikansioon; ne eivät ole kirjattavia.
            dirs[:] = [d for d in dirs if d != BOOKED_SUBDIR]
        if is_einvoice:
            # Verkkolaskujen liitteet kuuluvat laskunsa tositteeseen; ne eivät
            # ole erillisiä kuitteja kirjattavaksi.
            dirs[:] = [d for d in dirs if d != ATTACHMENT_DIR]
        file_set = set(files)
        for name in sorted(files):
            lower = name.lower()
            if is_einvoice and lower.endswith(".xml"):
                yield os.path.join(root, name), os.path.relpath(os.path.join(root, name), scan_dir), True
            elif lower.endswith(".pdf"):
                if is_einvoice and (os.path.splitext(name)[0] + ".xml") in file_set:
                    continue
                yield os.path.join(root, name), os.path.relpath(os.path.join(root, name), scan_dir), False


def _parse_finvoice_file(path: str):
    """Read a Finvoice XML file and parse it into an IncomingInvoice."""
    from finvoice_parser import parse_finvoice

    with open(path, "rb") as handle:
        return parse_finvoice(handle.read())


def scan_receipt_folder(
    source: str, journal_path: str, extra_sources: tuple[str, ...] = ()
) -> list:
    """Kuittikansion sisältö riveiksi.

    Ei aja OCR:ää lainkaan: se maksaa toistakymmentä sekuntia sivulta, ja
    kansiossa voi olla satoja kuitteja. Kuvamuotoinen kuitti näkyy siksi
    tyhjänä, kunnes se avataan - vasta silloin OCR ajetaan.
    """
    import expense_claim
    import invoice_booking as ib
    import receipt_cache
    import receipt_ledger
    from pdf_parser import parse_pdf_invoice

    skips = receipt_ledger.load_skips()
    booked_register = receipt_ledger.load_booked()
    ledger = receipt_ledger.load_ledger_entries()
    ledger_index = receipt_ledger.build_ledger_index(ledger)
    # Tiedostosta luetut tiedot välimuistista: jäsennys maksaa sekunnin
    # kuittia kohti, eikä muuttumaton tiedosto jäsenny eri tavalla
    # toisella kerralla. Kirjanpidon osumat lasketaan silti joka kerta,
    # koska ne muuttuvat ilman että kuitti muuttuu.
    cache = receipt_cache.load()
    seen_paths = set()
    cache_changed = False
    # Päiväkirja kerran koko skannaukselle, ei kerran kuittia kohden.
    journal_rows = ib.read_journal(journal_path)
    rows = []
    # Ensimmäinen tiedosto kullakin sisällöllä. Sama kuitti tulee tähän
    # kansioon kahdesti eri nimillä ja eri tavuina, joten sisältö on ainoa,
    # joka tunnistaa ne samaksi.
    first_with_content = {}

    scan_targets = [(source, False)] + [(extra, True) for extra in extra_sources]
    for scan_dir, is_einvoice in scan_targets:
        for path, rel_name, is_xml in _iter_receipt_files(scan_dir, is_einvoice):
            entry = {
                "path": path,
                "name": rel_name,
                "date": "",
                "supplier": "",
                "total": "",
                "vat": "",
                "status": "kirjaamatta (verkkolasku)" if is_xml else "kirjaamatta",
                "skipped": False,
                "ledger": [],
                "ledger_certain": False,
                # Järjestysavain. Laskun päiväys on oikea peruste, mutta
                # sitä ei aina saada luettua - silloin tiedoston ikä on
                # lähin arvaus siitä, milloin kuitti tuli.
                "sort_key": _file_date(path),
            }
            seen_paths.add(path)
            if is_xml:
                try:
                    invoice = _parse_finvoice_file(path)
                    checksum = receipt_ledger.file_checksum(path)
                    fingerprint = checksum
                except (OSError, ValueError) as exc:
                    entry["status"] = f"lukuvirhe: {exc}"
                    rows.append(entry)
                    continue
            elif (claim := expense_claim.read_back(path)) is not None:
                # Oma kululasku: tiedot lomakkeelta, ei arvattuina tekstistä.
                invoice = claim[0]
                checksum = receipt_ledger.file_checksum(path)
                fingerprint = receipt_ledger.content_fingerprint(path)
                doc_ids = receipt_ledger.document_ids(path)
            else:
                cached = receipt_cache.get(cache, path)
                if cached is not None:
                    invoice = receipt_cache.CachedInvoice(cached)
                    checksum = cached["checksum"]
                    fingerprint = cached["fingerprint"]
                else:
                    try:
                        invoice = parse_pdf_invoice(path, allow_ocr=False)
                        checksum = receipt_ledger.file_checksum(path)
                        fingerprint = receipt_ledger.content_fingerprint(path)
                    except (OSError, ValueError, PSException, PdfminerException, PdfiumError) as exc:
                        entry["status"] = f"lukuvirhe: {exc}"
                        rows.append(entry)
                        continue
                    data = receipt_cache.invoice_to_data(invoice)
                    data["checksum"] = checksum
                    data["fingerprint"] = fingerprint
                    data["doc_ids"] = receipt_ledger.document_ids(path)
                    receipt_cache.put(cache, path, data)
                    cache_changed = True
                    cached = data
                if "doc_ids" not in cached:
                    cached["doc_ids"] = receipt_ledger.document_ids(path)
                    receipt_cache.put(cache, path, cached)
                    cache_changed = True
                doc_ids = cached["doc_ids"]

            if invoice.invoice_date:
                entry["date"] = invoice.invoice_date.strftime("%d.%m.%Y")
                entry["sort_key"] = invoice.invoice_date
            entry["supplier"] = invoice.supplier_name or ""
            if invoice.total_amount:
                entry["total"] = f"{invoice.total_amount:.2f} €".replace(".", ",")
            if invoice.vat_amount is not None:
                entry["vat"] = f"{invoice.vat_amount:.2f} €".replace(".", ",")

            twin = first_with_content.setdefault(fingerprint, entry["name"])
            booked = ib.find_bookings_by_number(
                journal_path, invoice.invoice_number, rows=journal_rows
            ) or receipt_ledger.find_booked(
                booked_register, checksum, fingerprint, () if is_xml else doc_ids,
                invoice.total_amount, invoice.invoice_date, invoice.supplier_name,
            )
            # Laskun päiväys on oikea ankkuri, mutta kahdelta kolmasosalta
            # kuiteista sitä ei saada luettua - ne ovat sähköposti-
            # kuitteja, joissa ei ole päiväysotsikkoa lainkaan. Silloin
            # käytetään tiedoston ikää: kuitti saapuu kansioon suunnilleen
            # silloin kun se on kirjoitettu. Osuma on silti heikompi, koska
            # kerralla tuotu vanha kuittipino saa kaikki saman päivän.
            in_ledger = receipt_ledger.find_ledger_matches(
                ledger, invoice.total_amount, invoice.invoice_date,
                index=ledger_index,
            )
            certain = bool(in_ledger)
            if not in_ledger and not invoice.invoice_date:
                in_ledger = receipt_ledger.find_ledger_matches(
                    ledger, invoice.total_amount, entry["sort_key"],
                    index=ledger_index,
                )
            entry["skipped"] = checksum in skips
            entry["ledger"] = in_ledger
            entry["ledger_certain"] = certain

            # Järjestys on tarkoituksellinen: kirjattu laskuna on tarkin
            # tieto, kirjanpidon osuma on vahva vihje, ohitus on ihmisen
            # päätös, ja sisällön kaksoiskappale on pelkkä havainto.
            if booked:
                entry["status"] = "kirjattu: " + ", ".join(booked)
            elif in_ledger and certain:
                entry["status"] = "kirjanpidossa: " + ", ".join(in_ledger[:3])
            elif in_ledger:
                entry["status"] = (
                    "ehkä kirjanpidossa: " + ", ".join(in_ledger[:3])
                    + " (tiedoston päiväyksellä)"
                )
            elif entry["skipped"]:
                reason = (skips.get(checksum) or {}).get("syy") or ""
                entry["status"] = "ohitettu" + (f": {reason}" if reason else "")
            elif twin != entry["name"]:
                entry["status"] = f"sama sisältö: {twin}"
            elif not invoice.total_amount and not invoice.supplier_name:
                entry["status"] = "ei tekstikerrosta - avaa (OCR)"
            rows.append(entry)

    # Poistuneiden tiedostojen rivit pois, muuten välimuisti kasvaisi
    # ikuisesti: kuittikansio tyhjenee sitä mukaa kuin kuitit kirjataan.
    if os.path.isdir(source):
        before = len(cache)
        receipt_cache.prune(cache, seen_paths, source)
        if cache_changed or len(cache) != before:
            receipt_cache.save(cache)

    # Uusin ensin. Kirjaamattomia käsitellään sitä mukaa kuin kuitteja tulee,
    # ja aakkosjärjestys hautaa juuri saapuneen keskelle kansiota.
    rows.sort(key=lambda row: (row["sort_key"], row["name"]), reverse=True)
    return rows


class ExpenseClaimModal(ModalScreen):
    """Kululasku: ostosta tehdään tosite, joka kirjataan sitten kuittina (2941)."""

    CSS = """
    ExpenseClaimModal { align: center middle; }
    #expense-form {
        width: 90%; max-width: 90; height: auto; max-height: 90%;
        border: thick $primary; background: $surface; padding: 1 2;
    }
    #expense-form .expense-row { height: auto; }
    #expense-form .expense-field { width: 1fr; height: auto; margin-right: 1; }
    #expense-status { height: auto; min-height: 1; margin-top: 1; }
    #expense-buttons { height: 3; margin-top: 1; }
    """
    BINDINGS: ClassVar[list] = [
        ("escape", "cancel", "Peruuta"),
        Binding("ctrl+s", "create", "Luo ja kirjaa", priority=True),
    ]

    def __init__(self, claimant: str = "", company: str = ""):
        super().__init__()
        self.claimant = claimant
        self.company = company

    def compose(self) -> ComposeResult:
        from datetime import date

        from expense_claim import PAYMENT_METHODS

        with Vertical(id="expense-form"):
            yield Label("[bold]Uusi kululasku[/bold]  ostos omilla rahoilla, esim. käytetty laite käteisellä")
            def field(label: str, widget):
                return Vertical(Label(label), widget, classes="expense-field")

            yield Horizontal(
                field("Ostopäivä *", Input(value=f"{date.today():%d.%m.%Y}", placeholder="pp.kk.vvvv", id="expense-date")),
                field("Myyjä *", Input(placeholder="nimi tai nimimerkki", id="expense-seller")),
                classes="expense-row",
            )
            yield field("Mitä ostettiin *", Input(placeholder="esim. käytetty kannettava, merkki ja malli", id="expense-description"))
            yield Horizontal(
                field("Summa € *", Input(placeholder="75,00", id="expense-amount")),
                field("ALV %", Input(value="0", id="expense-vat")),
                field("Kulutili", Input(value="7690", id="expense-account")),
                classes="expense-row",
            )
            yield field("Maksutapa", Select([(m, m) for m in PAYMENT_METHODS], value=PAYMENT_METHODS[0],
                                           allow_blank=False, id="expense-payment"))
            yield field("Liitteet", Input(placeholder="kuvat tai PDF:t, raahaa tiedostot tähän", id="expense-attachments"))
            yield Static(
                "Käytetystä tavarasta ei yleensä saa vähentää ALV:tä: jätä 0. "
                "Liitteeksi esim. kuvakaappaus myynti-ilmoituksesta ja viesteistä.",
                id="expense-status",
            )
            yield Horizontal(
                Button("Luo tosite ja kirjaa (Ctrl+S)", id="btn-expense-create", variant="primary"),
                Button("Peruuta", id="btn-expense-cancel"),
                id="expense-buttons",
            )

    def on_mount(self) -> None:
        self.query_one("#expense-seller", Input).focus()

    def _claim(self):
        from decimal import Decimal, InvalidOperation

        import expense_claim as ec
        import invoice_fields as fields

        def val(field_id: str) -> str:
            return self.query_one(f"#{field_id}", Input).value.strip()

        day = fields.parse_date(val("expense-date"))
        if day is None:
            raise ec.ExpenseClaimError("Anna ostopäivä muodossa pp.kk.vvvv.")
        amount = fields.parse_amount(val("expense-amount"))
        if amount is None:
            raise ec.ExpenseClaimError("Anna summa, esim. 75,00.")
        try:
            vat = Decimal((val("expense-vat") or "0").replace(",", ".")) / Decimal(100)
        except InvalidOperation as exc:
            raise ec.ExpenseClaimError("ALV-kanta numerona, esim. 0 tai 25,5.") from exc
        claim = ec.ExpenseClaim(
            day=day,
            seller=val("expense-seller"),
            description=val("expense-description"),
            amount=amount,
            vat_rate=vat,
            account=val("expense-account") or "7690",
            payment=str(self.query_one("#expense-payment", Select).value),
            attachments=ec.parse_attachments(val("expense-attachments")),
            claimant=self.claimant,
            company=self.company,
        )
        claim.validate()
        return claim

    @on(Button.Pressed, "#btn-expense-create")
    def action_create(self) -> None:
        import expense_claim as ec

        try:
            claim = self._claim()
        except ec.ExpenseClaimError as exc:
            self.query_one("#expense-status", Static).update(f"[red]{escape(str(exc))}[/red]")
            return
        self.dismiss(claim)

    @on(Button.Pressed, "#btn-expense-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class BookReceiptModal(ModalScreen):
    """Kuitin kentät tarkistettavaksi ja korjattavaksi ennen kirjaamista.

    Poiminta on arvaus siinä missä sääntökin, joten mitään ei kirjata ennen
    kuin ihminen on katsonut. Ehdotus rakennetaan uudelleen jokaisesta
    muutoksesta, jotta tositerivit näkyvät sellaisina kuin ne kirjautuvat -
    eikä sellaisina kuin ne olisivat kirjautuneet ennen korjausta.
    """

    CSS = """
    BookReceiptModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }
    #receipt-container {
        width: 100;
        height: 44;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #receipt-fields {
        height: auto;
    }
    .receipt-field {
        width: 1fr;
        margin-right: 1;
    }
    #receipt-preview {
        height: 13;
        border: round $primary-muted;
        padding: 0 1;
        margin-top: 1;
        overflow-y: scroll;
    }
    #receipt-btns {
        layout: horizontal;
        align: right middle;
        height: auto;
        margin-top: 1;
    }
    .modal-btn {
        margin-left: 1;
    }
    """

    BINDINGS: ClassVar[list] = [
        ("escape", "cancel", "Peruuta"),
        Binding("ctrl+s", "book", "Kirjaa", priority=True),
    ]

    LIABILITIES: ClassVar[list[tuple[str, str]]] = [
        ("2871 Ostovelat (toimittaja)", "2871 Ostovelat"),
        ("2941 Velat osakkaille (oma kortti)", "2941 Velat osakkaille"),
    ]

    def __init__(self, pdf_path, invoice, config, year, journal_path, chart,
                 taken_vouchers=(), expense_account: str = "") -> None:
        super().__init__()
        self.pdf_path = pdf_path
        # Kululaskulla menotili on jo valittu lomakkeella.
        self.expense_account = expense_account
        self.invoice = invoice
        self.config = config
        self.year = str(year)
        self.journal_path = journal_path
        self.chart = chart
        self.taken_vouchers = tuple(taken_vouchers)
        self.proposal = None
        # Kirjanpidon viennit kerran, ei joka näppäilystä: niitä on tuhansia
        # eikä ne muutu tämän ikkunan aikana.
        self.ledger_entries = []
        self.ledger_warning = ""
        # Tositteet, joilla tämä kuitti näyttää jo kirjatulta. Kirjaaminen
        # vaatii silloin erillisen vahvistuksen ("Kirjaa silti").
        self.duplicate_of: list[str] = []
        self.booked_records = []
        self.doc_ids = []
        self.carried = []
        self.document_text = ""
        self._duplicate_confirmed = False
        # Esikatselun teksti sellaisenaan. Static ei anna sisältöään takaisin,
        # ja juuri tämä teksti on se, jonka perusteella ihminen päättää.
        self.preview_text = ""
        # Viimeksi itse ehdotettu tositenumero. Vastatilin vaihtuessa numero
        # lasketaan uudelleen vain jos kentässä on yhä tämä - eli jos kukaan
        # ei ole kirjoittanut siihen omaansa. Lippu tilan sijaan siksi, että
        # kentän asettaminen postittaa Input.Changedin, joka saapuu vasta
        # myöhemmin eikä erotu käyttäjän näppäilystä.
        self._suggested_tosite = ""

    # -- ulkoasu --------------------------------------------------------

    def compose(self) -> ComposeResult:
        from decimal import Decimal

        inv = self.invoice
        rate = inv.vat_rate
        # Kanta näytetään prosentteina, koska niin se on laskullakin - sisällä
        # se kulkee osuutena. Turhat nollat pois: "25,50" ja "14,00" ovat
        # kantoja, joita ei ole olemassa siinä muodossa.
        rate_text = ""
        if rate is not None:
            rate_text = f"{(Decimal(str(rate)) * 100):.2f}".rstrip("0").rstrip(".")
            rate_text = rate_text.replace(".", ",")

        yield Vertical(
            Label(f"[bold]{os.path.basename(self.pdf_path)}[/bold]"),
            Label(
                f"[dim]Lähde: {inv.text_source or '?'}"
                f"{'  |  profiili: ' + inv.profile_name if inv.profile_name else ''}[/dim]"
            ),
            Vertical(
                Horizontal(
                    Vertical(Label("Päivämäärä"),
                             Input(value=self._date_text(), id="f-date",
                                   classes="receipt-field")),
                    Vertical(Label("Laskun numero"),
                             Input(value=inv.invoice_number or "", id="f-number",
                                   classes="receipt-field")),
                    Vertical(Label("Tosite"),
                             Input(value="", id="f-tosite",
                                   classes="receipt-field")),
                ),
                Horizontal(
                    Vertical(Label("Toimittaja"),
                             Input(value=inv.supplier_name or "", id="f-supplier",
                                   classes="receipt-field")),
                    Vertical(Label("Summa €"),
                             Input(value=self._money_text(inv.total_amount),
                                   id="f-total", classes="receipt-field")),
                    Vertical(Label("ALV-kanta %"),
                             Input(value=rate_text, placeholder="tyhjä = sääntö",
                                   id="f-rate", classes="receipt-field")),
                ),
                Horizontal(
                    Vertical(Label("Menotili"),
                             Input(value=self.expense_account, placeholder="esim. 7660",
                                   id="f-account", classes="receipt-field")),
                    Vertical(Label("Vastatili (velka)"),
                             Select(self.LIABILITIES,
                                    value=("2941 Velat osakkaille"
                                           if inv.suggested_credit_account == 2941
                                           else "2871 Ostovelat"),
                                    allow_blank=False, id="f-liability",
                                    classes="receipt-field")),
                ),
                id="receipt-fields",
            ),
            Static("", id="receipt-preview"),
            Horizontal(
                Button("Kirjaa (Ctrl+S)", variant="primary", id="btn-book",
                       classes="modal-btn"),
                Button("Peruuta", variant="error", id="btn-receipt-cancel",
                       classes="modal-btn"),
                id="receipt-btns",
            ),
            id="receipt-container",
        )

    def on_mount(self) -> None:
        import receipt_ledger

        self.ledger_entries = receipt_ledger.load_ledger_entries()
        self.booked_records = receipt_ledger.load_booked()
        if self.pdf_path.lower().endswith(".pdf"):
            self.doc_ids = receipt_ledger.document_ids(self.pdf_path)
        self._load_carried()
        self._suggest_tosite()
        self._rebuild()
        self.query_one("#f-supplier", Input).focus()

    def _load_carried(self) -> None:
        import carried_purchases as cp

        try:
            self.carried = cp.load(dir_path)
        except (OSError, ValueError, TypeError) as exc:
            self.notify(f"Siirtyviä ostoja ei voitu lukea: {exc}", severity="error", timeout=10)
        if self.carried:
            self.document_text = cp.document_text(self.pdf_path)

    # -- kenttien luku --------------------------------------------------

    def _date_text(self) -> str:
        date = self.invoice.invoice_date
        return date.strftime("%d.%m.%Y") if date else ""

    @staticmethod
    def _money_text(value) -> str:
        if value is None:
            return ""
        return f"{value:.2f}".replace(".", ",")

    def _value(self, field_id: str) -> str:
        return self.query_one(f"#{field_id}", Input).value.strip()

    def _liability(self) -> str:
        return str(self.query_one("#f-liability", Select).value)

    def _suggest_tosite(self) -> None:
        """Tositenumero vastatilin mukaan.

        Ostovelka on ostolasku (OL). Osakkaan saatava ei ole ostolasku vaan
        muu tosite (ML), ja niin ne on tässä kirjanpidossa jo numeroitu.
        """
        import invoice_booking as ib

        prefix = "OL" if self._liability().startswith("2871") else "ML"
        number = ib.next_voucher_number(
            self.journal_path, self.year, prefix, taken=self.taken_vouchers
        )
        field = self.query_one("#f-tosite", Input)
        if field.value.strip() and field.value != self._suggested_tosite:
            return
        field.value = number
        self._suggested_tosite = number

    def _invoice_from_fields(self):
        """Kuitti sellaisena kuin se on ruudulla, ei sellaisena kuin se luettiin."""
        from decimal import Decimal, InvalidOperation

        import invoice_fields as fields

        inv = self.invoice.model_copy()
        inv.supplier_name = self._value("f-supplier") or None
        inv.invoice_number = self._value("f-number") or None

        date = fields.parse_date(self._value("f-date"))
        if date is not None:
            inv.invoice_date = date

        total = fields.parse_amount(self._value("f-total"))
        inv.total_amount = total if total is not None else Decimal("0.00")

        rate_text = self._value("f-rate")
        if rate_text:
            try:
                inv.vat_rate = Decimal(rate_text.replace(",", ".")) / Decimal(100)
            except InvalidOperation:
                inv.vat_rate = None
        else:
            inv.vat_rate = None

        # Erittely on luettu laskulta ja koskee luettua summaa. Jos summaa tai
        # kantaa on käsin muutettu, se ei enää päde - ja kirjaus käyttäisi sitä
        # sellaisenaan, koska se summautuu vanhaan loppusummaan.
        if (inv.net_amount is not None and inv.vat_amount is not None) and inv.net_amount + inv.vat_amount != inv.total_amount:
            inv.net_amount = None
            inv.vat_amount = None

        # Menotili annetaan profiilin kenttää pitkin vain jos se on kirjoitettu
        # tähän; muuten se päätellään toimittajan nimestä kuten ennenkin.
        account = self._value("f-account")
        if account:
            inv.suggested_debit_account = None
        return inv

    # -- ehdotus --------------------------------------------------------

    def _rebuild(self) -> None:
        from decimal import InvalidOperation

        import invoice_booking as ib

        self.proposal = None

        preview = self.query_one("#receipt-preview", Static)
        tosite = self._value("f-tosite") or None
        try:
            proposal = ib.propose_voucher(
                self._invoice_from_fields(),
                self.config,
                year=self.year,
                tosite=tosite,
                journal_path=self.journal_path,
                liability_account=self._liability(),
            )
        except (OSError, ValueError, InvalidOperation) as exc:
            self.proposal = None
            self._show_preview(
                preview, f"[red]Ehdotusta ei voitu muodostaa: {escape(str(exc))}[/red]"
            )
            return

        self.ledger_warning = self._ledger_warning(self._invoice_from_fields())

        account = self._value("f-account")
        if account:
            resolved = self._resolve_account(account)
            try:
                proposal.set_expense_account(resolved)
            except ValueError as exc:
                self.proposal = None
                self._show_preview(preview, f"[red]{escape(str(exc))}[/red]")
                return

        self.proposal = proposal
        self._show_preview(preview, self._render_proposal(proposal))

    def _ledger_warning(self, invoice) -> str:
        """Varoitus, jos kulu näyttää jo olevan kirjanpidossa.

        append_voucher tarkistaa kaksoiskirjauksen päiväkirjasta, eikä se näe
        tiliotteelta syntyneitä T-tositteita lainkaan - juuri niitä suurin osa
        kuiteista on. Ilman tätä kirjausikkuna kutsuisi kirjaamaan laskuksi
        kulun, joka on jo kirjattu maksusta.
        """
        import carried_purchases as cp
        import receipt_ledger

        carried = cp.matches_invoice(
            self.carried, self.document_text, invoice.supplier_name,
            invoice.total_amount, invoice.invoice_date,
        )
        if carried:
            self.duplicate_of = carried
            return (
                f"  [bold red]Osto on jo kirjattu tilauksesta: {escape(', '.join(carried[:3]))}[/bold red] "
                f"[red](siirtyvä osto).[/red]\n"
                f"  [red]Kirjaaminen tekisi kulusta tuplan ja vaatii vahvistuksen.[/red]"
            )

        registered = receipt_ledger.find_booked(
            self.booked_records, None, None, self.doc_ids,
            invoice.total_amount, invoice.invoice_date, invoice.supplier_name,
        )
        matches = receipt_ledger.find_ledger_matches(
            self.ledger_entries, invoice.total_amount, invoice.invoice_date
        )
        # Varmat osumat estävät kirjaamisen ilman vahvistusta; tiedoston
        # päiväykseen perustuva arvaus vain varoittaa.
        self.duplicate_of = registered + [m for m in matches if m not in registered]
        if registered:
            return (
                f"  [bold red]Sama kuitti on jo kirjattu: {escape(', '.join(registered[:3]))}[/bold red] "
                f"[red](sama summa ja asiakirjanumero tai toimittaja ja päivä).[/red]\n"
                f"  [red]Kirjaaminen vaatii vahvistuksen.[/red]"
            )
        anchor = "laskun päiväyksellä"
        if not matches and invoice.invoice_date is None:
            # Sähköpostikuitissa ei ole päiväysotsikkoa; tiedoston ikä on
            # lähin arvaus, mutta se on arvaus - sanotaan se ääneen.
            matches = receipt_ledger.find_ledger_matches(
                self.ledger_entries, invoice.total_amount, _file_date(self.pdf_path)
            )
            anchor = "tiedoston päiväyksellä, koska laskulta ei luettu päiväystä"

        if not matches:
            return ""
        return (
            f"  [bold red]Kulu näyttää jo olevan kirjanpidossa: "
            f"{escape(', '.join(matches[:3]))}[/bold red] "
            f"[red]({anchor}).[/red]\n"
            f"  [red]Tiliotteelta kirjattu maksu on jo tämä kulu; kuitti on sen "
            f"tosite. Kirjaaminen laskuksi kirjaisi sen toiseen kertaan.[/red]"
        )

    def _show_preview(self, preview, text: str) -> None:
        self.preview_text = text
        preview.update(text)

    def _resolve_account(self, text: str) -> str:
        """Tilinumerosta numero ja nimi, kuten päiväkirjassa."""
        number = text.split()[0] if text.split() else text
        name = self.chart.get(number)
        return f"{number} {name}" if name else text

    def _render_proposal(self, proposal) -> str:
        import invoice_booking as ib

        lines = []
        if self.ledger_warning:
            lines.append(self.ledger_warning)
        lines.append(f"[bold]Tosite {escape(proposal.tosite)}[/bold]")
        for row in proposal.rows:
            debit = ib.format_amount(row["Debet €"]) if row["Debet €"] else ""
            credit = ib.format_amount(row["Kredit €"]) if row["Kredit €"] else ""
            colour = get_account_color(get_tili_num(row))
            lines.append(
                f"  [{colour}]{escape(row['Tili']):<46}[/{colour}] "
                f"{debit:>10} {credit:>10}"
            )
        lines.append(
            f"  {'':<46} [bold]{ib.format_amount(proposal.debit_total):>10} "
            f"{ib.format_amount(proposal.credit_total):>10}[/bold]"
        )
        if proposal.rows:
            lines.append(f"  [dim]Selite: {escape(proposal.rows[0]['Selite'])}[/dim]")
        for warning in proposal.warnings:
            lines.append(f"  [yellow]HUOM[/yellow]  {escape(warning)}")
        if proposal.needs_account:
            lines.append("  [red]Menotili on asetettava ennen kirjaamista.[/red]")
        return "\n".join(lines)

    # -- tapahtumat -----------------------------------------------------

    @on(Input.Changed)
    def on_any_field_changed(self, event: Input.Changed) -> None:
        self._rebuild()

    @on(Select.Changed, "#f-liability")
    def on_liability_changed(self, event: Select.Changed) -> None:
        self._suggest_tosite()
        self._rebuild()

    @on(Button.Pressed, "#btn-book")
    def on_book_pressed(self) -> None:
        self.action_book()

    @on(Button.Pressed, "#btn-receipt-cancel")
    def on_cancel_pressed(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_book(self) -> None:
        import shutil

        import invoice_booking as ib
        from paths import vouchers_dir

        if self.proposal is None:
            self.notify("Ehdotus ei ole kelvollinen; korjaa kentät.", severity="error")
            return
        if self.duplicate_of and not self._duplicate_confirmed:
            def on_confirm(ok: bool | None) -> None:
                if ok:
                    self._duplicate_confirmed = True
                    self.action_book()

            self.app.push_screen(
                ConfirmSendModal(
                    "Kuitti näyttää jo kirjatulta",
                    f"Sama kulu on jo kirjanpidossa: {', '.join(self.duplicate_of[:3])}.\n\n"
                    "Kirjaa vain, jos tämä on eri osto (esim. toistuva tilaus eri kuukaudelta).",
                    "Kirjaa silti",
                ),
                on_confirm,
            )
            return

        try:
            ib.append_voucher(self.journal_path, self.proposal)
        except ValueError as exc:
            self.notify(str(exc), severity="error", timeout=10)
            return

        # Kuitti arkistoidaan tositenumerolla, kuten muutkin tositteet
        # (OL1_26.pdf, T001_26.pdf). Kopio, ei siirto: lähdekansio voi olla
        # pilvilevyllä, jossa tiedoston katoaminen näyttäisi virheeltä.
        archived = None
        try:
            target_dir = vouchers_dir(self.year)
            os.makedirs(target_dir, exist_ok=True)
            name = self.proposal.tosite.replace("/", "_")
            source_path = self.pdf_path
            if source_path.lower().endswith(".xml"):
                sibling_pdf = os.path.splitext(source_path)[0] + ".pdf"
                if os.path.isfile(sibling_pdf):
                    source_path = sibling_pdf
            ext = os.path.splitext(source_path)[1].lower() or ".pdf"
            archived = os.path.join(target_dir, f"{name}{ext}")
            shutil.copy2(source_path, archived)
        except OSError as exc:
            self.notify(
                f"Tosite kirjattiin, mutta kuitin arkistointi epäonnistui: {exc}",
                severity="warning",
                timeout=10,
            )
            archived = None

        # Rekisteriin ja pois saapuneista: seuraava kopio samasta kuitista
        # tunnistetaan, ja saapuneisiin jää vain kirjaamaton.
        import receipt_ledger
        from paths import receipt_inbox

        moved = None
        inv = self._invoice_from_fields()
        try:
            if self.pdf_path.lower().endswith(".pdf"):
                receipt_ledger.record_booked(
                    self.pdf_path, self.proposal.tosite, inv.total_amount, inv.invoice_date, inv.supplier_name
                )
            moved = receipt_ledger.move_to_booked(self.pdf_path, receipt_inbox(self.year))
        except OSError as exc:
            self.notify(f"Kuitti kirjattiin, mutta sen siirto kirjattuihin epäonnistui: {exc}",
                        severity="warning", timeout=10)

        self.dismiss({"tosite": self.proposal.tosite, "archived": archived, "moved": moved})


def wise_autofetch_default():
    """Noudetaanko saldot käynnistyksessä. Testeissä ei.

    Päätös tehdään ajonaikaisesti eikä luokkaa määriteltäessä:
    PYTEST_CURRENT_TEST asetetaan vasta testin ajaksi, mutta tämä moduuli
    tuodaan jo keräysvaiheessa. Luokkamuuttujaan jäädytetty arvo olisi siis
    aina True, ja jokainen app-testi soittaisi Wiseen - niin kävi, ja
    test_checks_tab.py alkoi kaatuilla satunnaisesti.
    """
    return "PYTEST_CURRENT_TEST" not in os.environ


class WageModal(ModalScreen):
    """Palkanmaksu osakkaalle: tiedot, joista tehdään laskelma vahvistettavaksi."""

    CSS = """
    WageModal { align: center middle; }
    #wage-form {
        width: 90%; max-width: 90; height: auto; max-height: 90%;
        border: thick $primary; background: $surface; padding: 1 2;
    }
    #wage-form .wage-row { height: auto; }
    #wage-form .wage-field { width: 1fr; height: auto; margin-right: 1; }
    #wage-status { height: auto; min-height: 1; margin-top: 1; }
    #wage-buttons { height: 3; margin-top: 1; }
    #wage-buttons Button { margin-right: 1; }
    """
    BINDINGS: ClassVar[list] = [
        ("escape", "cancel", "Peruuta"),
        Binding("ctrl+s", "calculate", "Laske", priority=True),
    ]

    def __init__(self, year: str, name: str, loan: Decimal, form=None, error: str = "") -> None:
        super().__init__()
        self.year, self.person, self.loan = str(year), name, loan
        self.form, self.error = form, error

    def compose(self) -> ComposeResult:
        from datetime import date

        from wages import BASES

        def field(label: str, widget):
            return Vertical(Label(label), widget, classes="wage-field")

        def day(value) -> str:
            return f"{value:%d.%m.%Y}"

        def money(value) -> str:
            return f"{value:.2f}".replace(".", ",") if value else ""

        f, today = self.form, date.today()
        loan = f"{self.loan:.2f}".replace(".", ",")
        with Vertical(id="wage-form"):
            yield Label(f"[bold]Palkanmaksu[/bold]  {escape(self.person)}")
            yield Horizontal(
                field("Maksupäivä *", Input(value=day(f.payment_date if f else today), id="wage-date")),
                field("Jakson alku *", Input(value=day(f.start if f else today.replace(day=1)), id="wage-start")),
                field("Jakson loppu *", Input(value=day(f.end if f else today), id="wage-end")),
                classes="wage-row",
            )
            yield Horizontal(
                field("Summa tarkoittaa", Select([(label, key) for key, label in BASES.items()], value=f.basis if f else "gross",
                                                 allow_blank=False, id="wage-basis")),
                field("Summa € *", Input(value=money(f.amount) if f else "", placeholder="1000,00", id="wage-gross")),
                classes="wage-row",
            )
            yield Horizontal(
                field("Puhelinetu €", Input(value=money(f.phone_benefit) if f else "", placeholder="20,00", id="wage-phone")),
                field("Ennakonpidätys %", Input(value=str(f.percent).replace(".", ",") if f and f.percent is not None else "",
                                                placeholder="tyhjä = verokortti", id="wage-percent")),
                classes="wage-row",
            )
            yield field(f"Kuittaa osakaslainaa € (kirjanpidossa {loan} €)",
                        Input(value=money(f.loan_offset) if f else "", placeholder="0,00", id="wage-offset"))
            yield Checkbox("Tee maksusta luonnos Wiseen", value=f.wise_draft if f else True, id="wage-wise")
            yield Static(f"[red]{escape(self.error)}[/red]" if self.error else
                         "Seuraavaksi näet laskelman. Mitään ei lähetetä ennen vahvistusta.", id="wage-status")
            yield Horizontal(
                Button("Laske (Ctrl+S)", id="btn-wage-calculate", variant="primary"),
                Button("Peruuta", id="btn-wage-cancel"),
                id="wage-buttons",
            )

    def on_mount(self) -> None:
        self.query_one("#wage-gross", Input).focus()

    def _read(self):
        from decimal import InvalidOperation

        import invoice_fields as fields
        from wages import ZERO, WageForm

        def val(field_id: str) -> str:
            return self.query_one(f"#{field_id}", Input).value.strip()

        def day(field_id: str, name: str):
            value = fields.parse_date(val(field_id))
            if value is None:
                raise ValueError(f"{name}: anna päivä muodossa pp.kk.vvvv.")
            return value

        def money(field_id: str, name: str):
            text = val(field_id)
            value = fields.parse_amount(text) if text else ZERO
            if value is None or value < 0:
                raise ValueError(f"{name}: anna summa, esim. 1000,00.")
            return value

        payment = day("wage-date", "Maksupäivä")
        if str(payment.year) != self.year:
            raise ValueError(f"Maksupäivä ei ole tilikaudella {self.year}. Vaihda ensin tilikausi.")
        start, end = day("wage-start", "Jakson alku"), day("wage-end", "Jakson loppu")
        if end < start:
            raise ValueError("Jakson loppu on ennen alkua.")
        amount = money("wage-gross", "Summa")
        if not amount:
            raise ValueError("Anna palkan summa.")
        percent = val("wage-percent").replace(",", ".")
        try:
            percent = Decimal(percent) if percent else None
        except InvalidOperation as exc:
            raise ValueError("Ennakonpidätys: anna prosentti, esim. 6,5.") from exc
        return WageForm(payment, start, end, amount, money("wage-phone", "Puhelinetu"), percent,
                        money("wage-offset", "Osakaslainan kuittaus"), self.query_one("#wage-wise", Checkbox).value,
                        str(self.query_one("#wage-basis", Select).value))

    @on(Button.Pressed, "#btn-wage-calculate")
    @on(Input.Submitted)
    def action_calculate(self) -> None:
        try:
            form = self._read()
        except ValueError as exc:
            self.query_one("#wage-status", Static).update(f"[red]{escape(str(exc))}[/red]")
            return
        self.dismiss(form)

    @on(Button.Pressed, "#btn-wage-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class CarriedPurchaseModal(ModalScreen):
    """Merkitsee ostovelan, jonka maksu ja lasku tulevat myöhemmin."""

    CSS = """
    CarriedPurchaseModal { align: center middle; background: rgba(0, 0, 0, 0.7); }
    #cp-container {
        width: 76; height: auto; border: thick $primary;
        background: $surface; padding: 1 2;
    }
    #cp-buttons { height: auto; align: right middle; margin-top: 1; }
    #cp-buttons Button { margin-left: 2; }
    """
    BINDINGS: ClassVar[list] = [("escape", "cancel", "Peruuta")]

    def __init__(self, tosite: str, amount, keywords: list[str], order: str, until: str, registered: bool):
        super().__init__()
        self.tosite, self.amount = tosite, amount
        self.keywords, self.order, self.until = keywords, order, until
        self.registered = registered

    def compose(self) -> ComposeResult:
        with Vertical(id="cp-container"):
            yield Label(f"[bold]Siirtyvä osto {escape(self.tosite)}, {self.amount:.2f} €[/bold]")
            yield Label("Maksut kuittaavat tämän velan eivätkä kirjaudu uudeksi kuluksi.")
            yield Label("Maksun hakusanat pilkulla erotettuna:")
            yield Input(value=", ".join(self.keywords), id="cp-keywords")
            yield Label("Tilausnumero (tunnistaa myöhemmin tulevan laskun):")
            yield Input(value=self.order, id="cp-order")
            yield Label("Maksuja odotetaan viimeistään (pp.kk.vvvv):")
            yield Input(value=self.until, id="cp-until")
            with Horizontal(id="cp-buttons"):
                yield Button("Tallenna", variant="primary", id="cp-save")
                if self.registered:
                    yield Button("Poista merkintä", variant="warning", id="cp-remove")
                yield Button("Peruuta", id="cp-cancel")

    @on(Button.Pressed, "#cp-save")
    @on(Input.Submitted)
    def on_save(self) -> None:
        import carried_purchases as cp

        try:
            until = cp.parse_day(self.query_one("#cp-until", Input).value)
        except ValueError:
            self.notify("Anna päivä muodossa pp.kk.vvvv.", severity="error")
            return
        self.dismiss({
            "keywords": self.query_one("#cp-keywords", Input).value.split(","),
            "order_number": self.query_one("#cp-order", Input).value,
            "valid_until": until,
        })

    @on(Button.Pressed, "#cp-remove")
    def on_remove(self) -> None:
        self.dismiss({"remove": True})

    @on(Button.Pressed, "#cp-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class BookkeepingApp(App):
    """Yhdistetty kirjanpidon täsmäytys-, selain- ja korjaustyökalu."""

    TITLE = "Bookkeeping Reconciliation & Browser Dashboard"

    # None = päätä ajonaikaisesti. Testi voi asettaa tämän suoraan.
    AUTO_FETCH_WISE = None

    # Päivityksen sarjallistus, ks. refresh_all_data.
    _refresh_running = False
    _refresh_pending = False
    _pending_stdout = ""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Aineisto ladataan vasta ensimmäisen piirron jälkeen, joten
        # "sovellus on käynnistynyt" ja "aineisto on ladattu" ovat eri
        # hetkiä. Testit odottavat jälkimmäistä tätä kautta; ilman
        # merkkiä ne lukisivat tyhjää näkymää.
        self.initial_load_complete = asyncio.Event()

    BINDINGS: ClassVar[list] = [
        ("q", "quit", "Lopeta"),
        ("e", "edit_row", "Muokkaa riviä"),
        ("k", "edit_cost_center", "Kustannuspaikka"),
        ("x", "carry_purchase", "Siirtyvä osto"),
        ("d", "delete_overrides", "Poista korjaukset"),
        ("delete", "soft_delete_selected", "Pehmeä poisto"),
        ("u", "restore_selected", "Palauta tosite"),
        ("r", "run_rebuild", "Jälleenrakenna"),
        ("w", "sync_statements", "Hae tiliotteet"),
        ("h", "pay_wage", "Palkanmaksu"),
        ("t", "send_payer_summary", "Erillisilmoitus (sotu)"),
        ("v", "pay_taxes", "Veronmaksu (OmaVero)"),
        ("b", "reimburse", "Kulukorvaukset"),
        ("n", "new_expense_claim", "Uusi kululasku"),
        ("p", "print_reports", "Tulosta PDF"),
        ("c", "edit_company", "Yrityksen tiedot"),
        ("a", "create_archive", "Luo arkisto"),
        ("o", "switch_tab('purchase_invoices_tab')", "Ostolaskut"),
        ("m", "switch_tab('sales_invoices_tab')", "Myyntilaskut"),
        Binding(
            "ctrl+left", "prev_year", "Edellinen vuosi (Ctrl+Vasen)", priority=True
        ),
        Binding(
            "ctrl+right", "next_year", "Seuraava vuosi (Ctrl+Oikea)", priority=True
        ),
        ("pageup", "prev_year", "Edellinen"),
        ("pagedown", "next_year", "Seuraava"),
        ("f1", "switch_tab('vouchers_tab')", "Tositteet"),
        ("f2", "switch_tab('sales_invoices_tab')", "Myyntilaskut"),
        ("f3", "switch_tab('accounts_tab')", "Tilit"),
        ("f4", "switch_tab('pl_tab')", "Tuloslask."),
        ("f5", "switch_tab('bs_tab')", "Tase"),
        ("f6", "switch_tab('summary_tab')", "Etusivu"),
        ("f7", "switch_tab('checks_tab')", "Tarkistukset"),
        ("f8", "switch_tab('receipts_tab')", "Saapuneet kuitit"),
        ("f9", "switch_tab('budget_tab')", "Budjetti"),
        ("f10", "switch_tab('deleted_tab')", "Poistetut"),
        ("i", "switch_tab('receipts_tab')", "Saapuneet kuitit"),
        ("s", "skip_receipt", "Ohita kuitti"),
        ("l", "copy_sales_invoice", "Kopioi lasku pohjaksi"),
        ("alt+f1", "switch_tab('vouchers_tab')", "Tositteet"),
        ("alt+f2", "switch_tab('sales_invoices_tab')", "Myyntilaskut"),
        ("alt+f3", "switch_tab('accounts_tab')", "Tilit"),
        ("alt+f4", "switch_tab('pl_tab')", "Tuloslask."),
        ("alt+f5", "switch_tab('bs_tab')", "Tase"),
        ("alt+f6", "switch_tab('summary_tab')", "Etusivu"),
        ("alt+f7", "switch_tab('checks_tab')", "Tarkistukset"),
        ("alt+f8", "switch_tab('receipts_tab')", "Saapuneet kuitit"),
        ("alt+f9", "switch_tab('budget_tab')", "Budjetti"),
        ("alt+f10", "switch_tab('deleted_tab')", "Poistetut"),
    ]

    def get_system_commands(self, screen):
        """Komentopaletti (Ctrl+P): Textualin omat ja jokainen nimetty pikanäppäin.

        Paletti ei muuten tunne sovelluksen toimintoja lainkaan, joten
        toiminto, jonka näppäintä ei muista, oli löydettävissä vain alapalkista.
        """
        yield from super().get_system_commands(screen)
        seen = set()
        for b in self.BINDINGS:
            key, action, description = (b.key, b.action, b.description) if isinstance(b, Binding) else b
            if not description or action in seen:
                continue
            seen.add(action)

            async def run(action=action) -> None:
                await self.run_action(action)

            yield SystemCommand(description, f"Näppäin {key}", run)

    CSS = """
    #custom-header {
        height: 1;
        dock: top;
        background: $panel;
        color: $text;
        align: center middle;
    }
    #app-main-title {
        text-style: bold;
    }
    #app-year-title {
        color: yellow;
        text-style: bold;
        margin-left: 2;
    }
    HeaderTitle {
        color: yellow;
        text-style: bold;
    }

        #global-year-container {
        layout: horizontal;
        height: 3;
        margin-bottom: 0;
        align: left middle;
    }
    #year-label {
        margin-top: 1;
        margin-right: 2;
    }
    .btn-year {
        margin-right: 1;
        min-width: 10;
    }
    #home {
        padding: 1 2;
    }
    .home-panel {
        border: round $primary-muted;
        border-title-color: $text;
        border-title-style: bold;
        border-subtitle-color: $text-muted;
        padding: 0 1;
        height: auto;
        margin-bottom: 1;
    }
    #home-cards {
        height: auto;
    }
    .home-card {
        width: 1fr;
        height: 5;
        margin: 0 1 1 0;
    }
    #home-card-statements {
        margin-right: 0;
    }
    #home DataTable {
        height: auto;
        max-height: 14;
    }
    .home-toolbar {
        height: auto;
        margin-top: 1;
    }
    .home-toolbar Button {
        margin-right: 2;
    }
    .home-muted {
        color: $text-muted;
        height: auto;
    }
    #home_overview_text {
        margin: 0 0 1 1;
    }
    #home-bottom {
        height: auto;
    }
    #summary_text {
        width: 2fr;
        margin-right: 1;
    }
    #home-year {
        width: 1fr;
    }
    #cb-finalize {
        margin: 1 0;
    }
    #summary-buttons {
        height: auto;
    }
    #sales-buttons, .sales-register-buttons {
        height: auto;
    }
    #sales-buttons Button, .sales-register-buttons Button {
        margin-right: 1;
    }
    #receipts-buttons {
        height: auto;
    }
    #receipts-buttons Button {
        margin-right: 1;
    }
    #summary-buttons Button {
        width: 100%;
        margin-bottom: 1;
    }
    #browser-container-vouchers, #browser-container-accounts {
        layout: grid;
        grid-size: 2;
        grid-columns: 1.1fr 0.9fr;
        height: 1fr;
    }
    #left-pane-vouchers, #left-pane-accounts {
        padding: 1;
        border-right: solid $primary-muted;
    }
    #right-pane-vouchers, #right-pane-accounts {
        padding: 1;
    }
    #search-label-vouchers, #search-label-accounts {
        margin-top: 1;
    }
    #search-bar-vouchers, #search-bar-accounts {
        margin-bottom: 1;
    }
    #facets-container {
        height: auto;
        margin-bottom: 1;
    }
    .facet-input {
        width: 1fr;
        margin-right: 1;
    }
    #table-vouchers, #table-accounts, #table-deleted-vouchers {
        height: 1fr;
        border: round $primary-muted;
    }
    #details-vouchers, #details-accounts {
        height: 12;
        border: round $primary-muted;
        margin-top: 1;
        margin-bottom: 1;
    }
    #balance-label-vouchers, #balance-label-accounts {
        background: $panel;
        padding: 1;
        margin-bottom: 1;
        border: round $primary-muted;
    }
    #checks-pane {
        height: 1fr;
        border: round $primary;
        padding: 1 2;
        background: $surface;
        overflow-y: scroll;
    }
    #pl_text {
        height: 1fr;
        overflow-y: scroll;
        padding: 1 2;
    }
    #bs_text {
        height: 1fr;
        overflow-y: scroll;
        padding: 1 2;
    }
    #budget_text {
        height: 1fr;
        overflow-y: scroll;
        padding: 1 2;
    }
    DataTable {
        height: 1fr;
    }
    TabbedContent ContentSwitcher {
        height: 1fr;
    }
    .tab-header {
        margin: 1 0 1 1;
        text-style: bold;
    }
    #checks-list {
        height: 9;
        border: round $primary-muted;
        margin-bottom: 1;
    }
    #checks-switcher {
        height: 1fr;
    }
    """

    @staticmethod
    def _panel(widget, title: str, subtitle: str = ""):
        widget.add_class("home-panel")
        widget.border_title = title
        if subtitle:
            widget.border_subtitle = subtitle
        return widget

    def _compose_home(self) -> ComposeResult:
        """Etusivu: tunnusluvut, maksettavat, saatavat, täsmäytys.

        Kortit ensin, koska niistä näkee yhdellä silmäyksellä, onko jotain
        tehtävää; taulukot vasta niiden alla.
        """
        with VerticalScroll(id="home"):
            with Horizontal(id="home-cards"):
                for card_id, title in (
                    ("home-card-cash", "Pankit yhteensä"),
                    ("home-card-payables", "Maksettavaa"),
                    ("home-card-receivables", "Saatavaa"),
                    ("home-card-statements", "Tiliotteet"),
                ):
                    yield self._panel(Static("…", id=card_id, classes="home-card"), title)

            yield self._panel(Static("…", id="home-taxes"), "Verot", "pääkirjasta")
            yield self._panel(
                Static("…", id="home-jars"), "Säästötilit",
                "tavoite kirjanpidosta · raha käytettävissä tarvittaessa",
            )
            yield self._panel(
                Static("…", id="home-cashflow"), "Kassaennuste 90 pv",
                "kaikki pankkitilit yhteensä · varovainen arvio",
            )

            with self._panel(
                Vertical(id="home-purchases"), "Maksettavat ostolaskut",
                "Enter avaa laskun tiedot",
            ):
                yield DataTable(id="home_unpaid_purchases_table", cursor_type="row", zebra_stripes=True)
                yield Static(
                    "Ei maksettavaa. Ajastetut näkyvät Ostolaskut-välilehdellä (o).",
                    id="home-purchases-empty",
                    classes="home-muted",
                )
                with Horizontal(id="home-purchases-toolbar", classes="home-toolbar"):
                    yield Button("Kopioi maksutiedot", id="btn-copy-payment", variant="primary", compact=True)
                    yield Button("Merkitse maksetuksi", id="btn-mark-purchase-paid", compact=True)

            with self._panel(Vertical(id="home-wise-drafts"), "Wise: odottaa maksua"):
                yield DataTable(id="home_wise_drafts_table", cursor_type="row", zebra_stripes=True)

            with self._panel(Vertical(id="home-reimb"), "Kulukorvaukset", "b maksaa erän"):
                yield Static(id="home-reimb-text")

            with self._panel(Vertical(id="home-sales"), "Avoimet myyntilaskut"):
                yield DataTable(id="home_unpaid_sales_table", cursor_type="row", zebra_stripes=True)
                yield Static("Ei avoimia myyntilaskuja.", id="home-sales-empty", classes="home-muted")
                with Horizontal(id="home-sales-toolbar", classes="home-toolbar"):
                    yield Button("Merkitse maksetuksi", id="btn-mark-sale-paid", compact=True)

            yield Static(id="home_overview_text", classes="home-muted")

            with Horizontal(id="home-bottom"):
                yield self._panel(Static(id="summary_text"), "Täsmäytys")
                with self._panel(Vertical(id="home-year"), "Tilikausi"):
                    yield Checkbox(
                        "Lukitse tilikausi (vie valmiiksi, numeroi tositteet)",
                        value=False,
                        id="cb-finalize",
                        compact=True,
                    )
                    with Vertical(id="summary-buttons"):
                        yield Button("Hae tiliotteet (w)", id="btn-sync-statements", compact=True)
                        yield Button("Tulosta PDF-raportit (p)", id="btn-print-reports", compact=True)
                        yield Button("Yrityksen tiedot (c)", id="btn-edit-company", compact=True)
                        yield Button("Luo arkisto (a)", id="btn-create-archive", compact=True)

    def compose(self) -> ComposeResult:
        yield Horizontal(
            Label("KIRJANPIDON HALLINTAPANEELI", id="app-main-title"),
            Label(f"— ★ {default_selected_year} ★", id="app-year-title"),
            Label("", id="app-wise-balance"),
            id="custom-header",
        )

        with TabbedContent(id="main_tabs"):
            with TabPane("Etusivu", id="summary_tab"):
                yield from self._compose_home()
            with TabPane("Ostolaskut", id="purchases_group"), TabbedContent(id="purchases_group-tabs"):
                with TabPane("Laskut", id="purchase_invoices_tab"):
                    yield Static(
                        "Tilikauden verkkolaskut. Enter avaa laskun tiedot: summat, tili, viite ja eräpäivä.",
                        classes="tab-header",
                    )
                    yield DataTable(id="purchase-invoices-table", cursor_type="row", zebra_stripes=True)
                with TabPane("Saapuneet kuitit", id="receipts_tab"):
                    yield Vertical(
                        Label("", id="receipts_header", classes="tab-header"),
                        Horizontal(
                            Button("Lue kansio uudelleen", id="btn-rescan-receipts"),
                            Button("Hae verkkolaskut (Maventa)", id="btn-fetch-maventa"),
                            Button("Ohita / palauta (s)", id="btn-skip-receipt"),
                            Button("Uusi kululasku (n)", id="btn-new-expense-claim"),
                            id="receipts-buttons",
                        ),
                        DataTable(id="receipts_table", cursor_type="row"),
                    )
            with TabPane("Myyntilaskut", id="sales_invoices_tab"), Vertical():
                yield Label("MYYNTILASKUT JA REKISTERIT", classes="tab-header")
                with Horizontal(id="sales-buttons"):
                    yield Button(
                        "Uusi myyntilasku",
                        id="btn-sales-new",
                        variant="primary",
                    )
                    yield Button(
                        "Lähetä verkkolaskuna",
                        id="btn-sales-send-maventa",
                        variant="success",
                    )
                    yield Button(
                        "Merkitse lähetetyksi",
                        id="btn-sales-mark-sent",
                    )
                    yield Button(
                        "Kopioi uuden pohjaksi (l)",
                        id="btn-sales-copy",
                    )
                    yield Button(
                        "Näytä PDF (Enter)",
                        id="btn-sales-open-pdf",
                    )
                    yield Button(
                        "Muokkaa lähettämätöntä",
                        id="btn-sales-edit-unsent",
                    )
                yield Label(
                    "Asiakkaat ja tuotteet tallentuvat paikalliseen rekisteriin. "
                    "Laskujen lähetys ja kirjaaminen tehdään erikseen."
                )
                with TabbedContent(id="sales-register-tabs"):
                    with TabPane("Laskut", id="sales-list-tab"):
                        yield DataTable(id="sales-invoices-table", cursor_type="row")
                    with TabPane("Luonnokset", id="sales-drafts-tab"), Vertical():
                        with Horizontal(classes="sales-register-buttons"):
                            yield Button("Jatka luonnosta (Enter)", id="btn-sales-open-draft", variant="primary")
                            yield Button("Poista luonnos", id="btn-sales-delete-draft", variant="error")
                        yield DataTable(id="sales-drafts-table", cursor_type="row")
                    with TabPane("Asiakkaat", id="sales-clients-tab"), Vertical():
                        with Horizontal(classes="sales-register-buttons"):
                            yield Button(
                                "Luo asiakas",
                                id="btn-sales-register-client",
                                variant="primary",
                            )
                            yield Button("Muokkaa valittua (Enter)", id="btn-sales-edit-client")
                        yield DataTable(id="sales-clients-table", cursor_type="row")
                    with TabPane("Tuotteet / palvelut", id="sales-items-tab"), Vertical():
                        with Horizontal(classes="sales-register-buttons"):
                            yield Button(
                                "Luo tuote / palvelu",
                                id="btn-sales-register-item",
                                variant="primary",
                            )
                            yield Button("Muokkaa valittua (Enter)", id="btn-sales-edit-item")
                        yield DataTable(id="sales-items-table", cursor_type="row")
            with TabPane("Kirjanpito", id="ledger_group"), TabbedContent(id="ledger_group-tabs"):
                with TabPane("Tositteet", id="vouchers_tab"):
                    yield Horizontal(
                        Vertical(
                            Label(
                                "[bold]Haku (Tosite, Pvm, Selite, Tili, Summa):[/bold]",
                                id="search-label-vouchers",
                            ),
                            Input(placeholder="Yleishaku...", id="search-bar-vouchers"),
                            Horizontal(
                                Input(
                                    placeholder="Tili",
                                    id="filter-acc",
                                    classes="facet-input",
                                ),
                                Input(
                                    placeholder="Teksti",
                                    id="filter-text",
                                    classes="facet-input",
                                ),
                                Input(
                                    placeholder="Pvm alku..loppu",
                                    id="filter-date",
                                    classes="facet-input",
                                ),
                                Input(
                                    placeholder="Summa min..max",
                                    id="filter-amount",
                                    classes="facet-input",
                                ),
                                id="facets-container",
                            ),
                            DataTable(id="table-vouchers", cursor_type="row"),
                            id="left-pane-vouchers",
                        ),
                        Vertical(
                            Label(
                                "[bold]Valitun tositteen vientirivit (E muokkaa, D poista korjaukset):[/bold]",
                                id="right-pane-title-vouchers",
                            ),
                            DataTable(id="details-vouchers", cursor_type="row"),
                            Label("Tasapaino: -", id="balance-label-vouchers"),
                            Label("[bold]TARKISTUKSET JA REKONSILIAATIO:[/bold]"),
                            Vertical(
                                Label("Ladataan tarkistuksia...", id="checks-label"),
                                id="checks-pane",
                            ),
                            id="right-pane-vouchers",
                        ),
                        id="browser-container-vouchers",
                    )
                with TabPane("Tilit", id="accounts_tab"):
                    yield Horizontal(
                        Vertical(
                            Label(
                                "[bold]Haku (Tilin numero tai nimi):[/bold]",
                                id="search-label-accounts",
                            ),
                            Input(placeholder="Etsi tiliä...", id="search-bar-accounts"),
                            DataTable(id="table-accounts", cursor_type="row"),
                            id="left-pane-accounts",
                        ),
                        Vertical(
                            Label(
                                "[bold]Valitun tilin tapahtumarivit (E muokkaa, D poista korjaukset):[/bold]",
                                id="right-pane-title-accounts",
                            ),
                            DataTable(id="details-accounts", cursor_type="row"),
                            Label("Tasapaino: -", id="balance-label-accounts"),
                            id="right-pane-accounts",
                        ),
                        id="browser-container-accounts",
                    )
                with TabPane("Poistetut", id="deleted_tab"):
                    yield Vertical(
                        Label(
                            "[bold]POISTETUT TOSITTEET (Paina 'u' palauttaaksesi valitun):[/bold]\n"
                        ),
                        DataTable(id="table-deleted-vouchers", cursor_type="row"),
                    )
            with TabPane("Raportit", id="reports_group"), TabbedContent(id="reports_group-tabs"):
                with TabPane("Tuloslaskelma", id="pl_tab"):
                    yield Static(id="pl_text")
                with TabPane("Tase", id="bs_tab"):
                    yield Static(id="bs_text")
                with TabPane("Budjetti", id="budget_tab"):
                    yield Vertical(
                        Button(
                            "Muokkaa budjettia (e)", id="btn-edit-budget", variant="primary"
                        ),
                        Static(id="budget_text"),
                    )
            with TabPane("Tarkistukset", id="checks_tab"):
                # Seitsemän tarkistusta oli seitsemänä välilehtenä, ja niiden
                # tila selvisi vain avaamalla ne yksitellen - useimmiten
                # todetakseen, ettei missään ole mitään. Lista kertoo sen
                # kerralla, ja taulukko avautuu vasta kun on jotain katsottavaa.
                yield Vertical(
                    Label("", id="checks_header", classes="tab-header"),
                    ListView(id="checks-list"),
                    ContentSwitcher(
                        Vertical(
                            Label("", id="unmatched_header", classes="tab-header"),
                            DataTable(id="unmatched_table", cursor_type="row"),
                            id="check-unmatched",
                        ),
                        Vertical(
                            Label("", id="duplicates_header", classes="tab-header"),
                            DataTable(id="duplicates_table", cursor_type="row"),
                            id="check-duplicates",
                        ),
                        Vertical(
                            DataTable(id="internal_table", cursor_type="row"),
                            id="check-internal",
                        ),
                        Vertical(
                            DataTable(id="gap_table", cursor_type="row"),
                            id="check-gap",
                        ),
                        Vertical(
                            DataTable(id="account_table", cursor_type="row"),
                            id="check-account",
                        ),
                        Vertical(
                            DataTable(id="neg_table", cursor_type="row"),
                            id="check-neg",
                        ),
                        Vertical(
                            Label("", id="missing_pdf_header", classes="tab-header"),
                            DataTable(id="missing_pdf_table", cursor_type="row"),
                            id="check-missing-pdf",
                        ),
                        initial="check-unmatched",
                        id="checks-switcher",
                    ),
                )

        yield Footer()

    async def on_mount(self) -> None:
        """Käyttöliittymä näkyviin ensin, aineisto sitten.

        Aineiston lataus kestää sekunteja, ja odotettuna tässä se piti
        ruudun tyhjänä koko sen ajan: käynnistys näytti jumittuneen.
        call_after_refresh ajaa latauksen vasta ensimmäisen piirron
        jälkeen, joten kehys, välilehdet ja tilarivi ovat näkyvissä heti
        ja kertovat itse mitä on kesken.
        """
        self.selected_year = default_selected_year
        self.chart = load_chart_of_accounts()
        self.refresh_sales_invoices()
        self.refresh_sales_registers()
        self.refresh_sales_drafts()

        # Tallennettu saldo heti näkyviin, nouto taustalla: verkkokutsu ei saa
        # viivyttää käynnistystä, ja ilman verkkoa viimeksi nähty luku on yhä
        # oikeampi kuin tyhjä rivi. Rivi kertoo itse ikänsä.
        self._show_wise_balance()
        auto = self.AUTO_FETCH_WISE
        if auto is None:
            auto = wise_autofetch_default()
        if auto:
            self.run_worker(self._refresh_wise_balance, thread=True)

        # Edellisen istunnon Etusivu heti näkyviin; tuore lataus korvaa sen.
        self._restore_home_snapshot()
        self.call_after_refresh(self._load_initial_data)

    async def _load_initial_data(self) -> None:
        try:
            await self.refresh_all_data()
            auto_sync = getattr(self, "AUTO_SYNC_STATEMENTS", None)
            if auto_sync if auto_sync is not None else wise_autofetch_default():
                self.sync_statements(manual=False)
                self.fetch_vero_status(manual=False)
                self.fetch_wise_drafts(manual=False)
                self.fetch_maventa_invoices(manual=False)
                self.create_scheduled_wise_drafts()
            # Fokus Etusivulle: TabbedContent vaihtaa välilehteä fokuksen
            # mukana, joten tositteiden hakupalkin fokusointi hyppäsi
            # käynnistyksessä Etusivulta Tositteisiin.
            self.query_one("#home_unpaid_purchases_table", DataTable).focus()
            from shareholder_withdrawals import get_daily_tax_tip
            tip = get_daily_tax_tip()
            self.notify(tip["text"], title=f"💡 Verovinkki: {tip['title']}", timeout=8)
        finally:
            # Myös epäonnistunut lataus on päättynyt lataus: merkki on
            # asetettava, tai odottaja jää roikkumaan ikuisesti.
            self.initial_load_complete.set()

    def _show_wise_balance(self) -> None:
        import sqlite3
        from decimal import InvalidOperation

        import wise_balances

        try:
            line = wise_balances.summary()
        except (OSError, sqlite3.Error, InvalidOperation):
            # Unreadable cached balances must not prevent browsing.
            line = "Wise: saldotietoa ei voitu lukea"
        self.query_one("#app-wise-balance", Label).update(line)

    def _refresh_wise_balance(self) -> None:
        """Taustasäie: nouda saldot ja päivitä rivi."""
        import wise_balances

        ok, message = wise_balances.refresh()
        if ok:
            self.call_from_thread(self._show_wise_balance)
        else:
            self.call_from_thread(
                self.query_one("#app-wise-balance", Label).update,
                f"Wise: {message}",
            )

    def action_switch_tab(self, tab_id: str) -> None:
        group = TAB_GROUPS.get(tab_id)
        if group:
            self.query_one("#main_tabs", TabbedContent).active = group
            self.query_one(f"#{group}-tabs", TabbedContent).active = tab_id
        else:
            self.query_one("#main_tabs", TabbedContent).active = tab_id

        # Siirretään fokus, jottei Textual pomppaa takaisin edelliseen välilehteen,
        # jossa aktiivinen fokus (kuten hakupalkki) sijaitsi.
        if tab_id == "vouchers_tab":
            self.query_one("#search-bar-vouchers", Input).focus()
            from shareholder_withdrawals import get_daily_tax_tip
            tip = get_daily_tax_tip()
            self.notify(tip["text"], title=f"💡 Verovinkki: {tip['title']}", timeout=8)
        elif tab_id == "accounts_tab":
            self.query_one("#search-bar-accounts", Input).focus()
        else:
            # Poistetaan fokus kokonaan, jolloin Textual ei yritä automaattisesti palauttaa näkymää
            self.set_focus(None)

    def _set_finalize_checkbox(self, value: bool) -> None:
        """Lukitusruudun tila ohjelmallisesti, ilman että se näyttää klikkaukselta.

        Ruutu asetettiin aiemmin lipun suojassa (_updating_finalize_checkbox),
        mutta Textual toimittaa Checkbox.Changedin viestinä vasta myöhemmin,
        jolloin lippu oli jo nollattu. Käsittelijä luuli käyttäjän
        klikanneen ja käynnisti jälleenrakennuksen - pelkästä tilikauden
        vaihdosta, ja lukitulle vuodelle --finalize-lipulla. Lukitus
        torjui sen, mutta sovellus yritti silti joka vaihdolla.

        prevent estää viestin syntymästä lainkaan, eikä ajoitus siksi
        vaikuta.
        """
        cb = self.query_one("#cb-finalize", Checkbox)
        if cb.value == value:
            return
        with cb.prevent(Checkbox.Changed):
            cb.value = value

    @on(Checkbox.Changed, "#cb-finalize")
    def on_finalize_changed(self, event: Checkbox.Changed) -> None:
        selected_year = self.selected_year
        year_dir = os.path.join(dir_path, selected_year)
        lock_file = os.path.join(year_dir, "locked")

        if not event.value and os.path.exists(lock_file):
            async def on_confirm(confirmed: bool) -> None:
                if self.selected_year != selected_year:
                    self.notify("Tilikausi vaihtui. Avaa lukitus valitsemalla tilikausi uudelleen.", severity="warning")
                    return
                if confirmed:
                    try:
                        os.remove(lock_file)
                        self.notify("Tilikauden lukitus avattu.", severity="information")
                    except OSError as e:
                        self._set_finalize_checkbox(True)
                        self.notify(f"Virhe lukituksen avaamisessa: {e}", severity="error")
                        return
                    self.run_rebuild()
                else:
                    self._set_finalize_checkbox(True)

            self.push_screen(ConfirmUnlockModal(self.selected_year), on_confirm)
        else:
            self.run_rebuild()

    @on(Button.Pressed)
    async def handle_button_press(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if not btn_id:
            return

        if btn_id == "btn-edit-budget":
            self.edit_budget()
            return

        if btn_id == "btn-print-reports":
            self.action_print_reports()
            return

        if btn_id == "btn-edit-company":
            self.edit_company()
            return

        if btn_id == "btn-create-archive":
            self.create_archive()
            return

        if btn_id == "btn-sales-new":
            self.create_sales_invoice()
            return

        if btn_id == "btn-sales-send-maventa":
            self.send_selected_sales_invoice_maventa()
            return

        if btn_id == "btn-sales-mark-sent":
            self.mark_selected_sales_invoice_sent()
            return

        if btn_id == "btn-sales-copy":
            self.copy_selected_sales_invoice()
            return

        if btn_id == "btn-sales-open-pdf":
            self.open_selected_sales_invoice_pdf()
            return

        if btn_id == "btn-sales-edit-unsent":
            self.edit_selected_unsent_sales_invoice()
            return

        if btn_id == "btn-sales-register-client":
            self.add_sales_client()
            return

        if btn_id == "btn-sales-register-item":
            self.add_sales_catalog_item()
            return

        if btn_id == "btn-sales-open-draft":
            self.open_selected_sales_draft()
            return

        if btn_id == "btn-sales-delete-draft":
            self.delete_selected_sales_draft()
            return

        if btn_id == "btn-sales-edit-client":
            self.edit_sales_register_row("clients")
            return

        if btn_id == "btn-sales-edit-item":
            self.edit_sales_register_row("items")
            return

        if btn_id.startswith("btn-year-"):
            year = btn_id.replace("btn-year-", "")
            await self.switch_year(year)

    async def switch_year(self, year: str) -> None:
        self.selected_year = year
        self.query_one("#app-year-title", Label).update(f"— ★ {self.selected_year} ★")

        # Animoitu ilmoitus ruudun reunaan
        self.notify(
            f"Kirjanpitodata päivitetty vuodelle {self.selected_year}",
            title="Tilikausi vaihtui",
            severity="information",
            timeout=2,
        )

        await self.refresh_all_data()
        self.refresh_sales_invoices()

    def load_cleaned_journal_vouchers(self) -> list[tuple[str, list[dict]]]:
        vouchers = []
        voucher_map = collections.OrderedDict()

        import db

        db_path = os.path.join(dir_path, "accounting.db")
        db.init_db(db_path)

        active_entries = db.get_active_journal_entries(db_path, self.selected_year)

        if active_entries:
            for entry in active_entries:
                tosite = entry["tosite"]
                row = {
                    "Pvm": entry["pvm"],
                    "Tosite": tosite,
                    "Tili": entry["tili"],
                    "Selite": entry["selite"],
                    "Debet €": f"{entry['debet']:.2f}"
                    if entry["debet"] is not None
                    else "0.00",
                    "Kredit €": f"{entry['kredit']:.2f}"
                    if entry["kredit"] is not None
                    else "0.00",
                    "Kustannuspaikka": entry.get("kustannuspaikka") or "",
                    "local_idx": 0,
                }
                voucher_map.setdefault(tosite, []).append(row)
        else:
            # Fallback to CSV files
            year_dir = os.path.join(dir_path, self.selected_year)
            journal_path = normalize_path(
                os.path.join(year_dir, "päiväkirja_cleaned.csv")
            )
            if not os.path.exists(journal_path):
                journal_path = normalize_path(os.path.join(year_dir, "päiväkirja.csv"))
            if not os.path.exists(journal_path):
                return vouchers
            with open(journal_path, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f, delimiter=";")
                # Sama järjestys kuin tietokantapolulla; tiedoston oma
                # järjestys ei ole taattu.
                csv_rows = list(reader)
            csv_rows.sort(key=lambda r: entry_key(r.get("Pvm"), r.get("Tosite")))
            for row in csv_rows:
                tosite = row["Tosite"]
                row["local_idx"] = 0
                voucher_map.setdefault(tosite, []).append(row)

        for tosite, rows in voucher_map.items():
            for i, r in enumerate(rows):
                r["local_idx"] = i

        return list(voucher_map.items())

    async def reload_browser_data(self) -> None:
        self.browser_vouchers = self.load_cleaned_journal_vouchers()

        # Ryhmitellään tilitapahtumat
        self.account_rows = collections.defaultdict(list)
        for tosite, rows in self.browser_vouchers:
            for r in rows:
                tili_num = get_tili_num(r)
                if not tili_num:
                    tili_num = "Tuntematon"
                self.account_rows[tili_num].append(r)

        self.populate_vouchers()
        self.populate_accounts(self.query_one("#search-bar-accounts", Input).value)
        self.update_vouchers_details()
        self.update_accounts_details()

    def calculate_suggested_class(
        self, personnel_average: int = 0
    ) -> tuple[str, float, float]:
        """Laskee ehdotetun yritysluokan (MIKRO, PIEN, ISO) liikevaihdon ja taseen loppusumman perusteella."""
        net_turnover = 0.0
        total_assets = 0.0

        account_rows = getattr(self, "account_rows", {})
        for tili_num, rows in account_rows.items():
            if not tili_num.isdigit():
                continue
            num = int(tili_num)

            deb_sum = 0.0
            kred_sum = 0.0
            for r in rows:
                deb_str = r.get("Debet €", "").replace(",", ".").replace(" ", "")
                kred_str = r.get("Kredit €", "").replace(",", ".").replace(" ", "")
                try:
                    deb_sum += float(deb_str) if deb_str else 0.0
                except ValueError:
                    pass
                try:
                    kred_sum += float(kred_str) if kred_str else 0.0
                except ValueError:
                    pass

            if 3000 <= num < 4000:
                net_turnover += kred_sum - deb_sum
            elif 1000 <= num < 2000:
                total_assets += deb_sum - kred_sum

        exceeded_micro = 0
        if total_assets > 450000.0:
            exceeded_micro += 1
        if net_turnover > 900000.0:
            exceeded_micro += 1
        if personnel_average > 10:
            exceeded_micro += 1

        exceeded_small = 0
        if total_assets > 7500000.0:
            exceeded_small += 1
        if net_turnover > 15000000.0:
            exceeded_small += 1
        if personnel_average > 50:
            exceeded_small += 1

        if exceeded_micro <= 1:
            suggestion = "MIKRO"
        elif exceeded_small <= 1:
            suggestion = "PIEN"
        else:
            suggestion = "ISO"

        return suggestion, net_turnover, total_assets

    def get_account_balance(self, tili_num, rows):
        deb_sum = 0.0
        kred_sum = 0.0
        for r in rows:
            deb_str = r.get("Debet €", "").replace(",", ".").replace(" ", "")
            kred_str = r.get("Kredit €", "").replace(",", ".").replace(" ", "")
            deb_sum += float(deb_str) if deb_str else 0.0
            kred_sum += float(kred_str) if kred_str else 0.0

        first_char = tili_num[0]
        if first_char in ["2", "3", "9"]:
            return kred_sum - deb_sum, deb_sum, kred_sum
        else:
            return deb_sum - kred_sum, deb_sum, kred_sum

    def populate_vouchers(self, query: str = "") -> None:
        from datetime import date

        table = self.query_one("#table-vouchers", DataTable)
        table.clear(columns=True)
        table.add_columns("Pvm", "Tosite", "Selite", "Summa", "Tila")

        # Read facet values
        acc_filter = self.query_one("#filter-acc", Input).value.strip().lower()
        text_filter = self.query_one("#filter-text", Input).value.strip().lower()
        date_filter = self.query_one("#filter-date", Input).value.strip()
        amount_filter = self.query_one("#filter-amount", Input).value.strip()

        q = self.query_one("#search-bar-vouchers", Input).value.lower().strip()

        # Parse date range (e.g. "2025-01-01..2025-01-31" or "01.01.2025..31.01.2025")
        start_date = None
        end_date = None
        if date_filter:
            parts = date_filter.split("..")

            # Optimization: Fast-path date parsing via date_key avoids strptime regex and ValueError unwinding
            def parse_filter_date(s):
                k = date_key(s)
                return None if k == date.max else k

            if len(parts) == 2:
                start_date = parse_filter_date(parts[0])
                end_date = parse_filter_date(parts[1])
            elif len(parts) == 1:
                start_date = parse_filter_date(parts[0])

        has_date_filter = start_date is not None or end_date is not None

        # Parse amount range (e.g. "10..100" or "50")
        min_amount = None
        max_amount = None
        if amount_filter:
            parts = amount_filter.split("..")
            if len(parts) == 2:
                try:
                    min_amount = float(parts[0].strip())
                except ValueError:
                    pass
                try:
                    max_amount = float(parts[1].strip())
                except ValueError:
                    pass
            elif len(parts) == 1:
                try:
                    min_amount = float(parts[0].strip())
                    max_amount = min_amount
                except ValueError:
                    pass

        for tosite, rows in self.browser_vouchers:
            pvm = rows[0]["Pvm"]
            deb_tot, kred_tot = get_voucher_totals(rows)

            # Optimization: Only parse date if date filtering is active (lazy evaluation),
            # and use date_key for fast slicing instead of strptime cascades (~16x speedup).
            v_date = None
            if has_date_filter:
                dt = date_key(pvm)
                v_date = None if dt == date.max else dt

            colored_accs = []
            for r in rows:
                tnum = get_tili_num(r)
                c = get_account_color(tnum)
                colored_accs.append(f"[{c}]{tnum}[/{c}]")
            accs_str = ",".join(colored_accs)
            selite = rows[0]["Selite"]
            desc = f"\\[{accs_str}] {selite}"

            # 1. Main Search Query Filter
            if q:
                match = (
                    q in tosite.lower()
                    or q in pvm.lower()
                    or q in desc.lower()
                    or any(
                        q in r["Tili"].lower() or q in r["Selite"].lower() for r in rows
                    )
                )
                if not match:
                    continue

            # 2. Account Filter
            if acc_filter:
                match = any(acc_filter in r["Tili"].lower() for r in rows)
                if not match:
                    continue

            # 3. Text/Keyword Filter
            if text_filter:
                match = text_filter in selite.lower() or any(
                    text_filter in r["Selite"].lower() for r in rows
                )
                if not match:
                    continue

            # 4. Date Range Filter
            if v_date:
                if start_date and v_date < start_date:
                    continue
                if end_date and v_date > end_date:
                    continue
            elif start_date or end_date:
                continue

            # 5. Amount Filter
            if min_amount is not None and deb_tot < min_amount:
                continue
            if max_amount is not None and deb_tot > max_amount:
                continue

            status = (
                "[green]OK[/green]"
                if abs(deb_tot - kred_tot) < 0.01
                else "[red]ERIPARI[/red]"
            )
            table.add_row(pvm, tosite, desc, f"{deb_tot:.2f} €", status, key=tosite)

    def populate_deleted_vouchers(self) -> None:
        table = self.query_one("#table-deleted-vouchers", DataTable)
        table.clear(columns=True)
        table.add_columns("Vuosi", "Tosite", "Pvm", "Selite", "Summa")

        import db

        db_path = os.path.join(dir_path, "accounting.db")
        db.init_db(db_path)

        deleted_vouchers = db.get_deleted_vouchers(db_path, self.selected_year)

        for v in deleted_vouchers:
            tosite = v["tosite"]
            year = v["year"]
            entries = db.get_voucher_entries(db_path, year, tosite)

            pvm = entries[0]["pvm"] if entries else "-"
            selite = entries[0]["selite"] if entries else "-"

            deb_tot = 0.0
            for r in entries:
                deb_tot += r.get("debet", 0.0) or 0.0

            table.add_row(year, tosite, pvm, selite, f"{deb_tot:.2f} €", key=tosite)

    def populate_accounts(self, query: str = "") -> None:
        table = self.query_one("#table-accounts", DataTable)
        table.clear(columns=True)
        q = query.lower().strip()
        table.add_columns("Tili", "Nimi", "Saldo", "Kpl")
        for tili_num in sorted(self.account_rows.keys()):
            rows = self.account_rows[tili_num]
            acc_name = self.chart.get(tili_num, "Tuntematon tili")

            if q and q not in tili_num and q not in acc_name.lower():
                continue

            bal, _deb_sum, _kred_sum = self.get_account_balance(tili_num, rows)
            first_char = tili_num[0]
            sign = "Cr" if first_char in ["2", "3", "9"] else "Db"
            bal_str = f"{bal:.2f} € ({sign})"

            table.add_row(tili_num, acc_name, bal_str, str(len(rows)), key=tili_num)

    @on(Input.Changed, "#search-bar-vouchers")
    def on_search_vouchers_changed(self, event: Input.Changed) -> None:
        self.populate_vouchers()

    @on(Input.Changed, ".facet-input")
    def on_facet_changed(self, event: Input.Changed) -> None:
        self.populate_vouchers()

    @on(Input.Changed, "#search-bar-accounts")
    def on_search_accounts_changed(self, event: Input.Changed) -> None:
        self.populate_accounts(event.value)

    @on(DataTable.RowHighlighted, "#table-vouchers")
    def on_voucher_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.selected_tosite = event.row_key.value
        self.update_vouchers_details()

    @on(DataTable.RowHighlighted, "#table-accounts")
    def on_account_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.selected_tili = event.row_key.value
        self.update_accounts_details()

    def update_vouchers_details(self) -> None:
        table = self.query_one("#details-vouchers", DataTable)
        table.clear(columns=True)

        if not hasattr(self, "selected_tosite") or not self.selected_tosite:
            self.query_one("#balance-label-vouchers", Label).update(
                "Ei valittua tositetta."
            )
            return

        rows = None
        for tosite, r in self.browser_vouchers:
            if tosite == self.selected_tosite:
                rows = r
                break

        if not rows:
            return

        table.add_columns("Rivi", "Tili", "Selite", "Debet", "Kredit", "Kustannuspaikka")
        for idx, r in enumerate(rows):
            deb_str = format_money(r.get("Debet €", ""))
            kred_str = format_money(r.get("Kredit €", ""))
            table.add_row(
                str(idx),
                r["Tili"],
                r["Selite"],
                deb_str,
                kred_str,
                escape(r.get("Kustannuspaikka") or ""),
                key=str(idx),
            )

        deb_tot, kred_tot = get_voucher_totals(rows)
        balance_ok = abs(deb_tot - kred_tot) < 0.01

        if balance_ok:
            self.query_one("#balance-label-vouchers", Label).update(
                f"Tasapaino: [green]TÄSMÄÄ[/green] (Debet: {deb_tot:.2f} € | Kredit: {kred_tot:.2f} €)"
            )
        else:
            self.query_one("#balance-label-vouchers", Label).update(
                f"Tasapaino: [red]ERIPARI[/red] (Debet: {deb_tot:.2f} € | Kredit: {kred_tot:.2f} € | Ero: {deb_tot - kred_tot:.2f} €)"
            )

    def update_accounts_details(self) -> None:
        table = self.query_one("#details-accounts", DataTable)
        table.clear(columns=True)

        if not hasattr(self, "selected_tili") or not self.selected_tili:
            self.query_one("#balance-label-accounts", Label).update(
                "Ei valittua tiliä."
            )
            return

        rows = self.account_rows.get(self.selected_tili, [])
        table.add_columns("Pvm", "Tosite", "Selite", "Debet", "Kredit")

        for idx, r in enumerate(rows):
            deb_str = format_money(r.get("Debet €", ""))
            kred_str = format_money(r.get("Kredit €", ""))
            tosite = r["Tosite"]
            row_key = f"{tosite}:{r['local_idx']}"
            table.add_row(r["Pvm"], tosite, r["Selite"], deb_str, kred_str, key=row_key)

        bal, deb_sum, kred_sum = self.get_account_balance(self.selected_tili, rows)
        first_char = self.selected_tili[0]
        sign = "Cr" if first_char in ["2", "3", "9"] else "Db"

        self.query_one("#balance-label-accounts", Label).update(
            f"Tili {self.selected_tili} | Debet: {deb_sum:.2f} € | Kredit: {kred_sum:.2f} € | Saldo: [cyan]{bal:.2f} € ({sign})[/cyan]"
        )

    def action_edit_row(self) -> None:
        active_tab = _active_tab_of(self)

        if active_tab == "budget_tab":
            self.edit_budget()
            return

        if active_tab == "vouchers_tab":
            details_table = self.query_one("#details-vouchers", DataTable)
            if details_table.cursor_row is None:
                return
            row_key = details_table.coordinate_to_cell_key(
                details_table.cursor_coordinate
            ).row_key.value

            if not hasattr(self, "selected_tosite") or not self.selected_tosite:
                return
            row_idx = int(row_key)
            tosite = self.selected_tosite

            rows = None
            for t, r in self.browser_vouchers:
                if t == tosite:
                    rows = r
                    break
            if not rows or row_idx >= len(rows):
                return
            current_tili = rows[row_idx]["Tili"]
            current_selite = rows[row_idx]["Selite"]
            self.selected_row_idx = row_idx
            self.edit_tosite = tosite
        elif active_tab == "accounts_tab":
            details_table = self.query_one("#details-accounts", DataTable)
            if details_table.cursor_row is None:
                return
            row_key = details_table.coordinate_to_cell_key(
                details_table.cursor_coordinate
            ).row_key.value

            parts = row_key.split(":")
            if len(parts) != 2:
                return
            tosite, local_idx_str = parts
            row_idx = int(local_idx_str)

            rows = None
            for t, r in self.browser_vouchers:
                if t == tosite:
                    rows = r
                    break
            if not rows or row_idx >= len(rows):
                return
            current_tili = rows[row_idx]["Tili"]
            current_selite = rows[row_idx]["Selite"]
            self.selected_row_idx = row_idx
            self.edit_tosite = tosite
        else:
            return

        self.push_screen(
            EditRowModal(tosite, row_idx, current_tili, current_selite, self.chart),
            self.on_edit_completed,
        )

    def on_edit_completed(self, result: tuple[str, str] | None) -> None:
        if not result:
            return

        new_acc, new_desc = result

        full_account_name = None
        if new_acc and new_acc in self.chart:
            acc_name = self.chart[new_acc]
            full_account_name = f"{new_acc} {acc_name}"

        if not full_account_name and not new_desc:
            return

        year_dir = os.path.join(dir_path, self.selected_year)
        overrides_path = os.path.join(year_dir, "rebuild_overrides.json")

        overrides = {}
        if os.path.exists(overrides_path):
            try:
                with open(overrides_path, "r", encoding="utf-8") as f:
                    overrides = json.load(f)
                if not isinstance(overrides, dict):
                    raise TypeError("Korjaustiedoston pitää olla JSON-objekti.")
                if self.edit_tosite in overrides and not isinstance(overrides[self.edit_tosite], dict):
                    raise TypeError("Tositteen korjausrivien pitää olla JSON-objekti.")
            except (OSError, ValueError, TypeError) as exc:
                self.notify(f"Korjausta ei tallennettu: {exc}", severity="error")
                return

        existing_ov = overrides.setdefault(self.edit_tosite, {}).get(
            str(self.selected_row_idx)
        )
        if not isinstance(existing_ov, dict):
            existing_ov = {"Tili": existing_ov} if existing_ov else {}

        if full_account_name:
            existing_ov["Tili"] = full_account_name
        if new_desc:
            existing_ov["Selite"] = new_desc

        overrides[self.edit_tosite][str(self.selected_row_idx)] = existing_ov

        temporary = None
        try:
            import stat
            import tempfile

            content = json.dumps(overrides, indent=2, ensure_ascii=False)
            mode = stat.S_IMODE(os.stat(overrides_path).st_mode) if os.path.exists(overrides_path) else 0o600
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=year_dir, delete=False
            ) as f:
                temporary = f.name
                f.write(content)
            os.chmod(temporary, mode)
            os.replace(temporary, overrides_path)
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Korjausta ei tallennettu: {exc}", severity="error")
            return
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    self.notify(f"Väliaikaistiedoston siivous epäonnistui: {exc}", severity="warning")

        self.run_rebuild()

    def known_cost_centers(self) -> list[str]:
        """Tunnetut kustannuspaikat: asetusten säännöt ja tositekohtaiset arvot sekä päiväkirjassa nähdyt arvot."""
        names: list[str] = []

        def add(value) -> None:
            value = str(value or "").strip()
            if value and value not in names:
                names.append(value)

        config = {}
        try:
            with open(
                os.path.join(dir_path, "rebuild_config.json"), "r", encoding="utf-8"
            ) as f:
                config = json.load(f)
        except (OSError, ValueError):
            config = {}
        cc_cfg = config.get("cost_centers") if isinstance(config, dict) else None
        if isinstance(cc_cfg, dict):
            for rule in cc_cfg.get("rules") or []:
                if isinstance(rule, dict):
                    add(rule.get("cost_center"))
            vouchers = cc_cfg.get("vouchers")
            for value in (vouchers.values() if isinstance(vouchers, dict) else []):
                add(value)

        for _tosite, rows in getattr(self, "browser_vouchers", []):
            for r in rows:
                add(r.get("Kustannuspaikka"))
        return sorted(names, key=str.lower)

    def action_edit_cost_center(self) -> None:
        active_tab = _active_tab_of(self)
        if active_tab == "vouchers_tab":
            tosite = getattr(self, "selected_tosite", None)
        elif active_tab == "accounts_tab":
            details_table = self.query_one("#details-accounts", DataTable)
            if details_table.cursor_row is None:
                return
            row_key = details_table.coordinate_to_cell_key(
                details_table.cursor_coordinate
            ).row_key.value
            # Tositenumero voi sisältää kaksoispisteen; rivin indeksi on viimeisenä.
            parts = row_key.rsplit(":", 1)
            tosite = parts[0] if len(parts) == 2 else None
        else:
            return
        if not tosite:
            return

        current = ""
        for t, rows in self.browser_vouchers:
            if t == tosite:
                current = next(
                    (r.get("Kustannuspaikka") for r in rows if r.get("Kustannuspaikka")),
                    "",
                ) or ""
                break

        self.edit_cc_tosite = tosite
        self.push_screen(
            EditCostCenterModal(tosite, current, self.known_cost_centers()),
            self.on_cost_center_completed,
        )

    def action_carry_purchase(self) -> None:
        """Merkitsee valitun ostotositteen siirtyväksi, jottei maksu tai lasku tuplaa kulua."""
        from datetime import date, timedelta

        import carried_purchases as cp

        tosite = getattr(self, "selected_tosite", None)
        if _active_tab_of(self) != "vouchers_tab" or not tosite:
            self.notify("Valitse ensin tosite Tositteet-välilehdeltä.", severity="warning")
            return
        rows = next((rows for t, rows in self.browser_vouchers if t == tosite), [])
        liability = cp.liability_of(rows)
        if liability is None:
            self.notify("Vain ostovelaksi kirjatun tositteen voi merkitä siirtyväksi.", severity="warning")
            return
        account, amount = liability
        try:
            day = cp.parse_day(rows[0]["Pvm"])
            old = cp.find(cp.load(dir_path), self.selected_year, tosite)
        except (OSError, ValueError, TypeError) as exc:
            self.notify(f"Siirtyvää ostoa ei avattu: {exc}", severity="error")
            return
        keywords, order = (old["hakusanat"], old.get("tilausnumero", "")) if old else cp.suggest(rows)
        until = date.fromisoformat(old["voimassa"]) if old else day + timedelta(days=cp.DEFAULT_DAYS)
        year = self.selected_year

        def done(result: dict | None) -> None:
            if result is None:
                return
            try:
                if result.get("remove"):
                    cp.unregister(dir_path, year, tosite)
                else:
                    cp.register(dir_path, year, tosite, day, amount, account, **result)
            except (OSError, ValueError, TypeError) as exc:
                self.notify(f"Siirtyvää ostoa ei tallennettu: {exc}", severity="error")
                return
            self.run_rebuild()

        self.push_screen(
            CarriedPurchaseModal(tosite, amount, keywords, order, f"{until:%d.%m.%Y}", old is not None), done
        )

    def on_cost_center_completed(self, result: str | None) -> None:
        """Tallentaa tositetason kustannuspaikan rebuild_overrides.json:iin.

        Sama tiedosto ja kirjoitustapa kuin rivin tilin muokkauksessa.
        Tyhjä arvo poistaa tositteen kustannuspaikka-avaimen. Rivikohtainen
        arvo (overrides[tosite][rivi]["Kustannuspaikka"]) voittaa tositetason.
        """
        if result is None:
            return
        tosite = self.edit_cc_tosite
        year_dir = os.path.join(dir_path, self.selected_year)
        overrides_path = os.path.join(year_dir, "rebuild_overrides.json")

        overrides = {}
        if os.path.exists(overrides_path):
            try:
                with open(overrides_path, "r", encoding="utf-8") as f:
                    overrides = json.load(f)
                if not isinstance(overrides, dict):
                    raise TypeError("Korjaustiedoston pitää olla JSON-objekti.")
                if tosite in overrides and not isinstance(overrides[tosite], dict):
                    raise TypeError("Tositteen korjausrivien pitää olla JSON-objekti.")
            except (OSError, ValueError, TypeError) as exc:
                self.notify(f"Kustannuspaikkaa ei tallennettu: {exc}", severity="error")
                return

        if result:
            overrides.setdefault(tosite, {})["Kustannuspaikka"] = result
        elif tosite in overrides:
            overrides[tosite].pop("Kustannuspaikka", None)
            if not overrides[tosite]:
                del overrides[tosite]

        temporary = None
        try:
            import stat
            import tempfile

            content = json.dumps(overrides, indent=2, ensure_ascii=False)
            mode = (
                stat.S_IMODE(os.stat(overrides_path).st_mode)
                if os.path.exists(overrides_path)
                else 0o600
            )
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=year_dir, delete=False
            ) as f:
                temporary = f.name
                f.write(content)
            os.chmod(temporary, mode)
            os.replace(temporary, overrides_path)
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Kustannuspaikkaa ei tallennettu: {exc}", severity="error")
            return
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    self.notify(
                        f"Väliaikaistiedoston siivous epäonnistui: {exc}",
                        severity="warning",
                    )

        self.run_rebuild()

    def edit_budget(self) -> None:
        config_path = os.path.join(dir_path, "rebuild_config.json")
        budget_config = None
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                if not isinstance(config, dict):
                    raise TypeError("Asetustiedoston pitää olla JSON-objekti.")
                if "budget" in config:
                    budget_config = config["budget"]
                    if not isinstance(budget_config, dict):
                        raise TypeError("Budjetin pitää olla JSON-objekti.")
            except (OSError, ValueError, TypeError) as exc:
                self.notify(f"Budjettia ei avattu: {exc}", severity="error")
                return
        if budget_config is None:
            budget_config = {
                "LIIKEVAIHTO": 3000.0,
                "MATERIAALIT JA PALVELUT": 500.0,
                "HENKILÖSTÖKULUT": 1000.0,
                "LIIKETOIMINNAN MUUT KULUT": 800.0,
            }

        self.push_screen(
            EditBudgetModal(budget_config),
            self.on_budget_edit_completed,
        )

    def on_budget_edit_completed(self, result: dict | None) -> None:
        if not result:
            return

        config_path = os.path.join(dir_path, "rebuild_config.json")
        config = {}
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                if not isinstance(config, dict):
                    raise TypeError("Asetustiedoston pitää olla JSON-objekti.")
            except (OSError, ValueError, TypeError) as exc:
                self.notify(f"Budjettia ei tallennettu: {exc}", severity="error")
                return

        config["budget"] = result
        temporary = None
        try:
            import stat
            import tempfile

            content = json.dumps(config, indent=2, ensure_ascii=False)
            original_mode = stat.S_IMODE(os.stat(config_path).st_mode) if os.path.exists(config_path) else 0o600
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=dir_path, delete=False
            ) as f:
                temporary = f.name
                f.write(content)
            os.chmod(temporary, original_mode)
            os.replace(temporary, config_path)
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Budjettia ei tallennettu: {exc}", severity="error")
            return
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    self.notify(f"Väliaikaistiedoston siivous epäonnistui: {exc}", severity="warning")

        self.run_rebuild()

    def action_delete_overrides(self) -> None:
        active_tab = _active_tab_of(self)
        if active_tab == "vouchers_tab":
            if not hasattr(self, "selected_tosite") or not self.selected_tosite:
                return
            tosite = self.selected_tosite
        elif active_tab == "accounts_tab":
            details_table = self.query_one("#details-accounts", DataTable)
            if details_table.cursor_row is None:
                return
            row_key = details_table.coordinate_to_cell_key(
                details_table.cursor_coordinate
            ).row_key.value
            parts = row_key.split(":")
            if len(parts) != 2:
                return
            tosite, _ = parts
        else:
            return

        year_dir = os.path.join(dir_path, self.selected_year)
        overrides_path = os.path.join(year_dir, "rebuild_overrides.json")

        try:
            with open(overrides_path, "r", encoding="utf-8") as f:
                overrides = json.load(f)
            if not isinstance(overrides, dict):
                raise TypeError("Korjaustiedoston pitää olla JSON-objekti.")
        except FileNotFoundError:
            return
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Korjauksia ei poistettu: {exc}", severity="error")
            return

        if tosite not in overrides:
            return
        del overrides[tosite]
        temporary = None
        try:
            import stat
            import tempfile

            content = json.dumps(overrides, indent=2, ensure_ascii=False)
            mode = stat.S_IMODE(os.stat(overrides_path).st_mode)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=year_dir, delete=False
            ) as f:
                temporary = f.name
                f.write(content)
            os.chmod(temporary, mode)
            os.replace(temporary, overrides_path)
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Korjauksia ei poistettu: {exc}", severity="error")
            return
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    self.notify(f"Väliaikaistiedoston siivous epäonnistui: {exc}", severity="warning")

        self.run_rebuild()

    async def action_soft_delete_selected(self) -> None:
        active_tab = _active_tab_of(self)
        if active_tab == "vouchers_tab":
            if not hasattr(self, "selected_tosite") or not self.selected_tosite:
                self.notify("Ei valittua tositetta poistettavaksi.", severity="warning")
                return
            tosite = self.selected_tosite

            import db

            db_path = os.path.join(dir_path, "accounting.db")
            db.init_db(db_path)
            db.soft_delete_voucher(db_path, self.selected_year, tosite)

            self.notify(f"Tosite {tosite} poistettu pehmeästi.", severity="information")
            await self.refresh_all_data()

    async def action_restore_selected(self) -> None:
        active_tab = _active_tab_of(self)
        if active_tab == "deleted_tab":
            table = self.query_one("#table-deleted-vouchers", DataTable)
            if table.cursor_row is None:
                self.notify(
                    "Ei valittua tositetta palautettavaksi.", severity="warning"
                )
                return
            row_coord = table.cursor_coordinate
            tosite = table.coordinate_to_cell_key(row_coord).row_key.value

            import db

            db_path = os.path.join(dir_path, "accounting.db")
            db.init_db(db_path)
            db.restore_voucher(db_path, self.selected_year, tosite)

            self.notify(f"Tosite {tosite} palautettu.", severity="information")
            await self.refresh_all_data()

    def action_run_rebuild(self) -> None:
        self.run_rebuild()

    # Tiliotteiden taustahaku käynnistyksessä; None = päätetään ajonaikaisesti
    # (testeissä ei hakua, ks. wise_autofetch_default).
    AUTO_SYNC_STATEMENTS = None

    def action_sync_statements(self) -> None:
        self.sync_statements()

    def _wage_context(self) -> tuple[str, Decimal]:
        """Palkansaaja ja hänen osakaslainansa kirjanpidossa."""
        import reimbursements

        try:
            with open(os.path.join(dir_path, "rebuild_config.json"), encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except (OSError, ValueError):
            cfg = {}
        name = ((cfg.get("shareholders") or [{}])[0]).get("name") or ""
        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        return name, reimbursements.plan(entries).loan

    def action_pay_wage(self, form=None, error: str = "") -> None:
        """Palkanmaksu: lomake, laskelma, tulorekisteri, tosite ja Wise-luonnos."""
        year = self.selected_year
        if os.path.exists(os.path.join(dir_path, year, "locked")):
            self.notify(f"Tilikausi {year} on lukittu.", severity="warning")
            return
        name, loan = self._wage_context()

        def on_form(result) -> None:
            if result is not None:
                self.notify("Lasketaan palkkaa ja haetaan verokorttia…")
                self._prepare_wage(result, year, name, loan)

        self.push_screen(WageModal(year, name, loan, form, error), on_form)

    @work(thread=True, exclusive=True, group="wage")
    def _prepare_wage(self, form, year: str, name: str, loan: Decimal) -> None:
        import tulorekisteri
        import wages
        from config import MissingCredential
        from dashboard import tax_position

        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        try:
            slip = wages.prepare(form, loan)
            body = (wages.summary(form, slip, wages.warnings_for(slip))
                    + "\n\n" + wages.profit_effect(slip, tax_position(entries, year), year))
        except (tulorekisteri.TulorekisteriError, MissingCredential, OSError, ValueError, KeyError) as exc:
            self.app.call_from_thread(self.action_pay_wage, form, str(exc))
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self.notify("Lähetetään palkkatietoilmoitus…")
                self._run_wage(form, slip, year, name)
            else:
                self.action_pay_wage(form)

        self.app.call_from_thread(
            self.push_screen, ConfirmSendModal("Palkanmaksu", body, "Ilmoita ja kirjaa"), on_confirm
        )

    @work(thread=True, group="wage-send")
    def _run_wage(self, form, slip, year: str, name: str) -> None:
        import webbrowser

        import tulorekisteri
        import wages
        import wise_drafts
        from config import MissingCredential
        from wise_client import WiseError
        from wise_payments import create_owner_draft

        def tell(text: str, severity: str = "error") -> None:
            self.app.call_from_thread(self.notify, text, severity=severity, timeout=20)

        try:
            entry, status, _ = tulorekisteri.send_wage(slip, send=True)
        except (tulorekisteri.TulorekisteriError, MissingCredential, OSError, ValueError) as exc:
            tell(f"Palkkatietoilmoitus epäonnistui, mitään ei kirjattu: {exc}. "
                 "Tarkista tulorekisteristä ennen uutta yritystä.")
            return
        if status.unclear:
            tell("Tulorekisteri ei kertonut käsittelyn tulosta, mitään ei kirjattu. "
                 "Tarkista tulorekisteristä ennen uutta yritystä.")
            return
        if not status.ok:
            errors = "; ".join(status.errors + [e for _, errs in status.invalid for e in errs]) or f"tila {status.status}"
            tell(f"Tulorekisteri ei hyväksynyt ilmoitusta, mitään ei kirjattu: {errors}")
            return

        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        journal = os.path.join(dir_path, year, "päiväkirja.csv")
        try:
            tosite = wages.book(journal, year, form, slip, entry["report_id"], name,
                                taken={e.voucher_id for e in entries})
        except (OSError, ValueError) as exc:
            tell(f"Palkka on ilmoitettu ({entry['report_id']}), mutta tositetta ei saatu kirjattua: {exc}. "
                 "Älä ilmoita uudelleen, kirjaa tosite käsin.")
            return

        tell(f"Palkka ilmoitettu tulorekisteriin ja kirjattu tositteelle {tosite}.", "information")
        cash = slip.net_pay - form.loan_offset
        if form.wise_draft and cash > 0:
            try:
                plan = create_owner_draft(cash, f"Palkka {slip.payment_date:%d.%m.%Y}",
                                          wages.transaction_id(entry["report_id"]), name)
                try:
                    wise_drafts.remember(plan, name)
                except OSError:
                    pass
                webbrowser.open(plan["review_url"])
            except (WiseError, MissingCredential, OSError, ValueError) as exc:
                tell(f"Wise-luonnos epäonnistui: {exc}. Maksa {cash:.2f} € itse.")
        elif cash > 0:
            tell(f"Maksa tilille {cash:.2f} €.", "information")
        self.app.call_from_thread(self.run_rebuild)

    def action_send_payer_summary(self) -> None:
        """Vanhimman ilmoittamattoman kuukauden erillisilmoitus tulorekisteriin, varmistuksen jälkeen."""
        import datetime as _dt

        import payroll_taxes
        import tulorekisteri

        try:
            month = payroll_taxes.next_report(payroll_taxes.load(int(self.selected_year)))
        except (OSError, ValueError) as e:
            self.notify(f"Tulorekisterin lokin luku epäonnistui: {e}", severity="error")
            return
        if month is None:
            self.notify("Kaikista palkkakuukausista on annettu erillisilmoitus.")
            return
        sotu = tulorekisteri.month_sotu(month.year, month.month)
        today = _dt.date.today()
        body = (
            f"Kuukausi {month.label}\n"
            f"Työnantajan sairausvakuutusmaksu {f'{sotu:.2f}'.replace('.', ',')} € (lähetetyistä palkoista)\n"
            f"Määräpäivä {month.report_due:%d.%m.%Y}\n\n"
            "Ilmoitus lähetetään tulorekisteriin (tuotanto)."
        )
        if (today.year, today.month) == (month.year, month.month):
            body += (
                "\n\nKuukausi on kesken. Jos maksat tässä kuussa vielä palkkaa, "
                "ilmoitus on korvattava. Lähetä mieluummin kuun vaihteen jälkeen."
            )

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._send_payer_summary(month.year, month.month, sotu)

        self.push_screen(
            ConfirmSendModal("Työnantajan erillisilmoitus", body, "Lähetä tulorekisteriin"), on_confirm
        )

    def _send_payer_summary(self, year: int, month: int, sotu: Decimal) -> None:
        async def _run():
            import asyncio

            import tulorekisteri

            try:
                _, st, _ = await asyncio.to_thread(tulorekisteri.send_payer_summary, year, month, sotu, True)
            except (tulorekisteri.TulorekisteriError, OSError, ValueError) as e:  # yhteysvirheet tulevat TulorekisteriErrorina
                self.notify(f"Erillisilmoitus epäonnistui: {e}", severity="error", timeout=15)
                return
            if st.ok:
                self.notify(f"Erillisilmoitus {month:02d}/{year} vastaanotettu (viite {st.ir_delivery_id}).")
            else:
                errors = "; ".join(st.errors + [e for _, errs in st.invalid for e in errs]) or f"tila {st.status}"
                self.notify(f"Tulorekisteri hylkäsi erillisilmoituksen: {errors}", severity="error", timeout=20)
            args = getattr(self, "_home_refresh_args", None)
            if args:
                self.refresh_home_dashboard(*args)

        self.notify(f"Lähetetään erillisilmoitus {month:02d}/{year}…")
        self.run_worker(_run())

    @on(Button.Pressed, "#btn-sync-statements")
    def on_sync_statements(self) -> None:
        self.sync_statements()

    @on(DataTable.RowSelected, "#home_unpaid_purchases_table")
    def on_home_purchase_selected(self) -> None:
        from dashboard import purchase_invoice_detail

        items = getattr(self, "_home_unpaid_purchases", [])
        row = self.query_one("#home_unpaid_purchases_table", DataTable).cursor_row
        if not items or row is None or not 0 <= row < len(items):
            return
        item = items[row]
        detail = purchase_invoice_detail(item["source_dir"], item["file"], item.get("status", ""))
        if detail:
            detail["scheduled"] = item.get("scheduled")
            detail["wise_draft"] = item.get("wise_draft")
        self.push_screen(PurchaseInvoiceModal(detail or item), self._after_invoice_modal)

    @on(DataTable.RowSelected, "#purchase-invoices-table")
    def on_purchase_invoice_selected(self) -> None:
        items = getattr(self, "_purchase_invoices", [])
        row = self.query_one("#purchase-invoices-table", DataTable).cursor_row
        if items and row is not None and 0 <= row < len(items):
            self.push_screen(PurchaseInvoiceModal(items[row]), self._after_invoice_modal)

    def _after_invoice_modal(self, result) -> None:
        if result == "changed":
            args = getattr(self, "_home_refresh_args", None)
            if args:
                self.refresh_home_dashboard(*args)

    def refresh_purchase_invoices(self, year_dir: str, wise_txs: list) -> None:
        """Ostolaskut-välilehti: kaikki tilikauden verkkolaskut tiloineen."""
        from dashboard import list_purchase_invoices

        try:
            table = self.query_one("#purchase-invoices-table", DataTable)
        except NoMatches:
            return
        items = list_purchase_invoices(year_dir, wise_txs)
        _mark_wise_drafts(items)
        self._purchase_invoices = items
        table.clear(columns=True)
        table.add_columns("Tila", "Laskupäivä", "Eräpäivä", "Toimittaja", "Summa", "Viite", "Lasku")
        for idx, it in enumerate(items):
            table.add_row(
                _status_markup(it),
                it["invoice_date"].strftime("%d.%m.%Y") if it["invoice_date"] else "-",
                it["due_date"].strftime("%d.%m.%Y") if it["due_date"] else "-",
                escape(it["supplier"][:40]),
                f"{it['amount']:.2f} {it['currency']}",
                escape(it["reference"]),
                escape(it["invoice_number"]),
                key=str(idx),
            )

    def sync_statements(self, manual: bool = True) -> None:
        """Tiliotteet Enable Bankingista, sitten jälleenrakennus.

        Korvaa käsin latauksen. Nouto vain täydentää tiliotteita: aiemmat
        rivit säilyvät, joten jälleenrakennus on turvallinen ajaa heti.

        manual=False on käynnistyksen taustahaku: se ajetaan vain, jos
        edellisestä hausta on yli 6 h (pankit rajoittavat hakuja, joita
        käyttäjä ei käynnistä), eikä se ilmoittele, ellei jotain löydy.
        Käsin painettu w torjutaan, jos edellisestä on alle 2 min.
        """
        from enable_banking_wise import (
            AUTO_SYNC_AFTER_SECONDS,
            MANUAL_COOLDOWN_SECONDS,
            seconds_since_sync,
        )

        if getattr(self, "_sync_running", False):
            if manual:
                self.notify("Tiliotteiden haku on jo käynnissä.")
            return
        since = seconds_since_sync()
        if manual and since is not None and since < MANUAL_COOLDOWN_SECONDS:
            self.notify(
                f"Haettu {int(since)} s sitten. Uusi haku aikaisintaan "
                f"{int(MANUAL_COOLDOWN_SECONDS - since)} s päästä.",
                severity="warning",
            )
            return
        if not manual and since is not None and since < AUTO_SYNC_AFTER_SECONDS:
            return
        self._sync_running = True
        year = self.selected_year
        if manual:
            self.notify(f"Haetaan tiliotteet kaikista pankeista ({year})…")
            self.fetch_vero_status(manual=True)
            self.fetch_wise_drafts(manual=True)
            self.fetch_maventa_invoices(manual=False)
            self.create_scheduled_wise_drafts()

        async def _run():
            import asyncio

            from enable_banking_wise import SyncError, record_sync, sync_year

            lines = []
            try:
                results = await asyncio.to_thread(sync_year, year, None, lines.append)
                record_sync()
            except SyncError as e:
                self.notify(str(e), severity="error" if manual else "warning", timeout=10)
                return
            except OSError as e:
                self.notify(f"Tiliotteiden haku epäonnistui: {e}", severity="error", timeout=10)
                return
            finally:
                self._sync_running = False

            for line in lines:
                if "umpeutunut" in line or "virhe" in line:
                    self.notify(line, severity="warning", timeout=10)
            added = sum(r["added"] for r in results)
            if not added:
                if manual:
                    self.notify("Tiliotteet ovat ajan tasalla.")
                args = getattr(self, "_home_refresh_args", None)
                if args:
                    self.refresh_home_dashboard(*args)  # päivittää "haettu"-ajan
                return
            self.notify(f"{added} uutta tapahtumaa. Jälleenrakennetaan…")
            if self.selected_year == year:
                self.run_rebuild()

        self.run_worker(_run())

    def _update_home_wise_drafts(self) -> None:
        """Etusivun "Wise: odottaa maksua": avoimet luonnokset viimeisimmästä hausta."""
        import datetime as _dt

        import wise_drafts
        from enable_banking_wise import relative_age

        state = wise_drafts.load()
        drafts = state.get("drafts") or []
        self._home_wise_drafts = drafts
        panel = self.query_one("#home-wise-drafts")
        panel.display = bool(drafts)
        if not drafts:
            return
        age = wise_drafts.age_seconds(state)
        panel.border_subtitle = (
            f"Enter avaa Wisessä · haettu {relative_age(age)}" if age is not None else "Enter avaa Wisessä"
        )
        table = self.query_one("#home_wise_drafts_table", DataTable)
        table.clear(columns=True)
        table.add_columns("Luotu", "Saaja", "Summa", "Viite", "Peruuntuu")
        today = _dt.date.today()
        for idx, d in enumerate(drafts):
            created = wise_drafts._created(d.get("created"))
            expires = wise_drafts.expires_on(d)
            if expires is None:
                exp_s = "-"
            else:
                days = (expires - today).days
                colour = "red" if days <= 2 else "yellow" if days <= 5 else "dim"
                exp_s = f"[{colour}]~{expires:%d.%m.} ({days} pv)[/{colour}]"
            try:
                amount = f"{Decimal(d.get('amount') or 0):.2f} {d.get('currency') or 'EUR'}".replace(".", ",")
            except ArithmeticError:
                amount = escape(str(d.get("amount")))
            table.add_row(
                f"{created:%d.%m.%Y}" if created else "-",
                escape(d.get("recipient") or "?"),
                amount,
                escape(d.get("reference") or ""),
                exp_s,
                key=str(idx),
            )

    def _update_home_reimbursements(self) -> None:
        """Etusivun Kulukorvaukset: omalla kortilla maksetut kuitit ja maksamaton velka."""
        import reimbursements

        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        rows = reimbursements.summary_lines(reimbursements.plan(entries))
        panel = self.query_one("#home-reimb")
        panel.display = bool(rows)
        self.query_one("#home-reimb-text", Static).update(
            "\n".join(f"[{c}]{escape(t)}[/{c}]" if c else escape(t) for c, t in rows)
        )

    def _pending_reimbursement_draft(self) -> dict | None:
        """Edellisen erän maksuluonnos, jos se on yhä maksamatta Wisessä."""
        import reimbursements
        import wise_drafts

        path = os.path.join(reimbursements.batch_dir(dir_path, self.selected_year), "erat.json")
        try:
            with open(path, encoding="utf-8") as f:
                batches = json.load(f)
        except (OSError, ValueError):
            return None
        open_ids = {d.get("id") for d in wise_drafts.load().get("drafts") or []}
        for batch in reversed(batches or []):
            if batch.get("transfer_id") in open_ids:
                return next(d for d in wise_drafts.load()["drafts"] if d.get("id") == batch["transfer_id"])
        return None

    def action_reimburse(self) -> None:
        """Kulukorvauserä: kuittaus osakaslainaa vastaan ensin, loput Wise-luonnoksena."""
        import webbrowser

        import reimbursements
        import wise_drafts

        pending = self._pending_reimbursement_draft()
        if pending:
            webbrowser.open(wise_drafts.review_url(pending))
            self.notify("Edellisen erän maksu odottaa yhä Wisessä; avattiin se.")
            return
        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        p = reimbursements.plan(entries)
        if p.owed <= 0:
            self.notify(
                "Yhtiö ei ole velkaa sinulle tilillä 2941, joten maksettavaa ei ole."
                + (f" Olet itse velkaa {p.owner_debt_2941:.2f} €.".replace(".", ",") if p.owner_debt_2941 else ""),
            )
            return

        def eur(v) -> str:
            return f"{v:,.2f} €".replace(",", "\u202f").replace(".", ",")

        lines = [f"{r.voucher:<9} {r.day:%d.%m.%Y}  {eur(r.amount):>12}  {r.description[:40]}" for r in p.receipts[:12]]
        if len(p.receipts) > 12:
            lines.append(f"… ja {len(p.receipts) - 12} muuta")
        body = (
            ("\n".join(lines) + "\n\n" if lines else "")
            + f"Yhtiö velkaa sinulle (2941)   {eur(p.owed)}\n"
            + f"Kuitataan osakaslainaa vastaan {eur(p.offset)}  (laina {eur(p.loan)} → {eur(p.loan - p.offset)})\n"
            + f"Maksetaan tilillesi           {eur(p.cash)}\n\n"
            + ("Kuittaus kirjataan päiväkirjaan (D 2941 / K 1755). " if p.offset else "")
            + ("Maksusta tehdään luonnos Wiseen; hyväksyt sen siellä. " if p.cash else "")
            + "Kulukorvauslaskelma (PDF) tallennetaan tositteeksi."
        )

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._run_reimbursement(p)

        self.push_screen(ConfirmSendModal("Kulukorvauserä", body, "Tee erä"), on_confirm)

    @work(thread=True, exclusive=True, group="reimburse")
    def _run_reimbursement(self, p) -> None:
        import datetime as _dt
        import webbrowser

        import invoice_booking as ib
        import reimbursements
        import wise_drafts
        from config import MissingCredential
        from wise_client import WiseError
        from wise_payments import create_owner_draft

        year = self.selected_year
        today = _dt.date.today()
        try:
            with open(os.path.join(dir_path, "rebuild_config.json"), encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except (OSError, ValueError):
            cfg = {}
        owner = ((cfg.get("shareholders") or [{}])[0]).get("name") or ""
        company = cfg.get("company_name") or ""
        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        journal = os.path.join(dir_path, str(year), "päiväkirja.csv")
        record = {"date": today.isoformat(), "owed": str(p.owed), "offset": str(p.offset), "cash": str(p.cash),
                  "receipts": [r.voucher for r in p.receipts], "offset_voucher": None, "transfer_id": None}
        errors = []
        if p.offset:
            try:
                tosite = ib.next_voucher_number(journal, year, "OL", taken={e.voucher_id for e in entries})
                rows = reimbursements.offset_rows(p, tosite, today)
                ib.append_voucher(journal, ib.BookingProposal(tosite, rows, []))
                record["offset_voucher"] = tosite
            except (OSError, ValueError) as e:
                self.app.call_from_thread(self.notify, f"Kuittauksen kirjaus epäonnistui: {e}", severity="error")
                return
        url = None
        if p.cash:
            stamp = _dt.datetime.now().strftime("%H%M%S")
            try:
                plan = create_owner_draft(
                    p.cash, f"Kulukorvaus {today:%d.%m.%Y}",
                    reimbursements.transaction_id(today, p.cash, stamp), owner,
                )
                record["transfer_id"] = plan["transfer_id"]
                url = plan["review_url"]
                try:
                    wise_drafts.remember(plan, owner)
                except OSError:
                    pass
            except (WiseError, MissingCredential, OSError, ValueError) as e:
                errors.append(f"Wise-luonnos epäonnistui: {e}")
        pdf = os.path.join(reimbursements.batch_dir(dir_path, year), f"{today:%Y-%m-%d}_kulukorvauslaskelma.pdf")
        try:
            os.makedirs(os.path.dirname(pdf), exist_ok=True)
            reimbursements.statement_pdf(pdf, p, today, record["offset_voucher"], record["transfer_id"], company, owner)
            record["statement"] = os.path.basename(pdf)
            reimbursements.save_batch(dir_path, year, record)
        except (OSError, ValueError) as e:
            errors.append(f"Laskelman tallennus epäonnistui: {e}")
        if url:
            webbrowser.open(url)
        done = []
        if record["offset_voucher"]:
            done.append(f"kuitattu {p.offset:.2f} € tositteella {record['offset_voucher']}".replace(".", ",", 1))
        if record["transfer_id"]:
            done.append(f"{p.cash:.2f} € luonnoksena Wisessä".replace(".", ",", 1))
        self.app.call_from_thread(
            self.notify, "Kulukorvauserä: " + (", ".join(done) or "ei muutoksia") + ".", timeout=12
        )
        for msg in errors:
            self.app.call_from_thread(self.notify, msg, severity="error", timeout=15)
        if record["offset_voucher"]:
            self.app.call_from_thread(self.run_rebuild)

    def _build_tax_payment_plan(self):
        import datetime as _dt

        import payroll_taxes
        import vero_payment
        import vero_sync

        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        vero_status = vero_sync.load_status()
        try:
            months = payroll_taxes.load(int(self.selected_year))
            payroll_taxes.mark_paid(months, entries, vero_status=vero_status)
        except (OSError, ValueError):
            months = []
        try:
            with open(os.path.join(dir_path, "rebuild_config.json"), encoding="utf-8") as f:
                configured = (json.load(f) or {}).get("alv_kausi")
        except (OSError, ValueError):
            configured = None
        return vero_payment.plan(
            today=_dt.date.today(),
            vero_status=vero_status,
            payroll_months=months,
            entries=entries,
            configured_vat_period=configured,
        )

    def action_pay_taxes(self) -> None:
        """Maksuluonnos Wiseen eräpäivään mennessä maksettavista veroista (OmaVero)."""
        import webbrowser

        import vero_payment
        import wise_drafts

        try:
            iban, reference = vero_payment.load_config_account(dir_path)
        except ValueError as e:
            self.notify(str(e), severity="error", timeout=15)
            return

        pending = vero_payment.pending_draft(wise_drafts.load().get("drafts"), reference)
        if pending:
            webbrowser.open(wise_drafts.review_url(pending))
            self.notify("Veronmaksun luonnos odottaa yhä Wisessä; avattiin se.")
            return

        p = self._build_tax_payment_plan()
        if p is None:
            self.notify("Ei maksettavia oma-aloitteisia veroja.")
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._create_tax_draft(p, iban, reference)

        self.push_screen(
            ConfirmSendModal(
                "Veronmaksu Wiseen (OmaVero)",
                vero_payment.modal_body(p, iban, reference),
                "Luo luonnos",
            ),
            on_confirm,
        )

    def _execute_tax_draft(self, p, iban: str, reference: str) -> dict:
        import vero_payment
        import wise_drafts
        from wise_payments import create_draft

        plan = create_draft(vero_payment.RECIPIENT, iban, p.amount, reference, p.invoice_number)
        try:
            wise_drafts.remember(plan, vero_payment.RECIPIENT)
        except OSError:
            pass
        return plan

    @work(thread=True, exclusive=True, group="vero-draft")
    def _create_tax_draft(self, p, iban: str, reference: str) -> None:
        import webbrowser

        from config import MissingCredential
        from wise_client import WiseError

        try:
            plan = self._execute_tax_draft(p, iban, reference)
        except (WiseError, MissingCredential, OSError, ValueError) as e:
            self.app.call_from_thread(
                self.notify, f"Wise-luonnos epäonnistui: {e}", severity="error", timeout=15
            )
            return
        webbrowser.open(plan["review_url"])
        amt = f"{p.amount:,.2f}".replace(",", "\u202f").replace(".", ",")
        self.app.call_from_thread(self._refresh_tax_draft_views)
        self.app.call_from_thread(
            self.notify,
            f"Veronmaksun luonnos {plan['transfer_id']} ({amt} €) Wisessä. "
            "Hyväksy maksu Wisen etusivulta (Tasks → Review).",
            timeout=12,
        )

    def _refresh_tax_draft_views(self) -> None:
        self._update_home_wise_drafts()
        self._update_home_taxes()

    @on(DataTable.RowSelected, "#home_wise_drafts_table")
    def on_home_wise_draft_selected(self) -> None:
        import webbrowser

        import wise_drafts

        drafts = getattr(self, "_home_wise_drafts", [])
        row = self.query_one("#home_wise_drafts_table", DataTable).cursor_row
        if drafts and row is not None and 0 <= row < len(drafts):
            webbrowser.open(wise_drafts.review_url(drafts[row]))

    def fetch_wise_drafts(self, manual: bool = True) -> None:
        """Wisen avoimet luonnokset taustalla (tiliotehaun yhteydessä).

        Käynnistyksessä vain, jos edellisestä hausta on yli 6 h; w hakee aina.
        """
        import wise_drafts
        from config import get_secret, load_dotenv

        if not wise_autofetch_default():  # testeissä ei verkkokutsuja
            return
        load_dotenv()
        if getattr(self, "_drafts_running", False) or not get_secret("WISE_API_TOKEN", required=False):
            return
        age = wise_drafts.age_seconds(wise_drafts.load())
        if not manual and age is not None and age < wise_drafts.FETCH_AFTER_SECONDS:
            return
        self._drafts_running = True

        async def _run():
            import asyncio

            from wise_client import WiseError

            try:
                await asyncio.to_thread(wise_drafts.fetch_and_save)
            except (WiseError, OSError, ValueError) as e:
                if manual:
                    self.notify(f"Wise-luonnosten haku: {e}", severity="warning", timeout=10)
                return
            finally:
                self._drafts_running = False
            args = getattr(self, "_home_refresh_args", None)
            if args:
                self.refresh_home_dashboard(*args)

        self.run_worker(_run())

    def fetch_vero_status(self, manual: bool = True) -> None:
        """Verotilin tila Vero API:sta taustalla Verot-paneeliin.

        Käynnistyksessä vain, jos edellisestä hausta on yli 6 h; w hakee
        aina. Ilman asetettua API-avainta ja varmennetta ei tehdä mitään.
        """
        import vero_sync

        if not wise_autofetch_default():  # testeissä ei verkkokutsuja
            return
        if getattr(self, "_vero_running", False) or not vero_sync.api_configured():
            return
        age = vero_sync.status_age_seconds(vero_sync.load_status())
        if not manual and age is not None and age < vero_sync.STATUS_AFTER_SECONDS:
            return
        self._vero_running = True
        year = int(self.selected_year)

        async def _run():
            import asyncio

            from vero_client import VeroError

            try:
                status = await asyncio.to_thread(vero_sync.fetch_status, year, dir_path)
                vero_sync.save_status(status)
            except (VeroError, OSError, ValueError) as e:
                self.notify(f"Vero API: {e}", severity="error" if manual else "warning", timeout=10)
                return
            finally:
                self._vero_running = False
            if status["missing"] > 1:
                self.notify(
                    f"Verotilillä {status['missing']:.2f} € veloituksia, joita ei ole kirjattu.",
                    severity="warning", timeout=10,
                )
            self._update_home_taxes()
            self._save_home_snapshot()

        self.run_worker(_run())

    def action_edit_company(self) -> None:
        self.edit_company()

    def edit_company(self) -> None:
        config_path = os.path.join(dir_path, "rebuild_config.json")
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            if not isinstance(config, dict):
                raise TypeError("Asetustiedoston pitää olla JSON-objekti.")
        except FileNotFoundError:
            config = {}
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Yritystietoja ei avattu: {exc}", severity="error")
            return

        personnel_avg = config.get("personnel_average", 0)
        suggestion, net_turnover, total_assets = self.calculate_suggested_class(
            personnel_avg
        )

        current_info = {
            "company_name": config.get("company_name", "Esimerkki Yritys Oy"),
            "business_id": config.get("business_id", "1234567-8"),
            "company_form": config.get("company_form", "oy"),
            "kotipaikka": config.get("kotipaikka", "Helsinki"),
            "company_class": config.get("company_class", suggestion),
            "personnel_average": personnel_avg,
            "tilinpaatos_tags": config.get("tilinpaatos_tags", []),
            "suggested_class": suggestion,
            "suggested_turnover": net_turnover,
            "suggested_assets": total_assets,
        }

        def on_company_edit_completed(result: dict | None) -> None:
            if result is None:
                return

            result = result.copy()
            for key in ["suggested_class", "suggested_turnover", "suggested_assets"]:
                result.pop(key, None)

            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                if not isinstance(cfg, dict):
                    raise TypeError("Asetustiedoston pitää olla JSON-objekti.")
            except FileNotFoundError:
                cfg = {}
            except (OSError, TypeError, ValueError) as exc:
                self.notify(f"Yritystietoja ei tallennettu: {exc}", severity="error")
                return

            cfg.update(result)

            temporary = None
            try:
                import stat
                import tempfile

                content = json.dumps(cfg, indent=2, ensure_ascii=False)
                mode = stat.S_IMODE(os.stat(config_path).st_mode) if os.path.exists(config_path) else 0o600
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=dir_path, delete=False
                ) as f:
                    temporary = f.name
                    f.write(content)
                os.chmod(temporary, mode)
                os.replace(temporary, config_path)
            except (OSError, TypeError, ValueError) as exc:
                self.notify(f"Yritystietoja ei tallennettu: {exc}", severity="error")
                return
            finally:
                if temporary is not None:
                    try:
                        os.unlink(temporary)
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        self.notify(f"Väliaikaistiedoston siivous epäonnistui: {exc}", severity="warning")

            self.notify("Yrityksen tiedot tallennettu.", severity="information")
            self.run_rebuild()

        self.push_screen(EditCompanyInfoModal(current_info), on_company_edit_completed)

    def action_print_reports(self) -> None:
        from textual.app import ScreenStackError
        from textual.css.query import NoMatches

        requested_year = self.selected_year
        self.notify("Tulostetaan PDF-raportteja...", title="Tulostus käynnistetty")
        try:
            finalize = self.query_one("#cb-finalize", Checkbox).value
        except (NoMatches, ScreenStackError):
            finalize = False

        async def _run():
            import asyncio

            try:
                cmd = [sys.executable, REBUILD_SCRIPT, "--year", requested_year]
                if finalize:
                    cmd.append("--finalize")
                res = await asyncio.to_thread(
                    subprocess.run, cmd, cwd=dir_path, capture_output=True, text=True
                )
            except OSError as exc:
                self.notify(
                    f"Virhe tilikauden {requested_year} tulostuksessa: {escape(str(exc))}",
                    title="Virhe", severity="error", timeout=5,
                )
                return

            if res.returncode != 0:
                detail = escape(res.stderr or res.stdout or "Ei virhetulostetta.")
                self.notify(
                    f"Tilikauden {requested_year} tulostus epäonnistui ({res.returncode}): {detail}",
                    title="Tulostus epäonnistui", severity="error", timeout=5,
                )
                return
            if self.selected_year != requested_year:
                self.notify(
                    f"Tilikauden {requested_year} raportit luotu. Nykyistä tilikautta ei päivitetty.",
                    severity="warning", timeout=5,
                )
                return
            self.notify(
                f"PDF- ja CSV-raportit luotu tilikauden {requested_year} kansioon!",
                title="Tulostus onnistui", severity="information", timeout=5,
            )
            await self.refresh_all_data(res.stdout)

        self.run_worker(_run())

    def action_create_archive(self) -> None:
        self.create_archive()

    def create_sales_invoice(self, template: dict | None = None) -> None:
        def completed(result: dict | None) -> None:
            if result is None:
                return
            self.refresh_sales_drafts()
            if "draft" in result:
                self.notify("Luonnos tallennettu. Jatka sitä Luonnokset-välilehdeltä.", title="Myyntilasku")
                return
            self.refresh_sales_invoices()
            invoice = result["invoice"]
            files = result["result"]
            message = (
                f"Myyntilasku {invoice.invoice_number} tallennettu: "
                f"{os.path.basename(files['pdf_path'])} ja "
                f"{os.path.basename(files['xml_path'])}."
            )
            if result["warnings"]:
                message += " Tarkista: " + " ".join(result["warnings"])
                severity = "warning"
            else:
                severity = "information"
            self.notify(
                message,
                title="Myyntilasku luotu",
                severity=severity,
                timeout=10,
            )
            self.push_screen(SalesInvoiceCreatedModal(invoice, files["pdf_path"]))

        self.push_screen(SalesInvoiceModal(self.selected_year, template), completed)

    def edit_selected_unsent_sales_invoice(self) -> None:
        """Avaa lähettämättömän laskun lomakkeelle; tallennus pitää numeron ja viitteen."""
        import json

        from sales_invoice import invoice_template

        sidecar_path = BookkeepingApp._selected_sales_invoice_sidecar(self)
        if not sidecar_path:
            return
        try:
            with open(sidecar_path, encoding="utf-8") as f:
                data = json.load(f)
            template = invoice_template(sidecar_path)
        except (OSError, ValueError) as exc:
            self.notify(f"Laskua ei voitu lukea: {escape(str(exc))}", severity="warning")
            return
        _, marked_paid = self._sales_payment_state(os.path.dirname(sidecar_path))
        if data.get("sent") or os.path.basename(sidecar_path) in marked_paid:
            self.notify(
                "Vain lähettämätöntä laskua voi muokata. Lähetetylle tee "
                "tarvittaessa hyvityslasku ja uusi lasku.",
                severity="warning",
            )
            return
        template.update(
            paiva=data.get("invoice_date"),
            muokkaa_numero=str(data.get("invoice_number") or ""),
            muokkaa_viite=data.get("reference_number"),
            muokkaa_tiedosto=sidecar_path,
        )
        self.create_sales_invoice(template)

    def copy_selected_sales_invoice(self) -> None:
        from sales_invoice import invoice_template

        sidecar_path = BookkeepingApp._selected_sales_invoice_sidecar(self)
        if not sidecar_path:
            return
        try:
            template = invoice_template(sidecar_path)
        except (OSError, ValueError) as exc:
            self.notify(f"Laskua ei voitu lukea: {escape(str(exc))}", severity="warning")
            return
        self.create_sales_invoice(template)

    def add_sales_client(self) -> None:
        def completed(client: dict | None) -> None:
            if client:
                self.refresh_sales_registers()
                self.notify(f"Asiakas {client['nimi']} lisätty rekisteriin.")

        self.push_screen(SalesClientModal(), completed)

    def add_sales_catalog_item(self) -> None:
        def completed(item: dict | None) -> None:
            if item:
                self.refresh_sales_registers()
                self.notify(f"{item['kuvaus']} lisätty tuoterekisteriin.")

        self.push_screen(SalesCatalogItemModal(), completed)

    def refresh_sales_drafts(self) -> None:
        import sales_invoice_drafts as drafts

        table = self.query_one("#sales-drafts-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Tallennettu", "Asiakas", "Päiväys", "Rivejä", "Yhteensä")
        for draft in drafts.load_drafts(dir_path):
            try:
                total = sum(sales_line(row, "")["yhteensa"] for row in draft.get("rivit") or [])
                total_text = f"{total:.2f} €"
            except (KeyError, ValueError, ArithmeticError):
                total_text = "?"
            table.add_row(
                str(draft.get("saved_at") or "").replace("T", " "),
                (draft.get("asiakas") or {}).get("nimi") or "—",
                draft.get("paiva") or "",
                str(len(draft.get("rivit") or [])),
                total_text,
                key=draft["id"],
            )

    def _selected_sales_draft(self) -> dict | None:
        import sales_invoice_drafts as drafts

        table = self.query_one("#sales-drafts-table", DataTable)
        if not table.row_count:
            self.notify("Luonnoksia ei ole.", severity="warning")
            return None
        draft_id = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        return next((d for d in drafts.load_drafts(dir_path) if d["id"] == draft_id), None)

    @on(DataTable.RowSelected, "#sales-drafts-table")
    def open_selected_sales_draft(self) -> None:
        draft = self._selected_sales_draft()
        if draft:
            self.create_sales_invoice(draft)

    def delete_selected_sales_draft(self) -> None:
        import sales_invoice_drafts as drafts

        draft = self._selected_sales_draft()
        if not draft:
            return
        drafts.delete_draft(draft["id"], dir_path)
        self.refresh_sales_drafts()
        self.notify("Luonnos poistettu.")

    def edit_sales_register_row(self, kind: str) -> None:
        import sales_invoice_registry as registry

        table_id = "#sales-clients-table" if kind == "clients" else "#sales-items-table"
        table = self.query_one(table_id, DataTable)
        if not table.row_count:
            self.notify("Rekisterissä ei ole vielä mitään muokattavaa.", severity="warning")
            return
        try:
            row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except CellDoesNotExist:
            self.notify("Valitse ensin rivi.", severity="warning")
            return
        record = next((row for row in registry.load_registry(dir_path)[kind] if row.get("id") == row_key), None)
        if record is None:
            self.notify("Riviä ei löytynyt rekisteristä.", severity="warning")
            return

        def completed(saved: dict | None) -> None:
            if saved:
                self.refresh_sales_registers()
                self.notify(f"{escape(saved.get('nimi') or saved.get('kuvaus') or '')} tallennettu.")

        modal = SalesClientModal(record) if kind == "clients" else SalesCatalogItemModal(record)
        self.push_screen(modal, completed)

    @on(DataTable.RowSelected, "#sales-clients-table")
    def _sales_client_row_selected(self) -> None:
        self.edit_sales_register_row("clients")

    @on(DataTable.RowSelected, "#sales-items-table")
    def _sales_item_row_selected(self) -> None:
        self.edit_sales_register_row("items")

    def refresh_sales_registers(self) -> None:
        import sales_invoice_registry as registry

        try:
            added = registry.import_sent_invoice_clients(dir_path)
        except (OSError, ValueError) as exc:
            added = []
            self.notify(f"Asiakkaiden tuonti laskuista epäonnistui: {escape(str(exc))}", severity="warning")
        if added:
            self.notify(f"Lähetetyistä laskuista lisätty asiakasrekisteriin: {escape(', '.join(added))}.")
        data = registry.load_registry(dir_path)
        clients = self.query_one("#sales-clients-table", DataTable)
        clients.clear(columns=True)
        clients.add_columns("Asiakas", "Sähköposti", "Y-tunnus", "Postitoimipaikka", "OVT", "Operaattori")
        for client in registry.sort_clients(data["clients"], dir_path):
            clients.add_row(
                client.get("nimi", ""),
                client.get("email", ""),
                client.get("y_tunnus", ""),
                client.get("postitoimipaikka", ""),
                client.get("ovt", ""),
                client.get("operaattori", ""),
                key=client.get("id", client.get("nimi", "")),
            )

        items = self.query_one("#sales-items-table", DataTable)
        items.clear(columns=True)
        items.add_columns("Tuote / palvelu", "Yksikkö", "Veroton hinta", "ALV")
        for item in registry.sort_items(data["items"]):
            items.add_row(
                item.get("kuvaus", ""),
                item.get("yksikko", "kpl"),
                f"{item.get('hinta', '')} €",
                f"{item.get('alv', '')} %" + (f" ({item['alv_peruste']})" if item.get("alv_peruste") else ""),
                key=item.get("id", item.get("kuvaus", "")),
            )

    def refresh_sales_invoices(self) -> None:
        """Refresh the selected year's saved outgoing invoices table."""
        from sales_invoice import invoice_dir

        table = self.query_one("#sales-invoices-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Lasku", "Päiväys", "Asiakas", "Yhteensä", "Viite", "Tila")
        self._sales_sent = {}
        self._update_sales_send_buttons(None)
        directory = invoice_dir(dir_path, self.selected_year, create=False)
        if not os.path.isdir(directory):
            return
        unpaid, marked = self._sales_payment_state(directory)
        invoices = []
        for name in os.listdir(directory):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(directory, name), encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                invoices.append((name, data))
        # Uusin ensin. Tiedostonimi ei käy: Kitsasin laskut ovat 24.json...,
        # omat 2026001_....json, ja merkkijonona 29 > 2026001.
        number = lambda d: str(d.get("invoice_number") or "")
        invoices.sort(key=lambda x: (str(x[1].get("invoice_date") or ""), len(number(x[1])), number(x[1])), reverse=True)
        self._sales_sent = {name: bool(data.get("sent")) for name, data in invoices}
        for name, data in invoices:
            sent = data.get("sent")
            if name in marked:
                status = "[green]Maksettu (käsin)[/green]"
            elif sent and unpaid is not None and name not in unpaid:
                status = "[green]Maksettu[/green]"
            elif isinstance(sent, dict) and sent.get("via") == "maventa":
                status = "Lähetetty (Maventa)"
            elif sent:
                status = "Lähetetty"
            else:
                status = "Lähettämättä"
            table.add_row(
                data.get("invoice_number", ""),
                data.get("invoice_date", ""),
                data.get("buyer", ""),
                f"{data.get('total', '')} €",
                data.get("reference_number", ""),
                status,
                key=name,
            )

    @on(DataTable.RowHighlighted, "#sales-invoices-table")
    def _sales_invoice_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._update_sales_send_buttons(event.row_key.value if event.row_key else None)

    def _update_sales_send_buttons(self, filename: str | None) -> None:
        """Lähetetylle tai valitsemattomalle laskulle ei tarjota lähetystä."""
        sent = getattr(self, "_sales_sent", {}).get(filename, True)
        for button_id in ("#btn-sales-send-maventa", "#btn-sales-mark-sent"):
            self.query_one(button_id, Button).disabled = sent

    def _sales_payment_state(self, directory: str) -> tuple[set | None, set]:
        """(maksamattomat tiedostot, käsin maksetuiksi merkityt).

        Sama sovitus Wise-tapahtumiin kuin Etusivulla, jotta välilehdet eivät
        kerro samasta laskusta eri asiaa. None = tapahtumia ei ole vielä
        ladattu, jolloin maksua ei väitetä kumpaankaan suuntaan.
        """
        from dashboard import (
            find_unpaid_sales_invoices,
            load_adjacent_bank_txs,
            load_paid_marks,
        )

        year_dir = os.path.dirname(os.path.dirname(directory))
        try:
            marked = set(load_paid_marks(year_dir)["myynti"])
        except (OSError, ValueError, KeyError, TypeError):
            marked = set()
        args = getattr(self, "_home_refresh_args", None)
        if not args or os.path.abspath(args[0]) != os.path.abspath(year_dir):
            return None, marked
        try:
            txs = list(args[1]) + load_adjacent_bank_txs(year_dir)
            items = find_unpaid_sales_invoices(year_dir, txs, include_previous_year=False)
        except (OSError, ValueError, TypeError):
            return None, marked
        return {i["file"] for i in items}, marked

    def _selected_sales_invoice_sidecar(self) -> str | None:
        table = self.query_one("#sales-invoices-table", DataTable)
        if table.cursor_row is None or table.cursor_row < 0 or table.row_count == 0:
            self.notify("Valitse ensin lasku taulukosta.", severity="warning")
            return None
        from sales_invoice import invoice_dir

        directory = invoice_dir(dir_path, self.selected_year, create=False)
        try:
            row_key, _ = table.coordinate_to_cell_key(table.cursor_coordinate)
            filename = row_key.value
        except CellDoesNotExist:
            self.notify("Valitse laskurivi.", severity="warning")
            return None
        return os.path.join(directory, filename)

    @on(DataTable.RowSelected, "#sales-invoices-table")
    def _sales_invoice_row_selected(self) -> None:
        self.open_selected_sales_invoice_pdf()

    def open_selected_sales_invoice_pdf(self) -> None:
        """Avaa valitun laskun PDF:n järjestelmän katseluohjelmaan (esikatselu ennen lähetystä)."""
        sidecar_path = BookkeepingApp._selected_sales_invoice_sidecar(self)
        if not sidecar_path:
            return
        pdf = os.path.splitext(sidecar_path)[0] + ".pdf"
        if not os.path.exists(pdf):
            self.notify(f"PDF:ää ei löydy: {escape(os.path.basename(pdf))}", severity="warning")
            return
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        try:
            subprocess.Popen([opener, pdf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.notify(f"PDF:n avaus epäonnistui: {escape(str(exc))}", severity="error")

    def mark_selected_sales_invoice_sent(self) -> None:
        sidecar_path = BookkeepingApp._selected_sales_invoice_sidecar(self)
        if not sidecar_path:
            return
        try:
            mark_sales_invoice_sent_manually(sidecar_path)
        except SalesInvoiceSendError as exc:
            self.notify(escape(str(exc)), severity="warning")
            return
        self.notify(f"Lasku {escape(os.path.basename(sidecar_path))} merkitty lähetetyksi.")
        self.refresh_sales_invoices()
        self.refresh_sales_registers()

    def send_selected_sales_invoice_maventa(self) -> None:
        sidecar_path = BookkeepingApp._selected_sales_invoice_sidecar(self)
        if not sidecar_path:
            return
        self.notify("Lähetetään verkkolaskua Maventaan...")
        self._send_sales_invoice_worker(sidecar_path)

    @work(thread=True, exclusive=True, group="maventa-send")
    def _send_sales_invoice_worker(self, sidecar_path: str) -> None:
        try:
            resp = send_sales_invoice_file(sidecar_path)
        except SalesInvoiceSendError as exc:
            self.call_from_thread(
                self.notify,
                f"Verkkolaskun lähetys epäonnistui: {escape(str(exc))}",
                severity="error",
                timeout=10,
            )
            return

        inv_id = resp.get("id") or ""
        msg = "Myyntilasku lähetetty Maventan kautta."
        if inv_id:
            msg = f"Myyntilasku lähetetty Maventan kautta (id: {escape(str(inv_id))})."
        self.call_from_thread(self.notify, msg, title="Verkkolasku lähetetty", timeout=8)
        self.call_from_thread(self.refresh_sales_invoices)
        self.call_from_thread(self.refresh_sales_registers)


    def create_archive(self) -> None:
        requested_year = self.selected_year
        self.notify(
            "Luodaan lakisääteistä tilikausiarkistoa...",
            title="Arkistointi käynnistetty",
        )

        async def _run():
            import asyncio
            import zipfile

            from archive import create_compliance_archive

            year_dir = os.path.join(dir_path, requested_year)
            try:
                zip_path = await asyncio.to_thread(
                    create_compliance_archive, year_dir, requested_year, dir_path
                )
                filename = os.path.basename(zip_path)
                self.notify(
                    f"Arkistopaketti {filename} luotu tilikauden {requested_year} kansioon!",
                    title="Arkistointi valmis",
                    severity="information",
                    timeout=6,
                )
            except (OSError, ValueError, TypeError, zipfile.BadZipFile, zipfile.LargeZipFile) as e:
                self.notify(
                    f"Virhe tilikauden {requested_year} arkistoinnissa: {escape(str(e))}",
                    title="Arkistointi epäonnistui",
                    severity="error",
                    timeout=6,
                )

        self.run_worker(_run())

    async def action_prev_year(self) -> None:
        try:
            idx = available_years.index(self.selected_year)
            if idx > 0:
                await self.switch_year(available_years[idx - 1])
        except ValueError:
            pass

    async def action_next_year(self) -> None:
        try:
            idx = available_years.index(self.selected_year)
            if idx < len(available_years) - 1:
                await self.switch_year(available_years[idx + 1])
        except ValueError:
            pass

    def run_rebuild(self) -> None:
        from textual.app import ScreenStackError
        from textual.css.query import NoMatches

        selected_year = self.selected_year
        self.query_one("#checks-label", Label).update(
            "Jälleenrakennetaan kirjanpitoa..."
        )

        try:
            finalize = self.query_one("#cb-finalize", Checkbox).value
        except (NoMatches, ScreenStackError):
            finalize = False

        async def _run():
            import asyncio

            try:
                cmd = [
                    sys.executable,
                    REBUILD_SCRIPT,
                    "--year",
                    selected_year,
                ]
                if finalize:
                    cmd.append("--finalize")
                res = await asyncio.to_thread(
                    subprocess.run, cmd, cwd=dir_path, capture_output=True, text=True
                )
            except OSError as e:
                message = f"Virhe tilikauden {selected_year} jälleenrakennuksessa: {e}"
                self.notify(message, severity="error")
                if self.selected_year == selected_year:
                    self.query_one("#checks-label", Label).update(f"[red]{escape(message)}[/red]")
                return

            if res.returncode != 0:
                message = f"Tilikauden {selected_year} jälleenrakennus epäonnistui ({res.returncode}): {res.stderr.strip()}"
                self.notify(message, severity="error")
                if self.selected_year == selected_year:
                    self.query_one("#checks-label", Label).update(f"[red]{escape(message)}[/red]")
                return
            if self.selected_year != selected_year:
                self.notify(f"Tilikauden {selected_year} jälleenrakennus valmistui. Valitse tilikausi uudelleen nähdäksesi tulokset.", severity="warning")
                return
            await self.refresh_all_data(res.stdout)


        self.run_worker(_run())

    def _checks_path(self) -> str:
        """Viimeisimmän jälleenrakennuksen tarkistustuloste."""
        return os.path.join(
            dir_path, self.selected_year, "raportit", "tarkistukset.txt"
        )

    def _saved_checks(self) -> str:
        """Tallennettu tarkistustuloste, jos se kuvaa nykyistä pääkirjaa.

        Tuloste on käyttökelpoinen vain, jos se on vähintään yhtä tuore kuin
        pääkirja: komentoriviltä ajettu jälleenrakennus kirjoittaa pääkirjan
        mutta ei tätä tiedostoa, jolloin tallennettu tuloste kuvaisi
        edellistä kirjanpitoa. Silloin palautetaan tyhjä ja rakennetaan.
        """
        path = self._checks_path()
        ledger = os.path.join(dir_path, self.selected_year, "pääkirja_cleaned.csv")
        try:
            if os.path.getmtime(path) < os.path.getmtime(normalize_path(ledger)):
                return ""
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def _save_checks(self, stdout: str) -> None:
        """Jälleenrakennuksen tuloste talteen seuraavaa katselua varten.

        Vain tuloste, jossa tarkistukset oikeasti ovat. Lukitun vuoden
        rakennus kieltäytyy ja tulostaa pelkän aloitusrivin; talletettuna se
        olisi ollut "tuore" ja päihittänyt oikeat tarkistukset joka
        katselulla.
        """
        if "VERIFICATION CHECKS" not in (stdout or ""):
            return
        path = self._checks_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(stdout)
        except OSError:
            pass

    async def update_checks_display(self, stdout: str = "") -> None:
        """Tarkistukset näkyviin.

        Katselu ei rakenna kirjanpitoa uudelleen. Tarkistukset syntyvät
        jälleenrakennuksen sivutuotteena, ja aiemmin jokainen päivitys -
        käynnistys ja jokainen tilikauden vaihto - ajoi koko rakennuksen
        aliprosessina vain lukeakseen sen tulosteen. Se maksoi viisi
        sekuntia joka kerta ja kirjoitti pääkirjan ja raportit uusiksi
        pelkän katsomisen takia.

        Nyt rakennuksen tuloste tallennetaan, ja katselu lukee sen.
        Rakennus ajetaan vain, jos tallennettua ei ole tai se on
        pääkirjaa vanhempi.
        """
        requested_year = self.selected_year
        if stdout:
            # Tuore tuloste jälleenrakennuksesta: talteen sellaisenaan.
            self._save_checks(stdout)
        else:
            stdout = self._saved_checks()

        # Lukittua vuotta ei rakenneta katselun takia: rakennus kieltäytyy
        # joka tapauksessa, joten yritys on pelkkä turha aliprosessi.
        year_locked = os.path.exists(
            os.path.join(dir_path, self.selected_year, "locked")
        )
        if not stdout and year_locked:
            stdout = (
                f"Tilikausi {self.selected_year} on lukittu. Tarkistukset "
                "lasketaan jälleenrakennuksessa, eikä lukittua vuotta rakenneta."
            )

        if not stdout:
            import asyncio

            try:
                try:
                    finalize = self.query_one("#cb-finalize", Checkbox).value
                except NoMatches:
                    finalize = False
                cmd = [
                    sys.executable,
                    REBUILD_SCRIPT,
                    "--year",
                    requested_year,
                ]
                if finalize:
                    cmd.append("--finalize")
                res = await asyncio.to_thread(
                    subprocess.run, cmd, cwd=dir_path, capture_output=True, text=True
                )
            except OSError as e:
                message = f"Tilikauden {requested_year} tarkistusten lataus epäonnistui: {e}"
                if self.selected_year == requested_year:
                    self.query_one("#checks-label", Label).update(f"[red]{escape(message)}[/red]")
                else:
                    self.notify(message, severity="error")
                return

            if self.selected_year != requested_year:
                self.notify(
                    f"Tilikauden {requested_year} tarkistusten lataus päättyi. Valitse tilikausi uudelleen nähdäksesi tulokset.",
                    severity="warning",
                )
                return
            if res.returncode != 0:
                self.query_one("#checks-label", Label).update(
                    f"[red]Tilikauden {requested_year} tarkistusten lataus epäonnistui ({res.returncode}): {escape(res.stderr or res.stdout)}[/red]"
                )
                return
            stdout = res.stdout
            self._save_checks(stdout)

        lines = stdout.split("\n")
        checks = []
        checks_started = False
        for line in lines:
            if "VERIFICATION CHECKS" in line:
                checks_started = True
                continue
            if checks_started:
                if "YEARLY VAT RETURN" in line:
                    break
                if line.strip():
                    checks.append(line.strip())

        vat_to_pay = ""
        net_profit = ""
        for line in lines:
            if "Net VAT to pay" in line or "308 " in line:
                vat_to_pay = line.strip()
            elif "Net Profit" in line:
                net_profit = line.strip()

        status_lines = []
        for c in checks:
            if "Reconciled" in c:
                if (
                    "Difference = 0.00" in c
                    or "Difference = -0.00" in c
                    or "Expected 0.00" in c
                ):
                    status_lines.append(f"[green]✓ {c}[/green]")
                else:
                    status_lines.append(f"[red]✗ {c}[/red]")
            elif "Journal Balances" in c:
                if "True" in c:
                    status_lines.append(f"[green]✓ {c}[/green]")
                else:
                    status_lines.append(f"[red]✗ {c}[/red]")
            else:
                status_lines.append(c)

        if vat_to_pay:
            status_lines.append(f"[yellow]{vat_to_pay}[/yellow]")
        if net_profit:
            status_lines.append(f"[cyan]{net_profit}[/cyan]")

        self.query_one("#checks-label", Label).update("\n".join(status_lines))

    async def refresh_all_data(self, rebuild_stdout: str = "") -> None:
        """Päivitys kerrallaan, uusin voittaa.

        Päivitys kestää sekunteja ja odottaa välillä, joten tilikauden
        vaihto kesken edellisen päästi kaksi ajoa lomittain. Tarkistusrivit
        lisätään kiinteillä id:illä, joten jälkimmäinen törmäsi
        ensimmäiseen ja koko sovellus kaatui DuplicateIdsiin - pelkkä
        tyhjennyksen odottaminen ei riitä, koska juuri se odotus päästää
        toisen ajon väliin.

        Kesken tullut pyyntö ei jää jonoon vaan korvaa edellisen odottavan:
        viidesti painettu vuodenvaihto ei saa ajaa päivitystä viidesti,
        ja vain viimeinen tilikausi on se, joka halutaan näkyviin.
        """
        if self._refresh_running:
            self._refresh_pending = True
            self._pending_stdout = rebuild_stdout
            return

        self._refresh_running = True
        try:
            while True:
                self._refresh_pending = False
                await self._refresh_all_data_once(rebuild_stdout)
                if not self._refresh_pending:
                    break
                rebuild_stdout = self._pending_stdout
        finally:
            self._refresh_running = False

    def _initialize_company_class(self) -> None:
        """Täydennä yritysluokka vain luettavaan asetustiedostoon."""
        config_path = os.path.join(dir_path, "rebuild_config.json")
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            if not isinstance(config, dict):
                raise TypeError("Asetustiedoston pitää olla JSON-objekti.")
        except FileNotFoundError:
            config = {}
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Yritysluokkaa ei alustettu: {exc}", severity="error")
            return

        if "company_class" in config:
            self._initialized_company_class = True
            return

        tags = config.get("tilinpaatos_tags")
        if tags is not None and not isinstance(tags, list):
            self.notify("Yritysluokkaa ei alustettu: tilinpäätöstunnisteiden pitää olla lista.", severity="error")
            return
        pers_avg = config.get("personnel_average", 0)
        suggestion, _, _ = self.calculate_suggested_class(pers_avg)
        config["company_class"] = suggestion
        if tags is None:
            form = config.get("company_form", "oy")
            if form == "oy":
                tags = [suggestion, "HENKILOSTO", "oypaaoma", "jakokelpoinen",
                        "sahko", "laatija", "ayeiosinko", "oyeiosinko"]
            else:
                tags = [suggestion, "HENKILOSTO", "tmipaaoma", "sahko", "laatija"]
        elif suggestion not in tags:
            tags.append(suggestion)
        config["tilinpaatos_tags"] = tags

        temporary = None
        try:
            import stat
            import tempfile

            content = json.dumps(config, indent=2, ensure_ascii=False)
            mode = stat.S_IMODE(os.stat(config_path).st_mode) if os.path.exists(config_path) else 0o600
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=dir_path, delete=False
            ) as f:
                temporary = f.name
                f.write(content)
            os.chmod(temporary, mode)
            os.replace(temporary, config_path)
        except (OSError, TypeError, ValueError) as exc:
            self.notify(f"Yritysluokkaa ei alustettu: {exc}", severity="error")
            return
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    self.notify(f"Väliaikaistiedoston siivous epäonnistui: {exc}", severity="warning")

        self._initialized_company_class = True
        self.run_rebuild()

    async def _refresh_all_data_once(self, rebuild_stdout: str = "") -> None:
        """Päivittää sekä selain-osan että kaikki täsmäytysraportit."""
        year_dir = os.path.join(dir_path, self.selected_year)

        # Tilateksti kertomaan mitä juuri nyt tehdään. Ilman tätä ruudulle
        # jäi edellisen jälleenrakennuksen teksti koko päivityksen ajaksi,
        # joten tilikauden vaihto näytti rakentavan kirjanpitoa uudelleen -
        # mitä se ei tee. Väärä tilateksti on pahempi kuin ei mitään: se
        # saa odottamaan väärää asiaa.
        try:
            self.query_one("#checks-label", Label).update(
                f"Päivitetään tilikauden {self.selected_year} tarkistuksia..."
            )
        except NoMatches:
            pass

        # Synkronoidaan lukitus-valintaruudun tila tilihakemiston lukitustiedoston perusteella
        try:
            lock_file = os.path.join(year_dir, "locked")
            is_locked = os.path.exists(lock_file)
            self._set_finalize_checkbox(is_locked)
        except NoMatches:
            pass

        # 1. Päivitetään selainosan tiedot
        await self.reload_browser_data()

        # Alustus epäonnistuu turvallisesti; muut tarkistukset jatkuvat.
        if not getattr(self, "_initialized_company_class", False):
            self._initialize_company_class()

        self.populate_deleted_vouchers()
        await self.update_checks_display(rebuild_stdout)

        # 1.5 Päivitetään Tuloslaskelma
        pl_static = self.query_one("#pl_text", Static)
        pl_static.update(self.generate_profit_loss_statement())

        # 1.6 Päivitetään Tase
        bs_static = self.query_one("#bs_text", Static)
        bs_static.update(self.generate_balance_sheet())

        # 1.7 Päivitetään Budjetti
        budget_static = self.query_one("#budget_text", Static)
        budget_static.update(self.generate_budget_comparison())

        # 2. Ladataan täsmäytystiedot logic.py avulla
        import sqlite3
        from decimal import InvalidOperation

        import pandas as pd

        try:
            paakirja, pankki, tase = await load_all_data(year_dir)
            self.tasmauttaja = Tasmauttaja(paakirja, pankki, tase)

            tasmaamattomat = self.tasmauttaja.etsi_tasmaamattomat_pankkitapahtumat()
            tuplat = self.tasmauttaja.etsi_potentiaaliset_tuplat()
            tase_erot = self.tasmauttaja.tarkista_paakirja_vs_tase()
            siirtoerot = self.tasmauttaja.etsi_sisaiset_siirtoerot()
            tositoaukot = self.tasmauttaja.etsi_tositenumero_aukot()
            vastatili_virheet = self.tasmauttaja.tarkista_vastatilit()
            negatiiviset = self.tasmauttaja.tarkista_negatiivinen_saldo()
            paakirja_bal, pankki_sum, pankki_ok = (
                self.tasmauttaja.tarkista_pankin_juokseva_saldo()
            )
            valuutta_varoitus = self.tasmauttaja.tarkista_valuuttatilin_aktiivisuus()
            saldo_aukot = self.tasmauttaja.tarkista_juoksevan_saldon_jatkuvuus()
            puuttuvat_pdf = self.tasmauttaja.etsi_puuttuvat_pdf_tositteet(year_dir)
        except (OSError, ValueError, InvalidOperation, sqlite3.Error, pd.errors.ParserError) as e:
            # Fallback jos tiedostoja ei ole ladattavissa
            summary = self.query_one("#summary_text", Static)
            summary.update(
                f"[red]Tietojen lataus täsmäytystä varten epäonnistui hakemistosta {self.selected_year}: {escape(str(e))}[/red]"
            )
            return

        # 3. Yhteenvedon päivitys
        summary = self.query_one("#summary_text", Static)
        summary_text = (
            f"Pääkirjan viennit (pankki {self.tasmauttaja.pankkitili}): {len(self.tasmauttaja.pankki_paakirja)}\n"
            f"Pankkitapahtumat (Wise):         {len(pankki)}\n"
            f"Täsmäämättömät pankkitapahtumat: {len(tasmaamattomat)}\n"
            f"Potentiaaliset tuplat:           {len(tuplat)}\n"
            f"Tase-eroavaisuudet:              {len(tase_erot)}\n"
            f"Epätasapainoiset sis. siirrot:   {len(siirtoerot)}\n"
            f"Tositenumeroaukot:               {len(tositoaukot)}\n"
            f"Puuttuvat PDF-tositteet:         {len(puuttuvat_pdf)}\n"
            f"Väärät vastatilit ({self.tasmauttaja.pankkitili}):        {len(vastatili_virheet)}\n"
            f"Negatiivinen saldo (päiviä):     {len(negatiiviset)}\n"
        )

        if valuutta_varoitus:
            summary_text += f"\n[yellow]{valuutta_varoitus}[/yellow]\n"

        summary_text += (
            f"\nPANKIN TÄSMÄYTYS:\n"
            f"  Avaava saldo ({self.tasmauttaja.pankkitili}):         {self.tasmauttaja.avaava_saldo():10.2f} EUR\n"
            f"  Pankin loppusaldo:           {pankki_sum:10.2f} EUR\n"
            f"  Pääkirjan loppusaldo ({self.tasmauttaja.pankkitili}): {paakirja_bal:10.2f} EUR\n"
            f"  Erotus:                      {paakirja_bal - pankki_sum:10.2f} EUR\n"
            f"  Status: [{'green' if pankki_ok else 'red'}]{'OK' if pankki_ok else 'EROTUS'}[/]\n"
        )

        if saldo_aukot:
            summary_text += (
                f"\n[red]SALDO-AUKOT (muutoseroja {len(saldo_aukot)} päivänä)[/red]\n"
            )
            for d, ero in saldo_aukot[:5]:
                summary_text += f"  {d}: {ero:10.2f} EUR\n"
            if len(saldo_aukot) > 5:
                summary_text += "  ...\n"

        try:
            from paths import db_path as get_db_path
            from shareholder_withdrawals import (
                calculate_tax_free_withdrawals,
                format_shareholder_summary,
                get_shareholder_balances,
            )

            sh_balances = get_shareholder_balances(get_db_path(), str(self.selected_year))
            sh_calc = calculate_tax_free_withdrawals(sh_balances, self.selected_year)
            summary_text += format_shareholder_summary(sh_calc, str(self.selected_year))
        except (OSError, sqlite3.Error) as exc:
            summary_text += f"\n[yellow]Osakastietoja ei voitu ladata: {escape(str(exc))}[/yellow]\n"

        summary.update(summary_text)
        self.refresh_home_dashboard(year_dir, pankki, paakirja_bal)

        # 4. Täsmäämättömät taulukko
        table = self.query_one("#unmatched_table", DataTable)
        table.clear(columns=True)
        table.add_columns("Pvm", "Summa EUR", "Selite", "Status")
        for pt, syy in tasmaamattomat:
            summa_str = (
                f"{pt.amount_eur:8.2f}"
                if pt.amount_eur is not None
                else f"({pt.amount} {pt.currency})"
            )
            table.add_row(str(pt.date), summa_str, pt.description, syy)

        unmatched_lbl = self.query_one("#unmatched_header", Label)
        if len(tasmaamattomat) == 0:
            unmatched_lbl.update(
                "[green]Kaikki pankkitapahtumat täsmäävät täydellisesti![/green]"
            )
        else:
            unmatched_lbl.update(
                f"[yellow]Löydettiin {len(tasmaamattomat)} täsmäämätöntä riviä.[/yellow]\n(Huom: Voi sisältää valuuttamuunnoksia USD/EUR, joita yksinkertainen sääntö ei osaa yhdistää.)"
            )

        # 5. Tuplat taulukko
        dup_table = self.query_one("#duplicates_table", DataTable)
        dup_table.clear(columns=True)
        dup_table.add_columns("Pvm", "Tosite 1", "Tosite 2", "Summa", "Syy")
        for v1, v2, syy in tuplat:
            summa = v1.debit if v1.debit != 0 else -v1.credit
            dup_table.add_row(
                str(v1.date), v1.voucher_id, v2.voucher_id, f"{summa:8.2f}", syy
            )

        dup_lbl = self.query_one("#duplicates_header", Label)
        if len(tuplat) == 0:
            dup_lbl.update("[green]Ei yhtään potentiaalista tuplaa löydetty![/green]")
        else:
            dup_lbl.update(
                f"[yellow]Löydettiin {len(tuplat)} potentiaalista tuplaa.[/yellow]\n(Huom: Algoritmi varoittaa kaikista samana päivänä tehdyistä samansuuruisista tilisiirroista tai kuiteista. Nämä ovat usein täysin normaaleja.)"
            )

        # 6. Tase-erot taulukko (Poistettu käytöstä, korvattu dynaamisella Tase-näkymällä)

        # 7. Sisäiset siirrot taulukko
        int_table = self.query_one("#internal_table", DataTable)
        int_table.clear(columns=True)
        int_table.add_columns("Pvm", "Tili #", "Tosite", "Selite", "Summa", "Ongelma")
        for pv, syy in siirtoerot:
            summa = pv.debit if pv.debit != 0 else -pv.credit
            int_table.add_row(
                str(pv.date),
                str(pv.account_number),
                pv.voucher_id,
                pv.description,
                f"{summa:8.2f}",
                syy,
            )

        # 8. Tosite-aukot taulukko
        gap_table = self.query_one("#gap_table", DataTable)
        gap_table.clear(columns=True)
        gap_table.add_columns("Tyyppi", "Väli alkaa", "Väli loppuu")
        for alku, loppu, tyyppi in tositoaukot:
            gap_table.add_row(tyyppi, alku, loppu)

        # 9. Väärät vastatilit taulukko
        acc_table = self.query_one("#account_table", DataTable)
        acc_table.clear(columns=True)
        acc_table.add_columns("Pvm", "Tosite", "Vastatili", "Nimi", "Summa")
        for pv, acc, nimi in vastatili_virheet:
            summa = pv.debit if pv.debit != 0 else -pv.credit
            acc_table.add_row(
                str(pv.date), pv.voucher_id, str(acc), nimi, f"{summa:8.2f}"
            )

        # 10. Negatiivinen saldo taulukko
        neg_table = self.query_one("#neg_table", DataTable)
        neg_table.clear(columns=True)
        neg_table.add_columns("Pvm", "Saldo")
        for pv_date, bal in negatiiviset:
            neg_table.add_row(str(pv_date), f"{bal:10.2f}")

        # 11. Puuttuvat PDF-tositteet taulukko
        pdf_table = self.query_one("#missing_pdf_table", DataTable)
        pdf_table.clear(columns=True)
        pdf_table.add_columns("Tosite", "Pvm", "Summa €", "Selite")
        for vid, pvm_str, summa_str, selite in puuttuvat_pdf:
            pdf_table.add_row(vid, pvm_str, summa_str, selite)

        pdf_lbl = self.query_one("#missing_pdf_header", Label)
        if len(puuttuvat_pdf) == 0:
            pdf_lbl.update(
                "[green]Kaikille tositteille löytyy PDF/kuitti-tiedosto![/green]"
            )
        else:
            pdf_lbl.update(
                f"[yellow]Löydettiin {len(puuttuvat_pdf)} tositetta/vientiä ilman PDF-kuittia/tositetta.[/yellow]"
            )

        # 12. Tarkistusten yhteenvetolista.
        await self.populate_checks(
            [
                ("check-unmatched", "Täsmäämättömät (Pankki)", len(tasmaamattomat)),
                ("check-duplicates", "Potentiaaliset tuplat", len(tuplat)),
                ("check-internal", "Sisäiset siirrot", len(siirtoerot)),
                ("check-gap", "Tosite-aukot", len(tositoaukot)),
                ("check-account", "Väärät vastatilit", len(vastatili_virheet)),
                ("check-neg", "Negatiivinen saldo", len(negatiiviset)),
                ("check-missing-pdf", "Puuttuvat PDF:t", len(puuttuvat_pdf)),
            ]
        )

        # 13. Saapuneet kuitit. Luetaan taustasäikeessä, koska PDF:iä voi olla
        # satoja eikä käyttöliittymä saa jäätyä niiden ajaksi.
        self.refresh_receipts()

    # ------------------------------------------------------------------
    # Tarkistukset
    # ------------------------------------------------------------------

    async def populate_checks(self, checks: list) -> None:
        """Tarkistusten lista lukumäärineen.

        Seitsemän tarkistusta oli seitsemänä välilehtenä, ja niiden tila
        selvisi vain avaamalla ne yksitellen - useimmiten todetakseen, ettei
        missään ole mitään. Luku rivin perässä kertoo sen kerralla.

        Tyhjennystä on odotettava. ListView.clear palauttaa AwaitRemoven
        eikä poista mitään heti, joten odottamatta jätettynä vanhat rivit
        ovat yhä paikallaan kun uudet lisätään - ja koska rivien id:t ovat
        kiinteät, toinen kutsu kaatoi sovelluksen DuplicateIdsiin. Ei
        näkynyt ensimmäisellä täytöllä vaan vasta tilikautta vaihdettaessa.
        """
        self.check_targets = [target for target, _label, _count in checks]

        listing = self.query_one("#checks-list", ListView)
        selected = listing.index or 0
        await listing.clear()
        for target, label, count in checks:
            colour = "yellow" if count else "green"
            dots = "." * max(1, 34 - len(label))
            listing.append(
                ListItem(
                    Label(f"{label} {dots} [{colour}]{count:>4}[/{colour}]"),
                    id=target,
                )
            )
        if listing.children:
            listing.index = min(selected, len(listing.children) - 1)

        total = sum(count for _target, _label, count in checks)
        header = self.query_one("#checks_header", Label)
        if total:
            header.update(
                f"[yellow]{total} huomautettavaa[/yellow] — "
                f"Enter avaa tarkistuksen taulukon."
            )
        else:
            header.update("[green]Kaikki tarkistukset puhtaita.[/green]")

    @on(ListView.Selected, "#checks-list")
    def on_check_selected(self, event: ListView.Selected) -> None:
        if event.item.id:
            self.query_one("#checks-switcher", ContentSwitcher).current = event.item.id

    @on(ListView.Highlighted, "#checks-list")
    def on_check_highlighted(self, event: ListView.Highlighted) -> None:
        # Nuolinäppäin riittää: taulukko vaihtuu sitä mukaa kuin listaa
        # selaa, eikä valintaa tarvitse vahvistaa erikseen.
        if event.item is not None and event.item.id:
            self.query_one("#checks-switcher", ContentSwitcher).current = event.item.id

    # ------------------------------------------------------------------
    # Saapuneet kuitit
    # ------------------------------------------------------------------

    def journal_path(self) -> str:
        return os.path.join(dir_path, self.selected_year, "päiväkirja.csv")

    def refresh_receipts(self) -> None:
        from paths import receipt_inbox
        from retention import SUBDIR as EINVOICE_SUBDIR

        source = receipt_inbox(self.selected_year)
        einvoice_dir = os.path.join(dir_path, self.selected_year, EINVOICE_SUBDIR)
        self.query_one("#receipts_header", Label).update(
            f"[dim]Luetaan kansiota {escape(source)} ...[/dim]"
        )
        self.scan_receipts(source, self.journal_path(), (einvoice_dir,))

    @work(thread=True, exclusive=True, group="receipts")
    def scan_receipts(
        self, source: str, journal_path: str, extra_sources: tuple[str, ...] = ()
    ) -> None:
        self.call_from_thread(
            self.show_receipts,
            source,
            scan_receipt_folder(source, journal_path, extra_sources=extra_sources),
        )

    def show_receipts(self, source: str, rows: list) -> None:
        table = self.query_one("#receipts_table", DataTable)
        table.clear(columns=True)
        table.add_columns("Tiedosto", "Pvm", "Toimittaja", "Summa", "ALV", "Tila")

        self.receipt_entries = {row["path"]: row for row in rows}
        unbooked = 0
        for row in rows:
            handled = row["status"].startswith(
                ("kirjattu", "kirjanpidossa", "ehkä kirjanpidossa", "ohitettu",
                 "sama sisältö")
            )
            if not handled:
                unbooked += 1
            colour = "dim" if handled else "white"
            table.add_row(
                f"[{colour}]{escape(row['name'][:44])}[/{colour}]",
                row["date"],
                escape(row["supplier"][:26]),
                row["total"],
                row["vat"],
                escape(row["status"]),
                key=row["path"],
            )

        header = self.query_one("#receipts_header", Label)
        if not os.path.isdir(source):
            header.update(
                f"[yellow]Kuittikansiota ei ole: {escape(source)}. "
                f"Ympäristömuuttuja KIRJANPITO_KUITIT osoittaa sen muualle.[/yellow]"
            )
        elif not rows:
            header.update(f"[green]Kansiossa {escape(source)} ei ole PDF-kuitteja.[/green]")
        else:
            header.update(
                f"{len(rows)} kuittia kansiossa {escape(source)} — "
                f"[yellow]{unbooked} käsittelemättä[/yellow]. "
                f"Enter avaa kuitin kirjattavaksi, s merkitsee ohitetuksi."
            )

    @on(Button.Pressed, "#btn-rescan-receipts")
    def on_rescan_receipts(self) -> None:
        self.refresh_receipts()

    @on(Button.Pressed, "#btn-fetch-maventa")
    def on_fetch_maventa(self) -> None:
        self.fetch_maventa_invoices()

    def refresh_home_dashboard(self, year_dir: str, wise_txs: list, ledger_balance_1910) -> None:
        """Päivittää Etusivun maksamattomat osto-/myyntilaskut ja yleisnäkymän."""
        from decimal import Decimal

        from dashboard import (
            build_home_overview,
            find_unpaid_purchase_invoices,
            find_unpaid_sales_invoices,
            load_adjacent_bank_txs,
        )

        self._home_refresh_args = (year_dir, wise_txs, ledger_balance_1910)
        try:
            # Edellisen vuoden laskut ja vuodenvaihteen yli maksetut sovitetaan
            # myös viereisten tilikausien tiliotteisiin.
            all_txs = list(wise_txs) + load_adjacent_bank_txs(year_dir)
            unpaid_purchases = find_unpaid_purchase_invoices(year_dir, all_txs)
            unpaid_sales = find_unpaid_sales_invoices(year_dir, all_txs)
            _mark_wise_drafts(unpaid_purchases)
            self._home_unpaid_all = unpaid_purchases
            # Ajastetut eivät vaadi toimia ennen päiväänsä: ne näkyvät vain
            # kortissa. Jos maksu ei näy tilillä ajallaan, tila on EI NÄY
            # TILILLÄ ja lasku palaa taulukkoon.
            actionable = [p for p in unpaid_purchases if p.get("status") != "AJASTETTU"]
            self._home_unpaid_purchases = actionable
            self._home_unpaid_sales = unpaid_sales
            try:
                self.refresh_sales_invoices()
            except NoMatches:
                pass

            p_table = self.query_one("#home_unpaid_purchases_table", DataTable)
            p_table.clear(columns=True)
            p_table.add_columns("Tila", "Eräpäivä", "Toimittaja", "Summa", "IBAN", "Viite", "Lasku")
            nothing_due = not actionable
            p_table.display = not nothing_due
            self.query_one("#home-purchases-toolbar").display = not nothing_due
            self.query_one("#home-purchases-empty").display = nothing_due
            panel = self.query_one("#home-purchases")
            panel.border_subtitle = "" if nothing_due else "Enter avaa laskun tiedot"
            for idx, item in enumerate(actionable):
                due_s = item["due_date"].strftime("%d.%m.%Y") if item["due_date"] else "-"
                status_s = _status_markup(item)
                amt_s = (
                    "Summa puuttuu"
                    if item.get("amount_missing")
                    else f"{item['amount']:.2f} {item.get('currency', 'EUR')}"
                )
                p_table.add_row(
                    status_s,
                    due_s,
                    escape(item["supplier"]),
                    amt_s,
                    escape(item["iban"]),
                    escape(item["reference"]),
                    escape(item["invoice_number"]),
                    key=str(idx),
                )

            self._update_home_wise_drafts()
            self._update_home_reimbursements()

            s_table = self.query_one("#home_unpaid_sales_table", DataTable)
            s_table.clear(columns=True)
            s_table.add_columns("Tila", "Eräpäivä", "Asiakas", "Summa", "Viite", "Lasku")
            for item in unpaid_sales:
                due_s = item["due_date"].strftime("%d.%m.%Y") if item["due_date"] else "-"
                amt_s = (
                    "Summa puuttuu"
                    if item.get("amount_missing")
                    else f"{item['amount']:.2f} {item.get('currency', 'EUR')}"
                )
                s_table.add_row(
                    escape(item["status"]),
                    due_s,
                    escape(item["buyer"]),
                    amt_s,
                    escape(item["reference"]),
                    escape(item["invoice_number"]),
                )

            ov = build_home_overview(
                ledger_balance_1910=Decimal(str(ledger_balance_1910)),
                unpaid_purchases=unpaid_purchases,
                unpaid_sales=unpaid_sales,
            )
            # Verot ja ennuste ensin: kortit näyttävät niiden tuloksen.
            self._update_home_taxes()
            self._update_home_jars()
            self._update_home_cashflow(unpaid_purchases, unpaid_sales)
            self._update_home_cards(ov, unpaid_purchases, unpaid_sales, wise_txs)
            self.refresh_purchase_invoices(year_dir, all_txs)

            empty = not unpaid_sales
            s_table.display = not empty
            self.query_one("#home-sales-empty").display = empty
            self.query_one("#home-sales-toolbar").display = not empty

            notes = []
            if ov["missing_amount_count"]:
                notes.append(f"[yellow]Summa puuttuu {ov['missing_amount_count']} laskulta[/yellow]")
            if ov.get("other_currency_count"):
                notes.append(f"Muissa valuutoissa {ov['other_currency_count']} laskua (ei summissa)")
            overview = self.query_one("#home_overview_text", Static)
            overview.update("  ·  ".join(notes))
            overview.display = bool(notes)
            self.call_after_refresh(self._save_home_snapshot)
        except NoMatches:
            return
        except Exception as exc:  # noqa: BLE001 — Etusivun virhe ei saa katkaista täsmäytystä
            try:
                self.query_one("#home_overview_text", Static).update(
                    f"[red]Etusivun päivitys epäonnistui: {escape(str(exc))}[/red]"
                )
            except NoMatches:
                pass

    def _combined_bank_balance(self) -> tuple[Decimal, list[tuple[str, Decimal]]]:
        """Euromääräisten pankkitilien yhteissaldo pääkirjasta ja tilikohtaiset saldot."""
        import bank_accounts

        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None) or []
        try:
            registry = bank_accounts.load_from_file(dir_path)
        except (OSError, ValueError):
            registry = bank_accounts.load(None)
        accounts = [a for a in registry if a.currency == "EUR" and a.role in ("checking", "savings")]
        per = []
        for a in accounts:
            num = int(a.ledger)
            bal = sum((e.debit - e.credit for e in entries if e.account_number == num), Decimal(0))
            label = a.bank.capitalize() if a.role == "checking" and a.bank else a.name
            per.append((label, bal))
        return sum((b for _, b in per), Decimal(0)), per

    def _update_home_cashflow(self, purchases: list, sales: list) -> None:
        """Kassaennuste-paneeli: tulevat suoritukset ja maksut, alin saldo, vaje."""
        import datetime as _dt

        from cashflow import build_forecast

        def eur(value) -> str:
            return f"{value:,.2f} €".replace(",", "\u202f").replace(".", ",")

        total, per = self._combined_bank_balance()
        today = _dt.date.today()
        from cashflow import Event

        vat = getattr(self, "_vat", None)
        extra = list(vat.events) if vat else []
        if vat and vat.overdue > 1:
            extra.append(Event(today, "ALV aiemmilta kausilta", -vat.overdue))
        f = build_forecast(total, sales, purchases, today, extra_events=extra)
        self._cash_forecast = f

        parts = " · ".join(f"{name} {eur(b)}" for name, b in per if b)
        lines = [f"[b]Saldo nyt {eur(total)}[/b]   [dim]{parts}[/dim]", ""]
        if not f.events:
            lines.append("[dim]Ei erääntyviä maksuja 90 päivään.[/dim]")
        for e in f.events[:12]:
            colour = "red" if e.balance < 0 else ("green" if e.amount > 0 else "")
            amount = f"{'+' if e.amount > 0 else ''}{eur(e.amount)}"
            weekday = ["ma", "ti", "ke", "to", "pe", "la", "su"][e.day.weekday()]
            row = f"{weekday} {e.day:%d.%m.}  {escape(e.label[:34]):<34} {amount:>14}   saldo {eur(e.balance):>14}"
            lines.append(f"[{colour}]{row}[/]" if colour else row)
        if len(f.events) > 12:
            lines.append(f"[dim]… ja {len(f.events) - 12} muuta[/dim]")
        lines.append("")
        below = f.first_below(Decimal(0))
        if below:
            lines.append(
                f"[b red]Saldo ei riitä {below.day:%d.%m.}: alin {eur(f.lowest)} ({f.lowest_day:%d.%m.}).[/] "
                "Siirrä rahaa tai siirrä maksua."
            )
        else:
            lines.append(f"[green]Saldo riittää.[/green] Alin {eur(f.lowest)} ({f.lowest_day:%d.%m.}).")
        if vat is None:
            lines.append("[dim]ALV-erät puuttuvat ennusteesta (pääkirjaa ei ladattu).[/dim]")
        if f.skipped_receivables:
            late = sum((s["amount"] for s in f.skipped_receivables if not s.get("amount_missing")), Decimal(0))
            lines.append(f"[dim]Myöhässä olevia saatavia {eur(late)} ei laskettu mukaan.[/dim]")
        self.query_one("#home-cashflow", Static).update("\n".join(lines))

    def _vat_status(self, entries: list, payable):
        """ALV-kausi, erät ja liikevaihtoraja; tallentaa tuloksen ennustetta varten."""
        import datetime as _dt

        from cashflow import vat_status

        try:
            with open(os.path.join(dir_path, "rebuild_config.json"), encoding="utf-8") as f:
                configured = (json.load(f) or {}).get("alv_kausi")
        except (OSError, ValueError):
            configured = None
        today = _dt.date.today()
        status = vat_status(entries, payable, today, today + _dt.timedelta(days=90), configured)
        self._vat = status
        if status.over_limit and not getattr(self, "_vat_limit_notified", False):
            self._vat_limit_notified = True
            self.notify(
                "Liikevaihto ylittää ALV-kauden rajan: ilmoita verokauden muutoksesta Verohallinnolle.",
                severity="error",
                timeout=15,
            )
        return status

    HOME_SNAPSHOT_STATICS = (
        "#home-card-cash", "#home-card-payables", "#home-card-receivables",
        "#home-card-statements", "#home-taxes", "#home-jars", "#home-cashflow", "#summary_text",
    )
    HOME_SNAPSHOT_TABLES = ("#home_unpaid_purchases_table", "#home_unpaid_sales_table")

    def _home_snapshot_path(self) -> str:
        return os.path.join(dir_path, str(self.selected_year), "raportit", "etusivu_valimuisti.json")

    def _save_home_snapshot(self) -> None:
        """Etusivun sisältö talteen, jotta seuraava käynnistys näyttää sen heti.

        Tallennetaan jokaisen päivityksen jälkeen eikä vasta lopetettaessa:
        kaatuminen tai suljettu pääte ei silloin vie tilaa mukanaan.
        """
        import datetime as _dt

        from paths import atomic_write

        try:
            data = {
                "year": str(self.selected_year),
                "saved": _dt.datetime.now().isoformat(timespec="minutes"),
                "statics": {
                    sel: self.query_one(sel, Static).content
                    for sel in self.HOME_SNAPSHOT_STATICS
                    if isinstance(self.query_one(sel, Static).content, str)
                },
                "tables": {},
            }
            for sel in self.HOME_SNAPSHOT_TABLES:
                table = self.query_one(sel, DataTable)
                data["tables"][sel] = {
                    "columns": [str(c.label) for c in table.columns.values()],
                    "rows": [[str(cell) for cell in table.get_row_at(i)] for i in range(table.row_count)],
                    "display": bool(table.display),
                }
            path = self._home_snapshot_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            atomic_write(path, json.dumps(data, ensure_ascii=False))
        except (NoMatches, OSError, TypeError, ValueError):
            pass

    def _restore_home_snapshot(self) -> None:
        """Edellisen istunnon Etusivu näkyviin ennen kuin aineisto on ladattu."""
        try:
            with open(self._home_snapshot_path(), encoding="utf-8") as f:
                data = json.load(f)
            if str(data.get("year")) != str(self.selected_year):
                return
            for sel, markup in (data.get("statics") or {}).items():
                if sel in self.HOME_SNAPSHOT_STATICS:
                    self.query_one(sel, Static).update(markup)
            for sel, spec in (data.get("tables") or {}).items():
                if sel not in self.HOME_SNAPSHOT_TABLES:
                    continue
                table = self.query_one(sel, DataTable)
                table.clear(columns=True)
                table.add_columns(*spec.get("columns") or [])
                for row in spec.get("rows") or []:
                    table.add_row(*row)
                table.display = bool(spec.get("display", True))
            saved = str(data.get("saved", ""))[-5:]
            self.query_one("#home_overview_text", Static).update(
                f"[dim]Edellinen tila klo {saved} – päivitetään…[/dim]"
            )
            self.query_one("#home_overview_text", Static).display = True
        except (OSError, ValueError, TypeError, NoMatches):
            pass

    def _update_home_jars(self) -> None:
        """Säästötilit-paneeli: jarin saldo vs. tavoite (ALV-velka, kustannuspaikan tulos)."""
        import bank_accounts
        from jars import jar_statuses

        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None)
        if not entries:
            return
        try:
            registry = bank_accounts.load_from_file(dir_path)
        except (OSError, ValueError):
            return
        balances: dict[str, Decimal] = {}
        dated: dict[str, list] = {}
        for e in entries:
            key = str(e.account_number)
            balances[key] = balances.get(key, Decimal(0)) + e.debit - e.credit
            dated.setdefault(key, []).append((e.date, e.debit - e.credit))
        statuses = jar_statuses(
            registry, balances, getattr(self, "_tax_payable", Decimal(0)) or Decimal(0),
            dir_path, int(self.selected_year), bank=self._wise_jar_balances(registry), dated=dated,
        )
        panel = self.query_one("#home-jars", Static)
        panel.display = bool(statuses)
        if not statuses:
            return

        def eur(value) -> str:
            return f"{value:,.2f} €".replace(",", "\u202f").replace(".", ",")

        lines = []
        for st in statuses:
            head = f"[b]{escape(st.name):<16}[/b] {eur(st.balance):>12}"
            if st.target is None:
                lines.append(f"{head}   [dim]{escape(st.basis)}[/dim]")
                continue
            diff = st.difference
            if st.in_sync:
                state = "[green]täsmää[/green]"
            elif diff > 0:
                state = f"[yellow]siirrä {eur(diff)} tilille[/yellow]"
            else:
                state = f"[dim]ylimääräistä {eur(-diff)}, voi käyttää[/dim]"
            lines.append(f"{head}   tavoite {eur(st.target):>12} [dim]({escape(st.basis)})[/dim]   {state}")
            if st.bank_diff is not None and abs(st.bank_diff) >= Decimal("0.01"):
                colour = "yellow" if abs(st.bank_diff) > 10 else "dim"
                lines.append(
                    f"  [{colour}]Wise {eur(st.bank_balance).strip()} ({st.bank_seen:%d.%m. %H:%M}), "
                    f"ero kirjanpitoon {eur(st.bank_diff).strip()}"
                    + (": kirjaamatonta rahastotuottoa? (KO-tosite 1911 / 9220)" if st.bank_diff > 0 else "")
                    + f"[/{colour}]"
                )
        panel.update("\n".join(lines))

    def _wise_jar_balances(self, registry) -> dict:
        """Wise API:n viimeksi nähdyt säästötilien saldot: {pääkirjatili: (saldo, haettu)}."""
        try:
            import datetime as _dt

            import wise_balances

            rows = {str(r["balance_id"]): r for r in wise_balances.latest()}
        except Exception:  # noqa: BLE001 - vertailu on lisätieto, ei saa kaataa paneelia
            return {}
        out = {}
        for a in registry:
            r = rows.get(str(a.statement_id or ""))
            if a.role != "savings" or not r or r.get("currency") != "EUR":
                continue
            try:
                seen = _dt.datetime.fromisoformat(r["seen_at"]).astimezone().replace(tzinfo=None)
            except (TypeError, ValueError):
                continue
            out[a.ledger] = (r["amount"], seen)
        return out

    def _update_home_taxes(self) -> None:
        """Verot-paneeli: maksettava ALV, verotilin maksut, muut verot, tuloveroarvio."""
        from dashboard import tax_position
        from tax_report import corporate_tax_rate

        entries = getattr(getattr(self, "tasmauttaja", None), "paakirja", None)
        if not entries:
            return
        t = tax_position(entries, self.selected_year)
        # ALV-purkki ja ALV:n erääntyneisyys lasketaan ilman palkkojen veroja,
        # joilla on omat eräpäivänsä (_payroll_tax_lines).
        self._tax_payable = t["payable"] - t["payroll"]
        vat = self._vat_status(entries, self._tax_payable)

        def eur(value) -> str:
            return f"{value:>12,.2f} €".replace(",", "\u202f").replace(".", ",")

        payable = t["payable"]
        overdue = vat.overdue if vat is not None else Decimal(0)
        # Kertynyt velka ei ole erääntynyt velka: OmaVero näyttää "Ei
        # erääntyviä veroja", kunnes kausi päättyy ja määräpäivä lähestyy.
        if overdue > 1:
            colour, state = "red", f"[red]erääntynyt {eur(overdue).strip()}[/red]"
        elif payable > 0:
            first_due = vat.events[0].day if vat is not None and vat.events else None
            colour = "yellow"
            state = f"[dim]ei erääntynyt{f', erä {first_due:%d.%m.%Y}' if first_due else ''}[/dim]"
        else:
            colour, state = "green", ""
        lines = [
            f"Arvonlisävero (2939 − 1763)       {eur(t['vat'])}",
            f"Verotilille maksettu (2920)       {eur(t['tax_account'])}",
        ]
        if t["other"]:
            lines.append(f"Muut verovelat                    {eur(t['other'])}")
        if t["payroll"]:
            lines.append(f"Palkkojen verot (2921 + 2923)     {eur(t['payroll'])}")
        lines.append(f"[b]Kertynyt verovelka               [{colour}]{eur(payable)}[/][/b]   {state}")
        if vat is not None:
            lines.append("")
            period_name = {"vuosi": "kalenterivuosi", "neljannes": "neljännesvuosi", "kuukausi": "kuukausi"}[vat.period]
            source = "" if vat.configured else " [dim](päätelty liikevaihdosta; aseta alv_kausi asetuksiin)[/dim]"
            lines.append(f"ALV-kausi: {period_name}{source}")
            for e in vat.events:
                lines.append(f"  erä {e.day:%d.%m.%Y}  {escape(e.label)}  {eur(-e.amount).strip()}")
            if vat.overdue > 1:
                lines.append(f"  [red]aiemmilta kausilta maksamatta {eur(vat.overdue).strip()}[/red]")
            if vat.limit:
                share = f"{vat.turnover:,.0f}".replace(",", "\u202f")
                limit = f"{vat.limit:,.0f}".replace(",", "\u202f")
                if vat.over_limit:
                    lines.append(
                        f"[b red]Liikevaihto {share} € ylittää {period_name}kauden rajan {limit} €. "
                        "Ilmoita verokauden muutoksesta Verohallinnolle (OmaVero) heti.[/]"
                    )
                elif vat.near_limit:
                    lines.append(
                        f"[yellow]Liikevaihto {share} € / raja {limit} € — lähellä rajaa, jonka ylittyessä "
                        "verokausi on vaihdettava ja siitä ilmoitettava Verohallinnolle.[/yellow]"
                    )
                else:
                    lines.append(f"[dim]Liikevaihto {share} € / {period_name}kauden raja {limit} €[/dim]")
        lines.extend(self._payroll_tax_lines(entries))
        lines.extend(self._vero_api_lines(eur))
        lines.extend(self._tax_payment_hint_lines(eur))
        lines.extend(self._shareholder_guard_lines())
        if t["income_tax_estimate"]:
            lines.append(
                f"[dim]Tuloveroarvio {corporate_tax_rate(self.selected_year) * 100:.0f} % tuloksesta     {eur(t['income_tax_estimate'])}"
                f"   (tulos {eur(t['profit']).strip()})[/dim]"
            )
        self.query_one("#home-taxes", Static).update("\n".join(lines))

    def _payroll_tax_lines(self, entries) -> list[str]:
        """Palkkojen verot: erillisilmoitus 5. ja maksu 12. päivä (payroll_taxes)."""
        import datetime as _dt

        import payroll_taxes
        import vero_sync

        try:
            items = payroll_taxes.load(int(self.selected_year))
        except (OSError, ValueError):
            return []
        payroll_taxes.mark_paid(items, entries, vero_status=vero_sync.load_status())
        self._payroll_months = items
        rows = payroll_taxes.status_lines(items, _dt.date.today())
        if not rows:
            return []
        out = ["", "[b]Palkkojen verot[/b]"]
        for colour, text in rows:
            out.append(f"  [{colour}]{escape(text)}[/{colour}]")
        return out

    def _shareholder_guard_lines(self) -> list[str]:
        """Ennenaikainen varojenjako ja vuodenvaihteen osakaslaina (shareholder_guard)."""
        import sqlite3

        import shareholder_guard
        from paths import db_path as get_db_path

        try:
            with open(os.path.join(dir_path, "rebuild_config.json"), encoding="utf-8") as f:
                config = json.load(f) or {}
        except (OSError, ValueError):
            config = {}
        try:
            with sqlite3.connect(get_db_path()) as conn:
                rows = shareholder_guard.db_rows(conn, self.selected_year)
        except sqlite3.Error:
            return []
        found = shareholder_guard.warnings(rows, self.selected_year, config)
        if not found:
            return []
        return ["", "[b yellow]Osakkaan nostot[/b yellow]"] + [f"  [yellow]{escape(w)}[/yellow]" for w in found]

    def _vero_api_lines(self, eur) -> list[str]:
        """OmaVeron tila Vero API:sta (viimeksi haettu), tai tyhjä."""
        import vero_sync
        from enable_banking_wise import age_colour, relative_age

        st = vero_sync.load_status()
        if not st or str(st.get("year")) != str(self.selected_year):
            return []
        age = vero_sync.status_age_seconds(st)
        raw_due = st.get("due_on_forecast") if "due_on_forecast" in st else st.get("total_debt")
        unused = Decimal(str(st.get("unused_payments") or 0))
        overdue = max(Decimal(str(raw_due or 0)) - unused, Decimal(0))
        missing = Decimal(str(st.get("missing") or 0))
        head = f"[{'red' if overdue > 0 else 'green'}]{eur(overdue).strip()}[/]"
        colour = age_colour(age)
        fetched = f"haettu {relative_age(age)}"
        # age_colour palauttaa 1-24 h ikäiselle "" -> "[]...[/]" kaataisi koko Etusivun.
        fetched = f"[{colour}]{fetched}[/{colour}]" if colour else fetched
        out = [
            "",
            f"OmaVero (API) {fetched}: erääntynyt {head}"
            + (f", käyttämättä {eur(unused).strip()}" if unused else ""),
        ]
        for u in st.get("upcoming") or []:
            out.append(f"  erä {escape(u.get('due') or '?')}  {escape(u.get('tax_type') or '')}  "
                       f"{eur(Decimal(str(u.get('amount') or 0))).strip()}")
        if abs(missing) > 1:
            out.append(
                f"  [red]Verotilin veloituksia kirjaamatta {eur(missing).strip()}[/red] "
                "[dim](python vero_sync.py)[/dim]"
            )
        else:
            out.append("  [dim]verotilin veloitukset kirjattu[/dim]")
        return out

    def _tax_payment_hint_lines(self, eur) -> list[str]:
        """Avoin veronmaksun Wise-luonnos tai seuraava nettomaksettava erä [v]."""
        import vero_payment
        import wise_drafts

        try:
            _, reference = vero_payment.load_config_account(dir_path)
            pending = vero_payment.pending_draft(wise_drafts.load().get("drafts"), reference)
        except ValueError:
            pending = None
        if pending:
            try:
                amt = eur(Decimal(str(pending.get("amount") or 0))).strip()
            except Exception:  # noqa: BLE001
                amt = f"{pending.get('amount') or '?'} €"
            return [f"  [cyan]Maksuluonnos {escape(amt)} Verohallinnolle odottaa Wisessä  \\[v][/cyan]"]

        p = self._build_tax_payment_plan()
        if p is None:
            return []
        has_payroll_only = all(i.source == "palkka" for i in p.items) and p.unused_credit == 0
        if has_payroll_only:
            return []
        note = f" (hyvitys −{eur(p.unused_credit).strip()} huomioitu)" if p.unused_credit > 0 else ""
        return [
            (
                f"  [yellow]Maksettava OmaVeroon {p.due_date:%d.%m.%Y} mennessä: "
                f"{eur(p.amount).strip()}{escape(note)}  \\[v][/yellow]"
            )
        ]

    def _update_home_cards(self, ov: dict, purchases: list, sales: list, wise_txs: list) -> None:
        """Etusivun tunnuslukukortit."""

        def eur(value) -> str:
            return f"{value:,.2f} €".replace(",", "\u202f").replace(".", ",")

        def next_due(items) -> str:
            dues = [x["due_date"] for x in items if x.get("due_date")]
            return f"erä {min(dues):%d.%m.}" if dues else ""

        def card(selector: str, big: str, small: str) -> None:
            self.query_one(selector, Static).update(f"[b $accent]{big}[/]\n[dim]{small}[/dim]")

        forecast = getattr(self, "_cash_forecast", None)
        if forecast is not None:
            below = forecast.first_below(Decimal(0))
            state = (
                f"[red]vaje {below.day:%d.%m.}[/red]" if below
                else f"ennuste OK, alin {eur(forecast.lowest)}"
            )
            card("#home-card-cash", eur(forecast.start_balance), f"Pääkirja: {eur(ov['ledger_balance_1910'])}\n{state}")
        else:
            card("#home-card-cash", eur(ov["ledger_balance_1910"]), "pääkirjan saldo")

        late = ov["overdue_purchase_count"]
        open_items = [p for p in purchases if not p.get("scheduled")]
        if ov["unpaid_purchase_count"]:
            big = eur(ov["unpaid_purchase_total"])
            small = f"{ov['unpaid_purchase_count']} laskua · " + (
                f"[red]{late} myöhässä[/red]" if late else next_due(open_items)
            )
        else:
            big, small = "[green]0 €[/green]", "ei maksettavaa"
        if ov.get("scheduled_missing_count"):
            small += f" · [red]{ov['scheduled_missing_count']} ei näy tilillä[/red]"
        scheduled = [p for p in purchases if p.get("status") == "AJASTETTU"]
        if scheduled:
            first = min(p["scheduled"] for p in scheduled)
            small += (
                f"\n{len(scheduled)} ajastettu {eur(ov['scheduled_purchase_total'])} · {first:%d.%m.}"
            )
        card("#home-card-payables", big, small)

        late = ov["overdue_sales_count"]
        if ov["unpaid_sales_count"]:
            big = eur(ov["unpaid_sales_total"])
            small = f"{ov['unpaid_sales_count']} laskua · " + (
                f"[red]{late} myöhässä[/red]" if late else next_due(sales)
            )
        else:
            big, small = "0 €", "ei avoimia laskuja"
        card("#home-card-receivables", big, small)

        from enable_banking_wise import age_colour, relative_age, seconds_since_sync

        days = [getattr(t, "date", None) for t in wise_txs or []]
        days = [d for d in days if d is not None]
        latest = f"tapahtumat {max(days):%d.%m.}" if days else "ei tapahtumia"
        try:
            from enable_banking_auth import days_left, list_sessions

            left = [days_left(sess) for _, sess in list_sessions()]
            consent = f"suostumus {min(left)} vrk" if left else "ei valtuutusta"
            if left and min(left) <= 14:
                consent = f"[yellow]{consent}[/yellow]"
        except (OSError, ValueError):
            consent = "suostumus ?"
        since = seconds_since_sync()
        colour = age_colour(since)
        fetched = f"haettu {relative_age(since)}"
        big = f"[{colour}]{fetched}[/{colour}]" if colour else fetched
        if getattr(self, "_sync_running", False):
            big = "haetaan…"
        card("#home-card-statements", big, f"{latest} · {consent}\nw hakee nyt")

    def _mark_home_invoice_paid(self, table_id: str, items_attr: str, label_key: str) -> None:
        """Kuittaa Etusivun valitun laskun maksetuksi (maksetut_laskut.json)."""
        from dashboard import PAID_MARKS_FILE, set_paid_mark

        items = getattr(self, items_attr, [])
        table = self.query_one(table_id, DataTable)
        row = table.cursor_row
        if not items or row is None or row < 0 or row >= len(items):
            self.notify("Valitse ensin lasku.", severity="warning")
            return
        item = items[row]
        try:
            set_paid_mark(item["source_dir"], item["kind"], item["file"])
        except (OSError, ValueError, TypeError) as exc:
            self.notify(f"Merkintä epäonnistui: {exc}", severity="error")
            return
        self.notify(
            f"Merkitty maksetuksi: {item[label_key]} {item['invoice_number']} "
            f"(perutaan poistamalla rivi tiedostosta {PAID_MARKS_FILE})"
        )
        args = getattr(self, "_home_refresh_args", None)
        if args:
            self.refresh_home_dashboard(*args)

    @on(Button.Pressed, "#btn-mark-purchase-paid")
    def on_mark_purchase_paid(self) -> None:
        self._mark_home_invoice_paid(
            "#home_unpaid_purchases_table", "_home_unpaid_purchases", "supplier"
        )

    @on(Button.Pressed, "#btn-mark-sale-paid")
    def on_mark_sale_paid(self) -> None:
        self._mark_home_invoice_paid(
            "#home_unpaid_sales_table", "_home_unpaid_sales", "buyer"
        )

    @on(Button.Pressed, "#btn-copy-payment")
    def on_copy_payment(self) -> None:
        items = getattr(self, "_home_unpaid_purchases", [])
        table = self.query_one("#home_unpaid_purchases_table", DataTable)
        if not items or table.cursor_row is None or table.cursor_row < 0 or table.cursor_row >= len(items):
            self.notify("Valitse ensin maksettava lasku.", severity="warning")
            return
        item = items[table.cursor_row]
        if item.get("amount_missing"):
            self.notify(
                f"Summa puuttuu laskulta ({item['supplier']}) — maksutietoja ei kopioitu.",
                severity="warning",
            )
            return
        currency = item.get("currency") or "EUR"
        amt_fi = f"{item['amount']:.2f}".replace(".", ",")
        text = (
            f"Saaja: {item['supplier']}\n"
            f"IBAN: {item['iban']}\n"
            f"Viite: {item['reference']}\n"
            f"Summa: {amt_fi} {currency}"
        )
        self.copy_to_clipboard(text)
        self.notify(f"Maksutiedot kopioitu: {item['supplier']} ({amt_fi} {currency})")

    def fetch_maventa_invoices(self, manual: bool = True) -> None:
        """Saapuneet verkkolaskut Maventasta.

        manual=False on käynnistyksen ja w-haun taustanouto: se ei
        ilmoittele, ellei uusia laskuja tai virheitä löydy.
        """
        if manual:
            self.notify("Haetaan saapuneita verkkolaskuja Maventasta...")
        self._fetch_maventa_worker(self.selected_year, manual)

    @work(thread=True, exclusive=True, group="maventa-fetch")
    def _fetch_maventa_worker(self, fallback_year: str, manual: bool = True) -> None:
        try:
            summary = fetch_maventa_invoices_for_root(dir_path, fallback_year=fallback_year)
        except MaventaFetchError as exc:
            self.call_from_thread(
                self.notify,
                f"Verkkolaskujen haku epäonnistui: {escape(str(exc))}",
                severity="error" if manual else "warning",
                timeout=10,
            )
            return

        archived = summary["archived"]
        skipped = summary["skipped"]
        errors = summary["errors"]
        already = f" ({skipped} oli jo arkistoitu)" if skipped else ""
        if errors:
            self.call_from_thread(
                self.notify,
                f"Haettu {archived} verkkolaskua{already}; {len(errors)} virhettä: "
                f"{escape(errors[0])}",
                severity="warning",
                timeout=10,
            )
        elif manual or archived:
            self.call_from_thread(
                self.notify,
                f"Haettu {archived} uutta verkkolaskua Maventasta{already}.",
                title="Verkkolaskut haettu",
                timeout=8,
            )
        self.call_from_thread(self.refresh_receipts)
        if archived:
            self.call_from_thread(self._refresh_after_new_einvoices)

    def create_scheduled_wise_drafts(self) -> None:
        """Ajastetut Wise-luonnokset, joiden päivä on tullut (wise_schedule)."""
        import datetime as _dt

        import wise_schedule

        items = wise_schedule.due_items(getattr(self, "_home_unpaid_all", None) or [], _dt.date.today())
        if items:
            self._create_scheduled_wise_worker(items)

    @work(thread=True, exclusive=True, group="wise-scheduled")
    def _create_scheduled_wise_worker(self, items: list) -> None:
        import datetime as _dt

        import wise_schedule

        results = wise_schedule.create_due(items, _dt.date.today())
        for r in results:
            self.call_from_thread(
                self.notify, wise_schedule.message(r),
                title="Maksa Wisessä",
                severity="error" if r.get("error") else "warning" if r.get("late") else "information",
                timeout=20,
            )
        if any(r.get("transfer_id") for r in results):
            self.call_from_thread(self._refresh_after_new_einvoices)

    def _refresh_after_new_einvoices(self) -> None:
        """Uudet verkkolaskut Ostolaskuihin ja Etusivun kassaennusteeseen."""
        args = getattr(self, "_home_refresh_args", None)
        if not args:
            return
        year_dir, wise_txs, _ = args
        self.refresh_purchase_invoices(year_dir, wise_txs)
        self.refresh_home_dashboard(*args)

    @on(Button.Pressed, "#btn-skip-receipt")
    def on_skip_receipt_pressed(self) -> None:
        self.action_skip_receipt()

    def action_copy_sales_invoice(self) -> None:
        if _active_tab_of(self) != "sales_invoices_tab":
            return
        self.copy_selected_sales_invoice()

    def action_skip_receipt(self) -> None:
        """Merkitsee valitun kuitin ohitetuksi, tai palauttaa sen listalle.

        Ohitus on ihmisen päätös siitä, ettei tiedostosta tule tositetta -
        maksuilmoitus, mainos, kaksoiskappale. Ilman sitä lista ei koskaan
        lyhene, koska suurin osa kansiosta ei ole kirjattavaa.
        """
        import receipt_ledger

        if _active_tab_of(self) != "receipts_tab":
            return

        table = self.query_one("#receipts_table", DataTable)
        if table.cursor_row is None or not table.row_count:
            return
        path = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        entry = getattr(self, "receipt_entries", {}).get(path)
        if entry is None:
            return

        try:
            if entry["skipped"]:
                receipt_ledger.unmark_skipped(path)
                self.notify(f"{entry['name']} palautettu kirjattavaksi.")
            else:
                receipt_ledger.mark_skipped(path)
                self.notify(f"{entry['name']} merkitty ohitetuksi.")
        except OSError as exc:
            self.notify(f"Ohituslistaa ei voitu kirjoittaa: {exc}", severity="error")
            return

        self.refresh_receipts()

    @on(Button.Pressed, "#btn-new-expense-claim")
    def action_new_expense_claim(self) -> None:
        cfg = {}
        try:
            with open(os.path.join(dir_path, "rebuild_config.json"), encoding="utf-8") as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            pass
        if not isinstance(cfg, dict):
            cfg = {}
        owner = ((cfg.get("shareholders") or [{}])[0]).get("name") or ""
        self.push_screen(
            ExpenseClaimModal(claimant=owner, company=cfg.get("company_name") or ""),
            self.on_expense_claim,
        )

    def on_expense_claim(self, claim) -> None:
        if claim is None:
            return
        import expense_claim as ec
        from paths import receipt_inbox

        inbox = receipt_inbox(self.selected_year)
        try:
            os.makedirs(inbox, exist_ok=True)
            path = ec.build_pdf(ec.target_path(inbox, claim), claim)
        except (OSError, ValueError) as exc:
            self.notify(f"Kululaskua ei voitu tehdä: {escape(str(exc))}", severity="error")
            return
        self.notify(f"Kululasku tallennettu: {os.path.basename(path)}")
        self.refresh_receipts()
        self.show_receipt_modal(path, ec.to_invoice(claim, path), expense_account=claim.account)

    @on(DataTable.RowSelected, "#receipts_table")
    def on_receipt_selected(self, event: DataTable.RowSelected) -> None:
        path = event.row_key.value
        if not path:
            return
        self.notify("Luetaan kuittia; kuvamuotoinen vie toistakymmentä sekuntia.")
        self.open_receipt(path)

    @work(thread=True, exclusive=True, group="receipt-open")
    def open_receipt(self, path: str) -> None:
        """Kuitti luetaan avattaessa uudelleen, nyt OCR sallittuna."""
        import expense_claim
        from pdf_parser import parse_pdf_invoice

        claim = expense_claim.read_back(path)
        if claim is not None:
            invoice, account = claim
            self.call_from_thread(self.show_receipt_modal, path, invoice, account)
            return
        try:
            if path.lower().endswith(".xml"):
                invoice = _parse_finvoice_file(path)
            else:
                invoice = parse_pdf_invoice(path)
        except (OSError, ValueError, PSException, PdfminerException, PdfiumError) as exc:
            self.call_from_thread(
                self.notify, f"Kuittia ei voitu lukea: {escape(str(exc))}", severity="error"
            )
            return
        self.call_from_thread(self.show_receipt_modal, path, invoice)

    def show_receipt_modal(self, path: str, invoice, expense_account: str = "") -> None:
        config_path = os.path.join(dir_path, "rebuild_config.json")
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            if not isinstance(config, dict):
                raise TypeError("Asetustiedoston pitää olla JSON-objekti.")
        except (OSError, ValueError, TypeError) as exc:
            self.notify(f"Asetuksia ei voitu lukea: {escape(str(exc))}", severity="error")
            return

        # Kannassa olevat tositenumerot mukaan, koska jälleenrakennus generoi
        # omansa eivätkä ne näy päiväkirjassa lainkaan.
        taken = [tosite for tosite, _rows in getattr(self, "browser_vouchers", [])]

        self.push_screen(
            BookReceiptModal(
                path, invoice, config, self.selected_year, self.journal_path(),
                self.chart, taken, expense_account=expense_account,
            ),
            self.on_receipt_booked,
        )

    def on_receipt_booked(self, result) -> None:
        if not result:
            return
        message = f"Kirjattu tositteelle {result['tosite']}."
        if result.get("archived"):
            message += f" Kuitti arkistoitu: {os.path.basename(result['archived'])}."
        if result.get("moved"):
            message += " Alkuperäinen siirretty saapuneista kansioon kirjatut/."
        message += " Aja jälleenrakennus (r), niin tosite näkyy raporteilla."
        self.notify(message, timeout=12)
        self.refresh_receipts()

    def generate_profit_loss_statement(self) -> Any:
        from datetime import datetime

        from rich.table import Table

        # Groups definition
        group_names = [
            "LIIKEVAIHTO",
            "MATERIAALIT JA PALVELUT",
            "HENKILÖSTÖKULUT",
            "LIIKETOIMINNAN MUUT KULUT",
            "RAHOITUSTUOTOT",
            "TILINPÄÄTÖSSIIRROT",
            "TULOVEROT",
        ]

        # Monthly accumulators: dict of group -> array of 13 floats (index 1 to 12)
        groups_monthly = {g: [0.0] * 13 for g in group_names}
        accounts_monthly = collections.defaultdict(lambda: [0.0] * 13)

        for tili_num, rows in self.account_rows.items():
            if not tili_num.isdigit():
                continue
            num = int(tili_num)
            if num < 3000:
                continue

            for r in rows:
                pvm_str = r.get("Pvm", "")
                month = 0
                for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y"):
                    try:
                        dt = datetime.strptime(pvm_str, fmt)
                        month = dt.month
                        break
                    except ValueError:
                        pass
                if month == 0:
                    continue

                deb_str = r.get("Debet €", "").replace(",", ".").replace(" ", "")
                kred_str = r.get("Kredit €", "").replace(",", ".").replace(" ", "")
                deb_val = float(deb_str) if deb_str else 0.0
                kred_val = float(kred_str) if kred_str else 0.0

                netto = deb_val - kred_val

                # Determine value according to normal sign of group
                if 3000 <= num < 4000:
                    val = -netto
                    groups_monthly["LIIKEVAIHTO"][month] += val
                    accounts_monthly[tili_num][month] += val
                elif 4000 <= num < 5000:
                    val = netto
                    groups_monthly["MATERIAALIT JA PALVELUT"][month] += val
                    accounts_monthly[tili_num][month] += val
                elif 5000 <= num < 7000:
                    val = netto
                    groups_monthly["HENKILÖSTÖKULUT"][month] += val
                    accounts_monthly[tili_num][month] += val
                elif 7000 <= num < 9000:
                    val = netto
                    groups_monthly["LIIKETOIMINNAN MUUT KULUT"][month] += val
                    accounts_monthly[tili_num][month] += val
                elif 9000 <= num < 9700:
                    val = -netto
                    groups_monthly["RAHOITUSTUOTOT"][month] += val
                    accounts_monthly[tili_num][month] += val
                elif 9700 <= num < 9900:
                    # Tilinpäätössiirrot: kulu positiivisena kuten reports.py:ssä
                    val = netto
                    groups_monthly["TILINPÄÄTÖSSIIRROT"][month] += val
                    accounts_monthly[tili_num][month] += val
                elif num >= 9900:
                    val = netto
                    groups_monthly["TULOVEROT"][month] += val
                    accounts_monthly[tili_num][month] += val

        # Create Rich Table
        table = Table(
            title=f"Kuukausittainen tuloslaskelma {self.selected_year}", show_lines=True
        )
        table.add_column("Tili / Ryhmä", style="cyan", no_wrap=True)
        # Add columns for months 1 to 12
        month_names = [
            "Tammi",
            "Helmi",
            "Maalis",
            "Huhti",
            "Touko",
            "Kesä",
            "Heinä",
            "Elo",
            "Syys",
            "Loka",
            "Marras",
            "Joulu",
        ]
        for m_name in month_names:
            table.add_column(m_name, justify="right")
        table.add_column("Yhteensä", justify="right", style="bold green")

        def format_row_values(monthly_vals):
            row = []
            total = 0.0
            for m in range(1, 13):
                val = monthly_vals[m]
                row.append(f"{val:.2f}" if abs(val) > 0.009 else "-")
                total += val
            row.append(f"{total:.2f}")
            return row, total

        # 1. Liikevaihto
        liikevaihto_row, _liikevaihto_tot = format_row_values(
            groups_monthly["LIIKEVAIHTO"]
        )
        table.add_row("[bold green]LIIKEVAIHTO YHTEENSÄ[/bold green]", *liikevaihto_row)
        for acc in sorted(accounts_monthly.keys()):
            if acc.startswith("3"):
                acc_name = self.chart.get(acc, "Tuntematon tili")
                row_vals, _ = format_row_values(accounts_monthly[acc])
                table.add_row(f"  {acc} {acc_name}", *row_vals)

        # 2. Materiaalit ja palvelut
        mat_row, _mat_tot = format_row_values(groups_monthly["MATERIAALIT JA PALVELUT"])
        table.add_row("[bold yellow]MATERIAALIT JA PALVELUT[/bold yellow]", *mat_row)
        for acc in sorted(accounts_monthly.keys()):
            if acc.startswith("4"):
                acc_name = self.chart.get(acc, "Tuntematon tili")
                row_vals, _ = format_row_values(accounts_monthly[acc])
                table.add_row(f"  {acc} {acc_name}", *row_vals)

        # 3. Henkilöstökulut
        pers_row, _pers_tot = format_row_values(groups_monthly["HENKILÖSTÖKULUT"])
        table.add_row("[bold blue]HENKILÖSTÖKULUT[/bold blue]", *pers_row)
        for acc in sorted(accounts_monthly.keys()):
            if acc.startswith(("5", "6")):
                acc_name = self.chart.get(acc, "Tuntematon tili")
                row_vals, _ = format_row_values(accounts_monthly[acc])
                table.add_row(f"  {acc} {acc_name}", *row_vals)

        # 4. Liiketoiminnan muut kulut
        other_row, _other_tot = format_row_values(
            groups_monthly["LIIKETOIMINNAN MUUT KULUT"]
        )
        table.add_row("[bold red]LIIKETOIMINNAN MUUT KULUT[/bold red]", *other_row)
        for acc in sorted(accounts_monthly.keys()):
            if acc.startswith(("7", "8")):
                acc_name = self.chart.get(acc, "Tuntematon tili")
                row_vals, _ = format_row_values(accounts_monthly[acc])
                table.add_row(f"  {acc} {acc_name}", *row_vals)

        # Liikevoitto
        liikevoitto_monthly = [0.0] * 13
        for m in range(1, 13):
            liikevoitto_monthly[m] = (
                groups_monthly["LIIKEVAIHTO"][m]
                - groups_monthly["MATERIAALIT JA PALVELUT"][m]
                - groups_monthly["HENKILÖSTÖKULUT"][m]
                - groups_monthly["LIIKETOIMINNAN MUUT KULUT"][m]
            )
        liikevoitto_row, _liikevoitto_tot = format_row_values(liikevoitto_monthly)
        table.add_row(
            "[bold magenta]LIIKEVOITTO (EBIT)[/bold magenta]", *liikevoitto_row
        )

        # 5. Rahoitustuotot
        fin_row, _fin_tot = format_row_values(groups_monthly["RAHOITUSTUOTOT"])
        table.add_row("[bold cyan]RAHOITUSTUOTOT JA -KULUT[/bold cyan]", *fin_row)
        for acc in sorted(accounts_monthly.keys()):
            if acc.isdigit() and 9000 <= int(acc) < 9700:
                acc_name = self.chart.get(acc, "Tuntematon tili")
                row_vals, _ = format_row_values(accounts_monthly[acc])
                table.add_row(f"  {acc} {acc_name}", *row_vals)

        # 6. Tilinpäätössiirrot (9700-9899) ja 7. Tuloverot (9900-)
        for group_key, label, lo, hi in (
            ("TILINPÄÄTÖSSIIRROT", "TILINPÄÄTÖSSIIRROT", 9700, 9900),
            ("TULOVEROT", "TULOVEROT", 9900, 10**9),
        ):
            group_row, group_total = format_row_values(groups_monthly[group_key])
            accs = [
                a for a in sorted(accounts_monthly.keys())
                if a.isdigit() and lo <= int(a) < hi
            ]
            if accs or abs(group_total) > 0.009:
                table.add_row(f"[bold cyan]{label}[/bold cyan]", *group_row)
                for acc in accs:
                    acc_name = self.chart.get(acc, "Tuntematon tili")
                    row_vals, _ = format_row_values(accounts_monthly[acc])
                    table.add_row(f"  {acc} {acc_name}", *row_vals)

        # Tilikauden tulos
        tulos_monthly = [0.0] * 13
        for m in range(1, 13):
            tulos_monthly[m] = (
                liikevoitto_monthly[m]
                + groups_monthly["RAHOITUSTUOTOT"][m]
                - groups_monthly["TILINPÄÄTÖSSIIRROT"][m]
                - groups_monthly["TULOVEROT"][m]
            )
        tulos_row, _tulos_tot = format_row_values(tulos_monthly)
        table.add_row("[bold green]TILIKAUDEN TULOS[/bold green]", *tulos_row)

        comp_csv_path = os.path.join(
            dir_path, self.selected_year, "raportit", "tuloslaskelma_cleaned.csv"
        )
        if os.path.exists(comp_csv_path):
            from rich.console import Group
            from rich.text import Text

            comp_table = Table(
                title="Tuloslaskelman vertailu edellisiin kausiin (prosentuaalinen muutos %)",
                show_lines=True,
            )
            with open(comp_csv_path, "r", encoding="utf-8") as f:
                reader = csv.reader(f, delimiter=";")
                header_row = next(reader, None)
                if header_row and len(header_row) >= 4:
                    comp_table.add_column(header_row[0], style="cyan", no_wrap=True)
                    comp_table.add_column(
                        header_row[1], justify="right", style="bold green"
                    )
                    comp_table.add_column(
                        header_row[2], justify="right", style="bold yellow"
                    )
                    comp_table.add_column(
                        header_row[3], justify="right", style="bold blue"
                    )

                    for parts in reader:
                        if not parts or not any(parts):
                            continue
                        if len(parts) >= 4:
                            label = parts[0]
                            c1, c2, c3 = parts[1], parts[2], parts[3]
                            if (
                                label.isupper()
                                or "LIIKEVOITTO" in label
                                or "TULOS" in label
                            ):
                                comp_table.add_row(
                                    f"[bold]{label}[/bold]",
                                    f"[bold]{c1}[/bold]",
                                    f"[bold]{c2}[/bold]",
                                    f"[bold]{c3}[/bold]",
                                )
                            else:
                                comp_table.add_row(label, c1, c2, c3)
            return Group(comp_table, Text(""), table)

        return table


    def generate_balance_sheet(self) -> str:
        assets_sum = collections.defaultdict(float)
        liabilities_sum = collections.defaultdict(float)

        # Laske tilikauden tulos lennosta (3xxx - 9xxx tulot ja kulut)
        net_profit = 0.0

        for tili_num, rows in self.account_rows.items():
            if not tili_num.isdigit():
                continue
            num = int(tili_num)

            deb_sum = 0.0
            kred_sum = 0.0
            for r in rows:
                deb_str = r.get("Debet €", "").replace(",", ".").replace(" ", "")
                kred_str = r.get("Kredit €", "").replace(",", ".").replace(" ", "")
                try:
                    deb_sum += float(deb_str) if deb_str else 0.0
                except ValueError:
                    pass
                try:
                    kred_sum += float(kred_str) if kred_str else 0.0
                except ValueError:
                    pass

            if num >= 3000:
                net_profit += kred_sum - deb_sum
            elif 1000 <= num < 2000:
                assets_sum[tili_num] += deb_sum - kred_sum
            elif 2000 <= num < 3000:
                liabilities_sum[tili_num] += kred_sum - deb_sum

        lines = ["[bold]TASE 31.12.[/bold]\n"]
        lines.append("[bold cyan]VASTAAVAA (ASSETS)[/]")

        total_assets = 0.0
        for a, val in sorted(assets_sum.items()):
            if abs(val) > 0.01:
                name = self.chart.get(a, "")
                lines.append(f"  {a} {name}: {val:.2f} €")
                total_assets += val

        lines.append(f"[bold cyan]YHTEENSÄ VASTAAVAA: {total_assets:.2f} €[/]")
        lines.append("")

        lines.append("[bold magenta]VASTATTAVAA (EQUITY & LIABILITIES)[/bold magenta]")
        total_liab = 0.0
        for a, val in sorted(liabilities_sum.items()):
            if abs(val) > 0.01:
                name = self.chart.get(a, "")
                lines.append(f"  {a} {name}: {val:.2f} €")
                total_liab += val

        lines.append(f"  2371 Tilikauden voitto/tappio: {net_profit:.2f} €")
        total_liab += net_profit

        lines.append(
            f"[bold magenta]YHTEENSÄ VASTATTAVAA: {total_liab:.2f} €[/bold magenta]"
        )
        lines.append("")

        balance_ok = abs(total_assets - total_liab) < 0.01
        status = (
            "[bold green]✓ TASE TÄSMÄÄ![/bold green]"
            if balance_ok
            else f"[bold red]✗ TASE EI TÄSMÄÄ! Erotus: {total_assets - total_liab:.2f} €[/bold red]"
        )
        lines.append(f"Tila: {status}")

        return "\n".join(lines)

    def generate_budget_comparison(self) -> Any:
        import json

        from rich.table import Table
        from rich.text import Text

        from budget import calculate_budget_comparison

        config_path = os.path.join(dir_path, "rebuild_config.json")
        budget_config = None
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                if not isinstance(config, dict):
                    raise TypeError("Asetustiedoston pitää olla JSON-objekti.")
                if "budget" in config:
                    budget_config = config["budget"]
                    if not isinstance(budget_config, dict):
                        raise TypeError("Budjetin pitää olla JSON-objekti.")
            except (OSError, ValueError, TypeError) as exc:
                return Text(f"Budjettivertailua ei voitu muodostaa: {exc}", style="red")
        if budget_config is None:
            budget_config = {
                "LIIKEVAIHTO": 3000.0,
                "MATERIAALIT JA PALVELUT": 500.0,
                "HENKILÖSTÖKULUT": 1000.0,
                "LIIKETOIMINNAN MUUT KULUT": 800.0,
            }

        flat_rows = []
        for tosite, rows in self.browser_vouchers:
            flat_rows.extend(rows)

        results = calculate_budget_comparison(flat_rows, budget_config)

        table = Table(title=f"Budjettivertailu {self.selected_year}", show_lines=True)
        table.add_column("Kuukausi", style="cyan", no_wrap=True)
        table.add_column("Kategoria", style="magenta")
        table.add_column("Toteutunut", justify="right")
        table.add_column("Budjetti", justify="right")
        table.add_column("Ero", justify="right")
        table.add_column("Ero %", justify="right")

        last_month = None
        for r in results:
            month_col = r["Kuukausi"] if r["Kuukausi"] != last_month else ""
            last_month = r["Kuukausi"]

            cat = r["Kategoria"]
            act = r["Toteutunut"]
            bud = r["Budjetti"]
            ero = r["Ero"]
            ero_pct = r["Ero %"]

            if cat == "LIIKEVAIHTO":
                if ero >= 0:
                    ero_str = f"[green]+{ero:.2f}[/green]"
                    pct_str = f"[green]+{ero_pct:.2f}%[/green]"
                else:
                    ero_str = f"[red]{ero:.2f}[/red]"
                    pct_str = f"[red]{ero_pct:.2f}%[/red]"
            else:
                if ero <= 0:
                    ero_str = f"[green]{ero:.2f}[/green]"
                    pct_str = f"[green]{ero_pct:.2f}%[/green]"
                else:
                    ero_str = f"[red]+{ero:.2f}[/red]"
                    pct_str = f"[red]+{ero_pct:.2f}%[/red]"

            table.add_row(month_col, cat, f"{act:.2f}", f"{bud:.2f}", ero_str, pct_str)

        return table


if __name__ == "__main__":
    app = BookkeepingApp()
    app.run()
