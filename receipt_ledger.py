"""Kuitin tunnistus ja ohituslista.

Kolme kysymystä, jotka menevät helposti sekaisin ja joihin vastaa eri asia:

1. Onko tämä TOSITE jo kirjattu? Laskunumero ja toimittaja päiväkirjassa,
   eli invoice_booking.find_existing_booking. Kirjanpidollinen kysymys, ja
   ainoa, joka saa estää kirjaamisen.
2. Onko tämä SISÄLTÖ jo nähty toisessa tiedostossa? Tekstin tiiviste.
3. Onko tämä TIEDOSTO päätetty jättää kirjaamatta? Tavujen tiiviste ja
   tämän moduulin ohituslista.

Tavujen tiiviste ei kelpaa kakkoseen, vaikka se on ilmeisin ehdokas. Tämän
kirjanpidon kuittikansiossa on 56 tiedostoa ja 56 eri tavutiivistettä -
eikä siis yhtään osumaa - vaikka joukossa on ainakin kaksi samaa tositetta
kahtena tiedostona: sama Google Cloud -maksukuitti ("2026-07 ehkä dupe ..."
ja "2026-08 ...", identtinen teksti samasta 0,38 euron maksusta) ja sama
Applen kuitti (dokumentti 840102438803). Sähköposti tulostuu PDF:ksi eri
tavuiksi joka kerta, joten tavutiiviste ei löydä kumpaakaan.

Tekstin tiiviste löytää molemmat. Se ei silti ole kirjanpidollinen totuus
vaan vihje: kaksi eri kuittia voi olla samansisältöistä, joten sisällön
osuma näytetään eikä sillä estetä mitään.
"""

import hashlib
import json
import os
import re

from pdfminer.pdfexceptions import PDFException

SKIP_FILE = "kuitit_ohitetut.json"


def _read_chunks(path, size=65536):
    with open(path, "rb") as handle:
        yield from iter(lambda: handle.read(size), b"")


def file_checksum(path):
    """Tiedoston tavujen sha256.

    Vastaa kysymykseen "onko tämä sama tiedosto", ei kysymykseen "onko tämä
    sama kuitti". Ohituslistan avain, koska ohitus koskee juuri sitä
    tiedostoa, jota ihminen katsoi.
    """
    digest = hashlib.sha256()
    for block in _read_chunks(path):
        digest.update(block)
    return digest.hexdigest()


def content_fingerprint(path):
    """Kuitin tekstisisällön sha256, tai tavutiiviste jos tekstiä ei ole.

    Välit tiivistetään ja kirjainkoko yhdenmukaistetaan, koska sama kuitti
    tulostuu eri kerroilla hieman eri tavoin ilman että sisältö muuttuu.
    Kuvamuotoisessa kuitissa ei ole tekstiä lainkaan; siinä ainoa käytössä
    oleva tunniste on tavutiiviste, eikä OCR:ää ajeta tämän takia.
    """
    from pdfplumber.utils.exceptions import PdfminerException

    from pdf_text import MIN_TEXT_CHARS, embedded_text

    try:
        text = embedded_text(path)
    except (OSError, ValueError, PDFException, PdfminerException):
        text = ""

    if len(text) < MIN_TEXT_CHARS:
        return file_checksum(path)

    normalised = re.sub(r"\s+", " ", text).strip().lower()
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


# Kuinka kaukana maksu saa olla laskun päiväyksestä ollakseen sama tapahtuma.
# Maksu tulee tavallisesti eräpäivänä eli noin kahden viikon päästä, mutta osa
# laskuista on jo maksettu ennen kuin ne päivätään.
#
# Yläraja on tarkoituksella tiukka, koska toistuvat tilaukset veloittavat saman
# summan joka kuukausi: 45 päivän ikkunalla heinäkuun iCloud-kuitti (9,99 €)
# osui elokuun tositteeseen, joka on 31 päivää myöhemmin.
LEDGER_DAYS_BEFORE = 14
LEDGER_DAYS_AFTER = 21

# Sentin heitto on valuuttakurssia ja pyöristystä, ei eri tapahtuma.
LEDGER_TOLERANCE = 0.02


