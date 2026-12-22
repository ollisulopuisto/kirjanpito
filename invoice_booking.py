"""Saapuneesta laskusta ehdotus kirjaukseksi.

Tämä on se puuttuva pala, joka yhdistää laskujen lukemisen kirjanpitoon.
Osat olivat valmiina - noutaminen (maventa_client), säilytys (retention),
lukeminen (pdf_parser, finvoice_parser) - mutta mikään ei tehnyt niistä
vientejä, joten parse_pdf_invoice():lla ei ollut yhtään kutsujaa.

MIHIN KIRJAUS MENEE

Ei accounting.db:hen. Kanta on jälleenrakennuksen tuotos, ei lähde:
rebuild_accounting kirjoittaa sinne ja poistaa lopuksi kaikki tilikauden
tositteet, joita sen omassa tuloksessa ei ole ("Prune any database vouchers
for this year that are no longer in this rebuild"). Kantaan lisätty lasku
katoaisi seuraavassa ajossa.

Ostolaskut kuuluvat tiedostoon <tilikausi>/päiväkirja.csv, joka on
jälleenrakennuksen syöte. Siellä ne myös sulkevat kehän: kun lasku on
kirjattu velaksi tilille 2871 ja maksu myöhemmin näkyy tiliotteella,
rebuild_accounting tunnistaa tositteen ostolaskuksi ja rakentaa
maksutositteen, joka kuittaa velan ja kirjaa Wisen palkkion.

MUOTO

Vienti noudattaa kirjanpidossa jo käytettyä tapaa (esim. OL2/26):

    30.06.2026;OL2/26;8380 Taloushallintopalvelut;Maventa Oy - ...;8,40;
    30.06.2026;OL2/26;1763 Arvonlisäverosaamiset;Maventa Oy - ...;2,16;
    30.06.2026;OL2/26;2871 Ostovelat;Maventa Oy - ...;;10,56

Käännetyssä verovelvollisuudessa (ulkomainen myyjä) laskun summa on veroton:
koko summa menee kuluksi, ja vero kirjataan sekä saamiseksi 1763:lle että
velaksi 2939:lle, jolloin ne kumoavat toisensa. Tämä on sama käsittely kuin
rebuild_accounting.py tekee tiliotteelta luetuille tapahtumille.

MITÄ TÄMÄ EI TEE

Ei kirjaa mitään itse. propose_voucher() palauttaa ehdotuksen huomioineen,
ja append_voucher() kirjoittaa sen vasta erikseen kutsuttuna. Kirjanpitoon
ei lisätä rivejä ilman että joku on katsonut niitä.
"""

import csv
import datetime
import io
import os
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from csv_safety import MARKER_COLUMN, MARKER_VALUE, escape_cell
from paths import atomic_write

JOURNAL_FIELDS = ["Pvm", "Tosite", "Tili", "Selite", "Debet €", "Kredit €"]

VAT_RECEIVABLE = "1763 Arvonlisäverosaamiset"
VAT_PAYABLE = "2939 Arvonlisäverovelka"
DEFAULT_LIABILITY = "2871 Ostovelat"

CENT = Decimal("0.01")


def account_number(account):
    """Tilin numero merkkijonosta "8380 Taloushallintopalvelut"."""
    match = re.match(r"\s*(\d+)", str(account or ""))
    return int(match.group(1)) if match else None


def is_expense_like(account):
    """Kelpaako tili ostolaskun veloituspuoleksi.

    Ostolaskun vastatili on kulu (4000-8999) tai tase-erä, jolle hankinta
    aktivoidaan (1000-1999). Vastaan ei kelpaa velka tai oma pääoma (2xxx)
    eikä myyntitili (3xxx).

    Tarkistus on olemassa siksi, etta jälleenrakennuksen outgoing_rules
    vastaa eri kysymykseen kuin tämä: se kertoo, mille tilille TILIOTTEEN
    maksu kirjataan. Maventalle maksettu lasku osuu siellä oikein tilille
    2871 Ostovelat, koska maksu kuittaa velan. Samasta säännöstä laskulle
    haettu menotili tuottaisi tositteen, joka veloittaa ja hyvittää samaa
    velkatiliä - se täsmää, mutta ei tarkoita mitään.
    """
    num = account_number(account)
    if num is None:
        return False
    if 1000 <= num < 2000:
        return True
    return 4000 <= num < 9000


