"""Tilikaudet, jotka eivät ole kalenterivuosia.

Koodi oletti, että tilikausi on kalenterivuosi ja että sen nimi on sen
vuosiluku. Esimerkki Oy:n ensimmäinen tilikausi alkoi 12.2.2025, ja se oli
financial_statement.py:ssä yhtenä kovakoodattuna if-haarana - poikkeus oli
siis jo olemassa, se ei vain ollut minkään muun koodin tiedossa.

Kirjanpitolain 1:4 § sallii ensimmäisen tilikauden olla jopa kahdeksantoista
kuukautta, mikä on Suomessa tavallista loppuvuodesta perustetuilla
yrityksillä.
"""

import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import fiscal_year as fy

D = datetime.date

# Tilikausi, joka ei ala vuodenvaihteesta: 1.4. - 31.3.
APRIL = [
    fy.FiscalPeriod("2024", D(2024, 4, 1), D(2025, 3, 31)),
    fy.FiscalPeriod("2025", D(2025, 4, 1), D(2026, 3, 31)),
]

# Pitkä ensimmäinen tilikausi: 18 kuukautta, laillinen maksimi.
LONG_FIRST = [
    fy.FiscalPeriod("2024", D(2023, 7, 1), D(2024, 12, 31)),
    fy.FiscalPeriod("2025", D(2025, 1, 1), D(2025, 12, 31)),
]


def test_unconfigured_years_stay_calendar_years():
    """Määrittelemätön menneisyys käyttäytyy kuten ennenkin."""
    assert fy.period_for_date(D(2019, 6, 1), []) == fy.calendar_period(2019)
    assert fy.label_for_date(D(2019, 6, 1), []) == "2019"
    assert fy.period_for_label("2019", []) == fy.calendar_period(2019)


def test_a_date_lands_in_its_fiscal_year_not_its_calendar_year():
    """15.3.2025 kuuluu tilikaudelle, joka alkoi 1.4.2024."""
    assert fy.label_for_date(D(2025, 3, 15), APRIL) == "2024"
    assert fy.label_for_date(D(2025, 4, 1), APRIL) == "2025"
    # Rajapäivät kuuluvat itse kaudelle.
    assert fy.label_for_date(D(2024, 4, 1), APRIL) == "2024"
    assert fy.label_for_date(D(2025, 3, 31), APRIL) == "2024"


def test_retention_counts_from_the_year_the_period_ended_not_its_name():
    """Tämä on se virhe, joka hävittäisi aineiston vuotta liian aikaisin.

    Tilikausi "2024" päättyy 31.3.2025, joten kuuden vuoden säilytysaika
    lasketaan vuodesta 2025: viimeinen päivä on 31.12.2031, ei 31.12.2030.
    """
    assert fy.retention_deadline("2024", 6, APRIL) == D(2031, 12, 31)
    # Nimestä laskettuna tulos olisi ollut vuotta aikaisempi.
    assert fy.retention_deadline("2024", 6, APRIL) != D(2030, 12, 31)
    # Kirjanpitokirjat kymmenen vuotta samasta vuodesta.
    assert fy.retention_deadline("2024", 10, APRIL) == D(2035, 12, 31)


def test_retention_for_a_calendar_year_is_unchanged():
    """Kalenterivuosilla laskenta ei saa muuttua."""
    assert fy.retention_deadline("2025", 6, []) == D(2031, 12, 31)
    assert fy.retention_deadline("2025", 10, []) == D(2035, 12, 31)


def test_an_eighteen_month_first_period_is_legal():
    """KPL 1:4 §: enintään kahdeksantoista kuukautta."""
    assert LONG_FIRST[0].months == 18
    assert fy.validate(LONG_FIRST) == []
    assert fy.label_for_date(D(2023, 8, 15), LONG_FIRST) == "2024"
    assert fy.label_for_date(D(2024, 11, 30), LONG_FIRST) == "2024"


def test_a_nineteen_month_period_is_rejected():
    too_long = [fy.FiscalPeriod("2024", D(2023, 7, 1), D(2025, 1, 31))]
    problems = fy.validate(too_long)
    assert len(problems) == 1
    assert "18" in problems[0] and "KPL 1:4" in problems[0]


def test_overlapping_periods_are_caught():
    overlapping = [
        fy.FiscalPeriod("2024", D(2024, 1, 1), D(2024, 12, 31)),
        fy.FiscalPeriod("2025", D(2024, 12, 1), D(2025, 12, 31)),
    ]
    assert any("päällekkäin" in p for p in fy.validate(overlapping))


def test_a_gap_between_periods_is_reported():
    """Aukko on laillisesti mahdoton, käytännössä unohtunut tilikausi."""
    gapped = [
        fy.FiscalPeriod("2024", D(2024, 1, 1), D(2024, 12, 31)),
        fy.FiscalPeriod("2026", D(2026, 1, 1), D(2026, 12, 31)),
    ]
    assert any("aukko" in p for p in fy.validate(gapped))


def test_consecutive_periods_are_not_a_gap():
    assert fy.validate(APRIL) == []
    assert fy.validate(LONG_FIRST) == []


def test_a_period_ending_before_it_starts_is_caught():
    backwards = [fy.FiscalPeriod("2024", D(2024, 12, 31), D(2024, 1, 1))]
    assert any("ennen alkuaan" in p for p in fy.validate(backwards))


def test_duplicate_labels_are_caught():
    """Nimi on myös hakemiston nimi, joten kaksoiskappale olisi kohtalokas."""
    dupes = [
        fy.FiscalPeriod("2025", D(2024, 1, 1), D(2024, 12, 31)),
        fy.FiscalPeriod("2025", D(2025, 1, 1), D(2025, 12, 31)),
    ]
    assert any("esiintyy 2 kertaa" in p for p in fy.validate(dupes))