def load_ledger_entries(db_path=None):
    """Kirjanpidon vientirivit (päivä, tosite, selite, summa) muistiin.

    Luetaan accounting.db:stä eikä päiväkirjasta, koska päiväkirja ei tunne
    kaikkia tositteita: tiliotteen tapahtumat ovat T-tositteita, jotka
    jälleenrakennus muodostaa, eivätkä ne ole päiväkirjassa lainkaan. Juuri
    ne ovat suurin osa kuiteista - kulu on kirjattu maksusta, ja kuitti on
    sen tosite eikä uusi kirjattava lasku.
    """
    import datetime
    import sqlite3

    if db_path is None:
        from paths import db_path as default_db_path

        db_path = default_db_path()

    if not os.path.exists(db_path):
        return []

    out = []
    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute(
            "select pvm, tosite, selite, debet, kredit from journal_entries"
        )
        for pvm, tosite, selite, debet, kredit in rows:
            try:
                date = datetime.datetime.strptime(pvm, "%d.%m.%Y").date()
            except (TypeError, ValueError):
                continue
            out.append(
                {
                    "date": date,
                    "tosite": (tosite or "").strip(),
                    "selite": selite or "",
                    "amounts": (round(debet or 0, 2), round(kredit or 0, 2)),
                }
            )
    except sqlite3.DatabaseError:
        # Kanta on jälleenrakennuksen tuotos; sen puuttuminen tai
        # rikkoutuminen ei saa estää kuittien käsittelyä.
        return []
    finally:
        connection.close()
    return out


def build_ledger_index(entries):
    """Vientirivit summan mukaan senttilokeroihin.

    Kuittilista kysyy osumia jokaiselle kuitille, ja kukin kysely kävi läpi
    kaikki kirjanpidon rivit - 70 kuittia kertaa koko kirjanpito, miljoonia
    vertailuja joka skannauksella. Indeksi rajaa ehdokkaat summan
    lähiympäristöön; lopullinen päätös tehdään yhä samalla ehdolla kuin
    ennenkin, joten tulos ei muutu.
    """
    index = {}
    for entry in entries:
        for amount in entry["amounts"]:
            if amount:
                index.setdefault(round(amount * 100), []).append(entry)
    return index


# Montako senttilokeroa kummaltakin puolelta haetaan. Toleranssi on kaksi
# senttiä; kolme antaa liukulukupyöristykselle väljyyttä. Lokerot vain
# esirajaavat - alkuperäinen ehto päättää - joten liian leveä ei muuta
# tulosta, liian kapea muuttaisi.
_INDEX_REACH = 3


def find_ledger_matches(entries, total, date, index=None):
    """Tositteet, joissa on tämän kuitin summa suunnilleen tähän aikaan.

    Vaatii päiväyksen. Pelkkä summa ei riitä tunnistamaan tapahtumaa: 16,20
    euron Google-lasku esiintyy kirjanpidossa monta kertaa vuodessa, ja
    päiväyksettä osuma olisi arvonta.

    Tulos on vihje eikä este. Se kertoo, että kulu näyttää jo olevan
    kirjanpidossa - tyypillisesti tiliotteelta - jolloin saman kuitin
    kirjaaminen laskuksi kirjaisi sen toiseen kertaan.
    """
    if not total or date is None:
        return []

    total = round(float(total), 2)
    if index is not None:
        # Sama rivi voi olla kahdessa lokerossa (debet ja kredit), joten
        # ehdokkaat yksilöidään identiteetin mukaan.
        cents = round(total * 100)
        seen = set()
        candidates = []
        for key in range(cents - _INDEX_REACH, cents + _INDEX_REACH + 1):
            for entry in index.get(key, ()):
                if id(entry) not in seen:
                    seen.add(id(entry))
                    candidates.append(entry)
    else:
        candidates = entries

    found = []
    for entry in candidates:
        # Nollasumma ei ole summa vaan tyhjä puoli: jokaisella rivillä on
        # debet tai kredit nollana. Mukana ollessaan se osui jokaiseen
        # riviin, kun kuitti oli pari senttiä - 0,02 euron kuitti näytti
        # olevan kirjanpidossa kymmenissä tositteissa.
        if all(
            not amount or abs(amount - total) > LEDGER_TOLERANCE
            for amount in entry["amounts"]
        ):
            continue
        delta = (entry["date"] - date).days
        if not (-LEDGER_DAYS_BEFORE <= delta <= LEDGER_DAYS_AFTER):
            continue
        if entry["tosite"] and entry["tosite"] not in found:
            found.append(entry["tosite"])
    return sorted(found)


