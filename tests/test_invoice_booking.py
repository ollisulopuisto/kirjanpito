"""Laskusta kirjaukseksi.

Osat olivat valmiina mutta mikään ei yhdistänyt niitä: parse_pdf_invoice()
oli mitattu ja testattu, eikä sillä ollut yhtään kutsujaa.

Kirjaus menee tiedostoon <tilikausi>/päiväkirja.csv eikä accounting.db:hen,
koska kanta on jälleenrakennuksen tuotos: rebuild_accounting poistaa
lopuksi kaikki tilikauden tositteet, joita sen omassa tuloksessa ei ole.
Kantaan lisätty lasku katoaisi seuraavassa ajossa.
"""

import datetime
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import invoice_booking as ib
from models import IncomingInvoice

CONFIG = {
    "outgoing_rules": [
        {
            "keywords": ["Maventa"],
            "account": "8380 Taloushallintopalvelut",
            "vat_type": "standard",
        },
        {
            "keywords": ["Hetzner"],
            "account": "7660 Atk-ohjelmistot, päivitykset ja ylläpito",
            "vat_type": "standard",
            "is_reverse_charge": True,
        },
        {"keywords": ["Verohallinto"], "account": "8440 Viranomaismaksut", "vat_type": "none"},
    ],
    "default_outgoing_account": "8560 Rahaliikenteen kulut",
    "vat_rates": {
        "before_2024_09_01": {"standard": 0.24, "none": 0.0},
        "after_2024_09_01": {"standard": 0.255, "none": 0.0},
    },
}


# Alkuperäinen ennen kuin autouse-kiinnike korvaa sen: sitä testataan suoraan.
LEARN_ACCOUNT = ib.account_from_history


@pytest.fixture(autouse=True)
def no_history_from_the_real_books(monkeypatch):
    """Kirjanpidosta oppiminen pois, ellei testi nimenomaan koske sitä.

    account_from_history lukee oletuksena oikeaa accounting.db:tä, jolloin
    testien tulos riippuisi siitä, mitä kirjanpitoon on kirjattu tänään.
    """
    monkeypatch.setattr(ib, "account_from_history", lambda *a, **k: (None, {}))


def invoice(**kwargs):
    base = {
        "supplier_name": "Maventa Oy",
        "invoice_number": "12345",
        "invoice_date": datetime.date(2026, 6, 30),
        "total_amount": Decimal("10.56"),
    }
    base.update(kwargs)
    return IncomingInvoice(**base)


def accounts(proposal):
    return [r["Tili"] for r in proposal.rows]


def amount_on(proposal, prefix):
    for r in proposal.rows:
        if r["Tili"].startswith(prefix):
            return r["Debet €"], r["Kredit €"]
    return None


# --- tositteen rakenne ------------------------------------------------


def test_a_domestic_invoice_splits_net_vat_and_gross():
    """Sama muoto kuin kirjanpidossa jo olevalla OL2/26:lla."""
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")

    assert accounts(p) == [
        "8380 Taloushallintopalvelut",
        "1763 Arvonlisäverosaamiset",
        "2871 Ostovelat",
    ]
    net, _ = amount_on(p, "8380")
    vat, _ = amount_on(p, "1763")
    _, gross = amount_on(p, "2871")
    assert net + vat == gross == Decimal("10.56")
    assert p.balances


def test_a_zero_rated_invoice_has_two_rows():
    p = ib.propose_voucher(
        invoice(supplier_name="Verohallinto", total_amount=Decimal("241.08")),
        CONFIG, year="2026", tosite="OL3/26",
    )
    assert accounts(p) == ["8440 Viranomaismaksut", "2871 Ostovelat"]
    assert amount_on(p, "8440")[0] == Decimal("241.08")
    assert p.balances


def test_reverse_charge_treats_the_total_as_net():
    """Ulkomainen myyjä ei veloita veroa.

    Koko summa on kulua, ja vero kirjataan sekä saamiseksi 1763:lle että
    velaksi 2939:lle, jolloin ne kumoavat toisensa. Sama käsittely kuin
    rebuild_accounting tekee tiliotteelta luetuille tapahtumille.
    """
    p = ib.propose_voucher(
        invoice(supplier_name="Hetzner Online GmbH", total_amount=Decimal("12.28")),
        CONFIG, year="2026", tosite="OL3/26",
    )
    assert "1763 Arvonlisäverosaamiset" in accounts(p)
    assert "2939 Arvonlisäverovelka" in accounts(p)
    # Kulu on koko summa, ei summa jaettuna verokannalla.
    assert amount_on(p, "7660")[0] == Decimal("12.28")
    # Vero kumoutuu itsensä kanssa.
    assert amount_on(p, "1763")[0] == amount_on(p, "2939")[1]
    assert amount_on(p, "2871")[1] == Decimal("12.28")
    assert p.balances


