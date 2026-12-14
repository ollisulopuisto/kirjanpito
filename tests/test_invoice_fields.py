"""Kenttien poiminta sanalaatikoista.

Sanalaatikot rakennetaan käsin, jotta testit eivät riipu PDF-tiedostoista
eivätkä OCR-malleista.
"""

import os
import sys
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import invoice_fields as F


def w(text, x0, top, width=40.0, height=10.0, page=1):
    return {
        "text": text,
        "x0": x0,
        "x1": x0 + width,
        "top": top,
        "bottom": top + height,
        "page": page,
        "width": 595.0,
        "height": 842.0,
    }


def row_of(texts, top, start=50.0, step=60.0):
    return [w(t, start + i * step, top) for i, t in enumerate(texts)]


# --------------------------------------------------------------------------
# Rivitys ja otsikot
# --------------------------------------------------------------------------


def test_rows_group_by_vertical_overlap():
    words = row_of(["Eräpäivä", "14.08.2026"], top=100) + row_of(["Viite", "12345"], top=200)
    grouped = F.rows(words)
    assert len(grouped) == 2
    assert [x["text"] for x in grouped[0]] == ["Eräpäivä", "14.08.2026"]


def test_multi_word_labels_are_found():
    """"Laskun numero" on kaksi erillistä sanalaatikkoa.

    Yhtä laatikkoa kerrallaan vertaava haku ei löytäisi otsikkoa lainkaan.
    """
    words = row_of(["Laskun", "numero", "14032575"], top=100)
    assert F.find_invoice_number(words) == "14032575"


def test_label_must_match_a_whole_word():
    """"yht" ei saa osua sanaan "Yhteystiedot".

    Osajonovertailu poimi loppusummaksi luvun väärältä riviltä, koska
    "Yhteystiedot" ja "Eläkevakuutusyhtiö" kelpasivat summan otsikoksi.
    """
    misleading = row_of(["Yhteystiedot", "2620,00"], top=100)
    assert F.find_labels(misleading, ("yht",)) == []

    genuine = row_of(["Yht.", "14,90"], top=200)
    assert F.find_labels(genuine, ("yht",))


# --------------------------------------------------------------------------
# Arvon sijainti suhteessa otsikkoon
# --------------------------------------------------------------------------


def test_value_is_read_from_the_right_of_the_label():
    words = row_of(["Eräpäivä", "14.08.2026"], top=100)
    assert F.find_date(words, F.DUE_DATE_LABELS) == date(2026, 8, 14)


def test_value_may_sit_below_the_label():
    words = [w("Eräpäivä", 50, 100), w("14.08.2026", 52, 112)]
    assert F.find_date(words, F.DUE_DATE_LABELS) == date(2026, 8, 14)


def test_flat_text_is_used_when_position_does_not_help():
    """Sijainti ja lukujärjestys epäonnistuvat eri tilanteissa."""
    assert F.find_date([], F.DUE_DATE_LABELS, "Eräpäivä: 14.08.2026") == date(2026, 8, 14)
    assert F.find_invoice_number([], "Laskun numero 14032575") == "14032575"


# --------------------------------------------------------------------------
# Tarkisteet karsivat vääriä osumia
# --------------------------------------------------------------------------


def test_reference_requires_a_valid_checksum():
    good = row_of(["Viitenumero", "765090385083"], top=100)
    assert F.find_reference(good) == "765090385083"

    bad = row_of(["Viitenumero", "765090385084"], top=100)
    assert F.find_reference(bad) is None


def test_reference_split_across_boxes_is_reassembled():
    """Viite painetaan viiden numeron ryhmiin, jolloin se hajoaa laatikoiksi."""
    words = row_of(["Viitenumero", "7650", "90385", "083"], top=100)
    assert F.find_reference(words) == "765090385083"


def test_iban_is_extended_until_the_checksum_passes():
    """Ahne lauseke nappaa seuraavan sanan mukaan ja tarkiste kaatuu.

    Tämä pudotti IBANin osuvuuden 28 prosenttiin, kunnes ehdokasta ryhdyttiin
    lyhentämään kunnes MOD-97 menee läpi.
    """
    text = "IBAN FI83 8000 0710 1841 88 Viitenumero 765090385083"
    assert F.find_iban([], text) == "FI8380000710184188"


def test_own_iban_is_skipped():
    text = "IBAN FI83 8000 0710 1841 88"
    assert F.find_iban([], text, own_ibans=("FI8380000710184188",)) is None


def test_ytunnus_requires_checksum_and_skips_our_own():
    words = row_of(["Y-tunnus", "3478209-8"], top=100)
    assert F.find_ytunnus(words) == "3478209-8"
    assert F.find_ytunnus(words, own_ytunnus="3478209-8") is None

    invalid = row_of(["Y-tunnus", "3478209-7"], top=100)
    assert F.find_ytunnus(invalid) is None