def test_dates_outside_every_known_period_are_distinguishable():
    """"Ei kuulu mihinkään tunnettuun tilikauteen" on eri asia kuin
    "kuuluu kalenterivuoteen" - se on yleensä merkki väärästä päiväyksestä."""
    assert fy.find_period(D(2030, 1, 1), APRIL) is None
    # Anteliaampi rajapinta antaa silti vastauksen.
    assert fy.period_for_date(D(2030, 1, 1), APRIL) == fy.calendar_period(2030)


def test_config_parsing_and_ordering():
    config = {
        "tilikaudet": [
            {"nimi": "2026", "alkaa": "2026-01-01", "paattyy": "2026-12-31"},
            {"nimi": "2025", "alkaa": "2025-02-12", "paattyy": "2025-12-31"},
        ]
    }
    periods = fy.periods_from_config(config)
    assert [p.label for p in periods] == ["2025", "2026"]
    assert periods[0].start == D(2025, 2, 12)


def test_a_missing_config_key_is_not_an_error():
    assert fy.periods_from_config({}) == []
    assert fy.periods_from_config(None) == []


def test_a_broken_period_entry_is_named():
    """Virheilmoituksesta pitää nähdä mikä tilikausi on rikki."""
    with pytest.raises(ValueError) as excinfo:
        fy.periods_from_config({"tilikaudet": [{"nimi": "x", "alkaa": "ei-paiva"}]})
    assert "ei-paiva" in str(excinfo.value)


def test_the_first_period_has_no_predecessor():
    """Ensimmäisellä tilikaudella ei ole avaavia saldoja.

    rebuild_accounting.py:ssä tämä oli ehtona year != "2025", eli tämän
    yrityksen perustamisvuosi oli kirjoitettu koodiin. Kenelle tahansa
    muulle se tarkoitti, että ensimmäiseltäkin tilikaudelta etsittiin
    edellistä - eikä sitä löytynyt.
    """
    assert fy.is_first_period("2024", APRIL)
    assert not fy.is_first_period("2025", APRIL)
    assert fy.previous_period("2024", APRIL) is None
    assert fy.previous_period("2025", APRIL).label == "2024"


def test_the_previous_period_comes_from_dates_not_from_the_name():
    """Nimestä vähentäminen toimii vain peräkkäisillä vuosiluvuilla.

    Pitkälle ensimmäiselle tilikaudelle annetaan luontevasti nimi kuten
    "2023-2024", jolloin int(nimi) - 1 ei tarkoita mitään.
    """
    named = [
        fy.FiscalPeriod("2023-2024", D(2023, 7, 1), D(2024, 12, 31)),
        fy.FiscalPeriod("2025", D(2025, 1, 1), D(2025, 12, 31)),
    ]
    assert fy.previous_period("2025", named).label == "2023-2024"
    assert fy.previous_period("2023-2024", named) is None


def test_an_undefined_year_has_no_previous_period_from_the_definition():
    """Määrittelemättömälle vuodelle ei keksitä edeltäjää.

    rebuild_accounting palaa tässä tapauksessa vanhaan arvaukseen year - 1,
    mutta se on kutsujan päätös, ei tämän moduulin.
    """
    assert fy.previous_period("2030", APRIL) is None
    assert not fy.is_defined("2030", APRIL)
    assert fy.is_defined("2024", APRIL)


def test_no_periods_configured_means_no_opinion():
    """Tyhjä määrittely ei saa väittää mitään ensimmäisyydestä."""
    assert fy.previous_period("2025", []) is None
    assert not fy.is_first_period("2025", [])
    assert not fy.is_defined("2025", [])


def test_periods_are_hashable():
    """__eq__ ilman __hash__ tekisi tilikaudesta hajautuskelvottoman.

    Virhe ilmenisi vasta käyttöpaikassa, kun tilikausi pannaan joukkoon tai
    sanakirjan avaimeksi.
    """
    a = fy.FiscalPeriod("2025", D(2025, 1, 1), D(2025, 12, 31))
    b = fy.FiscalPeriod("2025", D(2025, 1, 1), D(2025, 12, 31))
    assert len({a, b}) == 1
    assert {a: "x"}[b] == "x"


def test_an_undefined_non_numeric_label_says_what_is_wrong():
    """Pitkälle ensimmäiselle tilikaudelle annetaan luontevasti nimi kuten
    "2023-2024". Jos se puuttuu konfiguraatiosta, virheen pitää kertoa se."""
    with pytest.raises(ValueError) as excinfo:
        fy.period_for_label("2023-2024", [])
    message = str(excinfo.value)
    assert "2023-2024" in message
    assert fy.CONFIG_KEY in message


def test_format_period_matches_the_finnish_convention():
    assert fy.format_period("2024", APRIL) == "01.04.2024 - 31.03.2025"
    assert fy.format_period("2019", []) == "01.01.2019 - 31.12.2019"


def test_the_real_configuration_is_valid():
    """Tämän kirjanpidon omat tilikaudet."""
    periods = fy.load_periods()
    assert fy.validate(periods) == []
    labels = {p.label for p in periods}
    assert {"2025", "2026"} <= labels

    # Ensimmäinen tilikausi alkoi yrityksen perustamisesta, ei vuodenvaihteesta.
    first = fy.period_for_label("2025", periods)
    assert first.start == D(2025, 2, 12)
    assert first.end == D(2025, 12, 31)
    assert first.months == 11