def skips_path():
    """Ohituslistan sijainti.

    Projektin juuressa eikä tilikauden kansiossa: kuittikansio on yhteinen
    kaikille tilikausille, ja päätös "tämä ei ole tosite" koskee tiedostoa,
    ei tilikautta.
    """
    from paths import project_root

    return os.path.join(project_root(), SKIP_FILE)


def load_skips():
    """Ohituslista sanakirjana tiiviste -> tiedot. Puuttuva tiedosto ei ole virhe."""
    path = skips_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        # Rikkonainen ohituslista ei saa estää kuittien käsittelyä: pahin
        # seuraus on, että ohitettu kuitti näkyy taas kirjaamattomana.
        return {}
    return data if isinstance(data, dict) else {}


def save_skips(skips):
    from paths import atomic_write

    atomic_write(skips_path(), json.dumps(skips, ensure_ascii=False, indent=1, sort_keys=True))


def _load_skips_for_update():
    """Ohituslista muokattavaksi. Rikkinäistä listaa ei korvata.

    load_skips() palauttaa rikkinäisestä listasta tyhjän, mikä on oikein
    luettaessa. Muokatessa se tarkoittaisi, että seuraava tallennus
    kirjoittaisi tyhjän listan päälle ja kaikki ohituspäätökset katoaisivat.
    """
    path = skips_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except ValueError as exc:
        raise OSError(f"Ohituslista {path} on rikki, eikä sitä korvata: {exc}") from exc
    if not isinstance(data, dict):
        raise OSError(f"Ohituslista {path} ei ole JSON-olio, eikä sitä korvata.")
    return data


def mark_skipped(path, reason="", today=None):
    """Merkitsee tiedoston ohitetuksi. Palauttaa tiivisteen."""
    import datetime

    checksum = file_checksum(path)
    skips = _load_skips_for_update()
    skips[checksum] = {
        "tiedosto": os.path.basename(path),
        "pvm": (today or datetime.date.today()).strftime("%d.%m.%Y"),
        "syy": reason,
    }
    save_skips(skips)
    return checksum


def unmark_skipped(path):
    """Poistaa ohituksen. Palauttaa True jos jotain poistettiin."""
    checksum = file_checksum(path)
    skips = _load_skips_for_update()
    if checksum not in skips:
        return False
    del skips[checksum]
    save_skips(skips)
    return True


# --- Kirjattujen kuittien rekisteri ---------------------------------------
#
# Sama kuitti tulee kansioon uudelleen eri tavuina: sähköposti tulostetaan
# toisella sovelluksella, ja tulostusotsakkeet ja -päiväys muuttavat myös
# tekstiä. Siksi kirjatusta kuitista talletetaan sisällön tunnisteet:
# summa, päiväys, toimittaja ja asiakirjanumerot (Applen "Dokumentti
# 720230326267", tilausnumerot). Uusi kuitti on sama, jos summa täsmää ja
# lisäksi jokin asiakirjanumero on yhteinen tai toimittaja on sama muutaman
# päivän sisällä. Pelkkä yhteinen numero ei riitä, koska osa numeroista on
# joka kuitissa (myyjän ALV-numero, oma y-tunnus).

BOOKED_FILE = "kuitit_kirjatut.json"
BOOKED_SUBDIR = "kirjatut"
BOOKED_DATE_DAYS = 3
_DOC_ID = re.compile(r"(?<![A-Z0-9])(?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{6,}[A-Z0-9](?![A-Z0-9])")


def document_ids(path):
    """Kuitin pitkät numerot ja koodit (väh. 8 merkkiä, ainakin yksi numero)."""
    from pdfplumber.utils.exceptions import PdfminerException

    from pdf_text import embedded_text

    try:
        text = embedded_text(path)
    except (OSError, ValueError, PDFException, PdfminerException):
        return []
    ids = {m.group(0).replace("-", "") for m in _DOC_ID.finditer(text.upper())}
    return sorted(i for i in ids if len(i) >= 8)