class BookingProposal:
    """Ehdotus yhdeksi tositteeksi, huomioineen.

    Huomiot eivät estä kirjaamista vaan kertovat, mitä ehdotuksessa on
    päätelty eikä luettu. Ne ovat se osa, joka ihmisen on tarkistettava.
    """

    __slots__ = (
        "invoice",
        "is_reverse_charge",
        "liability_account",
        "needs_account",
        "rows",
        "tosite",
        "total",
        "warnings",
    )

    def __init__(self, tosite, rows, warnings, invoice=None, needs_account=False,
                 total=None, is_reverse_charge=False,
                 liability_account=DEFAULT_LIABILITY):
        self.tosite = tosite
        self.total = total if total is not None else Decimal("0.00")
        self.rows = rows
        self.warnings = list(warnings)
        self.invoice = invoice
        # Kenelle velka jää. Ostolaskusta se on toimittaja, mutta omalla
        # kortilla maksetusta kuitista osakas - eikä kirjaus saa vaihtaa
        # velkojaa kesken tositteen, kun menotili asetetaan jälkikäteen.
        self.liability_account = liability_account
        # True kun menotiliä ei voitu päätellä kelvollisesti. Ehdotus on
        # olemassa katsottavaksi, mutta sitä ei kirjoiteta päiväkirjaan
        # ennen kuin tili on asetettu.
        self.needs_account = needs_account
        self.is_reverse_charge = is_reverse_charge

    def set_expense_account(self, account, vat_rate=None, is_reverse_charge=None):
        """Asettaa menotilin ja tarvittaessa verokannan ihmisen valinnan mukaan.

        Verokanta on erikseen asetettavissa, koska sääntö, joka antoi
        kelvottoman menotilin, antoi samalla kertaa verokannan - eikä
        sekään koske laskua. Oikean konfiguraation Maventa-sääntö on
        vat_type "none", mikä on oikein tiliotteen maksulle (vero on jo
        kirjattu laskun yhteydessä) ja väärin itse laskulle.
        """
        if not is_expense_like(account):
            raise ValueError(
                f"{account!r} ei kelpaa ostolaskun menotiliksi: odotettu "
                f"kulutili (4000-8999) tai tase-erä (1000-1999)."
            )

        self.needs_account = False
        self.warnings = [
            w for w in self.warnings if "enotiliä ei voitu päätellä" not in w
        ]

        if vat_rate is None:
            self.rows[0]["Tili"] = account
            return self

        # Kaannetty verovelvollisuus sailyy ellei sita nimenomaan muuteta.
        # Oletusarvo False olisi vaihtanut ulkomaisen laskun kotimaiseksi
        # hiljaa, ja vero olisi kadonnut velan puolelta.
        if is_reverse_charge is None:
            is_reverse_charge = self.is_reverse_charge
        self.is_reverse_charge = is_reverse_charge

        rows, extra = _build_rows(
            account=account,
            vat_rate=Decimal(str(vat_rate)),
            is_reverse_charge=is_reverse_charge,
            total=self.total,
            invoice=self.invoice,
            date_str=self.rows[0]["Pvm"],
            tosite=self.tosite,
            selite=self.rows[0]["Selite"],
            liability_account=self.liability_account,
        )
        self.rows = rows
        # Vanhat verokäsittelyä koskevat huomiot korvautuvat uusilla: kanta
        # on nyt päätetty, joten niiden toistaminen olisi suoraan väärin.
        self.warnings = [
            w
            for w in self.warnings
            if "jaettu kannalla" not in w
            and "Verokanta tulee samasta" not in w
            and "Käännetty verovelvollisuus" not in w
        ] + extra
        return self

    @property
    def debit_total(self):
        return sum((r["Debet €"] for r in self.rows), Decimal("0.00"))

    @property
    def credit_total(self):
        return sum((r["Kredit €"] for r in self.rows), Decimal("0.00"))

    @property
    def balances(self):
        return self.debit_total == self.credit_total

    def __repr__(self):
        return (
            f"BookingProposal({self.tosite!r}, {len(self.rows)} riviä, "
            f"{len(self.warnings)} huomiota)"
        )


def format_amount(value):
    """Desimaalipilkku ja kaksi desimaalia, kuten päiväkirjassa."""
    return f"{value.quantize(CENT, rounding=ROUND_HALF_UP):.2f}".replace(".", ",")


