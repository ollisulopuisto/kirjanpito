"""Kuittien toimittajatunnisteet tulevat oletusten lisäksi konfiguraatiosta."""

import json

import logic


def test_vendor_keywords_extend_from_config(tmp_path, monkeypatch):
    (tmp_path / "rebuild_config.json").write_text(
        json.dumps({"kuittien_toimittajat": ["Skrolli", " "]}), encoding="utf-8"
    )
    monkeypatch.setenv("KIRJANPITO_ROOT", str(tmp_path))
    keywords = logic._pdf_vendor_keywords()
    assert "skrolli" in keywords
    assert "hetzner" in keywords
    assert " " not in keywords


def test_vendor_keywords_without_config_are_the_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRJANPITO_ROOT", str(tmp_path / "missing"))
    assert logic._pdf_vendor_keywords() == logic._PDF_VENDOR_KEYWORDS