def booked_path():
    from paths import project_root

    return os.path.join(project_root(), BOOKED_FILE)


def load_booked():
    try:
        with open(booked_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _supplier(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())[:12]


def record_booked(path, tosite, amount, date, supplier, today=None):
    """Kirjattu kuitti rekisteriin. Rikkinäistä rekisteriä ei korvata."""
    import datetime

    from paths import atomic_write

    target = booked_path()
    records = []
    if os.path.exists(target):
        try:
            with open(target, encoding="utf-8") as handle:
                records = json.load(handle)
        except ValueError as exc:
            raise OSError(f"Kuittirekisteri {target} on rikki, eikä sitä korvata: {exc}") from exc
    records.append({
        "tosite": tosite,
        "tiedosto": os.path.basename(path),
        "checksum": file_checksum(path),
        "fingerprint": content_fingerprint(path),
        "ids": document_ids(path),
        "summa": None if amount is None else f"{amount:.2f}",
        "pvm": date.isoformat() if date else None,
        "toimittaja": _supplier(supplier),
        "kirjattu": (today or datetime.date.today()).isoformat(),
    })
    atomic_write(target, json.dumps(records, ensure_ascii=False, indent=1))


def _doc_ids(ids):
    """Tunnisteet ilman ALV-numeron muotoisia (IE9700053D, FI12345671): ne ovat
    myyjän tai ostajan vakioita ja toistuvat jokaisessa kuitissa."""
    return {i for i in ids or () if not re.match(r"^[A-Z]{2}\d", i)}


def find_booked(records, checksum=None, fingerprint=None, ids=(), amount=None, date=None, supplier=None):
    """Tositteet, joilla sama kuitti on jo kirjattu (ks. rekisterin kuvaus yllä).

    Sama tiedosto tai sama teksti riittää sellaisenaan. Muuten summan on
    täsmättävä ja päivien sovittava yhteen (uudelleentulostettu kuitti
    kantaa saman laskupäivän): toistuva tilaus veloittaa saman summan joka
    kuukausi, ja osa asiakirjanumeroista (asiakasnumero) on joka kuussa sama.
    """
    import datetime

    found = []
    ids = _doc_ids(ids)
    key = _supplier(supplier)
    for rec in records or []:
        same = bool((checksum and rec.get("checksum") == checksum)
                    or (fingerprint and rec.get("fingerprint") == fingerprint))
        same_amount = (amount is not None and rec.get("summa") is not None
                       and f"{amount:.2f}" == rec["summa"])
        rec_date = datetime.date.fromisoformat(rec["pvm"]) if rec.get("pvm") else None
        days = abs((date - rec_date).days) if date and rec_date else None
        dates_agree = days is None or days <= BOOKED_DATE_DAYS
        shared_id = bool(ids & _doc_ids(rec.get("ids")))
        same_supplier_near = bool(key) and rec.get("toimittaja") == key and days is not None
        if same_amount and dates_agree and (shared_id or same_supplier_near):
            same = True
        if same and rec.get("tosite") not in found:
            found.append(rec.get("tosite"))
    return found


def move_to_booked(path, inbox):
    """Kirjattu kuitti saapuneista alikansioon kirjatut/. Palauttaa uuden polun tai None.

    Vain saapuneiden kansiosta: verkkolaskut ja muualta avatut jäävät paikalleen.
    Kopio on jo tilikauden tositteissa, joten tämä vain siivoaa saapuneet.
    """
    real_inbox = os.path.realpath(inbox)
    real = os.path.realpath(path)
    if not real.startswith(real_inbox + os.sep) or os.sep + BOOKED_SUBDIR + os.sep in real[len(real_inbox):]:
        return None
    target_dir = os.path.join(inbox, BOOKED_SUBDIR)
    os.makedirs(target_dir, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    target = os.path.join(target_dir, stem + ext)
    n = 2
    while os.path.exists(target):
        target = os.path.join(target_dir, f"{stem} ({n}){ext}")
        n += 1
    os.replace(path, target)
    return target