# --------------------------------------------------------------------------
# Loppusumma
# --------------------------------------------------------------------------


def test_total_takes_the_last_amount_on_the_label_row():
    """Rivillä on veroton summa, vero ja maksettava - viimeinen on maksettava."""
    words = row_of(["Yhteensä", "30,23", "7,26", "37,49"], top=100)
    assert F.find_total(words) == Decimal("37.49")


def test_total_prefers_the_more_specific_label():
    words = (
        row_of(["Summa", "100,00"], top=100)
        + row_of(["Maksettava", "124,00"], top=140)
    )
    assert F.find_total(words) == Decimal("124.00")


def test_total_parses_finnish_thousands():
    words = row_of(["Maksettava", "1.234,56"], top=100)
    assert F.find_total(words) == Decimal("1234.56")


# --------------------------------------------------------------------------
# Toimittajan nimi
# --------------------------------------------------------------------------


def test_supplier_name_comes_from_the_left_margin():
    words = (
        row_of(["Maventa", "Oy"], top=50, start=40)
        + row_of(["Ratapihantie", "11"], top=64, start=40)
    )
    assert F.find_supplier_name(words) == "Maventa Oy"


def test_our_own_name_is_not_the_supplier():
    words = row_of(["Esimerkki", "Oy"], top=50, start=40)
    assert F.find_supplier_name(words, own_names=("Esimerkki",)) is None


def test_a_row_may_hold_several_labels():
    """Taulukon rivi "Päivämäärä | Laskun numero" sisältää kaksi otsikkoa.

    Jos rivistä otetaan vain ensimmäinen osuma, laskun numeroksi luetaan
    päivämäärän solu.
    """
    # Solun arvo on solun vasemmassa reunassa, eli otsikon ALKUKOHDASSA:
    # "12810" on linjassa sanan "Laskun" kanssa, ei sanan "numero".
    header = row_of(["Päivämäärä", "Laskun", "numero"], top=100, start=300, step=70)
    values = [w("20.3.2025", 300, 116), w("12810", 370, 116)]
    words = header + values

    assert F.find_invoice_number(words) == "12810"
    assert F.find_date(words, F.INVOICE_DATE_LABELS) == date(2025, 3, 20)


def test_invoice_number_length_is_bounded():
    """Viivakoodialueen 20-numeroinen jäänne ei ole laskunumero."""
    words = row_of(["Laskun", "numero", "11118888222200001111"], top=100)
    assert F.find_invoice_number(words) is None


def test_reference_printed_in_groups_below_the_label():
    """Tilisiirtolomakkeen VIITENUMERO-sarakkeen alla viite on ryhmissä.

    Vain ensimmäinen ryhmä on otsikon sarakkeessa, joten sarakekohtainen
    below() palauttaa pelkän "246":n ja viite jää löytymättä.
    """
    header = row_of(["VIITENUMERO", "EURO", "YHTEENSÄ"], top=100, start=60, step=90)
    value = row_of(["246", "22873", "90000", "20007"], top=118, start=60, step=45)

    assert F.find_reference(header + value) == "246228739000020007"


def test_the_row_below_is_a_fallback_not_a_first_choice():
    """Jos alapuolinen rivi kokeiltaisiin ensin, se nappaisi arvon myös
    silloin kun oikea arvo on otsikon oikealla puolella - viite putosi
    88 %:sta 76 %:iin ennen kuin järjestys korjattiin."""
    words = (
        row_of(["Viitenumero", "765090385083"], top=100, start=60)
        + row_of(["1234561"], top=118, start=60)
    )
    assert F.find_reference(words) == "765090385083"


def test_due_date_label_order_decides_between_two_columns():
    """Rivillä voi olla kaksi päivämääräotsikkoa vierekkäin.

    Kun eräpäivä osuu viikonlopulle, laskulla on sekä "Eräpäivä" että
    "Viivästyskoroton maksupäivä". Maksun kannalta oikea on jälkimmäinen, ja
    se on myös se jonka tilisiirron viivakoodi koodaa.
    """
    header = (
        row_of(["Eräpäivä"], top=100, start=60)
        + row_of(["Viivästyskoroton", "maksupäivä"], top=100, start=200, step=90)
    )
    values = [w("31.05.2025", 60, 118), w("02.06.2025", 200, 118)]

    assert F.find_date(header + values, F.DUE_DATE_LABELS) == date(2025, 6, 2)


def test_plain_due_date_still_wins_when_it_is_the_only_one():
    words = row_of(["Eräpäivä", "14.08.2026"], top=100)
    assert F.find_date(words, F.DUE_DATE_LABELS) == date(2026, 8, 14)


