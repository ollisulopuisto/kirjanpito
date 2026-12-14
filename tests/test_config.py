import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config


def test_load_dotenv_parses_basic_pairs(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("WISE_API_TOKEN=abc123\nSTRIPE_API_KEY=sk_test_x\n", encoding="utf-8")
    monkeypatch.delenv("WISE_API_TOKEN", raising=False)
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)

    loaded = config.load_dotenv(str(env))

    assert loaded["WISE_API_TOKEN"] == "abc123"
    assert os.environ["STRIPE_API_KEY"] == "sk_test_x"


def test_load_dotenv_ignores_comments_blanks_and_export(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "\n"
        "# kommentti\n"
        "  \n"
        "export MAVENTA_CLIENT_ID=cid\n"
        "MAVENTA_CLIENT_SECRET = secret \n"
        "NOT_A_PAIR\n",
        encoding="utf-8",
    )
    loaded = config.load_dotenv(str(env))

    assert loaded["MAVENTA_CLIENT_ID"] == "cid"
    assert loaded["MAVENTA_CLIENT_SECRET"] == "secret"
    assert "NOT_A_PAIR" not in loaded


def test_load_dotenv_strips_matching_quotes(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        'A="kaksois"\nB=\'yksi\'\nC="ei pariton\nD=arvo # ei kommentti\n',
        encoding="utf-8",
    )
    loaded = config.load_dotenv(str(env))

    assert loaded["A"] == "kaksois"
    assert loaded["B"] == "yksi"
    assert loaded["C"] == '"ei pariton'
    assert loaded["D"] == "arvo # ei kommentti"


def test_load_dotenv_does_not_override_real_environment(tmp_path, monkeypatch):
    """Ympäristömuuttuja voittaa .env-tiedoston, jotta CI ja kertakäyttöiset
    ajot voivat ohittaa tiedoston."""
    env = tmp_path / ".env"
    env.write_text("WISE_PROFILE_ID=from_file\n", encoding="utf-8")
    monkeypatch.setenv("WISE_PROFILE_ID", "from_shell")

    config.load_dotenv(str(env))

    assert os.environ["WISE_PROFILE_ID"] == "from_shell"


def test_load_dotenv_missing_file_is_not_an_error(tmp_path):
    assert config.load_dotenv(str(tmp_path / "puuttuu.env")) == {}


def test_get_secret_returns_value(monkeypatch):
    monkeypatch.setenv("WISE_API_TOKEN", "tok")
    assert config.get_secret("WISE_API_TOKEN") == "tok"


def test_get_secret_missing_raises_with_actionable_message(monkeypatch):
    monkeypatch.delenv("NOPE_KEY", raising=False)
    with pytest.raises(config.MissingCredential) as exc:
        config.get_secret("NOPE_KEY")
    assert "NOPE_KEY" in str(exc.value)
    assert ".env" in str(exc.value)


def test_get_secret_optional_returns_default(monkeypatch):
    monkeypatch.delenv("NOPE_KEY", raising=False)
    assert config.get_secret("NOPE_KEY", required=False, default="oletus") == "oletus"


def test_get_secret_treats_blank_as_missing(monkeypatch):
    monkeypatch.setenv("BLANK_KEY", "   ")
    with pytest.raises(config.MissingCredential):
        config.get_secret("BLANK_KEY")


def test_wise_settings_reads_token_and_profile(monkeypatch):
    monkeypatch.setenv("WISE_API_TOKEN", "tok")
    monkeypatch.setenv("WISE_PROFILE_ID", "222")
    s = config.wise_settings()
    assert s["token"] == "tok"
    assert s["profile_id"] == 222


def test_wise_settings_profile_id_optional(monkeypatch):
    monkeypatch.setenv("WISE_API_TOKEN", "tok")
    monkeypatch.delenv("WISE_PROFILE_ID", raising=False)
    assert config.wise_settings()["profile_id"] is None


def test_redact_hides_secret_values():
    assert config.redact("sk_live_abcdef123456").endswith("3456")
    assert "abcdef" not in config.redact("sk_live_abcdef123456")
    assert config.redact("") == "(ei asetettu)"
    assert config.redact(None) == "(ei asetettu)"


