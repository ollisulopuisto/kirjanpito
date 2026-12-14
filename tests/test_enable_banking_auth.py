"""Valtuutuksen ajaminen ja istunnon säilytys.

PSD2-suostumus on määräaikainen, enintään 180 vuorokautta (Wise: 15552000
sekuntia). Istunto pitää siis tallentaa, sen ikä pitää tietää, ja
uusimisesta pitää muistuttaa ennen kuin nouto lakkaa toimimasta.
"""

import os
import stat
import sys
from datetime import UTC, datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import enable_banking_auth as auth

NOW = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)

SESSION = {
    "session_id": "sess-123",
    "valid_until": (NOW + timedelta(days=180)).isoformat(),
    "accounts": [
        {"uid": "acc-eur", "currency": "EUR", "iban": "BE79905000012333"},
        {"uid": "acc-jar", "currency": "EUR", "iban": None, "name": "ALV"},
    ],
}


# -- koodin poiminta --------------------------------------------------------


def test_the_code_can_be_pasted_as_the_whole_redirect_url():
    """Selain ei näytä koodia erikseen, vaan osoiterivillä.

    Käyttäjän on helpompi kopioida koko osoite kuin etsiä siitä yksi
    parametri, ja väärin leikattu koodi epäonnistuisi vasta /sessions
    -kutsussa.
    """
    url = "https://peliteoria.fi/kirjanpito/callback?code=abc123&state=kirjanpito"
    assert auth.code_from_input(url) == "abc123"


def test_a_bare_code_is_accepted_as_is():
    assert auth.code_from_input("  abc123  ") == "abc123"


def test_a_url_without_a_code_is_refused_not_guessed():
    with pytest.raises(ValueError):
        auth.code_from_input("https://peliteoria.fi/kirjanpito/callback?error=denied")


# -- istunnon säilytys ------------------------------------------------------


def test_the_session_file_is_not_readable_by_others(tmp_path):
    """Istuntotunnus avaa pääsyn tilitapahtumiin. Se on salaisuus."""
    path = tmp_path / "session.json"
    auth.save_session(SESSION, path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_a_saved_session_reads_back(tmp_path):
    path = tmp_path / "session.json"
    auth.save_session(SESSION, path)
    assert auth.load_session(path)["session_id"] == "sess-123"


def test_a_missing_session_is_none_not_an_error(tmp_path):
    assert auth.load_session(tmp_path / "ei-ole.json") is None


# -- voimassaolo ------------------------------------------------------------


def test_days_left_counts_down_to_the_expiry():
    assert auth.days_left(SESSION, now=NOW) == 180
    assert auth.days_left(SESSION, now=NOW + timedelta(days=179)) == 1


def test_an_expired_session_is_not_negative_but_zero():
    assert auth.days_left(SESSION, now=NOW + timedelta(days=200)) == 0


def test_reauthorisation_is_flagged_before_the_fetch_starts_failing():
    """Muistutus tulee ennen umpeutumista, ei vasta sen jälkeen.

    Jälkikäteen huomattuna aukko kirjanpidossa on jo syntynyt.
    """
    assert auth.needs_reauth(SESSION, now=NOW) is False
    assert auth.needs_reauth(SESSION, now=NOW + timedelta(days=170)) is True
    assert auth.needs_reauth(SESSION, now=NOW + timedelta(days=200)) is True


def test_no_session_at_all_needs_reauthorisation():
    assert auth.needs_reauth(None, now=NOW) is True


# -- tilien erottelu --------------------------------------------------------


def test_jars_are_kept_even_though_they_have_no_iban():
    """Wisen jarit jakavat päätilin IBANin, ja osa tulee ilman IBANia.

    Jos tilit suodatettaisiin IBANin perusteella, ALV-jar katoaisi - ja
    juuri siinä on se raha, jota kirjanpidossa seurataan omalla tilillään.
    """
    accounts = auth.usable_accounts(SESSION)
    assert [a["uid"] for a in accounts] == ["acc-eur", "acc-jar"]


def test_interrupted_session_save_keeps_the_old_session(tmp_path, monkeypatch):
    """Tyhjentynyt istunto pakottaisi pankkisuostumuksen uudelleen."""
    import paths

    path = tmp_path / "session.json"
    auth.save_session(SESSION, path)

    def broken(*args):
        raise OSError("virtakatko")

    monkeypatch.setattr(paths.os, "replace", broken)
    with pytest.raises(OSError):
        auth.save_session({**SESSION, "session_id": "uusi"}, path)
    assert auth.load_session(path)["session_id"] == "sess-123"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert os.listdir(tmp_path) == ["session.json"]


def test_session_stays_private_even_if_previously_world_readable(tmp_path):
    path = tmp_path / "session.json"
    path.write_text("{}", encoding="utf-8")
    os.chmod(path, 0o644)
    auth.save_session(SESSION, path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# -- useampi pankki ----------------------------------------------------------


def test_session_path_separates_other_banks_while_keeping_wise_default(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    wise_default = auth.session_path()
    assert wise_default == auth.session_path(bank="wise")
    assert wise_default.endswith("enable_banking_session.json")
    holvi_path = auth.session_path(bank="Holvi")
    assert holvi_path.endswith("enable_banking_session_holvi.json")
    assert holvi_path != wise_default


def test_authorize_passes_requested_bank_as_aspsp_name():
    calls = []

    class FakeClient:
        def start_authorization(self, **kwargs):
            calls.append(kwargs)
            return {"url": "https://bank.example/auth"}

    url, _ = auth.authorize(FakeClient(), bank="holvi")
    assert url == "https://bank.example/auth"
    assert calls[0]["aspsp_name"] == "Holvi"


def test_complete_and_load_session_keep_banks_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    class FakeClient:
        def create_session(self, code):
            return {
                "session_id": f"sess-{code}",
                "valid_until": (NOW + timedelta(days=90)).isoformat(),
                "accounts": [{"uid": "holvi-1", "currency": "EUR"}],
            }

    auth.complete(FakeClient(), "holvi", bank="holvi", now=NOW)
    loaded = auth.load_session(bank="holvi")
    assert loaded["session_id"] == "sess-holvi"
    assert loaded["aspsp"] == "Holvi"
    assert auth.load_session(bank="wise") is None


@pytest.mark.parametrize("bad_bank", ["holvy", "../x", "Holvi Oy", ""])
def test_unknown_or_invalid_bank_is_rejected(bad_bank):
    with pytest.raises(ValueError):
        auth.normalize_bank(bad_bank)


def test_list_sessions_warns_on_corrupt_session_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    auth.save_session(SESSION, bank="wise")
    corrupt = tmp_path / "kirjanpito" / "enable_banking_session_holvi.json"
    corrupt.write_text("{broken json", encoding="utf-8")

    sessions = auth.list_sessions()
    assert [b for b, _ in sessions] == ["wise"]
    err = capsys.readouterr().err
    assert "enable_banking_session_holvi.json" in err


def test_list_sessions_warns_and_skips_unknown_bank_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    auth.save_session(SESSION, bank="wise")
    stray = tmp_path / "kirjanpito" / "enable_banking_session_backup.json"
    stray.write_text('{"session_id": "old", "accounts": []}', encoding="utf-8")

    sessions = auth.list_sessions()
    assert [b for b, _ in sessions] == ["wise"]
    err = capsys.readouterr().err
    assert "enable_banking_session_backup.json" in err
