"""KIRJANPITO_ROOT ohjaa kaiken datan, myös ~/.config/kirjanpito/.env:stä."""

import paths


def test_root_from_user_env_file(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    (cfg / "kirjanpito").mkdir(parents=True)
    data = tmp_path / "data"
    (cfg / "kirjanpito" / ".env").write_text(f'WISE_API_TOKEN=x\nKIRJANPITO_ROOT="{data}"\n', encoding="utf-8")
    monkeypatch.delenv(paths.ENV_ROOT, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))

    assert paths.project_root() == str(data)
    assert paths.db_path() == str(data / "accounting.db")
    assert paths.rebuild_config_path() == str(data / "rebuild_config.json")


def test_environment_variable_wins_over_user_env_file(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    (cfg / "kirjanpito").mkdir(parents=True)
    (cfg / "kirjanpito" / ".env").write_text(f"KIRJANPITO_ROOT={tmp_path / 'a'}\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    monkeypatch.setenv(paths.ENV_ROOT, str(tmp_path / "b"))

    assert paths.project_root() == str(tmp_path / "b")


def test_db_defaults_follow_the_data_root(tmp_path, monkeypatch):
    import db

    monkeypatch.setenv(paths.ENV_ROOT, str(tmp_path))
    db.init_db()
    assert (tmp_path / "accounting.db").exists()
