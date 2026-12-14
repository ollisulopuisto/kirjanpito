import os
import sys
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rebuild_accounting import (
    merchant_key,
    payment_tolerance,
    resolve_transaction_details,
    word_in,
)

# Mock config for testing
TEST_CONFIG = {
    "sallitut_vastatilit": [1701, 2801, 1911, 1912, 1984],
    "incoming_rules": [
        {"keywords": ["Stripe", "Sanoma"], "account": "1701 Myyntisaamiset"},
        {
            "keywords": ["Moved"],
            "account": "2941 Velat osakkaille",
            "sub_rules": [
                {"keyword": "ALV", "account": "1911 ALV-tili"},
                {"keyword": "Bonus", "account": "1912 Bonustili"},
            ],
        },
    ],
    "default_incoming_account": "2941 Velat osakkaille",
    "outgoing_rules": [
        {
            "keywords": ["Moi HELSINKI", "Moi Mobiili"],
            "account": "8510 Matkapuhelinkulut",
            "vat_type": "standard",
        },
        {
            "keywords": ["Hetzner"],
            "account": "7660 Atk-ohjelmistot, päivitykset ja ylläpito",
            "vat_type": "standard",
            "is_reverse_charge": True,
        },
        {"keywords": ["Bookbeat"], "account": "8450 Kirjat", "vat_type": "reduced_14"},
        {
            "keywords": ["Moved"],
            "account": "8560 Rahaliikenteen kulut",
            "vat_type": "none",
            "sub_rules": [
                {"keyword": "ALV", "account": "1911 ALV-tili"},
                {"keyword": "Bonus", "account": "1912 Bonustili"},
            ],
        },
    ],
    "default_outgoing_account": "8560 Rahaliikenteen kulut",
    "vat_rates": {
        "before_2024_09_01": {"standard": 0.24, "reduced_14": 0.14, "none": 0.0},
        "after_2024_09_01": {"standard": 0.255, "reduced_14": 0.14, "none": 0.0},
    },
}