def test_every_proposal_balances():
    """Tositteen täsmääminen ei saa riippua laskun muodosta."""
    for supplier in ("Maventa Oy", "Hetzner Online GmbH", "Verohallinto", "Tuntematon Oy"):
        for total in ("10.56", "0.01", "1234.56", "999999.99"):
            p = ib.propose_voucher(
                invoice(supplier_name=supplier, total_amount=Decimal(total)),
                CONFIG, year="2026", tosite="OL3/26",
            )
            assert p.balances, f"{supplier} {total}: {p.debit_total} != {p.credit_total}"


def test_a_read_vat_split_is_preferred_over_a_derived_one():
    """Laskulta luettu erittely on parempi kuin kannalla jaettu."""
    p = ib.propose_voucher(
        invoice(net_amount=Decimal("8.40"), vat_amount=Decimal("2.16")),
        CONFIG, year="2026", tosite="OL3/26",
    )
    assert amount_on(p, "8380")[0] == Decimal("8.40")
    assert amount_on(p, "1763")[0] == Decimal("2.16")
    assert not any("jaettu kannalla" in w for w in p.warnings)


def test_a_derived_split_says_so():
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    assert any("jaettu kannalla" in w for w in p.warnings)


def test_a_split_that_does_not_add_up_is_never_used_as_read():
    """Velaksi kirjataan loppusumma, joka on se mitä maksetaan.

    Jos laskulta luettu erittely ei summaudu siihen, sitä ei voi käyttää
    sellaisenaan - tosite ei täsmäisi. Erittely johdetaan loppusummasta ja
    ristiriita kerrotaan.
    """
    p = ib.propose_voucher(
        invoice(net_amount=Decimal("8.00"), vat_amount=Decimal("2.00")),  # = 10, ei 10,56
        CONFIG, year="2026", tosite="OL3/26",
    )
    assert p.balances
    assert amount_on(p, "2871")[1] == Decimal("10.56")
    assert amount_on(p, "8380")[0] == Decimal("8.41")  # johdettu, ei luettu 8,00
    assert any("ei täsmää loppusummaan" in w for w in p.warnings)
    # Ristiriidasta ei saa kertoa kahdesti eikä väittää, ettei erittelyä luettu.
    assert not any("ei luettu laskulta" in w for w in p.warnings)


# --- huomiot ----------------------------------------------------------


def test_an_unknown_supplier_falls_back_and_says_so():
    p = ib.propose_voucher(
        invoice(supplier_name=""), CONFIG, year="2026", tosite="OL3/26"
    )
    assert "8560 Rahaliikenteen kulut" in accounts(p)
    assert any("oletus" in w for w in p.warnings)


def test_a_zero_total_is_flagged():
    p = ib.propose_voucher(
        invoice(total_amount=Decimal("0.00")), CONFIG, year="2026", tosite="OL3/26"
    )
    assert any("nolla tai negatiivinen" in w for w in p.warnings)


def test_an_invoice_dated_in_another_fiscal_year_is_flagged():
    """Joulukuun lasku tammikuun tilikaudelle on kirjausvirhe."""
    p = ib.propose_voucher(
        invoice(invoice_date=datetime.date(2025, 12, 30)),
        CONFIG, year="2026", tosite="OL3/26",
    )
    assert any("kuuluu" in w and "2025" in w for w in p.warnings)


def test_a_missing_date_is_flagged():
    p = ib.propose_voucher(
        invoice(invoice_date=None), CONFIG, year="2026", tosite="OL3/26"
    )
    assert any("päiväys" in w for w in p.warnings)


# --- menotilin kelpoisuus ---------------------------------------------


def test_a_liability_account_is_refused_as_the_expense_side():
    """Tämä löytyi vasta ajamalla ehdotus oikealla konfiguraatiolla läpi.

    outgoing_rules vastaa eri kysymykseen kuin ostolaskun kirjaus: se
    kertoo, mille tilille TILIOTTEEN maksu kirjataan. Maventalle maksettu
    lasku osuu siellä oikein tilille 2871 Ostovelat, koska maksu kuittaa
    velan. Samasta säännöstä laskulle haettuna tulos oli tosite, joka
    veloitti ja hyvitti samaa velkatiliä 62,00 eurolla - täsmäävä tosite,
    joka ei tarkoita mitään.
    """
    config = dict(CONFIG)
    config["outgoing_rules"] = [
        {"keywords": ["Maventa"], "account": "2871 Ostovelat", "vat_type": "standard"}
    ]
    p = ib.propose_voucher(invoice(), config, year="2026", tosite="OL3/26")

    assert p.needs_account
    assert any("ei kelpaa" in w for w in p.warnings)


