"""Muistutus tiliotteiden noutamisesta.

Wise ei anna hakea tiliotteita rajapinnasta suomalaisella yritystilillä,
joten ne ladataan käsin. Tämä laskee vain, kannattaako nyt käydä
lataamassa.

Aktiviteettisyötettä ei jäsennetä kirjanpidoksi: summat ovat muotoiltuja
merkkijonoja ilman suuntaa. Väärä laskenta voi korkeintaan kehottaa
lataamaan turhaan - se ei voi turmella kirjanpitoa.
"""

import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import wise_watch

D = datetime.date


def act(day, kind="TRANSFER"):
    return {"type": kind, "createdOn": f"{day}T12:00:00.000Z"}


class StubClient:
    """Palauttaa sivut järjestyksessä, uusin ensin."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    def get_activities(self, profile_id=None, **params):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return page


def statements(tmp_path, year, names, sub="tiliotteet"):
    directory = tmp_path / str(year) / sub
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).write_text("x", encoding="utf-8")
    return str(tmp_path)


# --- viimeisin ladattu päivä ------------------------------------------


def test_the_latest_date_comes_from_the_filenames(tmp_path):
    root = statements(tmp_path, 2026, [
        "statement_100000004_EUR_2026-01-01_2026-07-20.csv",
        "statement_100000004_EUR_2026-07-13_2026-08-03.csv",
    ])
    assert wise_watch.last_exported_date(root, 2026) == D(2026, 8, 3)


def test_both_filename_shapes_are_read(tmp_path):
    """Kansiossa on kahta nimeämistapaa."""
    root = statements(tmp_path, 2026, [
        "statement_2026-07-13_2026-08-03_csv",
        "statement_100000002_EUR_2026-01-01_2026-07-20.csv",
    ])
    assert wise_watch.last_exported_date(root, 2026) == D(2026, 8, 3)


def test_the_archive_subdirectory_is_searched(tmp_path):
    root = statements(tmp_path, 2026,
                      ["statement_x_2026-08-03.csv"],
                      sub=os.path.join("tiliotteet", "arkisto"))
    assert wise_watch.last_exported_date(root, 2026) == D(2026, 8, 3)


def test_no_statements_at_all(tmp_path):
    assert wise_watch.last_exported_date(str(tmp_path), 2026) is None


def test_a_year_with_no_statements_says_so(tmp_path):
    result = wise_watch.check(StubClient([{}]), "1", str(tmp_path), 2026)
    assert result["count"] is None
    assert "ei löydy yhtään ladattua tiliotetta" in result["message"]


# --- uusien tapahtumien laskenta --------------------------------------


def test_only_activities_after_the_cutoff_are_counted():
    client = StubClient([{"activities": [
        act("2026-08-05"), act("2026-08-04"),
        act("2026-08-03"),   # rajapäivä itse ei ole uusi
        act("2026-08-01"),
    ], "cursor": None}])
    found = wise_watch.activities_since(client, "1", D(2026, 8, 3))
    assert len(found) == 2


def test_paging_stops_at_the_first_old_activity():
    """Aktiviteetit tulevat uusin ensin, joten vanhan jälkeen ei tule uusia."""
    pages = [
        {"activities": [act("2026-08-05"), act("2026-08-04")], "cursor": "c1"},
        {"activities": [act("2026-08-02"), act("2026-08-01")], "cursor": "c2"},
        {"activities": [act("2026-07-01")], "cursor": None},
    ]
    client = StubClient(pages)
    found = wise_watch.activities_since(client, "1", D(2026, 8, 3))
    assert len(found) == 2
    assert client.calls == 2, "kolmatta sivua ei olisi pitänyt hakea"


def test_paging_is_bounded():
    """Loputon sivutus ei saa jäädä pyörimään."""
    endless = {"activities": [act("2026-08-05")], "cursor": "aina"}
    client = StubClient([endless])
    wise_watch.activities_since(client, "1", D(2026, 1, 1), max_pages=3)
    assert client.calls == 3


def test_unparseable_dates_are_skipped_not_counted():
    client = StubClient([{"activities": [
        {"type": "X", "createdOn": "ei-paiva"},
        act("2026-08-05"),
    ], "cursor": None}])
    found = wise_watch.activities_since(client, "1", D(2026, 8, 3))
    assert len(found) == 1


# --- viesti -----------------------------------------------------------


def test_nothing_new_says_there_is_no_reason_to_download(tmp_path):
    root = statements(tmp_path, 2026, ["statement_x_2026-08-03.csv"])
    client = StubClient([{"activities": [act("2026-08-01")], "cursor": None}])
    result = wise_watch.check(client, "1", root, 2026, today=D(2026, 8, 6))

    assert result["count"] == 0
    assert "Ei uusia tapahtumia" in result["message"]
    assert "03.08.2026" in result["message"]
    assert "3 vrk" in result["message"]


def test_new_activities_are_reported_by_type(tmp_path):
    root = statements(tmp_path, 2026, ["statement_x_2026-08-03.csv"])
    client = StubClient([{"activities": [
        act("2026-08-05", "TRANSFER"),
        act("2026-08-05", "CARD_TRANSACTION"),
        act("2026-08-04", "CARD_TRANSACTION"),
        act("2026-08-01", "TRANSFER"),
    ], "cursor": None}])
    result = wise_watch.check(client, "1", root, 2026, today=D(2026, 8, 6))

    assert result["count"] == 3
    assert result["by_type"] == {"TRANSFER": 1, "CARD_TRANSACTION": 2}
    assert result["newest"] == D(2026, 8, 5)
    assert "3 uutta tapahtumaa" in result["message"]
    assert "CARD_TRANSACTION 2" in result["message"]


def test_the_summary_of_an_empty_list_is_empty():
    assert wise_watch.summarise([]) == {"count": 0, "by_type": {}, "newest": None}


def test_cancelled_and_pending_activities_do_not_trigger_a_nudge():
    """Peruttu siirto ei päädy tiliotteelle.

    Ilman tätä testitilaukseksi luotu ja peruttu siirto kehotti lataamaan
    tiliotteet, joilla ei ollut mitään uutta.
    """
    client = StubClient([{"activities": [
        dict(act("2026-08-05"), status="CANCELLED"),
        dict(act("2026-08-05"), status="REQUIRES_ATTENTION"),
        dict(act("2026-08-04"), status="COMPLETED"),
    ], "cursor": None}])
    found = wise_watch.activities_since(client, "1", D(2026, 8, 3))
    assert len(found) == 1
    assert found[0]["status"] == "COMPLETED"


def test_an_activity_without_a_status_still_counts():
    """Tuntematon tila ei saa hiljaa kadottaa tapahtumaa."""
    client = StubClient([{"activities": [act("2026-08-05")], "cursor": None}])
    assert len(wise_watch.activities_since(client, "1", D(2026, 8, 3))) == 1


def test_a_closed_fiscal_year_is_not_nagged_forever(tmp_path):
    """Päättyneen kauden jälkeiset tapahtumat kuuluvat seuraavalle kaudelle.

    Ilman ylärajaa tilikauden 2025 tarkistus laski mukaan koko vuoden 2026
    liikenteen - 171 tapahtumaa - ja kehotti lataamaan tiliotteita kaudelle,
    joka on jo suljettu.
    """
    client = StubClient([{"activities": [
        act("2026-08-05"), act("2026-01-15"),
        act("2025-12-30"),
    ], "cursor": None}])
    found = wise_watch.activities_since(
        client, "1", D(2025, 12, 1), until=D(2025, 12, 31)
    )
    assert len(found) == 1
    assert wise_watch._activity_date(found[0]) == D(2025, 12, 30)


HEADER = ("TransferWise ID,Date,Date Time,Amount,Currency,Description,"
          "Payment Reference,Running Balance\n")


def csv_statement(directory, name, dates):
    """Tiliote, jossa on annetut tapahtumapäivät (DD-MM-YYYY)."""
    directory.mkdir(parents=True, exist_ok=True)
    rows = "".join(
        f"TX{i},{d},{d} 12:00:00,10.00,EUR,Testi,,100.00\n"
        for i, d in enumerate(dates)
    )
    (directory / name).write_text(HEADER + rows, encoding="utf-8")


def test_the_date_comes_from_the_statement_contents(tmp_path):
    """Sisältö on totuus, nimi vain lupaus.

    Nimi voi luvata jakson, jolla ei ole yhtään tapahtumaa.
    """
    csv_statement(tmp_path / "2026" / "tiliotteet",
                  "statement_1_EUR_2026-01-01_2026-08-31.csv",
                  ["20-07-2026", "03-08-2026"])
    assert wise_watch.last_exported_date(str(tmp_path), 2026) == D(2026, 8, 3)


def test_an_empty_statement_falls_back_to_its_filename(tmp_path):
    """Valuutalle, jolla ei ole liikettä, jää pelkkä otsikkorivi.

    Nimi on silloin ainoa tieto siitä, että jakso on haettu.
    """
    directory = tmp_path / "2026" / "tiliotteet"
    directory.mkdir(parents=True)
    (directory / "statement_1_SEK_2026-01-01_2026-08-03.csv").write_text(
        HEADER, encoding="utf-8")
    assert wise_watch.last_exported_date(str(tmp_path), 2026) == D(2026, 8, 3)


def test_statements_are_found_in_nested_directories(tmp_path):
    """Purettu vientipaketti tekee oman alihakemistonsa.

    Kiinteä lista hakemistoja jätti uusimmat huomaamatta.
    """
    nested = tmp_path / "2026" / "tiliotteet" / "ajantasaiset"
    csv_statement(nested, "statement_1_EUR_2026-01-01_2026-08-03.csv",
                  ["03-08-2026"])
    deeper = tmp_path / "2026" / "tiliotteet" / "arkisto" / "statement_2026_csv"
    csv_statement(deeper, "statement_1_EUR_2026-01-01_2026-07-20.csv",
                  ["20-07-2026"])

    assert len(wise_watch.statement_files(str(tmp_path), 2026)) == 2
    assert wise_watch.last_exported_date(str(tmp_path), 2026) == D(2026, 8, 3)


def test_the_row_date_format_is_not_confused_with_the_filename_format(tmp_path):
    """Rivillä 03-08-2026 on 3. elokuuta, ei 8. maaliskuuta."""
    csv_statement(tmp_path / "2026" / "tiliotteet",
                  "statement_1_EUR_2026-01-01_2026-01-01.csv", ["03-08-2026"])
    assert wise_watch.last_exported_date(str(tmp_path), 2026) == D(2026, 8, 3)


def test_an_unreadable_statement_does_not_crash_the_check(tmp_path):
    directory = tmp_path / "2026" / "tiliotteet"
    directory.mkdir(parents=True)
    (directory / "statement_1_EUR_2026-08-03.csv").write_bytes(b"\xff\xfe not csv")
    assert wise_watch.last_exported_date(str(tmp_path), 2026) == D(2026, 8, 3)
