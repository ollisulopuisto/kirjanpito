"""Laskun kenttien poiminta sanalaatikoista.

Perusidea on Kitsaksesta (artoh/kitupiikki): otsikon arvo ei ole
lukujärjestyksessä seuraava sana vaan se, joka on otsikon oikealla puolella
samalla rivillä - tai sen alla. Pelkkä teksti ei kerro kumpaa, joten sanat
luetaan sijainteineen.

Toinen Kitsaksen idea on tarkisteet: laskulla on kymmeniä numerosarjoja, ja
vain tarkiste erottaa viitenumeron sattumanvaraisesta numerosta. Siksi
viite, Y-tunnus ja IBAN hyväksytään vasta kun tarkiste täsmää.

Otsikkolistat on koottu sekä Kitsaksesta että tämän kirjanpidon 512 oikeasta
PDF:stä; jälkimmäisestä tulivat mukaan ruotsin- ja englanninkieliset muodot,
joita Kitsas ei tunne.
"""

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from fi_validate import (
    is_valid_iban,
    is_valid_reference,
    is_valid_ytunnus,
    parse_amount,
)

# Otsikkosynonyymit. Vertailu on pienaakkosin ja osajonona, kuten Kitsaksessa.
# Järjestyksellä on väliä: find_date kokeilee otsikot tässä järjestyksessä.
# "Viivästyskoroton maksupäivä" on ensin, koska se on se päivä johon asti
# maksun voi suorittaa ilman viivästyskorkoa - ja se on myös se päivä, jonka
# tilisiirron viivakoodi koodaa. Kun eräpäivä osuu viikonlopulle, laskulla on
# molemmat ("Eräpäivä 31.05.2025 | Viivästyskoroton maksupäivä 02.06.2025"),
# ja maksun kannalta oikea on jälkimmäinen.
DUE_DATE_LABELS = ("viivästyskoroton maksupäivä", "viivästyskoroton",
                   "eräpäivä", "eräpvm", "erapaiva", "due date", "förfallodag",
                   "maksettava viimeistään")
INVOICE_DATE_LABELS = ("laskun päiväys", "laskun pvm", "päivämäärä", "päiväys",
                       "laskutettu", "invoice date", "fakturadatum", "pvm")
INVOICE_NUMBER_LABELS = ("laskun numero", "laskunumero", "laskun nro", "laskunro",
                         "lasku #", "invoice number", "invoice no", "fakturanummer")
TOTAL_LABELS = ("yhteensä", "verollinen", "maksettava", "loppusumma", "total",
                "summa", "amount due", "yht")
REFERENCE_LABELS = ("viitenumero", "viite", "reference", "ref")
IBAN_LABELS = ("iban", "tilinumero", "pankkitili")
YTUNNUS_LABELS = ("y-tunnus", "y-tunn", "ytunnus", "fo-nummer", "business id",
                  "alv-tunnus", "vat id", "vat number")

# Yhtiömuodon päätteet, joilla toimittajan nimi tunnistetaan vasemmasta
# marginaalista.
COMPANY_SUFFIXES = ("oy", "oyj", "ry", "ky", "ay", "osk", "yhtiö", "ab", "abp",
                    "yhtymä", "yhdistys", "gmbh", "ltd", "inc", "as")

# Tilisiirtolomakkeen kenttäotsikot. Lomakkeessa otsikko ja arvo ovat samalla
# rivillä ("Mottagare DNA Oyj"), joten rivitys nappaa otsikon mukaan nimeen.
#
# Saajan ja maksajan otsikot pidetään erillään tarkoituksella: saajan ruutu
# SISÄLTÄÄ toimittajan nimen, maksajan ruutu on ostaja eli tämä yritys itse.
# Jos molemmista vain riisuttaisiin otsikko, maksajan rivi "nimi ja PELITEORIA
# OY" kelpaisi toimittajaksi - se päättyy yhtiömuotoon siinä missä oikeakin.
_PAYEE_LABEL_WORDS = frozenset((
    "saaja", "saajan", "tilinumero", "mottagare", "mottagarens", "kontonummer",
    "betalningsmottagare", "beneficiary", "payee", "iban", "bic",
))
_PAYER_LABEL_WORDS = frozenset((
    "maksaja", "maksajan", "betalare", "betalarens", "payer", "nimi", "namn",
    "osoite", "adress", "address", "ja", "och",
))

_DATE_RE = re.compile(r"\b([0-3]?\d)[./-]([01]?\d)[./-](\d{4}|\d{2})\b")

# Kirjoitettu kuukausi. Applen kuiteissa päiväys on aina muodossa
# "6. elokuuta 2026", eikä niissä ole numeroista päiväystä lainkaan.
_MONTHS_FI = ("tammi", "helmi", "maalis", "huhti", "touko", "kesä",
              "heinä", "elo", "syys", "loka", "marras", "joulu")
