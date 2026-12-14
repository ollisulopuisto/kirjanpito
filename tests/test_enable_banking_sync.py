"""Tapahtumien nouto kaikilta tileiltä ja sen vertaaminen tiliotteeseen.

Kysymys, johon tämä vastaa: mitkä Wisen CSV-tiliotteen sarakkeista PSD2-
aineisto oikeasti täyttää. Vastaus on mitattava eikä arvattava, koska
vertailukohta on olemassa - ladatut tiliotteet samoilta jaksoilta.
"""

import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import enable_banking_sync as sync

# Tilien muoto on Enable Bankingin oikeasta vastauksesta: IBAN on
# account_idin sisällä, ja jarin nimi on detailsissa namen ollessa tyhjä.
ACCOUNTS = [
    {"uid": "acc-eur", "currency": "EUR", "name": "Esimerkki Oy",
     "details": "EUR", "cash_account_type": "CACC",
     "account_id": {"iban": "BE79905000012333", "other": None}},
    {"uid": "acc-alv", "currency": "EUR", "name": "", "details": "ALV",
     "cash_account_type": "SVGS",
     "account_id": {"iban": None, "other": None}},
    {"uid": "acc-usd", "currency": "USD", "name": "Esimerkki Oy",
     "details": "USD", "cash_account_type": "CACC",
     "account_id": {"iban": None,
                    "other": {"identification": "644089757410091",
                              "scheme_name": "BBAN"}}},
]

TX = {
    "entry_reference": "TX-1",
    "booking_date": "2026-03-04",
    "transaction_amount": {"amount": "44.30", "currency": "EUR"},
    "credit_debit_indicator": "DBIT",
    "remittance_information": ["Hsl Mobiili HSL"],
}


class FakeClient:
    """Tallentaa mitä tilejä kysyttiin, palauttaa saman tapahtuman."""

    def __init__(self, per_account=None):
        self.asked = []
        self.per_account = per_account or {}

    def get_transactions(self, account_uid, date_from=None, date_to=None):
        self.asked.append(account_uid)
        return self.per_account.get(account_uid, [TX])


# -- tilien nimeäminen ------------------------------------------------------


def test_a_jar_is_named_by_its_details_because_its_name_is_empty():
    """Wisen jar tulee tyhjällä namella; "ALV" on detailsissa.

    Nimikentästä luettuna raportti näyttäisi jarin UIDina, ja juuri ALV-jar
    on se tili, jota kirjanpidossa seurataan omanaan.
    """
    assert sync.account_label(ACCOUNTS[1]) == "ALV"


def test_an_account_without_a_name_falls_back_to_the_iban_tail():
    """IBAN on account_idin sisällä, ei tilin juuressa."""
    nameless = {**ACCOUNTS[0], "name": "", "details": ""}
    assert sync.account_label(nameless).endswith("2333")


def test_the_bban_serves_when_there_is_no_iban():
    nameless = {**ACCOUNTS[2], "name": "", "details": ""}
    assert sync.account_label(nameless).endswith("0091")


def test_an_account_with_neither_still_gets_a_label():
    assert sync.account_label({"uid": "acc-x"})


# -- nouto ------------------------------------------------------------------


def test_every_account_is_fetched_including_the_jars():
    """Jarit ovat oikeaa rahaa. Yksikään tili ei saa jäädä kysymättä."""
    client = FakeClient()

    sync.fetch_all(client, ACCOUNTS, date(2026, 1, 1), date(2026, 9, 20))

    assert client.asked == ["acc-eur", "acc-alv", "acc-usd"]


def test_rows_come_back_in_the_statement_shape():
    client = FakeClient()
    result = sync.fetch_all(client, ACCOUNTS[:1], date(2026, 1, 1), date(2026, 9, 20))
    row = result[0]["rows"][0]
    assert row["Date"] == "04-03-2026"
    assert row["Amount"] == "-44.30"


def test_an_account_with_no_transactions_is_still_reported():
    """Tyhjä jar ei saa kadota raportista: tyhjyys on sekin tulos."""
    client = FakeClient({"acc-alv": []})
    result = sync.fetch_all(client, ACCOUNTS, date(2026, 1, 1), date(2026, 9, 20))
    alv = next(r for r in result if r["account"]["uid"] == "acc-alv")
    assert alv["rows"] == []


# -- sarakekattavuus --------------------------------------------------------