def test_wise_settings_expands_tilde_in_private_key_path(monkeypatch, tmp_path):
    """~ pitää laajentaa: open() ei tee sitä, ja .env:ssä polku on ~-alkuinen.

    Ilman laajennusta allekirjoitus kaatuu FileNotFoundErroriin vasta siinä
    vaiheessa kun Wise on jo lähettänyt haasteen.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("WISE_API_TOKEN", "tok")
    monkeypatch.setenv("WISE_PRIVATE_KEY_PATH", "~/keys/wise_private_key.pem")
    s = config.wise_settings()
    assert s["private_key_path"] == str(tmp_path / "keys" / "wise_private_key.pem")


def test_wise_settings_private_key_path_is_optional(monkeypatch):
    monkeypatch.setenv("WISE_API_TOKEN", "tok")
    monkeypatch.delenv("WISE_PRIVATE_KEY_PATH", raising=False)
    assert config.wise_settings(load=False)["private_key_path"] is None


# -- Enable Banking ---------------------------------------------------------


def test_enable_banking_settings_reads_the_application_id(monkeypatch, tmp_path):
    key = tmp_path / "eb.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----\nabc\n", encoding="utf-8")
    monkeypatch.setenv("ENABLE_BANKING_APPLICATION_ID", "7d391d56-363b-4a5d")
    monkeypatch.setenv("ENABLE_BANKING_PRIVATE_KEY_PATH", str(key))

    s = config.enable_banking_settings(load=False)

    assert s["application_id"] == "7d391d56-363b-4a5d"
    assert s["private_key_pem"].startswith("-----BEGIN PRIVATE KEY-----")


def test_enable_banking_settings_expands_tilde(monkeypatch, tmp_path):
    """Sama virhe kuin Wisen avaimessa: open() ei tunne ~-merkkiä."""
    monkeypatch.setenv("HOME", str(tmp_path))
    keys = tmp_path / ".config" / "kirjanpito" / "keys"
    keys.mkdir(parents=True)
    (keys / "enablebanking_private_key.pem").write_text("PEM", encoding="utf-8")
    monkeypatch.setenv("ENABLE_BANKING_APPLICATION_ID", "id")
    monkeypatch.setenv(
        "ENABLE_BANKING_PRIVATE_KEY_PATH",
        "~/.config/kirjanpito/keys/enablebanking_private_key.pem",
    )

    s = config.enable_banking_settings(load=False)

    assert s["private_key_path"] == str(keys / "enablebanking_private_key.pem")
    assert s["private_key_pem"] == "PEM"


def test_enable_banking_accepts_the_key_inline(monkeypatch):
    """Vercelillä ei ole levyä: avain tulee ympäristömuuttujana.

    Rivinvaihdot ovat siellä kirjaimellisina \\n-merkkeinä, koska
    ympäristömuuttuja on yksi rivi.
    """
    monkeypatch.setenv("ENABLE_BANKING_APPLICATION_ID", "id")
    monkeypatch.delenv("ENABLE_BANKING_PRIVATE_KEY_PATH", raising=False)
    monkeypatch.setenv(
        "ENABLE_BANKING_PRIVATE_KEY",
        "-----BEGIN PRIVATE KEY-----\\nabc\\n-----END PRIVATE KEY-----",
    )

    pem = config.enable_banking_settings(load=False)["private_key_pem"]

    assert pem.splitlines()[0] == "-----BEGIN PRIVATE KEY-----"
    assert pem.splitlines()[1] == "abc"


def test_enable_banking_says_which_setting_is_missing(monkeypatch):
    monkeypatch.delenv("ENABLE_BANKING_APPLICATION_ID", raising=False)
    with pytest.raises(config.MissingCredential) as e:
        config.enable_banking_settings(load=False)
    assert "ENABLE_BANKING_APPLICATION_ID" in str(e.value)


def test_enable_banking_reports_a_key_path_that_points_nowhere(monkeypatch, tmp_path):
    """Puuttuva tiedosto on virhe heti, ei vasta JWT:tä allekirjoitettaessa."""
    monkeypatch.setenv("ENABLE_BANKING_APPLICATION_ID", "id")
    monkeypatch.delenv("ENABLE_BANKING_PRIVATE_KEY", raising=False)
    missing = tmp_path / "ei-ole.pem"
    monkeypatch.setenv("ENABLE_BANKING_PRIVATE_KEY_PATH", str(missing))

    with pytest.raises(config.MissingCredential) as e:
        config.enable_banking_settings(load=False)
    assert str(missing) in str(e.value)