_MONTH_NAME_PATTERN = rf"(?:{'|'.join(_MONTHS_FI)})kuuta"
_TEXT_DATE_RE = re.compile(
    rf"\b([0-3]?\d)\.\s*({_MONTH_NAME_PATTERN})\s+(\d{{4}})\b", re.IGNORECASE
)
_FLAT_DATE_PATTERN = (
    rf"[0-3]?\d[./-][01]?\d[./-]\d{{2,4}}|[0-3]?\d\.\s*{_MONTH_NAME_PATTERN}\s+\d{{4}}"
)
_YTUNNUS_RE = re.compile(r"\b\d{7}-\d\b")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9\s]{6,32}\b")
_MONEY_RE = re.compile(r"\b\d{1,3}(?:[  .]\d{3})*[,.]\d{2}\b")

# Kitsaksen kynnysarvot pisteinä: alapuolinen laatikko on "sama sarake" jos
# vasemmat reunat ovat 12 pisteen sisällä ja pystyväli alle 8 pistettä.
_BELOW_LEFT_TOLERANCE = 12.0
_BELOW_GAP = 8.0


def _norm(text):
    return (text or "").strip().lower()


_label_cache = {}


def _label_matches(phrase, label):
    """Osuuko otsikko kokonaisena sanana.

    Pelkkä osajonovertailu on liian löysä: "yht" osuu sanoihin
    "Yhteystiedot" ja "Eläkevakuutusyhtiö", jolloin loppusummaksi valikoituu
    satunnainen luku väärältä riviltä. Kitsas vertaa osajonona ja kärsii
    samasta, mutta sen otsikkolistalla on "yht" mukana.
    """
    pattern = _label_cache.get(label)
    if pattern is None:
        # Otsikon sisäiset välit voivat puuttua (OCR) tai olla useampia.
        body = r"\s*".join(re.escape(part) for part in label.split())
        pattern = re.compile(rf"(?<![0-9a-zåäö]){body}(?![0-9a-zåäö])")
        _label_cache[label] = pattern
    return pattern.match(phrase) is not None


def rows(words):
    """Ryhmittelee sanat riveiksi pystysuoran limityksen perusteella."""
    ordered = sorted(words, key=lambda w: (w["page"], w["top"], w["x0"]))
    result = []
    for w in ordered:
        placed = False
        for row in result:
            first = row[0]
            if first["page"] != w["page"]:
                continue
            # Sama rivi jos pystysuunnassa limittyvät.
            if w["top"] < first["bottom"] and w["bottom"] > first["top"]:
                row.append(w)
                placed = True
                break
        if not placed:
            result.append([w])
    for row in result:
        row.sort(key=lambda w: w["x0"])
    return result


def find_label_spans(words, labels, max_words=4):
    """Otsikon viimeinen sanalaatikko, myös monisanaisilla otsikoilla.

    "Laskun numero" ja "Invoice date" ovat PDF:ssä kaksi erillistä
    sanalaatikkoa, joten yhtä laatikkoa kerrallaan vertaava haku ei löydä
    niitä lainkaan. Otsikkoa etsitään siksi peräkkäisten sanojen yhdistelmistä
    rivi kerrallaan, ja ankkuriksi otetaan osuman viimeinen sana - arvo on
    sen oikealla puolella.
    """
    hits = []
    for row in rows(words):
        start = 0
        while start < len(row):
            matched = 0
            # Lyhin osuma ensin: otsikon span saa sisältää vain otsikon.
            # Pisimmästä aloittaminen nieli myös arvon samaan spaniin, jolloin
            # right_of() katsoi arvon OHI ja viite putosi 88 %:sta 32 %:iin.
            for size in range(1, min(max_words, len(row) - start) + 1):
                span = row[start : start + size]
                phrase = _norm(" ".join(w["text"] for w in span))
                if not phrase:
                    continue
                if any(_label_matches(phrase, label) for label in labels):
                    hits.append(span)
                    matched = size
                    break
            # Rivillä voi olla monta otsikkoa vierekkäin: taulukon rivi
            # "Päivämäärä | Laskun numero" sisältää kaksi eri kentän otsikkoa,
            # ja kummankin arvo on oman solunsa alla. Jos rivistä otettaisiin
            # vain ensimmäinen osuma, laskun numeron arvoksi luettaisiin
            # päivämäärän solu.
            start += matched if matched else 1
    return hits


def find_labels(words, labels, max_words=4):
    """Otsikon viimeinen sanalaatikko - siitä katsotaan oikealle."""
    return [span[-1] for span in find_label_spans(words, labels, max_words)]