def test_coverage_counts_only_the_columns_that_arrive_filled():
    """Tyhjä sarake on tyhjä, vaikka avain olisi olemassa.

    to_statement_row palauttaa Total feesin aina, arvonaan tyhjä merkkijono,
    koska palkkiolle ei ole vastinetta PSD2-aineistossa. Jos kattavuus
    laskettaisiin avaimista, palkkio näyttäisi saapuvan.
    """
    rows = [
        {"Date": "04-03-2026", "Amount": "-44.30", "Payment Reference": "",
         "Total fees": ""},
        {"Date": "05-03-2026", "Amount": "-10.00", "Payment Reference": "KL16",
         "Total fees": ""},
    ]

    got = sync.coverage(rows)

    assert got["Date"] == 2
    assert got["Payment Reference"] == 1
    assert got["Total fees"] == 0


def test_coverage_of_nothing_is_empty_not_an_error():
    assert sync.coverage([]) == {}


def test_missing_columns_are_named():
    """Raportin pitää kertoa mitä EI tule, ei vain mitä tulee."""
    rows = [{"Date": "04-03-2026", "Amount": "-44.30", "Total fees": ""}]
    assert "Total fees" in sync.missing_columns(rows)
    assert "Date" not in sync.missing_columns(rows)


# -- raportin muoto ---------------------------------------------------------


def test_the_comparison_is_printed_line_by_line(tmp_path):
    """describe palauttaa monirivisen merkkijonon, ei rivilistaa.

    Ilman splitlinesia raportti kävisi sen merkki kerrallaan ja tulostaisi
    yhden kirjaimen riville - vertailu oli lukukelvoton oikeassa ajossa.
    """
    csv_path = tmp_path / "statement_1_EUR_2026-01-01_2026-08-10.csv"
    csv_path.write_text(
        "TransferWise ID,Date,Amount,Currency,Description\n"
        "X-1,04-03-2026,-44.30,EUR,Testi\n",
        encoding="utf-8",
    )
    results = sync.fetch_all(FakeClient(), ACCOUNTS[:1],
                             date(2026, 1, 1), date(2026, 9, 20))

    lines = []
    sync.report(results, directory=str(tmp_path), out=lines.append)

    assert any("rajapinnasta" in line for line in lines), f"vertailu puuttuu: {lines}"
    assert not any(len(line.strip()) == 1 for line in lines), \
        "raportti tulostui merkki kerrallaan"


# -- tiliotteen kohdistus ---------------------------------------------------


def test_a_jar_is_not_compared_to_the_main_accounts_statement(tmp_path):
    """Valuutta ei tunnista tiliä: EUR-tilejä on päätili ja jarit.

    Pelkkä valuuttahaku antoi jarille päätilin tiliotteen ja raportoi 179
    puuttuvaa tapahtumaa, joita ei ole olemassa. Väärä hälytys vie tunteja
    etsimään aukkoa, jota ei ole.
    """
    csv_path = tmp_path / "statement_100000002_EUR_2026-01-01_2026-08-10.csv"
    csv_path.write_text(
        "TransferWise ID,Date,Amount,Currency,Description\n"
        "X-1,04-03-2026,-44.30,EUR,Testi\n",
        encoding="utf-8",
    )
    # Päätilillä on tiliotteen tapahtuma, jarilla oma erilainen.
    jar_tx = {**TX, "booking_date": "2026-05-09",
              "transaction_amount": {"amount": "300.00", "currency": "EUR"}}
    client = FakeClient({"acc-alv": [jar_tx]})
    results = sync.fetch_all(client, ACCOUNTS[:2],
                             date(2026, 1, 1), date(2026, 9, 20))

    assigned = sync.assign_statements(results, str(tmp_path))

    assert assigned == {0: str(csv_path)}, \
        "tiliote kuuluu päätilille, ei jarille"


def test_a_jar_with_no_statement_says_so_instead_of_comparing(tmp_path):
    csv_path = tmp_path / "statement_100000002_EUR_2026-01-01_2026-08-10.csv"
    csv_path.write_text(
        "TransferWise ID,Date,Amount,Currency,Description\n"
        "X-1,04-03-2026,-44.30,EUR,Testi\n",
        encoding="utf-8",
    )
    jar_tx = {**TX, "booking_date": "2026-05-09",
              "transaction_amount": {"amount": "300.00", "currency": "EUR"}}
    client = FakeClient({"acc-alv": [jar_tx]})
    results = sync.fetch_all(client, ACCOUNTS[:2],
                             date(2026, 1, 1), date(2026, 9, 20))

    lines = []
    sync.report(results, directory=str(tmp_path), out=lines.append)

    jar_at = next(i for i, line in enumerate(lines) if line.strip().startswith("ALV"))
    assert any("ei ladattua tiliotetta" in line for line in lines[jar_at:])
    assert not any("puuttuu" in line for line in lines[jar_at:])


