"""Saldojen automaattinen seuranta.

Tiliotetta ei saa rajapinnasta suomalaisella yritystilillä (ks. wise_watch),
mutta saldot saa ilman vahvaa tunnistautumista. Tämä moduuli tekee niistä
aikasarjan: mitä tilillä oli ja milloin.
"""

import os
import sqlite3
import sys
from datetime import UTC, datetime
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import wise_balances

BALANCES = [
    {"id": 900, "currency": "EUR", "type": "STANDARD", "name": None,
     "amount": {"value": 266.59, "currency": "EUR"}},
    {"id": 901, "currency": "EUR", "type": "SAVINGS", "name": "ALV",
     "amount": {"value": 212.36, "currency": "EUR"}},
    {"id": 902, "currency": "USD", "type": "STANDARD", "name": None,
     "amount": {"value": 0.0, "currency": "USD"}},
]

T1 = datetime(2026, 9, 20, 9, 0, tzinfo=UTC)
T2 = datetime(2026, 9, 21, 9, 0, tzinfo=UTC)
T3 = datetime(2026, 9, 22, 9, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "accounting.db")


def test_jars_are_included_and_named():
    """ALV-jar on oikeaa rahaa. types=STANDARD jättää sen pois."""
    rows = wise_balances.snapshot_rows(BALANCES, T1)
    jar = next(r for r in rows if r["balance_id"] == 901)
    assert jar["name"] == "ALV"
    assert jar["balance_type"] == "SAVINGS"
    assert jar["amount"] == Decimal("212.36")


def test_amounts_stay_exact(db):
    """Sentin murto-osa ei saa kadota liukuluvun kautta."""
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    latest = {r["balance_id"]: r["amount"] for r in wise_balances.latest(db)}
    assert latest[900] == Decimal("266.59")
    assert isinstance(latest[900], Decimal)


def test_unchanged_balance_is_not_stored_twice(db):
    """Sovellus käynnistyy monta kertaa päivässä; rivi vain muutoksesta."""
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    written = wise_balances.save_snapshot(BALANCES, db, fetched_at=T2)
    assert written == 0
    assert len(wise_balances.history(db, balance_id=900)) == 1


def test_changed_balance_adds_a_row(db):
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    moved = [dict(b) for b in BALANCES]
    moved[0]["amount"] = {"value": 300.00, "currency": "EUR"}
    written = wise_balances.save_snapshot(moved, db, fetched_at=T2)
    assert written == 1
    hist = wise_balances.history(db, balance_id=900)
    assert [r["amount"] for r in hist] == [Decimal("266.59"), Decimal("300.00")]


def test_latest_gives_one_row_per_balance(db):
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    moved = [dict(b) for b in BALANCES]
    moved[0]["amount"] = {"value": 300.00, "currency": "EUR"}
    wise_balances.save_snapshot(moved, db, fetched_at=T2)
    latest = wise_balances.latest(db)
    assert len(latest) == 3
    assert {r["balance_id"]: r["amount"] for r in latest}[900] == Decimal("300.00")


def test_latest_reports_when_the_balance_was_last_seen(db):
    """Käyttöliittymä näyttää saldon iän: vanha luku ei saa näyttää tuoreelta."""
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T3)
    row = next(r for r in wise_balances.latest(db) if r["balance_id"] == 900)
    assert row["changed_at"] == T1.isoformat()
    assert row["seen_at"] == T3.isoformat()


def test_malformed_balances_are_skipped_not_guessed():
    rows = wise_balances.snapshot_rows(
        [{"id": None}, {"id": 900}, "roska", BALANCES[0]], T1
    )
    assert [r["balance_id"] for r in rows] == [900]


def test_total_in_eur_ignores_other_currencies(db):
    """USD-saldoa ei muunneta tässä: kurssi kuuluu exchange.py:hyn."""
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    assert wise_balances.total(db, "EUR") == Decimal("478.95")


def test_schema_is_created_on_demand(db):
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    with sqlite3.connect(db) as conn:
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "wise_balances" in names


# -- käyttöliittymän rivi ---------------------------------------------------


def test_summary_shows_eur_total_and_freshness(db):
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    line = wise_balances.summary(db, now=T1)
    assert "478.95" in line
    assert "tänään" in line


def test_summary_dates_a_stale_reading(db):
    """Vanha luku ei saa näyttää tuoreelta: päivä näkyviin."""
    wise_balances.save_snapshot(BALANCES, db, fetched_at=T1)
    line = wise_balances.summary(db, now=datetime(2026, 10, 1, tzinfo=UTC))
    assert "2026-09-20" in line
    assert "tänään" not in line


def test_summary_says_so_when_nothing_is_stored(db):
    assert "ei saldotietoa" in wise_balances.summary(db)


def test_refresh_never_raises_when_credentials_are_missing(db, monkeypatch):
    """Käynnistys ei saa kaatua siihen, ettei tunnusta ole asetettu."""
    import config

    def boom(*a, **kw):
        raise config.MissingCredential("WISE_API_TOKEN puuttuu.")

    monkeypatch.setattr(config, "wise_settings", boom)
    ok, message = wise_balances.refresh(db)
    assert ok is False
    assert "WISE_API_TOKEN" in message


def test_refresh_never_raises_when_the_network_is_down(db, monkeypatch):
    import config
    import wise_client

    monkeypatch.setattr(config, "wise_settings",
                        lambda load=True: {"token": "t", "profile_id": 1,
                                           "private_key_path": None})

    class Failing:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        profile_id = 1

        def get_all_balances(self):
            raise wise_client.WiseError("Yhteysvirhe")

    monkeypatch.setattr(wise_client, "WiseClient", Failing)
    ok, message = wise_balances.refresh(db)
    assert ok is False
    assert "Yhteysvirhe" in message


def test_refresh_stores_what_it_fetched(db, monkeypatch):
    import config
    import wise_client

    monkeypatch.setattr(config, "wise_settings",
                        lambda load=True: {"token": "t", "profile_id": 1,
                                           "private_key_path": None})

    class Fake:
        profile_id = 1

        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_all_balances(self):
            return BALANCES

    monkeypatch.setattr(wise_client, "WiseClient", Fake)
    ok, _ = wise_balances.refresh(db, now=T1)
    assert ok is True
    assert wise_balances.total(db, "EUR") == Decimal("478.95")


def test_the_app_does_not_fetch_balances_during_tests():
    """Käyttöliittymän testi ei saa soittaa Wiseen.

    on_mount noutaa saldot taustasäikeessä. Ilman tätä vahtia jokainen
    app-testi tekisi verkkokutsun, mikä hidastaa ja tekee testeistä
    satunnaisesti kaatuvia - niin kävi test_checks_tab.py:lle.
    """
    import app

    assert app.wise_autofetch_default() is False