def parse_amount(text):
    if text is None or str(text).strip() == "":
        return Decimal("0.00")
    cleaned = str(text).replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return Decimal("0.00")


def read_journal(journal_path):
    """Päiväkirjan rivit sellaisenaan. Puuttuva tiedosto ei ole virhe."""
    if not os.path.exists(journal_path):
        return []
    with open(journal_path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def next_voucher_number(journal_path, year, prefix="OL", taken=()):
    """Seuraava vapaa tositenumero, esim. "OL3/26".

    Numerointi jatkaa tilikauden suurimmasta käytössä olevasta numerosta.
    Aukkoja ei täytetä: uudelleenkäytetty numero törmäisi arkistoituun
    tositteeseen, jonka joku on jo nähnyt sillä numerolla.

    taken on lisäjoukko jo käytettyjä numeroita. Päiväkirja ei nimittäin
    tunne kaikkia tilikauden tositteita: rebuild_accounting generoi omansa
    (ML34-36/26 ovat siellä kovakoodattuina), eivätkä ne näy päiväkirjassa
    lainkaan. Ilman tätä päiväkirjaan kirjoitettu ML34/26 törmäisi niistä
    ensimmäiseen ja kaksi eri tositetta kantaisi samaa numeroa.
    """
    suffix = str(year)[-2:]
    highest = 0
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)/{re.escape(suffix)}$")
    numbers = [(row.get("Tosite") or "").strip() for row in read_journal(journal_path)]
    numbers.extend(str(t).strip() for t in taken or ())
    for number in numbers:
        match = pattern.match(number)
        if match:
            highest = max(highest, int(match.group(1)))
    return f"{prefix}{highest + 1}/{suffix}"


def _build_rows(account, vat_rate, is_reverse_charge, total, invoice,
                date_str, tosite, selite, liability_account=DEFAULT_LIABILITY):
    """Tositteen rivit ja niita koskevat huomiot.

    Yhteinen sekä ensimmäiselle ehdotukselle että menotilin asettamiselle,
    jottei verokäsittely pääse eroamaan niiden välillä.
    """
    warnings = []

    def row(tili, debet=Decimal("0.00"), kredit=Decimal("0.00")):
        return {
            "Pvm": date_str,
            "Tosite": tosite,
            "Tili": tili,
            "Selite": selite,
            "Debet €": debet.quantize(CENT, rounding=ROUND_HALF_UP),
            "Kredit €": kredit.quantize(CENT, rounding=ROUND_HALF_UP),
        }

    rows = []
    if is_reverse_charge:
        # Ulkomainen myyjä ei veloita veroa: summa on veroton. Vero kirjataan
        # sekä saamiseksi että velaksi, jolloin ne kumoavat toisensa.
        vat = (total * vat_rate).quantize(CENT, rounding=ROUND_HALF_UP)
        rows.append(row(account, debet=total))
        if vat > Decimal("0.00"):
            rows.append(row(VAT_RECEIVABLE, debet=vat))
            rows.append(row(VAT_PAYABLE, kredit=vat))
        rows.append(row(liability_account, kredit=total))
        warnings.append(
            "Käännetty verovelvollisuus: laskun summa tulkitaan verottomaksi."
        )
        return rows, warnings

    if vat_rate > Decimal("0.00"):
        read_net = getattr(invoice, "net_amount", None)
        read_vat = getattr(invoice, "vat_amount", None)
        split_is_usable = (
            read_net is not None
            and read_vat is not None
            and (read_net + read_vat).quantize(CENT) == total.quantize(CENT)
        )

        if read_net is not None and read_vat is not None and not split_is_usable:
            # Velaksi kirjataan loppusumma, joka on se mitä maksetaan, joten
            # erittelyn on summauduttava siihen. Muuten tosite ei täsmäisi.
            warnings.append(
                f"Laskulta luettu veroton {format_amount(read_net)} + vero "
                f"{format_amount(read_vat)} ei täsmää loppusummaan "
                f"{format_amount(total)}; erittely johdettu loppusummasta. Tarkista."
            )

        if split_is_usable:
            net, vat = read_net, read_vat
        else:
            net = (total / (Decimal("1.00") + vat_rate)).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            vat = total - net
            if read_net is None or read_vat is None:
                warnings.append(
                    f"Veroerittelyä ei luettu laskulta; jaettu kannalla "
                    f"{(vat_rate * 100).quantize(Decimal('0.1'))} %."
                )
        rows.append(row(account, debet=net))
        rows.append(row(VAT_RECEIVABLE, debet=vat))
        rows.append(row(liability_account, kredit=total))
        return rows, warnings

    rows.append(row(account, debet=total))
    rows.append(row(liability_account, kredit=total))
    return rows, warnings