# -- useampi pankki ----------------------------------------------------------


def _setup_multi_bank(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    import config
    import enable_banking_auth as auth
    import enable_banking_client

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    valid_until = (datetime.now(UTC) + timedelta(days=60)).isoformat()
    auth.save_session(
        {
            "session_id": "sess-wise",
            "valid_until": valid_until,
            "accounts": [{"uid": "wise-eur", "currency": "EUR", "name": "Wise Main"}],
        },
        bank="wise",
    )
    auth.save_session(
        {
            "session_id": "sess-holvi",
            "valid_until": valid_until,
            "accounts": [{"uid": "holvi-eur", "currency": "EUR", "name": "Holvi Main"}],
        },
        bank="holvi",
    )

    fetched_uids = []

    class FakeSyncClient:
        def __init__(self, app_id, key_pem):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_transactions(self, uid, date_from, date_to):
            fetched_uids.append(uid)
            return []

    monkeypatch.setattr(
        config,
        "enable_banking_settings",
        lambda: {"application_id": "app-1", "private_key_pem": "pem"},
    )
    monkeypatch.setattr(enable_banking_client, "EnableBankingClient", FakeSyncClient)
    return fetched_uids


def test_main_fetches_only_requested_bank_when_bank_flag_given(tmp_path, monkeypatch):
    fetched_uids = _setup_multi_bank(tmp_path, monkeypatch)
    rc = sync.main(["--bank", "holvi", "--no-compare"])
    assert rc == 0
    assert fetched_uids == ["holvi-eur"]


def test_main_fetches_all_configured_banks_when_bank_omitted(tmp_path, monkeypatch):
    fetched_uids = _setup_multi_bank(tmp_path, monkeypatch)
    rc = sync.main(["--no-compare"])
    assert rc == 0
    assert set(fetched_uids) == {"wise-eur", "holvi-eur"}


def test_statements_without_bank_compares_only_wise(tmp_path, monkeypatch, capsys):
    _setup_multi_bank(tmp_path, monkeypatch)
    compared_dirs = []
    orig_report = sync.report

    def spy_report(results, directory=None, out=print):
        compared_dirs.append(directory)
        return orig_report(results, directory=directory, out=out)

    monkeypatch.setattr(sync, "report", spy_report)
    stmt_dir = tmp_path / "stmts"
    stmt_dir.mkdir()
    rc = sync.main(["--statements", str(stmt_dir)])
    assert rc == 0
    assert compared_dirs == [str(stmt_dir), None]


def test_expired_secondary_bank_warns_and_still_syncs_valid_bank(
    tmp_path, monkeypatch, capsys
):
    from datetime import UTC, datetime, timedelta

    import enable_banking_auth as auth

    fetched_uids = _setup_multi_bank(tmp_path, monkeypatch)
    expired = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    auth.save_session(
        {"session_id": "sess-holvi", "valid_until": expired, "accounts": [{"uid": "holvi-eur"}]},
        bank="holvi",
    )
    rc = sync.main(["--no-compare"])
    assert rc == 1
    assert fetched_uids == ["wise-eur"]
    assert "Holvi" in capsys.readouterr().err


def test_api_error_on_one_bank_does_not_discard_other_bank(tmp_path, monkeypatch, capsys):
    import enable_banking_client

    _setup_multi_bank(tmp_path, monkeypatch)

    class PartialFailClient:
        def __init__(self, app_id, key_pem):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_transactions(self, uid, date_from, date_to):
            if uid == "holvi-eur":
                raise enable_banking_client.EnableBankingError("holvi down")
            return []

    monkeypatch.setattr(enable_banking_client, "EnableBankingClient", PartialFailClient)
    rc = sync.main(["--no-compare"])
    assert rc == 1
    captured = capsys.readouterr()
    assert "Wise Main" in captured.out
    assert "holvi down" in captured.err