def right_of(words, anchor, limit=320.0):
    """Saman rivin sanat otsikon oikealla puolella, vasemmalta lukien."""
    out = [
        w
        for w in words
        if w["page"] == anchor["page"]
        and w["x0"] >= anchor["x1"] - 1
        and w["x0"] - anchor["x1"] <= limit
        and w["top"] < anchor["bottom"]
        and w["bottom"] > anchor["top"]
    ]
    return sorted(out, key=lambda w: w["x0"])


def below(words, anchor, limit=40.0):
    """Sanat suoraan otsikon alapuolella samassa sarakkeessa."""
    out = [
        w
        for w in words
        if w["page"] == anchor["page"]
        and abs(w["x0"] - anchor["x0"]) < _BELOW_LEFT_TOLERANCE
        and 0 <= w["top"] - anchor["bottom"] <= limit
    ]
    return sorted(out, key=lambda w: w["top"])


def below_row(words, anchor, limit=40.0):
    """Otsikon alapuolisen rivin sanat otsikon kohdalta oikealle.

    Taulukkosolun arvo voi olla monessa palassa: viitenumero painetaan
    ryhmiin "246 22873 90000 20007", jotka ovat samalla rivillä mutta joista
    vain ensimmäinen on otsikon sarakkeessa. below() palauttaa pelkän
    ensimmäisen ryhmän, jolloin viitteestä jää käteen "246".
    """
    aligned = below(words, anchor, limit)
    if not aligned:
        return []
    first = aligned[0]
    row = [
        w
        for w in words
        if w["page"] == first["page"]
        and w["top"] < first["bottom"]
        and w["bottom"] > first["top"]
        and w["x0"] >= first["x0"] - 2
    ]
    return sorted(row, key=lambda w: w["x0"])


def candidates_for(words, labels):
    """Arvoehdokkaat otsikon ympäriltä: oikealta, alta ja otsikon omasta tekstistä.

    Järjestys on Kitsaksen: ensin oikea, sitten alapuoli, viimeisenä otsikon
    oma teksti (jolloin arvo on kirjoitettu samaan laatikkoon).
    """
    out = []
    for span in find_label_spans(words, labels):
        # Oikealle katsotaan otsikon VIIMEISESTÄ sanasta, alas sen
        # ENSIMMÄISESTÄ: taulukkosolussa arvo on solun vasemmassa reunassa,
        # eli otsikon alkukohdassa. "Laskun numero" -otsikon alla oleva
        # "12810" on linjassa sanan "Laskun" kanssa, ei sanan "numero".
        for w in right_of(words, span[-1]):
            out.append(w["text"])
        for w in below(words, span[0]):
            out.append(w["text"])
        out.append(" ".join(x["text"] for x in span))
    return out


def _joined_variants(texts, max_join=4):
    """Peräkkäisten katkelmien yhdistelmät.

    Viitenumero on painettu viiden numeron ryhmiin, jolloin se hajoaa
    useaksi sanalaatikoksi. Kitsas liittää seuraavia paloja kunnes tarkiste
    täsmää; sama idea tässä.

    Pisimmät yhdistelmät kokeillaan ensin. Lyhyt alkupala voi läpäistä
    tarkisteen sattumalta - esimerkiksi "7650" on kelvollinen nelinumeroinen
    viite - ja voittaisi muuten oikean, pidemmän viitteen.
    """
    for size in range(max_join, 0, -1):
        for start in range(max(0, len(texts) - size + 1)):
            yield "".join(texts[start : start + size])


def find_reference(words, full_text=""):
    """Viitenumero, tarkiste varmistettuna."""
    texts = candidates_for(words, REFERENCE_LABELS)
    for candidate in _joined_variants(texts):
        cleaned = re.sub(r"[^0-9A-Za-z]", "", candidate)
        if cleaned and is_valid_reference(cleaned):
            return cleaned.upper()

    # Otsikon alapuolinen rivi kokonaisuudessaan. Tilisiirtolomakkeen
    # VIITENUMERO-sarakkeen alla viite on ryhmissä ("246 22873 90000 20007"),
    # joista vain ensimmäinen osuu otsikon sarakkeeseen - below() palauttaisi
    # pelkän "246":n. Tämä on VARAREITTI: jos se kokeiltaisiin ensin, se
    # nappaisi alapuolisen rivin myös silloin kun arvo on otsikon oikealla,
    # ja viite putosi 88 %:sta 76 %:iin.
    for span in find_label_spans(words, REFERENCE_LABELS):
        # Rivi katkaistaan ensimmäiseen päivämäärään tai rahamäärään: siihen
        # loppuu viitteen solu ja alkaa seuraava. Ilman katkaisua "10 00290"
        # liimautui eräpäivään ja summaan 20-numeroiseksi jonoksi, joka meni
        # tarkisteesta läpi sattumalta.
        row = []
        for w in below_row(words, span[0]):
            text = w["text"]
            if _DATE_RE.search(text) or _MONEY_RE.search(text):
                break
            row.append(text)
        for candidate in _joined_variants(row, max_join=6):
            cleaned = re.sub(r"[^0-9A-Za-z]", "", candidate)
            if cleaned and is_valid_reference(cleaned):
                return cleaned.upper()

    # Otsikko voi puuttua kokonaan; kokeillaan koko tekstin numerosarjoja.
    for match in re.findall(r"\bRF\d{2}[0-9A-Z]{1,21}\b|\b\d{4,20}\b", full_text or ""):
        if is_valid_reference(match):
            return match.upper()
    return None