def _named_account(account):
    """Tili muodossa "7660 Atk-ohjelmistot, päivitykset ja ylläpito".

    Toimittajaprofiilin suggested_debit_account on pelkkä numero, mutta
    päiväkirjassa tili on numero ja nimi. Pelkkä numero täsmäytyisi oikein -
    get_tili_num lukee vain alun - mutta näkyisi raporteilla nimettömänä
    rivinä, joka ei muistuta mitään muuta tiliä kirjanpidossa.
    """
    text = str(account).strip()
    if not text.isdigit():
        return text

    from paths import project_root
    from rebuild_accounting import load_chart_of_accounts

    name = load_chart_of_accounts(project_root()).get(text)
    return f"{text} {name}" if name else text


def _supplier_key(supplier_name):
    """Toimittajan tunnistava sana, jolla se löytyy tiliotteen selitteestä.

    Ensimmäinen sana, joka ei ole yhtiömuoto: "Apple Distribution
    International Ltd" tunnistuu sanasta "Apple", joka on se, mikä
    korttitapahtumassa lukee. Pisin sana olisi "Distribution", joka ei osu
    mihinkään.
    """
    from invoice_fields import COMPANY_SUFFIXES

    for word in re.findall(r"[^\W\d_]+", supplier_name or "", re.UNICODE):
        if word.lower() in COMPANY_SUFFIXES:
            continue
        if len(word) >= 3:
            return word
    return None


def _usable_learned_account(account, default_account):
    """Kelpaako kirjanpidosta löytynyt tili menotiliksi.

    Oletustili suljetaan pois, vaikka se on kelvollinen kulutili. Sen
    esiintyminen historiassa ei kerro, että joku olisi valinnut sen - se on
    se, mikä tuli kun kukaan ei valinnut mitään. Sen oppiminen toistaisi
    päättämättömyyden uusille laskuille.

    Saamiset (1700-1999) eivät ole menotilejä, vaikka is_expense_like ne
    hyväksyy: 1701 Myyntisaamiset osui Applen hakuun, koska Applelta myös
    tulee tuloa.
    """
    number = account_number(account)
    if number is None:
        return False
    if (account or "").strip() == (default_account or "").strip():
        return False
    return 1000 <= number < 1700 or 4000 <= number < 9000


def account_from_history(supplier_name, config, db_path=None):
    """Menotili siitä, mille tilille tämän toimittajan ostot on kirjattu.

    Sääntö ja profiili ovat kumpikin jonkun aiemmin kirjoittamia arvauksia,
    mutta kirjanpito on tehtyjä päätöksiä. Kun kumpikaan ei tiedä, tämä
    tietää: DNA:n laskut on kirjattu tilille 8530 yhdeksän kertaa ja
    Hetznerin tilille 7660 viisitoista.

    Osuma haetaan riviltä eikä tositteelta. Tositetasolla haku poimi
    Hetznerin tositteista myös rivit, joilla luki jotain aivan muuta -
    Koulutus ja Työntekijäpalkat - koska ne sattuivat olemaan samassa
    tositteessa.

    Palauttaa (tili, laskurit) tai (None, {}).
    """
    import collections
    import re as _re
    import sqlite3

    key = _supplier_key(supplier_name)
    if not key:
        return None, {}

    if db_path is None:
        from paths import db_path as default_db_path

        db_path = default_db_path()
    if not os.path.exists(db_path):
        return None, {}

    default_account = (config or {}).get(
        "default_outgoing_account", "8560 Rahaliikenteen kulut"
    )
    pattern = _re.compile(rf"\b{_re.escape(key)}\b", _re.IGNORECASE)

    counts = collections.Counter()
    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute(
            "select tili, selite from journal_entries where debet > 0"
        )
        for tili, selite in rows:
            if not pattern.search(selite or ""):
                continue
            if _usable_learned_account(tili, default_account):
                counts[tili.strip()] += 1
    except sqlite3.DatabaseError:
        return None, {}
    finally:
        connection.close()

    if not counts:
        return None, {}
    return counts.most_common(1)[0][0], dict(counts)