def test_reference_stops_at_the_next_cell():
    """Alapuolinen rivi jatkuu seuraavaan sarakkeeseen.

    Tilisiirron alarivi on "Viitenumero | Eräpäivä | Yhteensä", ja ilman
    katkaisua viite liimautui eräpäivään ja summaan 20-numeroiseksi jonoksi,
    joka läpäisi tarkisteen sattumalta.
    """
    header = (
        row_of(["Viitenumero"], top=100, start=60)
        + row_of(["Eräpäivä"], top=100, start=260)
        + row_of(["Yhteensä"], top=100, start=400)
    )
    values = [
        w("10", 60, 118), w("00290", 100, 118),
        w("17.03.2025", 260, 118), w("8 032,00", 400, 118),
    ]
    assert F.find_reference(header + values) == "1000290"


def test_invoice_number_accepts_short_and_prefixed_forms():
    """Alaraja 3 hylkäsi 31 oikeaa laskua, joiden numerointi alkaa ykkösestä,
    ja etuliitteen 3 merkin raja hylkäsi "RPiDK-184171"."""
    assert F.find_invoice_number(row_of(["Laskun", "numero", "2"], top=100)) == "2"
    assert (
        F.find_invoice_number(row_of(["Invoice", "Number:", "RPiDK-184171"], top=100))
        == "RPiDK-184171"
    )


def test_invoice_number_upper_bound_still_holds():
    """Yläraja on se joka torjuu viivakoodialueen jäänteen."""
    words = row_of(["Laskun", "numero", "11118888222200001111"], top=100)
    assert F.find_invoice_number(words) is None


# --------------------------------------------------------------------------
# Toimittajan nimi tilisiirtolomakkeelta
# --------------------------------------------------------------------------


def test_giro_form_label_is_not_part_of_the_supplier_name():
    """Lomakkeessa otsikko ja nimi ovat samalla rivillä.

    DNA:n laskulta luettiin toimittajaksi "Mottagare DNA Oyj", koska rivitys
    ottaa saajan ruudun otsikon mukaan nimeen.
    """
    words = row_of(["Mottagare", "DNA", "Oyj"], top=617, start=31)
    assert F.find_supplier_name(words) == "DNA Oyj"


def test_the_payer_box_is_never_the_supplier():
    """Maksajan ruutu on ostaja itse.

    Otsikon riisuminen tekisi maksajan rivistä kelvollisen toimittajan: se
    päättyy yhtiömuotoon siinä missä saajan rivikin.
    """
    words = row_of(["nimi", "ja", "PELITEORIA", "OY"], top=650, start=42)
    assert F.find_supplier_name(words) is None


def test_a_bare_company_suffix_is_not_a_name():
    """Riisumisen jälkeen "Saaja Oy" olisi pelkkä "Oy"."""
    assert F.find_supplier_name(row_of(["Saaja", "Oy"], top=100, start=40)) is None


# --------------------------------------------------------------------------
# Veroerittely
# --------------------------------------------------------------------------


def test_vat_breakdown_on_one_line():
    """Elisan veroerittely: kanta, veroton, vero ja verollinen samalla rivillä."""
    text = "Veroerittely\nALV 25,5 % 25,48 6,50 31,98\n"
    result = F.find_vat([], text, total=Decimal("31.98"))
    assert result["vat_rate"] == Decimal("0.255")
    assert result["net_amount"] == Decimal("25.48")
    assert result["vat_amount"] == Decimal("6.50")


def test_vat_breakdown_with_three_decimals():
    """DNA painaa erittelyn kolmella desimaalilla.

    parse_amount lukisi "23,888" tuhaterottimena luvuksi 23888, ja _MONEY_RE
    ei löydä riviltä yhtään lukua.
    """
    text = "Verokantaerittely\nALV 25,5% 23,888 6,092 29,980\n"
    result = F.find_vat([], text, total=Decimal("29.98"))
    assert result["net_amount"] == Decimal("23.89")
    assert result["vat_amount"] == Decimal("6.09")
    # Velaksi kirjataan loppusumma, joten osien on summauduttava siihen.
    assert result["net_amount"] + result["vat_amount"] == Decimal("29.98")


def test_vat_amount_alone_is_enough_when_the_total_is_known():
    """Applen kuitissa kanta ja vero ovat eri riveillä eikä verotonta ole."""
    text = "iCloud 9,99 €\nALV 25,5 % veloitettu\n2,03 €\n"
    result = F.find_vat([], text, total=Decimal("9.99"))
    assert result["net_amount"] == Decimal("7.96")
    assert result["vat_amount"] == Decimal("2.03")