def find_ytunnus(words, full_text="", own_ytunnus=None):
    """Toimittajan Y-tunnus.

    Ostajan oma tunnus on samalla sivulla, joten se suljetaan pois. Kitsas
    tekee saman, mutta ei tarkista tarkistetta lainkaan.
    """
    own = re.sub(r"\s", "", (own_ytunnus or "")).upper()

    ordered = []
    ordered.extend(candidates_for(words, YTUNNUS_LABELS))
    ordered.extend(_YTUNNUS_RE.findall(full_text or ""))

    for candidate in ordered:
        for match in _YTUNNUS_RE.findall(candidate) or [candidate]:
            value = match.strip()
            if not is_valid_ytunnus(value):
                continue
            if own and value.replace(" ", "").upper() == own:
                continue
            return value
    return None


def iban_candidates(text):
    """IBAN-alkuiset jaksot, katkaistuna kohdasta jossa tarkiste täsmää.

    IBAN on painettu neljän merkin ryhmiin, joten yksi ahne lauseke nappaa
    mukaan myös seuraavan sanan eikä tarkiste enää täsmää. Siksi alusta
    otetaan kaikki merkit ja kokeillaan pituuksia pisimmästä lyhimpään,
    kunnes MOD-97 menee läpi - sama "liitä kunnes tarkiste kelpaa" -idea
    jota Kitsas käyttää viitenumeroon.
    """
    out = []
    for match in re.finditer(r"\b[A-Z]{2}\d{2}", text or ""):
        tail = re.sub(r"[^A-Z0-9]", "", (text[match.start() :] or "").upper())
        # Pisin IBAN on 34 merkkiä, lyhin 15.
        for length in range(min(34, len(tail)), 14, -1):
            candidate = tail[:length]
            if is_valid_iban(candidate):
                out.append(candidate)
                break
    return out


def find_iban(words, full_text="", own_ibans=()):
    """Ensimmäinen kelvollinen IBAN, omat tilit pois lukien."""
    own = {re.sub(r"\s", "", i).upper() for i in own_ibans or ()}

    sources = candidates_for(words, IBAN_LABELS)
    joined = " ".join(w["text"] for w in words)
    for blob in (" ".join(sources), joined, full_text or ""):
        for value in iban_candidates((blob or "").upper()):
            if value not in own:
                return value
    return None


def value_after_label_in_text(full_text, labels, value_pattern):
    """Otsikko ja arvo peräkkäin pelkässä tekstissä.

    Sijaintiin perustuva haku ei löydä arvoa jos se on painettu kauas
    otsikosta tai eri riville kuin mihin rivitys sen ryhmittelee. Litteä
    teksti ei tunne sijaintia mutta säilyttää lukujärjestyksen, joten nämä
    kaksi tapaa epäonnistuvat eri tilanteissa. OCR pudottaa välilyöntejä,
    joten välit ovat valinnaisia.
    """
    if not full_text:
        return None
    for label in labels:
        pattern = re.escape(label).replace(r"\ ", r"\s*")
        match = re.search(
            rf"{pattern}\s*:?\s*({value_pattern})", full_text, re.IGNORECASE
        )
        if match:
            return match.group(1).strip()
    return None


def _parse_date(text):
    match = _DATE_RE.search(text or "")
    if match:
        day, month, year = match.groups()
    else:
        match = _TEXT_DATE_RE.search(text or "")
        if not match:
            return None
        day, name, year = match.groups()
        month = _MONTHS_FI.index(_norm(name)[: -len("kuuta")]) + 1
    if len(str(year)) == 2:
        year = f"20{year}"
    try:
        return datetime(int(year), int(month), int(day)).date()
    except ValueError:
        return None


# Sähköpostikuitin otsikkorivi: "From: Wise | noreply@wise.com Thursday
# 18. Jun at 14.19". Päiväystä ei ole missään muualla, eikä siinä ole
# vuosilukua - se otetaan erikseen.
_MONTHS_EN = ("jan", "feb", "mar", "apr", "may", "jun",
              "jul", "aug", "sep", "oct", "nov", "dec")