def _rule_for_supplier(supplier_name, config, invoice_date):
    """Menotili, verokanta ja käännetty verovelvollisuus toimittajan nimestä.

    Käyttää jälleenrakennuksen omia sääntöjä, jotta laskusta ja tiliotteelta
    tehty kirjaus päätyy samalle tilille. Kaksi eri sääntökokoelmaa ajautuisi
    väistämättä erilleen.
    """
    from rebuild_accounting import resolve_transaction_details

    return resolve_transaction_details(
        supplier_name or "", True, invoice_date, config
    )


def _selite(invoice):
    supplier = (invoice.supplier_name or "Tuntematon toimittaja").strip()
    number = (invoice.invoice_number or "").strip()
    if number:
        return f"{supplier} - lasku {number}"
    description = (getattr(invoice, "description", None) or "").strip()
    return f"{supplier} - {description}" if description else supplier


def propose_voucher(invoice, config, year=None, tosite=None, journal_path=None,
                    liability_account=DEFAULT_LIABILITY):
    """Ehdotus tositteeksi saapuneesta laskusta.

    Palauttaa BookingProposalin. Ei kirjoita mitään.

    liability_account on se, kenelle velka jää. Oletus on toimittaja
    (2871 Ostovelat), mutta omalla kortilla maksettu kuitti on velkaa
    osakkaalle (2941): tavara on yhtiön, raha lähti omasta pussista, ja
    kuittautuu vasta kun yhtiö maksaa korvauksen.
    """
    warnings = []

    invoice_date = invoice.invoice_date
    if invoice_date is None:
        invoice_date = datetime.date.today()
        warnings.append(
            "Laskulta puuttuu päiväys; ehdotuksessa käytetään tätä päivää. Tarkista."
        )

    if year is None:
        from fiscal_year import label_for_date

        year = label_for_date(invoice_date)
    else:
        from fiscal_year import find_period

        period = find_period(invoice_date)
        if period is not None and period.label != str(year):
            warnings.append(
                f"Laskun päiväys {invoice_date.strftime('%d.%m.%Y')} kuuluu "
                f"tilikaudelle {period.label}, ei tilikaudelle {year}."
            )

    if tosite is None:
        if journal_path is None:
            from paths import data_dir

            journal_path = os.path.join(data_dir(year), "päiväkirja.csv")
        tosite = next_voucher_number(journal_path, year)

    total = invoice.total_amount or Decimal("0.00")
    if total <= Decimal("0.00"):
        warnings.append("Laskun loppusumma on nolla tai negatiivinen; tarkista lukeminen.")

    currency = (getattr(invoice, "currency", None) or "EUR").upper()
    if currency != "EUR":
        # Summa kirjataan sellaisenaan, koska muuntokurssia ei ole tässä.
        # Ilman huomautusta 48 dollaria kirjautuisi 48 euroksi.
        warnings.append(
            f"Laskun valuutta on {currency}, ei euro. Summa {format_amount(total)} "
            f"kirjataan sellaisenaan; muunna se ennen kirjaamista."
        )

    account, vat_rate, is_reverse_charge = _rule_for_supplier(
        invoice.supplier_name, config, invoice_date
    )
    default_account = (config or {}).get(
        "default_outgoing_account", "8560 Rahaliikenteen kulut"
    )
    if invoice.suggested_debit_account:
        account = _named_account(invoice.suggested_debit_account)
        warnings.append(
            f"Menotili {account} tulee toimittajaprofiilista, ei nimen perusteella."
        )
    elif not (invoice.supplier_name or "").strip():
        warnings.append(
            f"Toimittajan nimeä ei luettu, joten menotili on oletus: {account}."
        )
    elif not is_expense_like(account) or account.strip() == default_account.strip():
        # Sääntö ei tiedä: se antoi joko velkatilin (oikein tiliotteen
        # maksulle, mahdoton laskulle) tai oletuksen, joka tarkoittaa ettei
        # tälle toimittajalle ole sääntöä lainkaan. Kirjanpidossa on silti
        # tehtyjä päätöksiä samasta toimittajasta.
        learned, counts = account_from_history(invoice.supplier_name, config)
        if learned:
            others = sorted(
                (acc for acc in counts if acc != learned),
                key=lambda acc: -counts[acc],
            )
            note = (
                f"Menotili {learned} päätelty kirjanpidosta: tämän toimittajan "
                f"ostot on kirjattu sinne {counts[learned]} kertaa."
            )
            if others:
                note += " Muita käytettyjä: " + ", ".join(
                    f"{acc} ({counts[acc]})" for acc in others[:2]
                )
            warnings.append(note)
            account = learned

    needs_account = False
    if not is_expense_like(account):
        # outgoing_rules kertoo, mille tilille TILIOTTEEN maksu kirjataan.
        # Maventalle maksettu lasku osuu siellä oikein tilille 2871, koska
        # maksu kuittaa velan - mutta laskun menotiliksi se on väärin, ja
        # tuottaisi tositteen joka veloittaa ja hyvittää samaa velkatiliä.
        warnings.append(
            f"Menotiliä ei voitu päätellä: sääntö antoi tilin {account!r}, joka ei "
            f"kelpaa ostolaskun veloituspuoleksi. Aseta tili ennen kirjaamista "
            f"(set_expense_account)."
        )
        needs_account = True

    vat_rate = Decimal(str(vat_rate))

    # Laskulta luettu kanta voittaa säännön. Sääntö on arvaus toimittajan
    # nimen perusteella ja kuvaa ensisijaisesti TILIOTTEEN maksua, kun taas
    # laskulle painettu kanta koskee tätä nimenomaista ostoa. Elisan laskulla
    # ero on koko vähennys: säännöttömälle toimittajalle kanta on 0 %, jolloin
    # 6,50 euron vähennyskelpoinen vero jäisi kirjaamatta.
    rate_from_invoice = getattr(invoice, "vat_rate", None)
    if rate_from_invoice is not None:
        rate_from_invoice = Decimal(str(rate_from_invoice))
        if is_reverse_charge:
            # Käännetyssä verovelvollisuudessa myyjä ei veloita veroa, ja
            # laskulle on tyypillisesti painettu nimenomaan "ALV 0 %". Se on
            # odotettu tulos eikä ristiriita; huomautus on paikallaan vain jos
            # laskulla on veroa, jota säännön mukaan ei pitäisi olla.
            if rate_from_invoice > Decimal(0):
                warnings.append(
                    f"Sääntö sanoo käännettyä verovelvollisuutta, mutta laskulle "
                    f"on painettu kanta "
                    f"{(rate_from_invoice * 100).quantize(Decimal('0.1'))} %. "
                    f"Tarkista kumpi pätee."
                )
        else:
            if rate_from_invoice != vat_rate:
                warnings.append(
                    f"Verokanta {(rate_from_invoice * 100).quantize(Decimal('0.1'))} % "
                    f"luettu laskulta; sääntö olisi antanut "
                    f"{(vat_rate * 100).quantize(Decimal('0.1'))} %."
                )
            vat_rate = rate_from_invoice

    date_str = invoice_date.strftime("%d.%m.%Y")
    selite = _selite(invoice)

    if needs_account and rate_from_invoice is None:
        # Sääntö, joka antoi kelvottoman menotilin, antoi samalla kertaa
        # verokannan - eikä sekään koske laskua. Verokäsittely päätetään
        # vasta kun tili on päätetty.
        warnings.append(
            "Verokanta tulee samasta säännöstä kuin hylätty menotili, joten "
            "sitäkään ei voi käyttää sellaisenaan. Anna kanta menotilin kanssa "
            "(set_expense_account(tili, vat_rate=...))."
        )

    rows, row_warnings = _build_rows(
        account=account,
        vat_rate=vat_rate,
        is_reverse_charge=is_reverse_charge,
        total=total,
        invoice=invoice,
        date_str=date_str,
        tosite=tosite,
        selite=selite,
        liability_account=liability_account,
    )
    warnings.extend(row_warnings)

    proposal = BookingProposal(
        tosite, rows, warnings, invoice, needs_account, total, is_reverse_charge,
        liability_account,
    )
    if not proposal.balances:
        # Tämä on ohjelmointivirhe, ei laskun ominaisuus.
        raise ValueError(
            f"Ehdotettu tosite {tosite} ei täsmää: debet {proposal.debit_total} "
            f"!= kredit {proposal.credit_total}"
        )
    return proposal


