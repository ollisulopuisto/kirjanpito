"""Vahdin oma testi: se ei saa nukkua eikä huutaa turhaan.

Vahti tarkkailee oikeaa kirjanpitoaineistoa, joten sitä ei voi testata
koskemalla siihen. Vertailufunktiot testataan siksi suoraan.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import conftest


def _file(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_an_unchanged_file_is_not_a_change(tmp_path):
    path = _file(tmp_path, "pääkirja_cleaned.csv", "Pvm;Tosite\n")
    before = conftest.fingerprint([path])

    assert conftest.describe_changes(before, conftest.fingerprint([path])) == []


def test_changed_content_is_reported(tmp_path):
    path = _file(tmp_path, "pääkirja_cleaned.csv", "Pvm;Tosite\n")
    before = conftest.fingerprint([path])
    _file(tmp_path, "pääkirja_cleaned.csv", "Pvm;Tosite\nrivi\n")

    (line,) = conftest.describe_changes(before, conftest.fingerprint([path]))
    assert "pääkirja_cleaned.csv" in line


def test_the_same_size_with_different_content_is_still_a_change(tmp_path):
    """Koko yksin ei riitä: ylikirjoitus voi olla tavulleen yhtä pitkä."""
    path = _file(tmp_path, "pääkirja_cleaned.csv", "AAAA")
    before = conftest.fingerprint([path])
    _file(tmp_path, "pääkirja_cleaned.csv", "BBBB")

    assert conftest.describe_changes(before, conftest.fingerprint([path]))


def test_a_deleted_file_is_a_change(tmp_path):
    path = _file(tmp_path, "pääkirja_cleaned.csv", "Pvm\n")
    before = conftest.fingerprint([path])
    os.remove(path)

    (line,) = conftest.describe_changes(before, conftest.fingerprint([path]))
    assert "poistettiin" in line


def test_a_created_file_is_a_change(tmp_path):
    path = str(tmp_path / "pääkirja_cleaned.csv")
    before = conftest.fingerprint([path])
    _file(tmp_path, "pääkirja_cleaned.csv", "Pvm\n")

    (line,) = conftest.describe_changes(before, conftest.fingerprint([path]))
    assert "luotiin" in line


def test_the_real_ledger_and_database_are_watched():
    """Vahdin kohteet: jos lista tyhjenee, vahti nukkuu huomaamatta.

    Puhtaassa checkoutissa (esim. CI) oikeata aineistoa ei ole lainkaan,
    jolloin vahdilla ei ole mitään tarkkailtavaa eikä listan tyhjyys ole
    vika. Silloin testi ohitetaan: assertiot täyttävät tarkoituksensa vain
    koneella, jossa oikea aineisto on.
    """
    watched = conftest.watched_paths()
    if not watched:
        pytest.skip("oikeaa kirjanpitoaineistoa ei ole tässä checkoutissa")

    assert any(p.endswith("accounting.db") for p in watched)
    assert any(p.endswith("pääkirja_cleaned.csv") for p in watched)


def test_a_same_size_change_says_so_instead_of_printing_the_same_number(tmp_path):
    path = _file(tmp_path, "pääkirja_cleaned.csv", "AAAA")
    before = conftest.fingerprint([path])
    _file(tmp_path, "pääkirja_cleaned.csv", "BBBB")

    (line,) = conftest.describe_changes(before, conftest.fingerprint([path]))
    assert "sisältö muuttui" in line
    assert "4 -> 4" not in line