_EMAIL_DATE_RE = re.compile(
    rf"\b([0-3]?\d)\.\s*({'|'.join(_MONTHS_EN)})[a-z]*\b", re.IGNORECASE
)


def find_email_date(full_text, saved_on):
    """Sähköpostin lähetyspäivä, tai None.

    Kuittisähköposteissa ei ole laskun päiväystä lainkaan, ja ilman sitä
    kulua ei voi verrata kirjanpitoon. Otsikkorivin päivä on lähin oikea
    vastaus: se on se päivä, jona kuitti kirjoitettiin.

    Vuotta ei otsikkorivillä ole, joten se päätellään tiedoston iästä.
    Kuitti tallennetaan sinä päivänä tai sen jälkeen, joten tulevaisuuteen
    osuva päivä kuuluu edelliselle vuodelle - joulukuun kuitti tallentuu
    usein vasta tammikuussa.
    """
    match = _EMAIL_DATE_RE.search(full_text or "")
    if not match or saved_on is None:
        return None

    day = int(match.group(1))
    month = _MONTHS_EN.index(_norm(match.group(2))[:3]) + 1
    for year in (saved_on.year, saved_on.year - 1):
        try:
            candidate = datetime(year, month, day).date()
        except ValueError:
            return None
        if candidate <= saved_on:
            return candidate
    return None


def parse_date(text):
    """Päivämäärä merkkijonosta, tai None.

    Sama lukija kuin poiminnalla, jotta käsin kirjoitettu päiväys tulkitaan
    ruudulla täsmälleen kuten laskulta luettu.
    """
    return _parse_date(text)


def find_date(words, labels, full_text="", exclude=()):
    """Päivämäärä otsikon läheltä, sitten litteästä tekstistä.

    Otsikot kokeillaan annetussa järjestyksessä, joten listan alkupää voittaa
    loppupään. Sillä on merkitystä silloin kun samalla rivillä on kaksi eri
    päivämääräotsikkoa vierekkäin.
    """
    for label in labels:
        for candidate in candidates_for(words, (label,)):
            parsed = _parse_date(candidate)
            if parsed and parsed not in exclude:
                return parsed

    flat = value_after_label_in_text(full_text, labels, _FLAT_DATE_PATTERN)
    parsed = _parse_date(flat)
    if parsed and parsed not in exclude:
        return parsed
    return None


def find_invoice_number(words, full_text="", labels=None):
    """Laskun numero. Vaaditaan numeroita, jottei otsikko itse kelpaa."""
    label_set = tuple(labels) if labels else INVOICE_NUMBER_LABELS
    for candidate in candidates_for(words, label_set):
        value = candidate.strip().strip(":").strip()
        # Yläraja on se joka merkitsee: se estää viivakoodialueen
        # 20-numeroisen jäänteen "11118888222200001111". Alaraja 3 sen sijaan
        # hylkäsi 31 oikeaa laskua, joiden numerointi alkaa ykkösestä ("2",
        # "3", "4"), ja etuliitteen 3 merkin raja hylkäsi "RPiDK-184171".
        if re.fullmatch(r"[A-Za-z]{0,6}[-/]?\d{1,12}", value) and any(
            ch.isdigit() for ch in value
        ):
            return value

    flat = value_after_label_in_text(
        full_text, label_set, r"[A-Za-z]{0,6}[-/]?\d{1,12}"
    )
    return flat or None


# Tarkimmasta väljimpään. "Maksettava" tarkoittaa maksettavaa summaa, kun
# taas "summa" ja "yht" esiintyvät myös rivikohtaisissa välisummissa.
_TOTAL_LABELS_BY_PRECISION = (
    ("maksettava", "amount due", "loppusumma", "maksettavaa"),
    ("yhteensä", "total"),
    ("verollinen", "summa", "yht"),
)


# Tilisiirtolomakkeen tunnisteet. Lomake on standardoitu, joten se on
# luotettavampi lähde kuin sivun muu teksti.
_GIRO_MARKERS = ("tilisiirto", "girering", "credit transfer", "saajan tilinumero",
                 "mottagarens kontonummer", "förf.dag")
_GIRO_AMOUNT_LABELS = ("eur", "euro")


def has_giro_form(words):
    """Onko sivun alalaidassa suomalainen tilisiirtolomake."""
    for w in words:
        if _norm(w["text"]) in _GIRO_MARKERS:
            return True
    joined = _norm(" ".join(x["text"] for x in words))
    return any(m in joined for m in ("tilisiirto", "girering"))


