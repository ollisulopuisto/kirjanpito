"""Avaavien saldojen päättely tilikausien perusteella.

rebuild_accounting.py päätteli edellisen tilikauden kahdella oletuksella,
jotka pitivät paikkansa vain tässä kirjanpidossa: että ensimmäinen tilikausi
on 2025 ja että edellinen on aina nimi miinus yksi.

Seuraus ei ollut vain väärä otsikko. Kun edellistä pääkirjaa ei löytynyt,
koodi kutsui main():ia sille - ja se taas omalle edeltäjälleen. Ehto
year != "2025" pysäytti ketjun vuoteen 2025; sitä aiemmin alkaneella
yrityksellä ei ollut mitään, mikä olisi pysäyttänyt sen.

Nämä testit kiinnittävät päättelyn ilman koko rakennuksen ajamista.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import datetime

import fiscal_year as fy

D = datetime.date

# Yritys, jonka tilikausi on 1.4. - 31.3. ja joka aloitti 2027.
APRIL_STARTER = [
    fy.FiscalPeriod("2027", D(2027, 4, 1), D(2028, 3, 31)),
    fy.FiscalPeriod("2028", D(2028, 4, 1), D(2029, 3, 31)),
]


def resolve_previous(year, periods, root_dirs=(), tmp_path=None):
    """Kutsuu rebuild_accountingin omaa päättelyä, ei kopiota siitä.

    Tämä testi toisti aluksi logiikan omana toteutuksenaan, jolloin se olisi
    voinut jäädä vihreäksi vaikka oikea koodi muuttuisi. Tilikaudet menevät
    parametrina sisään, joten mitään ei tarvitse paikata moduulitasolla -
    paikkaus vuotaisi muihin testeihin.

    Tilikausihakemistot luodaan levylle, koska ehto on niiden olemassaolo.
    """
    from rebuild_accounting import resolve_previous_period

    root = str(tmp_path) if tmp_path is not None else os.path.join(os.sep, "ei-ole")
    if tmp_path is not None:
        for name in root_dirs:
            os.makedirs(os.path.join(root, name), exist_ok=True)

    return resolve_previous_period(year, root, periods)


def test_a_company_whose_first_year_is_not_2025_has_no_opening_balances():
    prev, build = resolve_previous("2027", APRIL_STARTER)
    assert prev is None
    assert not build


def test_the_second_period_opens_from_the_first(tmp_path):
    prev, build = resolve_previous("2028", APRIL_STARTER, {"2027"}, tmp_path)
    assert prev == "2027"
    assert build


def test_opening_balances_are_dated_the_first_day_of_the_period():
    """Ei vuodenvaihde vaan tilikauden alku."""
    period = fy.period_for_label("2028", APRIL_STARTER)
    assert period.start.strftime("%d.%m.%Y") == "01.04.2028"


def test_a_missing_previous_directory_does_not_trigger_a_rebuild(tmp_path):
    """Tämä on se ehto, joka esti loputtoman rekursion.

    Ilman sitä puuttuva hakemisto johti main():n kutsuun edelliselle
    vuodelle, joka teki saman omalle edeltäjälleen.
    """
    prev, build = resolve_previous("2028", APRIL_STARTER, set(), tmp_path)
    assert prev == "2027"
    assert not build, "puuttuvaa tilikautta ei saa lähteä rakentamaan"


def test_an_unconfigured_installation_keeps_the_old_guess(tmp_path):
    """Ilman tilikausimäärittelyä käytös säilyy ennallaan."""
    prev, build = resolve_previous("2027", [], {"2026"}, tmp_path)
    assert prev == "2026"
    assert build


def test_this_bookkeeping_still_behaves_as_before(tmp_path):
    """2025 on ensimmäinen, 2026 avautuu siitä - kuten kovakoodattunakin."""
    periods = fy.load_periods()
    assert resolve_previous("2025", periods, tmp_path=tmp_path)[0] is None
    assert resolve_previous("2026", periods, {"2025"}, tmp_path) == ("2025", True)
    assert fy.period_for_label("2026", periods).start.strftime("%d.%m.%Y") == "01.01.2026"