def test_vat_rate_in_a_table_cell_without_the_word():
    """Maventan erittely on otsikkorivi ja sen alla pelkkä "25,5% 2,80 0,71 3,51"."""
    text = "Verokanta Veroton hinta Alv Verollinen hinta\n25,5% 2,80 0,71 3,51\n"
    result = F.find_vat([], text, total=Decimal("3.51"))
    assert result["vat_rate"] == Decimal("0.255")
    assert result["vat_amount"] == Decimal("0.71")


def test_a_discount_percentage_is_not_a_vat_rate():
    """Alennusprosentti on laskulla samannäköinen kuin kanta."""
    text = "Alennusprosentti: 81,65%\nAlennus 81,65 8,35 90,00\n"
    assert F.find_vat([], text, total=Decimal("90.00")) == {}


def test_a_split_that_does_not_add_up_is_rejected():
    """Rivikohtainen välisumma ei ole erittely, vaikka kanta olisi vieressä.

    Väärin luettu erittely olisi pahempi kuin puuttuva: kirjaus käyttäisi sitä
    sellaisenaan eikä johtaisi jakoa kannasta.
    """
    text = "ALV 25,5 % 7,99 2,04 10,03\n"
    result = F.find_vat([], text, total=Decimal("31.98"))
    assert result == {"vat_rate": Decimal("0.255")}
    assert "vat_amount" not in result


def test_mixed_rates_without_a_matching_breakdown_give_no_rate():
    """Kahta kantaa ei voi kuvata yhdellä luvulla."""
    text = "ALV 25,5 % 10,00 2,55 12,55\nALV 14 % 10,00 1,40 11,40\n"
    assert F.find_vat([], text, total=Decimal("99.00")) == {}


def test_a_written_month_is_a_date():
    """Applen kuiteissa ei ole numeroista päiväystä lainkaan."""
    text = "Lasku\n6. elokuuta 2026\n"
    assert F.find_date([], ("Lasku",), text) == date(2026, 8, 6)


# --------------------------------------------------------------------------
# Kellonaika ja päiväys eivät ole rahaa
# --------------------------------------------------------------------------


def test_a_clock_time_is_not_the_total():
    """Sähköpostikuitin lähetysaika voitti oikean summan.

    Googlen 0,38 euron maksukuitista luettiin 20,52 euroa, koska varareitti
    ottaa sivun suurimman luvun ja "at 20.52" näyttää rahalta.
    """
    text = (
        "From: Google Payments Saturday 1. Aug at 20.52\n"
        "Maksusi 0,38 € lisättiin palveluun Google Cloud Platform 1.8.2026.\n"
    )
    assert F.find_total([], text) == Decimal("0.38")


def test_a_date_is_not_the_total():
    """Päiväyksen alku "04.08" osuu rahalausekkeeseen."""
    text = "Paketti on rekisteröity 04.08.2026\nHinta 12,50 €\n"
    assert F.find_total([], text) == Decimal("12.50")


def test_finnish_clock_prefixes_are_recognised():
    assert list(F.money_in_text("Lähetetty klo 21.56 ja summa 9,99")) == [
        Decimal("9.99")
    ]
    assert list(F.money_in_text("kello 13.20, maksettu 4,50")) == [Decimal("4.50")]


def test_a_real_amount_after_a_time_is_still_read():
    """Suodatus koskee kellonaikaa itseään, ei kaikkea sen jälkeistä."""
    amounts = list(F.money_in_text("at 20.52 the total was 31,98 EUR"))
    assert amounts == [Decimal("31.98")]


# --------------------------------------------------------------------------
# Sähköpostikuitin lähetyspäivä
# --------------------------------------------------------------------------


def test_the_email_header_date_is_read_when_there_is_no_other():
    """Kuittisähköpostissa ei ole laskun päiväystä lainkaan."""
    text = "From: Wise | noreply@wise.com Thursday 18. Jun at 14.19\nTo: olli@\n"
    assert F.find_email_date(text, date(2026, 8, 3)) == date(2026, 6, 18)


def test_the_year_comes_from_when_the_receipt_was_saved():
    """Otsikkorivillä ei ole vuotta."""
    text = "Saturday 1. Aug at 20.52"
    assert F.find_email_date(text, date(2026, 8, 2)) == date(2026, 8, 1)


def test_a_december_receipt_saved_in_january_belongs_to_the_year_before():
    """Kuitti tallennetaan lähetyspäivänä tai sen jälkeen, ei ennen."""
    text = "Monday 20. Dec at 9.10"
    assert F.find_email_date(text, date(2027, 1, 5)) == date(2026, 12, 20)


def test_no_header_date_is_not_an_error():
    assert F.find_email_date("Lasku 12,50 EUR", date(2026, 8, 3)) is None
    assert F.find_email_date("Thursday 18. Jun at 14.19", None) is None