def find_total_from_giro(words):
    """Maksettava summa tilisiirtolomakkeen EUR-ruudusta.

    Lomake on pankkien standardoima, ja sen summaruutu sisältää nimenomaan
    maksettavan summan - ei riviselitteitä, välisummia eikä leipätekstissä
    mainittuja lukuja. Sivun muut "yhteensä"-osumat voivat olla mitä tahansa:
    yhdellä laskulla "Verollinen hinta" on taulukon sarakeotsikko ja toisella
    "yhteensä 2 620,00 euroa" on virke leipätekstissä.
    """
    if not words:
        return None
    if not has_giro_form(words):
        return None

    page_bottom = max(w["bottom"] for w in words)
    # Lomake on sivun alaosassa.
    lower = [w for w in words if w["top"] > page_bottom * 0.55]

    best = None
    for anchor in lower:
        if _norm(anchor["text"]) not in _GIRO_AMOUNT_LABELS:
            continue
        # Summa on EUR-otsikon ruudussa: otsikon oikealla puolella JA sen
        # alapuolella. Pelkkä right_of vaatii pystysuoran limityksen ja
        # pelkkä below vasemman reunan kohdakkuuden; kumpikaan ei osu, koska
        # otsikko on ruudun vasemmassa ylänurkassa ja luku sen alapuolella
        # oikeammalla.
        for w in lower:
            if w["page"] != anchor["page"]:
                continue
            if w["x0"] < anchor["x0"] - 4:
                continue
            if w["x0"] - anchor["x1"] > 260:
                continue
            if not (-4 <= w["top"] - anchor["top"] <= 30):
                continue
            for match in _MONEY_RE.findall(w["text"]):
                amount = parse_amount(match)
                if amount is not None and amount > Decimal(0):
                    # Ruudun viimeinen luku on maksettava summa.
                    best = amount
    return best


def find_total(words, full_text="", labels=None):
    """Maksettava loppusumma.

    Otetaan otsikkorivin VIIMEINEN rahamäärä, ei suurinta: laskurivillä
    "Yhteensä 30,23 7,26 37,49" viimeinen on maksettava ja aiemmat ovat
    veroton summa ja vero. Suurin osuisi oikeaan vain sattumalta.

    Otsikot käydään tarkkuusjärjestyksessä, koska "summa" ja "yht" esiintyvät
    myös välisummissa.
    """
    # Tilisiirtolomake ensin: se on standardoitu ja sisältää maksettavan
    # summan, kun taas sivun "yhteensä" voi olla sarakeotsikko tai virke.
    from_giro = find_total_from_giro(words)
    if from_giro is not None:
        return from_giro

    groups = ((tuple(labels),) + _TOTAL_LABELS_BY_PRECISION) if labels else _TOTAL_LABELS_BY_PRECISION
    for label_group in groups:
        best = None
        for anchor in find_labels(words, label_group):
            row_values = []
            for w in right_of(words, anchor, limit=400.0):
                for match in _MONEY_RE.findall(w["text"]):
                    amount = parse_amount(match)
                    if amount is not None:
                        row_values.append(amount)
            # Otsikon omaan laatikkoon kirjoitettu summa.
            for match in _MONEY_RE.findall(anchor["text"]):
                amount = parse_amount(match)
                if amount is not None:
                    row_values.append(amount)
            if row_values:
                last = row_values[-1]
                if best is None or last > best:
                    best = last
        if best is not None:
            return best

    # Varareitti: sivun suurin rahamäärä. Kellonajat ja päiväykset on
    # suodatettava, koska ne ovat tyypillisesti suurempia kuin oikea summa.
    best = None
    for amount in money_in_text(full_text or ""):
        if best is None or amount > best:
            best = amount
    return best


# Verokannan ilmaisu laskulla: "ALV 25,5 %", "ALV 25,5%", "Sisältää ALV:n
# 25,5 %", "Moms 25,5 %". Kannan ja tunnisteen väliin mahtuu muutama merkki,
# mutta ei numeroita - muuten "Alv-numero FI05925096" kelpaisi kannaksi.
_VAT_RATE_RE = re.compile(
    r"(?:alv|moms|vat)\b[^0-9%\n]{0,15}?(\d{1,2}(?:[,.]\d{1,2})?)\s*%",
    re.IGNORECASE,
)

# Verokanta taulukon solussa ilman sanaa: Maventan erittely on otsikkorivi
# "Verokanta Veroton hinta Alv Verollinen hinta" ja sen alla pelkkä
# "25,5% 2,80 0,71 3,51". Tämä on tarkoituksella löysä lauseke, ja siksi
# sitä käytetään vasta toisena eikä koskaan pelkän kannan lähteenä:
# kelvatakseen sen on läpäistävä koko ristiintarkistus.
_LINE_RATE_RE = re.compile(r"^[  \t]*(\d{1,2}(?:[,.]\d{1,2})?)\s*%", re.MULTILINE)