def find_existing_booking(journal_path, invoice):
    """Tositenumero, jolla lasku on jo kirjattu, tai None.

    Sama lasku noudetaan väistämättä uudelleen - nouto on toistettava eikä
    välittäjä tiedä mitä on jo kirjattu - joten kaksoiskirjaus on
    todennäköisin virhe, jonka tämä koodi voi aiheuttaa. Tunnistus perustuu
    laskun numeroon ja toimittajan nimeen, jotka molemmat ovat selitteessä.
    Pelkkä numero ei riitä: eri toimittajilla on samoja laskunumeroita.
    """
    number = (invoice.invoice_number or "").strip()
    supplier = (invoice.supplier_name or "").strip()
    if not number or not supplier:
        return None

    needle_number = f"lasku {number}".lower()
    needle_supplier = supplier.lower()
    for row in read_journal(journal_path):
        selite = (row.get("Selite") or "").lower()
        if needle_number in selite and needle_supplier in selite:
            return (row.get("Tosite") or "").strip() or None
    return None


def find_bookings_by_number(journal_path, number, rows=None):
    """Tositenumerot, joiden selitteessä on tämä laskunumero.

    Löysempi kuin find_existing_booking eikä kelpaa kirjaamisen esteeksi:
    sama numero voi olla kahdella toimittajalla. Tämä on olemassa
    näytettäväksi - selitteen toimittajanimi on se, jonka kirjaaja antoi,
    eikä se välttämättä ole sama kuin laskulta luettu, jolloin tiukka haku
    ei löydä käsin nimettyä tositetta ja kuitti näyttäisi kirjaamattomalta.

    rows ovat valmiiksi luetut päiväkirjan rivit. Kuittilista kysyy tätä
    jokaiselle kuitille, ja ilman sitä koko päiväkirja luettiin ja
    jäsennettiin uudelleen joka kuitille erikseen.
    """
    number = (number or "").strip()
    if not number:
        return []

    needle = f"lasku {number}".lower()
    out = []
    for row in rows if rows is not None else read_journal(journal_path):
        if needle in (row.get("Selite") or "").lower():
            tosite = (row.get("Tosite") or "").strip()
            if tosite and tosite not in out:
                out.append(tosite)
    return out