def test_resolve_outgoing_matching():
    # Standard VAT matching
    acc, vat, rev = resolve_transaction_details(
        "Moi Helsinki phone bill", True, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "8510 Matkapuhelinkulut"
    assert vat == Decimal("0.255")
    assert not rev

    # Reverse charge matching
    acc, vat, rev = resolve_transaction_details(
        "Hetzner Online server hosting", True, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "7660 Atk-ohjelmistot, päivitykset ja ylläpito"
    assert vat == Decimal("0.255")
    assert rev

    # Reduced VAT matching
    acc, vat, rev = resolve_transaction_details(
        "Bookbeat subscription", True, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "8450 Kirjat"
    assert vat == Decimal("0.14")
    assert not rev


def test_resolve_sub_rules():
    # Test sub-rule matching for outgoing
    acc, vat, rev = resolve_transaction_details(
        "Moved to ALV savings", True, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "1911 ALV-tili"
    assert vat == Decimal("0.0")
    assert not rev

    acc, vat, rev = resolve_transaction_details(
        "Moved to Bonus jar", True, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "1912 Bonustili"

    # Test sub-rule matching for incoming
    acc, vat, _rev = resolve_transaction_details(
        "Moved from ALV account", False, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "1911 ALV-tili"

    # Fallback to main rule account if sub-rules don't match
    acc, vat, _rev = resolve_transaction_details(
        "Moved to general", True, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "8560 Rahaliikenteen kulut"


def test_resolve_default_fallbacks():
    # Outgoing fallback
    acc, vat, _rev = resolve_transaction_details(
        "Unknown vendor payment", True, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "8560 Rahaliikenteen kulut"
    assert vat == Decimal("0.0")

    # Incoming fallback
    acc, vat, _rev = resolve_transaction_details(
        "Unknown customer transfer", False, date(2025, 1, 1), TEST_CONFIG
    )
    assert acc == "2941 Velat osakkaille"
    assert vat == Decimal("0.0")


def test_resolve_vat_rates_cutoff():
    # Standard VAT rate before 1.9.2024
    acc, vat, rev = resolve_transaction_details(
        "Moi Helsinki", True, date(2024, 8, 31), TEST_CONFIG
    )
    assert vat == Decimal("0.24")
    assert acc == "8510 Matkapuhelinkulut"
    assert not rev

    # Standard VAT rate on 1.9.2024
    _acc, vat, _rev = resolve_transaction_details(
        "Moi Helsinki", True, date(2024, 9, 1), TEST_CONFIG
    )
    assert vat == Decimal("0.255")

    # Standard VAT rate after 1.9.2024
    _acc, vat, _rev = resolve_transaction_details(
        "Moi Helsinki", True, date(2024, 10, 15), TEST_CONFIG
    )
    assert vat == Decimal("0.255")


def test_reduced_rate_epochs_are_expressible():
    """Alennetun kannan muutokset pitää pystyä ilmaisemaan taulukossa.

    Aiemmin päivämäärävertailu oli kiinteä kahden haaran if 2024-09-01:lle,
    joten 1.1.2026 voimaan tullut lasku 14 % -> 13,5 % ei voinut näkyä
    lainkaan: HSL- ja kirjaostot laskettiin yhä vanhalla kannalla.
    """
    from rebuild_accounting import resolve_vat_rates

    config = {
        "vat_rates": {
            "before_2024_09_01": {"standard": 0.24, "reduced_14": 0.14},
            "after_2024_09_01": {"standard": 0.255, "reduced_14": 0.14},
            "after_2026_01_01": {"standard": 0.255, "reduced_14": 0.135},
        }
    }

    # Ennen ensimmäistä rajapäivää käytetään before-epookkia.
    assert resolve_vat_rates(config, date(2024, 8, 31))["standard"] == 0.24
    # 1.9.2024 alkaen yleinen kanta on 25,5 %.
    assert resolve_vat_rates(config, date(2024, 9, 1))["standard"] == 0.255
    # Alennettu kanta on 14 % koko vuoden 2025.
    assert resolve_vat_rates(config, date(2025, 1, 1))["reduced_14"] == 0.14
    assert resolve_vat_rates(config, date(2025, 12, 31))["reduced_14"] == 0.14
    # 1.1.2026 alkaen alennettu kanta on 13,5 %.
    assert resolve_vat_rates(config, date(2026, 1, 1))["reduced_14"] == 0.135
    assert resolve_vat_rates(config, date(2026, 8, 4))["reduced_14"] == 0.135


def test_reduced_rate_accounts_follow_the_2025_change():
    """8450 Kirjat ja 7800 Matkaliput siirtyivät 14 %:n kantaan 1.1.2025,
    kun taas 8460 Lehdet jäi 10 %:iin. Konfiguraatiossa kaikki kolme olivat
    reduced_10, joten kirja- ja matkalippuostot vähennettiin liian pienellä
    kannalla."""
    import json
    import os

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(repo, "rebuild_config.json")
    if not os.path.exists(path):
        path = os.path.join(repo, "rebuild_config.example.json")
    with open(path, encoding="utf-8") as f:
        config = json.load(f)

    by_account = {}
    for group in ("incoming_rules", "outgoing_rules"):
        for rule in config.get(group, []):
            acc = rule.get("account")
            if acc:
                by_account.setdefault(acc, set()).add(rule.get("vat_type"))

    # Kirjat ja matkaliput eivät saa olla enää 10 %:n kannassa. Ilman
    # vat_typeä jäävät säännöt (esim. Spirit/Delta, ulkomaan lennot) ovat
    # tarkoituksella nollaverokannassa, joten niitä ei vaadita tähän.
    assert "reduced_10" not in by_account.get("7800 Matkaliput", set())
    assert "reduced_10" not in by_account.get("8450 Kirjat", set())
    assert "reduced_14" in by_account.get("7800 Matkaliput", set())
    assert "reduced_14" in by_account.get("8450 Kirjat", set())

    # Lehdet on oikein 10 %:ssa - tätä ei saa "korjata".
    assert by_account.get("8460 Lehdet") == {"reduced_10"}


def test_resolve_sub_rules_overrides():
    # Test a sub-rule that overrides vat_type
    override_config = {
        "outgoing_rules": [
            {
                "keywords": ["TestVendor"],
                "account": "8340 Koulutus",
                "vat_type": "standard",
                "sub_rules": [
                    {
                        "keyword": "special_no_vat",
                        "account": "7050 Työterveyshuolto",
                        "vat_type": "none",
                    }
                ],
            }
        ],
        "vat_rates": TEST_CONFIG["vat_rates"],
    }

    # Matches parent rule
    acc, vat, _rev = resolve_transaction_details(
        "Payment to TestVendor", True, date(2025, 1, 1), override_config
    )
    assert acc == "8340 Koulutus"
    assert vat == Decimal("0.255")

    # Matches sub-rule and overrides vat_type to none
    acc, vat, _rev = resolve_transaction_details(
        "Payment to TestVendor special_no_vat", True, date(2025, 1, 1), override_config
    )
    assert acc == "7050 Työterveyshuolto"
    assert vat == Decimal("0.0")


# --- maksun ja laskun yhdistäminen ------------------------------------


def test_a_small_payment_does_not_match_any_small_invoice():
    """Kiinteä 15 euron toleranssi oli pienillä summilla katastrofaalinen.

    Se hyväksyi minkä tahansa alle 15 euron maksun minkä tahansa alle 15
    euron ostolaskun suoritukseksi. Niin kävi oikeasti: Googlen 0,38 euron
    pilvimaksu kiinnittyi Applen 9,99 euron iCloud-kulukorvaukseen.
    """
    assert abs(Decimal("0.38") - Decimal("9.99")) > payment_tolerance(
        Decimal("0.38"), Decimal("9.99")
    )


def test_a_tip_does_not_break_the_match():
    """Käsin kirjattu tosite ja kortilta veloitettu summa eroavat osuudella.

    Kahvit Squaren kautta amerikkalaisessa kahvilassa: tosite kirjattiin
    kupeista, kortilta veloitettiin tippi päälle. 15,0 % ja 16,9 % ovat
    Squaren tippipainikkeita. Pelkkä prosentti summasta olisi hylännyt
    molemmat oikeat parit.
    """
    for pay, liability in ((Decimal("11.81"), Decimal("10.37")),
                           (Decimal("5.98"), Decimal("5.17"))):
        assert abs(pay - liability) < payment_tolerance(pay, liability)


def test_vat_sized_difference_still_matches():
    """Käännetyssä verovelvollisuudessa maksu on veroton, velka verollinen."""
    assert abs(Decimal("31.86") - Decimal("39.98")) < payment_tolerance(
        Decimal("31.86"), Decimal("39.98")
    )


def test_bank_fees_on_a_large_payment_are_still_absorbed():
    """Isoilla summilla ero on taas kiinteä pankkikulu, ei osuus."""
    assert abs(Decimal("980.00") - Decimal("990.00")) < payment_tolerance(
        Decimal("980.00"), Decimal("990.00")
    )
    # Kolmasosa tuhannen euron laskusta olisi mieletön haarukka.
    assert payment_tolerance(Decimal("100000.00")) == Decimal("15.00")


def test_the_tolerance_never_falls_below_a_rounding_cent():
    assert payment_tolerance(Decimal("0.10")) == Decimal("0.05")


def test_the_bigger_side_decides_the_tolerance():
    """Muuten pieni maksu saisi pienen haarukan ja tarttuisi isoon laskuun."""
    assert payment_tolerance(Decimal("0.38"), Decimal("9.99")) == payment_tolerance(
        Decimal("9.99"), Decimal("0.38")
    )


def test_a_word_does_not_match_inside_another_word():
    """Osajonovertailu yhdisti "cloud"in sanaan "iCloud"."""
    assert not word_in("cloud", "apple icloud+ 2 tt -tilaus")
    assert word_in("cloud", "google*cloud mxxwml cc google.com")


def test_matching_still_finds_the_supplier_name():
    assert word_in("hetzner", "card transaction issued by hetzner online gmbh")
    assert word_in("maventa", "maventa oy - verkkolaskupalvelut")


def test_the_same_merchant_matches_with_or_without_a_space_by_the_star():
    """Wise kirjoittaa kauppiastunnuksen kahdella tavalla.

    "Google*Cloud Mxxwml" ja "Google *Cloud Qnqjfv" ovat sama kauppias, ja
    ilman normalisointia sääntö osui vain toiseen: kesäkuun pilvimaksu jäi
    yksin oletustilille muiden mentyä oikealle kulutilille.
    """
    assert merchant_key("Google *Cloud") == merchant_key("Google*Cloud")
    assert merchant_key("Anthropic* Claude") == merchant_key("Anthropic*Claude")


def test_a_rule_reaches_both_spellings():
    config = {
        "outgoing_rules": [
            {
                "keywords": ["Google*Cloud"],
                "account": "7660 Atk-ohjelmistot",
                "vat_type": "standard",
                "is_reverse_charge": True,
            }
        ],
        "default_outgoing_account": "8560 Rahaliikenteen kulut",
        "vat_rates": {"after_2024_09_01": {"standard": 0.255, "none": 0.0}},
    }
    for desc in (
        "Card transaction issued by Google*Cloud Mxxwml",
        "Card transaction issued by Google *Cloud Qnqjfv",
    ):
        account, _rate, reverse = resolve_transaction_details(
            desc, True, date(2026, 6, 1), config
        )
        assert account == "7660 Atk-ohjelmistot"
        assert reverse is True