# Erittelyn luvut. Kaksi desimaalia ei riitä: DNA painaa veroerittelynsä
# kolmella ("ALV 25,5% 23,888 6,092 29,980"), jolloin _MONEY_RE ei löydä
# riviltä yhtään lukua.
_VAT_MONEY_RE = re.compile(r"-?\d{1,3}(?:[  .]\d{3})*[,.]\d{2,3}(?!\d)")

# Suomen yleisin kanta on 25,5 %; yli 30 % ei ole verokanta vaan jokin muu
# prosenttiluku, tyypillisesti alennus ("Alennusprosentti: 81,65%").
_MAX_VAT_RATE = Decimal(30)

# Sentin pyöristys erittelyn ja loppusumman välillä on tavallista, koska
# laskulla luvut ovat rivikohtaisia. Kahta senttiä suurempi ero ei enää ole
# pyöristystä vaan väärin luettu luku.
_VAT_TOLERANCE = Decimal("0.02")


def _parse_vat_number(text):
    """Erittelyn luku Decimaliksi, myös kolmella desimaalilla.

    parse_amount ei kelpaa tähän: se päättelee desimaalierottimen sijainnista
    lopusta ja tulkitsee siksi kolmen desimaalin "23,888" tuhaterottimeksi eli
    luvuksi 23888. Tässä erotin tiedetään jo, koska _VAT_MONEY_RE vaati sen.
    """
    negative = text.strip().startswith("-")
    cleaned = re.sub(r"[^0-9,.]", "", text)
    sep = max(cleaned.rfind(","), cleaned.rfind("."))
    if sep < 0:
        return None
    whole = re.sub(r"[^0-9]", "", cleaned[:sep]) or "0"
    decimals = cleaned[sep + 1 :]
    amount = Decimal(f"{whole}.{decimals}")
    return -amount if negative else amount


def _vat_numbers_after(full_text, end_index, lines_ahead=2):
    """Erittelyn luvut kannan osumasta eteenpäin.

    Ikkuna ulottuu seuraaville riveille, koska asettelu vaihtelee: DNA ja
    Elisa painavat veroton/vero/verollinen samalle riville kannan kanssa,
    Applen kuitissa "ALV 25,5 % veloitettu" ja "2,03 €" ovat eri riveillä.
    """
    tail = full_text[end_index : end_index + 400]
    window = "\n".join(tail.splitlines()[: lines_ahead + 1])
    out = []
    for match in _VAT_MONEY_RE.finditer(window):
        amount = _parse_vat_number(match.group(0))
        if amount is not None:
            out.append(amount)
    return out


def _vat_split_fits(net, vat, rate, total):
    """Onko veroton + vero uskottava erittely tälle kannalle ja summalle.

    Kaksi ristiintarkistusta: osien on summauduttava loppusummaan ja veron on
    oltava kannan mukainen osuus verottomasta. Yksin kumpikaan ei riitä -
    riviltä poimitut kolme lukua voivat summautua oikein olematta erittely.
    """
    if net is None or vat is None or total is None:
        return False
    if net <= Decimal(0) or vat < Decimal(0):
        return False
    if abs((net + vat) - total) > _VAT_TOLERANCE:
        return False
    return abs(vat - (net * rate)) <= _VAT_TOLERANCE


def find_vat(words, full_text="", total=None):
    """Verokanta ja veroerittely laskulta.

    Palauttaa sanakirjan avaimilla vat_rate (osuutena, esim. 0,255),
    net_amount ja vat_amount. Arvo puuttuu sanakirjasta, jos sitä ei saatu
    luettua luotettavasti: kanta ilman erittelyä on tavallinen tulos, ja
    silloin kirjaus jakaa loppusumman itse.

    Erittely kelpuutetaan vasta ristiintarkistuksen jälkeen, koska laskulla on
    kymmeniä lukuja ja moni niistä on rivikohtainen välisumma. Väärin luettu
    erittely olisi pahempi kuin puuttuva: kirjaus käyttäisi sitä sellaisenaan.
    """
    text = full_text or " ".join(w["text"] for w in words or ())
    if not text:
        return {}

    def rates_from(pattern):
        out = []
        for match in pattern.finditer(text):
            rate = parse_amount(match.group(1))
            if rate is None or rate < Decimal(0) or rate > _MAX_VAT_RATE:
                continue
            out.append((rate / Decimal(100), match.end()))
        return out

    # Nimetty kanta ensin, taulukkosolu vasta sen jälkeen: löysempi lauseke ei
    # saa voittaa sitä, joka sanoo suoraan olevansa ALV.
    named = rates_from(_VAT_RATE_RE)

    for rate, end in named + rates_from(_LINE_RATE_RE):
        numbers = _vat_numbers_after(text, end)
        # Kolme lukua on veroton, vero ja verollinen; kaksi on veroton ja vero.
        # Yksi luku on vero, jolloin veroton jää loppusummasta - niin Applen
        # kuitti on muotoiltu ("ALV 25,5 % veloitettu" ja alla "2,03 €").
        candidates = []
        if len(numbers) >= 2:
            candidates.append((numbers[0], numbers[1]))
        if len(numbers) >= 1 and total is not None:
            candidates.append((total - numbers[0], numbers[0]))

        for net, vat in candidates:
            if not _vat_split_fits(net, vat, rate, total):
                continue
            net = net.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            vat = vat.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            # Kolmen desimaalin erittely pyöristyy sentteihin erikseen, jolloin
            # summa voi heittää sentin loppusummasta. Velaksi kirjataan
            # loppusumma, joten ero otetaan verosta - muuten kirjaus hylkäisi
            # koko erittelyn ja johtaisi sen kannasta.
            if net + vat != total:
                vat = total - net
            return {"vat_rate": rate, "net_amount": net, "vat_amount": vat}

    # Kanta ilman kelvollista erittelyä. Vain nimetty kanta kelpaa tähän:
    # pelkkä "25,5%" taulukossa voi olla mitä tahansa, ja ilman erittelyä sitä
    # ei ristiintarkistettu millään. Yksi kanta on laskun kanta; useampi eri
    # kanta tarkoittaa jaettua laskua, jota ei voi kuvata yhdellä luvulla.
    distinct = {rate for rate, _ in named}
    if len(distinct) == 1:
        return {"vat_rate": distinct.pop()}
    return {}