def _with_marker_column(text):
    """Päiväkirjan teksti merkkisarakkeen kanssa. Palauttaa (teksti, muuttui)."""
    if not text.strip():
        return text, False
    lines = text.splitlines(keepends=True)
    header = next(csv.reader([lines[0]], delimiter=";"))
    if MARKER_COLUMN in header:
        return text, False
    # Merkkisolu lisätään tietueen viimeiselle fyysiselle riville. Lainausmerkeissä
    # oleva monirivinen Selite on yksi tietue, eikä sen sisälle saa lisätä mitään.
    ends = set()
    reader = csv.reader(lines, delimiter=";")
    for n, record in enumerate(reader):
        if n > 0 and record:
            ends.add(reader.line_num - 1)
    out = []
    for i, line in enumerate(lines):
        body = line.rstrip("\r\n")
        ending = line[len(body):] or "\n"
        if i == 0:
            out.append(body + ";" + MARKER_COLUMN + ending)
        elif i in ends:
            out.append(body + ";" + ending)
        else:
            out.append(line)
    return "".join(out), True


def _backup_original(journal_path, text):
    """.bak on alkuperäinen päiväkirja ennen merkkisaraketta; sitä ei korvata.

    migrate_legacy_csv tunnistaa sen juuri tällä perusteella.
    """
    backup = journal_path + ".bak"
    if not os.path.exists(backup):
        atomic_write(backup, text)


