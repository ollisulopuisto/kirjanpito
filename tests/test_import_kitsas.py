"""import_kitsas: Kitsas-viennin kopiointi tilikausikansioon."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import import_kitsas


def _make_source(tmp_path, name="2025-02-12"):
    """Luo vientipuun: tositteet/ ja liitteet/, mukana piilotiedosto."""
    source = tmp_path / "kitsas-export" / name
    (source / "tositteet" / "alainen").mkdir(parents=True)
    (source / "liitteet").mkdir(parents=True)
    (source / "tositteet" / "tosite1.txt").write_text("tosite", encoding="utf-8")
    (source / "tositteet" / "alainen" / "tosite2.txt").write_text("toinen", encoding="utf-8")
    (source / "tositteet" / ".DS_Store").write_text("roskaa", encoding="utf-8")
    (source / "liitteet" / "liite1.pdf").write_text("pdf", encoding="utf-8")
    return str(source)


def _workspace(tmp_path, monkeypatch):
    """Ohjaa skriptin työtilan tmp-hakemistoon, ei repositorioon."""
    app_dir = tmp_path / "workspace"
    app_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(import_kitsas, "__file__", str(app_dir / "import_kitsas.py"))
    return app_dir


def test_imports_both_folders_and_skips_hidden_files(tmp_path, monkeypatch):
    source = _make_source(tmp_path)
    app_dir = _workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["import_kitsas.py", source])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "k")

    import_kitsas.main()

    target = app_dir / "2025"
    assert (target / "tositteet" / "tosite1.txt").read_text(encoding="utf-8") == "tosite"
    assert (target / "tositteet" / "alainen" / "tosite2.txt").exists()
    assert (target / "liitteet" / "liite1.pdf").exists()
    assert not (target / "tositteet" / ".DS_Store").exists()


def test_year_comes_from_source_dir_name(tmp_path, monkeypatch):
    source = _make_source(tmp_path, name="2026-01-05")
    app_dir = _workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["import_kitsas.py", source])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "kyllä")

    import_kitsas.main()

    assert (app_dir / "2026" / "tositteet" / "tosite1.txt").exists()


def test_cancel_copies_nothing(tmp_path, monkeypatch):
    source = _make_source(tmp_path)
    app_dir = _workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["import_kitsas.py", source])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "e")

    with pytest.raises(SystemExit) as exc:
        import_kitsas.main()

    assert exc.value.code == 0
    assert not (app_dir / "2025").exists()


def test_missing_source_exits_with_error(tmp_path, monkeypatch):
    _workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(
        sys, "argv", ["import_kitsas.py", str(tmp_path / "ei-olemassa")]
    )
    # Käyttäjä ei anna korvaavaa polkua.
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")

    with pytest.raises(SystemExit) as exc:
        import_kitsas.main()

    assert exc.value.code == 1


def test_missing_subfolder_is_skipped(tmp_path, monkeypatch, capsys):
    source = tmp_path / "kitsas-export" / "2025-02-12"
    (source / "tositteet").mkdir(parents=True)
    (source / "tositteet" / "tosite1.txt").write_text("tosite", encoding="utf-8")
    app_dir = _workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["import_kitsas.py", str(source)])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "k")

    import_kitsas.main()

    out = capsys.readouterr().out
    assert "liitteet' ei löytynyt lähteestä" in out
    assert (app_dir / "2025" / "tositteet" / "tosite1.txt").exists()
