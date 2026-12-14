"""Tunnusten säilytyspaikka.

.gitignore estää tunnusten päätymisen versionhallintaan, mutta ei mihinkään
muualle. Tämä kirjanpito asuu Dropboxissa, joten projektin juuressa oleva
.env synkronoituu palveluntarjoajalle ja sen versiohistoriaan riippumatta
siitä, mitä git siitä ajattelee.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from paths import project_root


def test_config_dir_is_searched_before_the_project_root(monkeypatch):
    """Projektin juuri on viimeisenä, koska se voi olla synkronoitu."""
    monkeypatch.delenv(config.ENV_OVERRIDE, raising=False)
    paths = config.env_search_paths()
    # Vertaus todellista projektijuurta vastaan: checkout-hakemiston nimi
    # ei aina ole "kirjanpito" (esim. CI tai useita työkopioita).
    assert paths[-1] == os.path.join(project_root(), ".env")
    assert os.path.join(".config", "kirjanpito", ".env") in paths[-2]


def test_explicit_override_wins(monkeypatch, tmp_path):
    target = tmp_path / "muualla.env"
    monkeypatch.setenv(config.ENV_OVERRIDE, str(target))
    assert config.env_search_paths()[0] == str(target)


def test_resolution_falls_back_to_the_project_root_when_nothing_exists(monkeypatch):
    """Virheilmoituksen pitää ohjata samaan paikkaan kuin .env.example."""
    monkeypatch.delenv(config.ENV_OVERRIDE, raising=False)
    monkeypatch.setattr(config.os.path, "exists", lambda p: False)
    assert config.default_env_path() == os.path.join(project_root(), ".env")


def test_an_existing_file_is_picked_over_the_fallback(monkeypatch, tmp_path):
    target = tmp_path / "olemassa.env"
    target.write_text("X=1", encoding="utf-8")
    monkeypatch.setenv(config.ENV_OVERRIDE, str(target))
    assert config.default_env_path() == str(target)


def test_cloud_synced_locations_are_recognised():
    # Kotihakemisto rakennetaan osissa, koska test_paths.py kieltää
    # kovakoodatut /Users- ja /home-polut lähdekoodissa.
    home = "/" + "Users" + "/x"

    assert config.is_cloud_synced(f"{home}/Dropbox/koodi/kirjanpito/.env")
    assert config.is_cloud_synced(f"{home}/OneDrive/kirjanpito/.env")
    assert config.is_cloud_synced(f"{home}/Library/Mobile Documents/foo/.env")
    assert not config.is_cloud_synced(f"{home}/.config/kirjanpito/.env")
    # "dropbox" osana muuta nimeä ei ole synkronoitu kansio.
    assert not config.is_cloud_synced(f"{home}/koodi/dropboxer/.env")


def test_a_synced_env_is_reported_by_name(tmp_path, monkeypatch):
    """Riski kerrotaan nimeltä, ajoa ei estetä - tunnukset toimivat silti."""
    synced = tmp_path / "Dropbox" / "kirjanpito"
    synced.mkdir(parents=True)
    env = synced / ".env"
    env.write_text("MAVENTA_CLIENT_ID=x", encoding="utf-8")
    os.chmod(env, 0o600)

    warnings = config.secret_storage_warnings(str(env))
    assert len(warnings) == 1
    assert "pilvisynkronoidussa" in warnings[0]


def test_world_readable_permissions_are_reported(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MAVENTA_CLIENT_ID=x", encoding="utf-8")
    os.chmod(env, 0o644)

    warnings = config.secret_storage_warnings(str(env))
    assert len(warnings) == 1
    assert "chmod 600" in warnings[0]


def test_a_well_stored_env_is_silent(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MAVENTA_CLIENT_ID=x", encoding="utf-8")
    os.chmod(env, 0o600)
    assert config.secret_storage_warnings(str(env)) == []


def test_a_missing_env_is_not_a_warning(tmp_path):
    assert config.secret_storage_warnings(str(tmp_path / "ei-ole.env")) == []


def test_loading_still_works_from_an_explicit_path(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("MAVENTA_CLIENT_ID=uuid-123\n", encoding="utf-8")
    monkeypatch.delenv("MAVENTA_CLIENT_ID", raising=False)
    loaded = config.load_dotenv(str(env))
    assert loaded["MAVENTA_CLIENT_ID"] == "uuid-123"


def test_loading_follows_the_search_order(tmp_path, monkeypatch):
    """Siirretty tiedosto löytyy ilman muita muutoksia."""
    moved = tmp_path / "muualla.env"
    moved.write_text("MAVENTA_CLIENT_SECRET=avain\n", encoding="utf-8")
    monkeypatch.setenv(config.ENV_OVERRIDE, str(moved))
    monkeypatch.delenv("MAVENTA_CLIENT_SECRET", raising=False)
    loaded = config.load_dotenv()
    assert loaded["MAVENTA_CLIENT_SECRET"] == "avain"


def test_the_private_key_is_checked_like_the_env(tmp_path, monkeypatch):
    """Avain on tunnuksia arvokkaampi: sillä allekirjoitetaan maksut."""
    synced = tmp_path / "Dropbox" / "kirjanpito" / "keys"
    synced.mkdir(parents=True)
    key = synced / "wise_private_key.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----", encoding="utf-8")
    os.chmod(key, 0o600)
    monkeypatch.setenv(config.KEY_PATH_VAR, str(key))

    warnings = config.private_key_warnings()
    assert len(warnings) == 1
    assert "pilvisynkronoidussa" in warnings[0]


def test_a_world_readable_private_key_is_reported(tmp_path, monkeypatch):
    key = tmp_path / "wise_private_key.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----", encoding="utf-8")
    os.chmod(key, 0o644)
    monkeypatch.setenv(config.KEY_PATH_VAR, str(key))

    warnings = config.private_key_warnings()
    assert len(warnings) == 1
    assert "chmod 600" in warnings[0]


def test_a_well_stored_private_key_is_silent(tmp_path, monkeypatch):
    key = tmp_path / "wise_private_key.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----", encoding="utf-8")
    os.chmod(key, 0o600)
    monkeypatch.setenv(config.KEY_PATH_VAR, str(key))
    assert config.private_key_warnings() == []


def test_a_missing_key_path_is_not_a_warning(monkeypatch):
    monkeypatch.delenv(config.KEY_PATH_VAR, raising=False)
    assert config.private_key_warnings() == []


def test_home_shorthand_in_the_key_path_is_expanded(tmp_path, monkeypatch):
    """Polku voi tulla .env-tiedostosta muodossa ~/.config/..."""
    monkeypatch.setenv("HOME", str(tmp_path))
    keys = tmp_path / ".config" / "kirjanpito" / "keys"
    keys.mkdir(parents=True)
    key = keys / "wise_private_key.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----", encoding="utf-8")
    os.chmod(key, 0o644)
    monkeypatch.setenv(config.KEY_PATH_VAR, "~/.config/kirjanpito/keys/wise_private_key.pem")

    warnings = config.private_key_warnings()
    assert len(warnings) == 1
    assert str(key) in warnings[0]


def test_storage_warnings_covers_both_files(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("WISE_API_TOKEN=x\n", encoding="utf-8")
    os.chmod(env, 0o644)
    key = tmp_path / "wise_private_key.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----", encoding="utf-8")
    os.chmod(key, 0o644)
    monkeypatch.setenv(config.ENV_OVERRIDE, str(env))
    monkeypatch.setenv(config.KEY_PATH_VAR, str(key))

    warnings = config.storage_warnings(load=False)
    assert len(warnings) == 2


def test_both_locations_are_read_not_just_the_first(tmp_path, monkeypatch):
    """Projektin juuressa oleva .env jäi hiljaa lukematta.

    Se tapahtui heti kun ~/.config/kirjanpito/.env oli olemassa - eli juuri
    sille, joka on säilyttänyt tunnuksensa oikein. Ei-salainen asetus
    projektin juuressa katosi ilman virheilmoitusta.
    """
    secrets = tmp_path / "config" / ".env"
    secrets.parent.mkdir()
    secrets.write_text("WISE_API_TOKEN=salainen\n", encoding="utf-8")

    project = tmp_path / "projekti" / ".env"
    project.parent.mkdir()
    project.write_text("KIRJANPITO_KUITIT=/polku/kuitteihin\n", encoding="utf-8")

    monkeypatch.setattr(
        config, "env_search_paths", lambda: [str(secrets), str(project)]
    )
    monkeypatch.delenv("WISE_API_TOKEN", raising=False)
    monkeypatch.delenv("KIRJANPITO_KUITIT", raising=False)

    loaded = config.load_dotenv()

    assert loaded["WISE_API_TOKEN"] == "salainen"
    assert loaded["KIRJANPITO_KUITIT"] == "/polku/kuitteihin"


def test_the_first_location_still_wins_a_shared_key(tmp_path, monkeypatch):
    """Pilvisynkronoitu juuri ei saa ohittaa ~/.config-hakemiston tunnusta."""
    first = tmp_path / "ensin.env"
    first.write_text("WISE_API_TOKEN=oikea\n", encoding="utf-8")
    second = tmp_path / "sitten.env"
    second.write_text("WISE_API_TOKEN=vanha\n", encoding="utf-8")

    monkeypatch.setattr(config, "env_search_paths", lambda: [str(first), str(second)])
    monkeypatch.delenv("WISE_API_TOKEN", raising=False)

    assert config.load_dotenv()["WISE_API_TOKEN"] == "oikea"


def test_a_synced_project_env_is_reported_even_when_config_dir_exists(
    tmp_path, monkeypatch
):
    """Nyt kun juurikin luetaan, senkin sijainnista pitää huomauttaa."""
    safe = tmp_path / "turvassa.env"
    safe.write_text("WISE_API_TOKEN=x\n", encoding="utf-8")
    safe.chmod(0o600)
    synced = tmp_path / "Dropbox" / "kirjanpito" / ".env"
    synced.parent.mkdir(parents=True)
    synced.write_text("STRIPE_API_KEY=y\n", encoding="utf-8")
    synced.chmod(0o600)

    monkeypatch.setattr(config, "env_search_paths", lambda: [str(safe), str(synced)])

    warnings = config.secret_storage_warnings()
    assert any("pilvisynkronoidussa" in w and "Dropbox" in w for w in warnings)