def _ensure_marker_column(journal_path):
    """Lisää päiväkirjan otsikkoon merkkisarakkeen, jos sitä ei ole.

    Vanhat rivit saavat tyhjän merkin (luetaan sellaisinaan); ohjelman lisäämät
    rivit saavat MARKER_VALUE, jolloin lukija purkaa vain niiden suojauksen.
    Alkuperäisestä jää .bak-kopio. Kirjoitus on atominen: kaatuminen kesken
    ei katkaise päiväkirjaa.
    """
    with open(journal_path, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    migrated, changed = _with_marker_column(text)
    if changed:
        _backup_original(journal_path, text)
        atomic_write(journal_path, migrated)


def append_voucher(journal_path, proposal, allow_duplicate=False):
    """Kirjoittaa ehdotuksen päiväkirjaan. Palauttaa lisättyjen rivien määrän.

    Kirjoittaminen on erillään ehdottamisesta, jotta mikään ei päädy
    kirjanpitoon ilman erillistä päätöstä.
    """
    if not proposal.rows:
        raise ValueError("Ehdotuksessa ei ole rivejä.")
    if not proposal.balances:
        raise ValueError(
            f"Tosite {proposal.tosite} ei täsmää; sitä ei kirjoiteta päiväkirjaan."
        )
    if proposal.needs_account:
        raise ValueError(
            f"Tositteen {proposal.tosite} menotiliä ei ole päätetty; "
            f"aseta se set_expense_account():lla ennen kirjaamista."
        )

    if not allow_duplicate and proposal.invoice is not None:
        existing = find_existing_booking(journal_path, proposal.invoice)
        if existing:
            raise ValueError(
                f"Lasku on jo kirjattu tositteella {existing}. "
                f"allow_duplicate=True ohittaa tarkistuksen."
            )

    directory = os.path.dirname(journal_path)
    if directory:
        os.makedirs(directory, exist_ok=True)

    # Koko päiväkirja kirjoitetaan kerralla atomisesti eikä rivejä lisätä
    # tiedoston perään yksitellen: kesken katkennut lisäys jättäisi
    # täsmäämättömän puolikkaan tositteen, ja duplikaattitarkistus estäisi
    # sen jälkeen kirjaamasta laskua uudelleen.
    text = ""
    if os.path.exists(journal_path):
        with open(journal_path, "r", encoding="utf-8", newline="") as f:
            text = f.read()
    if text.strip():
        migrated, changed = _with_marker_column(text)
        if changed:
            _backup_original(journal_path, text)
            text = migrated
    else:
        text = ""

    # Jos päiväkirja ei pääty rivinvaihtoon, lisätty rivi liimautuisi
    # viimeiseen olemassa olevaan vientiin ja turmelisi sen. Päiväkirja on
    # kirjanpidon syöte, joten virhe olisi aineistossa eikä vain ajossa.
    if text and not text.endswith(("\n", "\r")):
        text += "\n"

    # Sarakkeet luetaan tiedoston omasta otsikosta: päiväkirjassa voi olla
    # valinnaisia sarakkeita (esim. Kustannuspaikka), ja kiinteä sarakelista
    # kirjoittaisi arvot väärille sarakkeille. Tuntemattomat sarakkeet jäävät
    # tyhjiksi.
    if text:
        fieldnames = next(csv.reader([text.splitlines()[0]], delimiter=";"))
        # BOM kuuluu tiedoston alkuun, ei ensimmäisen sarakkeen nimeen.
        fieldnames[0] = fieldnames[0].lstrip("\ufeff")
    else:
        fieldnames = JOURNAL_FIELDS + [MARKER_COLUMN]
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer,
        fieldnames=fieldnames,
        restval="",
        delimiter=";",
        lineterminator="\n",
    )
    if not text:
        writer.writeheader()
    for row in proposal.rows:
        # Selite ja tili ovat tekstiä, joka on peräisin laskun
        # lähettäjältä. Taulukkolaskenta lukisi merkillä = tai @ alkavan
        # solun kaavaksi, joten se suojataan kirjoitettaessa.
        writer.writerow(
            {
                "Pvm": row["Pvm"],
                "Tosite": escape_cell(row["Tosite"]),
                "Tili": escape_cell(row["Tili"]),
                "Selite": escape_cell(row["Selite"]),
                "Debet €": format_amount(row["Debet €"])
                if row["Debet €"] > Decimal("0.00")
                else "",
                "Kredit €": format_amount(row["Kredit €"])
                if row["Kredit €"] > Decimal("0.00")
                else "",
                MARKER_COLUMN: MARKER_VALUE,
            }
        )
    atomic_write(journal_path, text + buffer.getvalue())
    return len(proposal.rows)


def describe(proposal):
    """Ehdotus ihmisen luettavaksi, tarkastusta varten."""
    lines = [f"Tosite {proposal.tosite}"]
    for row in proposal.rows:
        debit = format_amount(row["Debet €"]) if row["Debet €"] else ""
        credit = format_amount(row["Kredit €"]) if row["Kredit €"] else ""
        lines.append(
            f"  {row['Pvm']}  {row['Tili']:<45} {debit:>10} {credit:>10}"
        )
    lines.append(
        f"  {'':<47} {format_amount(proposal.debit_total):>10} "
        f"{format_amount(proposal.credit_total):>10}"
    )
    for warning in proposal.warnings:
        lines.append(f"  HUOM  {warning}")
    return "\n".join(lines)