def test_a_proposal_without_a_decided_account_is_never_written(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")

    config = dict(CONFIG)
    config["outgoing_rules"] = [
        {"keywords": ["Maventa"], "account": "2871 Ostovelat", "vat_type": "standard"}
    ]
    p = ib.propose_voucher(invoice(), config, year="2026", tosite="OL3/26")
    with pytest.raises(ValueError) as excinfo:
        ib.append_voucher(str(journal), p)
    assert "menotiliä" in str(excinfo.value)
    assert len(journal.read_text(encoding="utf-8").splitlines()) == 1


def test_setting_the_account_makes_the_proposal_bookable(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")

    config = dict(CONFIG)
    config["outgoing_rules"] = [
        {"keywords": ["Maventa"], "account": "2871 Ostovelat", "vat_type": "standard"}
    ]
    p = ib.propose_voucher(invoice(), config, year="2026", tosite="OL3/26")
    p.set_expense_account("8380 Taloushallintopalvelut")

    assert not p.needs_account
    assert accounts(p)[0] == "8380 Taloushallintopalvelut"
    assert ib.append_voucher(str(journal), p) == 3


def test_the_vat_rate_from_a_rejected_rule_is_also_rejected():
    """Sama sääntö antoi tilin ja kannan; kumpikaan ei koske laskua.

    Oikean konfiguraation Maventa-sääntö on vat_type "none", mikä on
    oikein tiliotteen maksulle - vero on jo kirjattu laskun yhteydessä -
    ja väärin itse laskulle. Ilman tätä ehdotus olisi ollut veroton.
    """
    config = dict(CONFIG)
    config["outgoing_rules"] = [
        {"keywords": ["Maventa"], "account": "2871 Ostovelat", "vat_type": "none"}
    ]
    p = ib.propose_voucher(invoice(), config, year="2026", tosite="OL3/26")
    assert any("Verokanta tulee samasta" in w for w in p.warnings)

    p.set_expense_account("8380 Taloushallintopalvelut", vat_rate="0.255")
    assert accounts(p) == [
        "8380 Taloushallintopalvelut",
        "1763 Arvonlisäverosaamiset",
        "2871 Ostovelat",
    ]
    assert amount_on(p, "8380")[0] + amount_on(p, "1763")[0] == Decimal("10.56")
    assert p.balances
    # Ratkaistuista huomioista ei saa jäädä jälkiä.
    assert not any("Verokanta tulee samasta" in w for w in p.warnings)
    assert not any("enotiliä ei voitu päätellä" in w for w in p.warnings)


def test_setting_only_the_account_leaves_the_rows_alone():
    """Ilman kantaa vaihdetaan vain tili, ei rakenneta tositetta uusiksi."""
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    before = len(p.rows)
    p.set_expense_account("7660 Atk-ohjelmistot, päivitykset ja ylläpito")
    assert len(p.rows) == before
    assert accounts(p)[0] == "7660 Atk-ohjelmistot, päivitykset ja ylläpito"
    assert p.balances


def test_reverse_charge_survives_setting_the_account():
    """Oletusarvo olisi vaihtanut ulkomaisen laskun kotimaiseksi hiljaa.

    Silloin 2939 Arvonlisäverovelka olisi kadonnut tositteelta ja vero
    jäänyt kokonaan kirjaamatta velan puolelle.
    """
    p = ib.propose_voucher(
        invoice(supplier_name="Hetzner Online GmbH", total_amount=Decimal("12.28")),
        CONFIG, year="2026", tosite="OL3/26",
    )
    assert p.is_reverse_charge
    p.set_expense_account("7660 Atk-ohjelmistot, päivitykset ja ylläpito", vat_rate="0.255")

    assert "2939 Arvonlisäverovelka" in accounts(p)
    assert amount_on(p, "7660")[0] == Decimal("12.28")
    assert p.balances


def test_reverse_charge_can_be_turned_off_deliberately():
    p = ib.propose_voucher(
        invoice(supplier_name="Hetzner Online GmbH", total_amount=Decimal("12.28")),
        CONFIG, year="2026", tosite="OL3/26",
    )
    p.set_expense_account("7660 Atk", vat_rate="0.255", is_reverse_charge=False)
    assert "2939 Arvonlisäverovelka" not in accounts(p)
    assert p.balances


def test_appending_to_a_journal_without_a_trailing_newline(tmp_path):
    """Päiväkirja on kirjanpidon syöte, joten virhe olisi aineistossa.

    Ilman tätä lisätty rivi liimautui viimeiseen olemassa olevaan vientiin
    ja turmeli sen.
    """
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "01.01.2026;ML1/26;1910 Pankkitili 1;aiempi vienti;5,00;",  # ei rivinvaihtoa
        encoding="utf-8",
    )

    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    ib.append_voucher(str(journal), p)

    lines = journal.read_text(encoding="utf-8").splitlines()
    # Vanha rivi säilyy, ja sille tulee tyhjä merkkisolu (luetaan sellaisenaan).
    assert lines[0].endswith(";Kirjanpito Escaped")
    assert lines[1] == "01.01.2026;ML1/26;1910 Pankkitili 1;aiempi vienti;5,00;;"
    assert lines[2].startswith("30.06.2026;OL3/26;")
    # Rivit luetaan yhä kelvollisena CSV:nä.
    rows = ib.read_journal(str(journal))
    assert len(rows) == 4
    assert rows[0]["Tosite"] == "ML1/26"


def test_setting_a_nonsense_account_is_refused():
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    for bad in ("2871 Ostovelat", "3000 Myynti", "ei numeroa"):
        with pytest.raises(ValueError):
            p.set_expense_account(bad)


def test_expense_like_boundaries():
    """Kulu 4000-8999, tase-erä 1000-1999. Ei velkaa, ei myyntiä."""
    assert ib.is_expense_like("8380 Taloushallintopalvelut")
    assert ib.is_expense_like("4000 Ostot")
    assert ib.is_expense_like("1250 Koneet ja kalusto")
    assert not ib.is_expense_like("2871 Ostovelat")
    assert not ib.is_expense_like("2941 Velat osakkaille")
    assert not ib.is_expense_like("3000 Myynti")
    assert not ib.is_expense_like("9900 Ennakkoverot")
    assert not ib.is_expense_like("")
    assert not ib.is_expense_like(None)


def test_the_real_configuration_does_not_silently_produce_nonsense():
    """Oikean konfiguraation Maventa-sääntö osoittaa tilille 2871.

    Jos joku myöhemmin muuttaa säännön kulutiliksi, tämä testi alkaa
    kertoa muuta - se on tieto, ei vika.
    """
    import json

    from paths import rebuild_config_path

    with open(rebuild_config_path(), encoding="utf-8") as f:
        real_config = json.load(f)

    p = ib.propose_voucher(invoice(), real_config, year="2026", tosite="OL3/26")
    if p.needs_account:
        assert any("ei kelpaa" in w for w in p.warnings)
    else:
        assert ib.is_expense_like(accounts(p)[0])


# --- numerointi -------------------------------------------------------


def test_numbering_continues_from_the_highest_in_use(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "18.06.2026;OL1/26;8770 X;a;241,08;\n"
        "30.06.2026;OL2/26;8380 Y;b;8,40;\n"
        "01.07.2026;ML33/26;1910 Z;c;5,00;\n",
        encoding="utf-8",
    )
    assert ib.next_voucher_number(str(journal), "2026") == "OL3/26"
    assert ib.next_voucher_number(str(journal), "2026", prefix="ML") == "ML34/26"


def test_numbering_does_not_reuse_gaps(tmp_path):
    """Uudelleenkäytetty numero törmäisi arkistoituun tositteeseen."""
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "18.06.2026;OL1/26;8770 X;a;1,00;\n"
        "30.06.2026;OL7/26;8380 Y;b;2,00;\n",
        encoding="utf-8",
    )
    assert ib.next_voucher_number(str(journal), "2026") == "OL8/26"


