"""Toimittajakohtaiset profiilit."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import invoice_fields as F
import invoice_profiles as P
from models import IncomingInvoice

PROFILES = [
    {"name": "Maventa Oy",
     "match": {"ytunnus": "3478209-8", "keywords": ["Maventa"]},
     "set": {"supplier_name": "Maventa Oy", "suggested_debit_account": 6800}},
    {"name": "Outo Oy",
     "match": {"keywords": ["OUTO"]},
     "text_repair": "collapse_repeated_glyphs",
     "labels": {"total_amount": ["Kaikkiaan"]},
     "regex": {"invoice_number": r"LASKU\s+(\d+)"}},
]


def test_profile_matches_on_ytunnus_regardless_of_spacing():
    assert P.match_profile(PROFILES, "Y-tunnus 3478209-8")["name"] == "Maventa Oy"
    assert P.match_profile(PROFILES, "Y-tunnus 3478209 - 8")["name"] == "Maventa Oy"


def test_profile_matches_on_keyword_when_ytunnus_is_absent():
    assert P.match_profile(PROFILES, "Lasku Maventa Oy:ltä")["name"] == "Maventa Oy"
    assert P.match_profile(PROFILES, "ei tunnistettavaa") is None


def test_settings_override_heuristics():
    """Y-tunnuksesta tunnistettu toimittaja tiedetään varmemmin kuin arvaamalla."""
    invoice = IncomingInvoice(supplier_name="Arvattu Nimi")
    P.apply_settings(invoice, PROFILES[0])
    assert invoice.supplier_name == "Maventa Oy"
    assert invoice.suggested_debit_account == 6800


def test_profile_regex_reads_from_the_whole_text():
    assert P.regex_value(PROFILES[1], "invoice_number", "LASKU 12810: 1(1)") == "12810"
    assert P.regex_value(PROFILES[1], "invoice_number", "ei numeroa") is None
    assert P.regex_value(None, "invoice_number", "LASKU 12810") is None


def test_profile_labels_come_before_the_general_ones():
    labels = P.labels_for(PROFILES[1], "total_amount", F.TOTAL_LABELS)
    assert labels[0] == "Kaikkiaan"
    assert "yhteensä" in labels


# --------------------------------------------------------------------------
# Tekstikorjaus
# --------------------------------------------------------------------------


def test_quadrupled_glyphs_are_collapsed():
    """Eräs generaattori kirjoittaa jokaisen merkin neljästi.

    "20.3.2025" on tiedostossa muodossa "22220000....3333....2222000022225555",
    jolloin päivämäärää ei löydy lainkaan.
    """
    broken = "22220000....3333....2222000022225555"
    assert P.collapse_repeated_glyphs(broken) == "20.3.2025"


def test_ordinary_text_is_left_alone():
    """Korjaus ei saa rikkoa tavallista tekstiä."""
    for text in ("Vasarakatu 27", "40320 JYVÄSKYLÄ", "1000,00", "Laskun numero 12810",
                 "MEDICS24", "FI8380000710184188"):
        assert P.collapse_repeated_glyphs(text) == text


def test_repair_only_runs_when_the_profile_asks_for_it():
    broken = "22220000....3333....2222000022225555"
    assert P.repair_text(PROFILES[0], broken) == broken
    assert P.repair_text(PROFILES[1], broken) == "20.3.2025"
    assert P.repair_text(None, broken) == broken


def test_repair_applies_to_word_boxes_too():
    words = [{"text": "22220000....3333....2222000022225555", "x0": 1.0, "x1": 2.0,
              "top": 1.0, "bottom": 2.0, "page": 1, "width": 595.0, "height": 842.0}]
    assert P.repair_words(PROFILES[1], words)[0]["text"] == "20.3.2025"
    assert P.repair_words(PROFILES[0], words)[0]["text"].startswith("2222")


def test_shipped_profiles_load():
    profiles = P.load_profiles()
    assert profiles, "invoice_profiles.yaml ei latatunut"
    names = {p.get("name") for p in profiles}
    # Nämä olivat aiemmin kovakoodattuna pdf_parser.py:ssä.
    assert {"Maventa Oy", "Elisa Oyj", "Hetzner Online GmbH"} <= names


def test_repair_handles_adjacent_duplicate_characters():
    """Alkuperäisen tekstin kaksoiskirjaimet sulauttavat jaksot yhteen.

    "13366" nelinkertaistuu muotoon "11113333333366666666", jonka jaksot ovat
    4, 8 ja 8 - kaksi kolmosta ja kaksi kuutosta vierekkäin. Yhtäpitkyyttä
    vaatinut ehto hylkäsi juuri nämä sanat, jolloin laskun numeroksi valikoitui
    viitteen ensimmäinen ryhmä "67" oikean numeron 13366 sijaan.
    """
    assert P.collapse_repeated_glyphs("11113333333366666666") == "13366"
    assert P.collapse_repeated_glyphs("66667777") == "67"
    # Kaksinkertaistus samalla säännöllä.
    assert P.collapse_repeated_glyphs("LLaasskkuu") == "Lasku"


def test_repair_still_leaves_ordinary_long_words_alone():
    for text in ("FI8380000710184188", "Arvonlisäverosaamiset", "765090385083",
                 "info@example.com", "2025-03-03"):
        assert P.collapse_repeated_glyphs(text) == text


def test_every_profile_account_exists_in_the_chart():
    """Profiilin menotili päätyy päiväkirjaan sellaisenaan.

    Kolme profiilia osoitti tiliin 6800, jota ei ole tilikartassa lainkaan,
    ja se olisi kirjautunut nimettömänä rivinä, joka ei muistuta mitään muuta
    tiliä kirjanpidossa.
    """
    from paths import project_root
    from rebuild_accounting import load_chart_of_accounts

    chart = load_chart_of_accounts(project_root())
    assert chart, "tilikarttaa ei löytynyt"

    missing = []
    for profile in P.load_profiles():
        account = (profile.get("set") or {}).get("suggested_debit_account")
        if account is None:
            continue
        if str(account) not in chart:
            missing.append((profile.get("name"), account))

    assert missing == []