def _without_leading_form_label(line):
    """Rivi ilman alkuun jäänyttä lomakeotsikkoa, tai None jos rivi on maksajan.

    Palauttaa rivin sellaisenaan, jos otsikkoa ei ole. None tarkoittaa, ettei
    riviä saa käyttää toimittajan nimenä lainkaan.
    """
    parts = line.split()
    index = 0
    saw_payee_label = False
    while index < len(parts):
        word = _norm(parts[index]).strip(":.,")
        if word in _PAYER_LABEL_WORDS and not saw_payee_label:
            # Maksajan ruutu on ostaja, ei toimittaja.
            return None
        if word in _PAYEE_LABEL_WORDS:
            saw_payee_label = True
            index += 1
            continue
        break
    return " ".join(parts[index:])


# Kellonaika ja päiväys näyttävät rahamäärältä. Sähköpostikuitissa lukee
# "Saturday 1. Aug at 20.52", ja koska loppusumman varareitti ottaa sivun
# suurimman luvun, kello voitti aina oikean summan: Googlen 0,38 euron
# maksukuitista luettiin 20,52 euroa. Mitattuna 56 kuitin kansiossa
# kahdellatoista summa oli kellonaika tai päiväys.
_TIME_PREFIX_RE = re.compile(r"(?:\bat|\bklo|\bkello|\bkl)\s*$", re.IGNORECASE)


def money_in_text(text):
    """Tekstin rahamäärät, kellonajat ja päiväykset pois suodatettuna."""
    text = text or ""
    for match in _MONEY_RE.finditer(text):
        # "at 20.52" on kello, ei summa.
        if _TIME_PREFIX_RE.search(text[max(0, match.start() - 8) : match.start()]):
            continue
        tail = text[match.end() : match.end() + 6]
        # "04.08.2026" osuu lausekkeeseen alustaan "4.08"; jatkuva numero
        # kertoo, ettei luku lopu tähän.
        if re.match(r"[.,]\d", tail):
            continue
        amount = parse_amount(match.group(0))
        if amount is not None:
            yield amount


def find_supplier_name(words, own_names=()):
    """Toimittajan nimi vasemmasta marginaalista yhtiömuodon perusteella."""
    own = {_norm(n) for n in own_names or ()}

    for row in rows(words):
        if not row:
            continue
        first = row[0]
        if first["x0"] > 150:
            continue
        line = " ".join(w["text"] for w in row).strip()
        if any(ch.isdigit() for ch in line):
            continue
        # Tilisiirtolomakkeen saajan ruudussa otsikko on samalla rivillä kuin
        # nimi, jolloin nimeksi tuli "Mottagare DNA Oyj". Pituus tarkistetaan
        # vasta riisumisen jälkeen, jottei otsikko kelpuuta liian lyhyttä nimeä.
        line = _without_leading_form_label(line)
        if line is None or len(line) < 5:
            continue
        low = _norm(line)
        if any(o and o in low for o in own):
            continue
        words_in_line = low.replace(".", "").split()
        last_word = words_in_line[-1] if words_in_line else ""
        # Pelkkä yhtiömuoto ei ole nimi: "Saaja Oy" riisuttuna on "Oy".
        if last_word in COMPANY_SUFFIXES and len(words_in_line) >= 2:
            return line
    return None