def test_numbering_ignores_other_years(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "18.06.2025;OL332/25;8770 X;a;1,00;\n",
        encoding="utf-8",
    )
    assert ib.next_voucher_number(str(journal), "2026") == "OL1/26"


def test_numbering_starts_at_one_for_an_empty_journal(tmp_path):
    assert ib.next_voucher_number(str(tmp_path / "ei-ole.csv"), "2026") == "OL1/26"


# --- kirjoittaminen ---------------------------------------------------


def test_appending_writes_the_finnish_format(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")

    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    assert ib.append_voucher(str(journal), p) == 3

    written = journal.read_text(encoding="utf-8").splitlines()[1:]
    assert written[0].startswith("30.06.2026;OL3/26;8380 Taloushallintopalvelut;")
    # Desimaalipilkku, ja käyttämätön sarake tyhjä eikä nolla.
    #
    # 8,41 eikä 8,40: tämä on loppusummasta kannalla 25,5 % johdettu erittely.
    # Oikealla laskulla OL2/26 luki 8,40 + 2,16, mikä vastaa kantaa 25,71 % -
    # sentin ero on juuri se syy, miksi laskulta luettu erittely on parempi
    # kuin johdettu.
    assert written[0].endswith(";8,41;;v1")
    assert written[2].endswith(";;10,56;v1")


def test_the_same_invoice_is_not_booked_twice(tmp_path):
    """Nouto on toistettava eikä välittäjä tiedä mitä on jo kirjattu.

    Kaksoiskirjaus on todennäköisin virhe, jonka tämä koodi voi aiheuttaa.
    """
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")

    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    ib.append_voucher(str(journal), p)

    again = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL4/26")
    with pytest.raises(ValueError) as excinfo:
        ib.append_voucher(str(journal), again)
    assert "OL3/26" in str(excinfo.value)

    # Päiväkirjaan ei jäänyt ylimääräisiä rivejä.
    assert len(journal.read_text(encoding="utf-8").splitlines()) == 4


def test_a_duplicate_can_be_forced(tmp_path):
    """Hyvityslasku samalla numerolla on laillinen syy kirjata uudelleen."""
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    ib.append_voucher(
        str(journal), ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    )
    ib.append_voucher(
        str(journal),
        ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL4/26"),
        allow_duplicate=True,
    )
    assert len(journal.read_text(encoding="utf-8").splitlines()) == 7


def test_duplicate_detection_needs_both_number_and_supplier(tmp_path):
    """Pelkkä numero ei riitä: eri toimittajilla on samoja laskunumeroita."""
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    ib.append_voucher(
        str(journal), ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    )

    other = ib.propose_voucher(
        invoice(supplier_name="Verohallinto"), CONFIG, year="2026", tosite="OL4/26"
    )
    assert ib.append_voucher(str(journal), other) == 2


def test_an_unbalanced_proposal_is_never_written(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")

    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    p.rows[0]["Debet €"] = Decimal("999.99")  # rikotaan tosite
    with pytest.raises(ValueError):
        ib.append_voucher(str(journal), p)
    assert len(journal.read_text(encoding="utf-8").splitlines()) == 1


def test_a_new_journal_gets_a_header(tmp_path):
    journal = tmp_path / "uusi.csv"
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL1/26")
    ib.append_voucher(str(journal), p)
    assert journal.read_text(encoding="utf-8").splitlines()[0] == (
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kirjanpito Escaped"
    )


def test_the_written_voucher_reads_back_as_a_purchase_invoice(tmp_path):
    """Kehä sulkeutuu vasta jos jälleenrakennus tunnistaa tositteen.

    rebuild_accounting pitää tositetta ostolaskuna, jos siinä ei ole
    pankkiriviä ja se hyvittää tiliä 2871 tai 2941. Silloin tiliotteelle
    myöhemmin ilmestyvä maksu kuittaa velan settlement_lines():llä.
    """
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    ib.append_voucher(
        str(journal), ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    )

    rows = ib.read_journal(str(journal))
    accs = [r["Tili"].split()[0] for r in rows]
    assert "1910" not in accs, "tositteessa ei saa olla pankkiriviä"
    liability = [r for r in rows if r["Tili"].startswith("2871")]
    assert len(liability) == 1
    assert ib.parse_amount(liability[0]["Kredit €"]) > Decimal("0.00")


def test_describe_shows_totals_and_warnings():
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    text = ib.describe(p)
    assert "OL3/26" in text
    assert "10,56" in text
    assert "HUOM" in text


# --- laskulta luettu verokanta ----------------------------------------


def test_the_rate_printed_on_the_invoice_beats_the_rule():
    """Sääntö on arvaus nimestä, laskun kanta koskee tätä ostoa.

    Elisalle ei ole sääntöä lainkaan, joten kanta olisi 0 % ja koko summa
    menisi kuluksi - 6,50 euron vähennyskelpoinen vero jäisi kirjaamatta.
    """
    inv = invoice(
        supplier_name="Elisa Oyj",
        total_amount=Decimal("31.98"),
        vat_rate=Decimal("0.255"),
        net_amount=Decimal("25.48"),
        vat_amount=Decimal("6.50"),
    )
    proposal = ib.propose_voucher(inv, CONFIG, journal_path="/nonexistent.csv")

    assert amount_on(proposal, "1763") == (Decimal("6.50"), Decimal("0.00"))
    assert amount_on(proposal, "2871") == (Decimal("0.00"), Decimal("31.98"))
    assert any("luettu laskulta" in warning for warning in proposal.warnings)


def test_a_rate_read_from_the_invoice_is_not_reported_as_missing():
    """Huomautus hylätystä säännöstä koski kantaa, joka nyt tulee laskulta."""
    inv = invoice(
        supplier_name="Tuntematon Oy",
        total_amount=Decimal("31.98"),
        vat_rate=Decimal("0.255"),
    )
    proposal = ib.propose_voucher(inv, CONFIG, journal_path="/nonexistent.csv")

    assert not any("Anna kanta menotilin" in w for w in proposal.warnings)


def test_zero_percent_on_a_reverse_charge_invoice_is_not_a_conflict():
    """Käännetyssä verovelvollisuudessa laskulle painetaan juuri "ALV 0 %"."""
    inv = invoice(
        supplier_name="Hetzner Online GmbH",
        total_amount=Decimal("20.17"),
        vat_rate=Decimal(0),
        net_amount=Decimal("20.17"),
        vat_amount=Decimal("0.00"),
    )
    proposal = ib.propose_voucher(inv, CONFIG, journal_path="/nonexistent.csv")

    assert proposal.is_reverse_charge
    assert not any("Tarkista kumpi pätee" in w for w in proposal.warnings)
    # Kanta pysyy säännön antamana: summa on veroton ja vero kirjataan
    # molemmille puolille.
    assert amount_on(proposal, "1763") == (Decimal("5.14"), Decimal("0.00"))


def test_vat_charged_on_a_reverse_charge_supplier_is_flagged():
    inv = invoice(
        supplier_name="Hetzner Online GmbH",
        total_amount=Decimal("20.17"),
        vat_rate=Decimal("0.255"),
    )
    proposal = ib.propose_voucher(inv, CONFIG, journal_path="/nonexistent.csv")

    assert any("Tarkista kumpi pätee" in w for w in proposal.warnings)


def test_a_receipt_paid_from_ones_own_pocket_is_owed_to_the_shareholder():
    """Omalla kortilla maksettu kuitti ei ole velkaa toimittajalle.

    Tavara on yhtiön ja raha lähti omasta pussista, joten velka on
    osakkaalle ja kuittautuu vasta kun yhtiö maksaa korvauksen.
    """
    inv = invoice(
        supplier_name="Apple Distribution International Ltd",
        total_amount=Decimal("9.99"),
        vat_rate=Decimal("0.255"),
        net_amount=Decimal("7.96"),
        vat_amount=Decimal("2.03"),
    )
    proposal = ib.propose_voucher(
        inv, CONFIG, journal_path="/nonexistent.csv",
        liability_account="2941 Velat osakkaille",
    )

    assert amount_on(proposal, "2941") == (Decimal("0.00"), Decimal("9.99"))
    assert amount_on(proposal, "2871") is None
    assert proposal.balances


def test_the_creditor_survives_setting_the_expense_account():
    """Menotilin asettaminen rakentaa rivit uudelleen; velkoja ei saa vaihtua."""
    inv = invoice(
        supplier_name="Tuntematon Oy",
        total_amount=Decimal("9.99"),
    )
    proposal = ib.propose_voucher(
        inv, CONFIG, journal_path="/nonexistent.csv",
        liability_account="2941 Velat osakkaille",
    )
    proposal.set_expense_account("7660 Atk-ohjelmistot", vat_rate="0.255")

    assert amount_on(proposal, "2941") == (Decimal("0.00"), Decimal("9.99"))
    assert amount_on(proposal, "2871") is None


def test_a_profile_account_gets_its_name_from_the_chart():
    """Profiilin tili on pelkkä numero; päiväkirjassa tili on numero ja nimi."""
    inv = invoice(supplier_name="Tuntematon Oy", suggested_debit_account=7660)
    proposal = ib.propose_voucher(inv, CONFIG, journal_path="/nonexistent.csv")

    assert proposal.rows[0]["Tili"].startswith("7660 ")


# --- menotili kirjanpidon historiasta ---------------------------------


def a_ledger(tmp_path, rows):
    """Pieni accounting.db, jossa on annetut vientirivit."""
    import sqlite3

    path = tmp_path / "accounting.db"
    con = sqlite3.connect(str(path))
    con.execute(
        "create table journal_entries (id integer primary key, year text, "
        "tosite text, pvm text, tili text, selite text, debet real, kredit real)"
    )
    for tili, selite, debet in rows:
        con.execute(
            "insert into journal_entries (year,tosite,pvm,tili,selite,debet,kredit) "
            "values ('2026','T1/26','01.01.2026',?,?,?,0)",
            (tili, selite, debet),
        )
    con.commit()
    con.close()
    return str(path)


def test_the_account_is_learned_from_how_this_supplier_was_booked_before():
    """Sääntö ja profiili ovat arvauksia; kirjanpito on tehtyjä päätöksiä."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        import pathlib

        db = a_ledger(
            pathlib.Path(tmp),
            [
                ("8530 Datasiirtokulut", "Sent money to DNA Oyj", 19.84),
                ("8530 Datasiirtokulut", "DNA internet", 19.84),
            ],
        )
        account, counts = LEARN_ACCOUNT("DNA Oyj", CONFIG, db_path=db)

    assert account == "8530 Datasiirtokulut"
    assert counts == {"8530 Datasiirtokulut": 2}


def test_the_default_account_is_not_learned():
    """Oletustili historiassa tarkoittaa, ettei kukaan valinnut mitään.

    Sen oppiminen toistaisi päättämättömyyden uusille laskuille.
    """
    import pathlib
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        db = a_ledger(
            pathlib.Path(tmp),
            [("8560 Rahaliikenteen kulut", "Sent money to Elisa Oyj", 32.78)],
        )
        account, counts = LEARN_ACCOUNT("Elisa Oyj", CONFIG, db_path=db)

    assert account is None
    assert counts == {}


def test_a_receivable_is_not_an_expense_account():
    """1701 Myyntisaamiset osui Applen hakuun, koska Applelta tulee myös tuloa."""
    import pathlib
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        db = a_ledger(
            pathlib.Path(tmp),
            [
                ("1701 Myyntisaamiset", "Apple podcasts toukokuu", 16.71),
                ("7660 Atk-ohjelmistot", "Apple Podcasters Program", 15.93),
            ],
        )
        account, _ = LEARN_ACCOUNT(
            "Apple Distribution International Ltd", CONFIG, db_path=db
        )

    assert account == "7660 Atk-ohjelmistot"


def test_the_supplier_is_recognised_by_its_first_real_word():
    """Korttitapahtumassa lukee "Apple", ei "Distribution"."""
    assert ib._supplier_key("Apple Distribution International Ltd") == "Apple"
    assert ib._supplier_key("Hetzner Online GmbH") == "Hetzner"
    assert ib._supplier_key("Oy Testi Ab") == "Testi"
    assert ib._supplier_key("Oy") is None


def test_a_partial_word_is_not_a_supplier_match():
    """Sanaraja estää sen, että "Moi" osuisi keskelle toista sanaa."""
    import pathlib
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        db = a_ledger(
            pathlib.Path(tmp),
            [("8510 Matkapuhelinkulut", "Moitteeton Palvelu Oy", 10.00)],
        )
        account, _ = LEARN_ACCOUNT("Moi Mobiili Oy", CONFIG, db_path=db)

    assert account is None


def test_history_fills_in_when_the_rule_gives_a_liability(monkeypatch):
    """Maventan sääntö antaa 2871, joka on mahdoton laskun menotiliksi."""
    config = dict(CONFIG)
    config["outgoing_rules"] = [
        {"keywords": ["Maventa"], "account": "2871 Ostovelat", "vat_type": "standard"}
    ]
    monkeypatch.setattr(
        ib,
        "account_from_history",
        lambda *a, **k: ("8380 Taloushallintopalvelut", {"8380 Taloushallintopalvelut": 3}),
    )

    proposal = ib.propose_voucher(invoice(), config, journal_path="/nonexistent.csv")

    assert proposal.rows[0]["Tili"] == "8380 Taloushallintopalvelut"
    assert not proposal.needs_account
    assert any("päätelty kirjanpidosta" in w for w in proposal.warnings)


def test_a_working_rule_is_not_overridden_by_history(monkeypatch):
    """Historiaa käytetään vain kun sääntö ei tiedä, ei sen ohi."""
    monkeypatch.setattr(
        ib, "account_from_history", lambda *a, **k: ("9999 Väärä", {"9999 Väärä": 9})
    )

    proposal = ib.propose_voucher(invoice(), CONFIG, journal_path="/nonexistent.csv")

    assert proposal.rows[0]["Tili"] == "8380 Taloushallintopalvelut"


def test_a_dollar_invoice_is_flagged_before_it_becomes_euros():
    """48 dollaria kirjautuisi 48 euroksi, mikä on noin kymmenen prosenttia liikaa."""
    inv = invoice(
        supplier_name="Obsidian", total_amount=Decimal("48.00"), currency="USD"
    )
    proposal = ib.propose_voucher(inv, CONFIG, journal_path="/nonexistent.csv")

    assert any("valuutta on USD" in w for w in proposal.warnings)


def test_appended_rows_carry_a_per_row_marker_and_old_rows_stay_literal(tmp_path):
    from rebuild_accounting import read_prior_journal

    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "01.01.2026;ML1/26;1910 Pankkitili 1;'Vendor literal;5,00;\n",
        encoding="utf-8",
    )
    inv = invoice()
    p = ib.propose_voucher(inv, CONFIG, year="2026", tosite="OL3/26")
    for r in p.rows:
        r["Selite"] = "=cmd|'/c calc'!A1"
    ib.append_voucher(str(journal), p)

    assert (tmp_path / "päiväkirja.csv.bak").exists()
    on_disk = journal.read_text(encoding="utf-8")
    assert ";'=cmd|" in on_disk  # escaped on disk
    rows = read_prior_journal(str(journal))
    assert rows[0]["Selite"] == "'Vendor literal"  # hand-typed row: left alone
    assert rows[1]["Selite"] == "=cmd|'/c calc'!A1"  # our row: unescaped


def test_marker_column_migration_keeps_multiline_descriptions_intact(tmp_path):
    import csv as csv_module

    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        '01.01.2026;ML1/26;1910 Pankkitili 1;"rivi yksi\nrivi kaksi";5,00;\n'
        "\n"
        "02.01.2026;ML2/26;1910 Pankkitili 1;toinen;6,00;\n",
        encoding="utf-8",
    )
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL3/26")
    ib.append_voucher(str(journal), p)
    with open(journal, encoding="utf-8", newline="") as f:
        rows = list(csv_module.DictReader(f, delimiter=";"))
    assert rows[0]["Selite"] == "rivi yksi\nrivi kaksi"
    assert rows[0]["Kirjanpito Escaped"] == ""
    assert rows[1]["Selite"] == "toinen"
    assert rows[-1]["Kirjanpito Escaped"] == "v1"


# -- kaatumisen kesto -------------------------------------------------------


def _crash_on_replace(monkeypatch):
    import paths

    def broken(*args):
        raise OSError("virtakatko")

    monkeypatch.setattr(paths.os, "replace", broken)


def test_interrupted_append_leaves_journal_untouched(tmp_path, monkeypatch):
    """Katkennut lisäys ei saa jättää puolikasta tositetta: duplikaattitarkistus
    estäisi sen jälkeen kirjaamasta laskua uudelleen."""
    journal = tmp_path / "päiväkirja.csv"
    original = (
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €;" + ib.MARKER_COLUMN + "\n"
        "01.01.2026;ML1/26;1910 Pankkitili 1;Vanha;5,00;;\n"
    )
    journal.write_text(original, encoding="utf-8")
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL9/26")

    _crash_on_replace(monkeypatch)
    with pytest.raises(OSError):
        ib.append_voucher(str(journal), p)
    assert journal.read_text(encoding="utf-8") == original
    assert sorted(os.listdir(tmp_path)) == ["päiväkirja.csv"]

    monkeypatch.undo()
    assert ib.append_voucher(str(journal), p) == len(p.rows)


def test_interrupted_marker_migration_keeps_original_journal(tmp_path, monkeypatch):
    journal = tmp_path / "päiväkirja.csv"
    original = (
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "01.01.2026;ML1/26;1910 Pankkitili 1;Vanha;5,00;\n"
    )
    journal.write_text(original, encoding="utf-8")
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL9/26")

    _crash_on_replace(monkeypatch)
    with pytest.raises(OSError):
        ib.append_voucher(str(journal), p)
    assert journal.read_text(encoding="utf-8") == original


def test_existing_backup_is_not_replaced(tmp_path):
    """migrate_legacy_csv tunnistaa .bak:n alkuperäiseksi päiväkirjaksi."""
    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    backup = tmp_path / "päiväkirja.csv.bak"
    backup.write_text("ALKUPERÄINEN", encoding="utf-8")
    ib.append_voucher(str(journal), ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL9/26"))
    assert backup.read_text(encoding="utf-8") == "ALKUPERÄINEN"


def test_append_to_empty_existing_journal_writes_header(tmp_path):
    from rebuild_accounting import read_prior_journal

    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("", encoding="utf-8")
    p = ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL9/26")
    ib.append_voucher(str(journal), p)
    assert len(read_prior_journal(str(journal))) == len(p.rows)


def test_append_preserves_crlf_and_journal_mode(tmp_path):
    journal = tmp_path / "päiväkirja.csv"
    head = "Pvm;Tosite;Tili;Selite;Debet €;Kredit €;" + ib.MARKER_COLUMN + "\r\n"
    old = "01.01.2026;ML1/26;1910 Pankkitili 1;Vanha;5,00;;\r\n"
    journal.write_bytes((head + old).encode("utf-8"))
    os.chmod(journal, 0o640)
    ib.append_voucher(str(journal), ib.propose_voucher(invoice(), CONFIG, year="2026", tosite="OL9/26"))
    assert journal.read_bytes().startswith((head + old).encode("utf-8"))
    assert os.stat(journal).st_mode & 0o777 == 0o640
