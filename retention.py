"""Saapuneiden verkkolaskujen säilytys.

Maventan integraatiosopimuksen kohta 6 sanoo asian suoraan: palvelua ei voi
pitää lain tarkoittamana arkistona eikä Maventa sitoudu säilyttämään
välitettyjä asiakirjoja mitään vähimmäisaikaa. Kirjanpitolaki taas vaatii
tositteiden säilyttämisen kuusi vuotta sen kalenterivuoden lopusta, jonka
aikana tilikausi on päättynyt. Näiden kahden välissä ei ole verkkoa: jos
laskua ei oteta talteen noudettaessa, sitä ei välttämättä ole myöhemmin
missään.

Siksi tässä ei riitä tiedoston kirjoittaminen levylle. Tosite on
todistusvoimainen vain jos siitä tiedetään mistä se on tullut ja milloin,
ja että se on yhä sama tiedosto. Jokaisen laskun viereen kirjoitetaan
JSON-kuvailutiedosto, jossa on:

  - Maventan alkuperäinen metadata sellaisenaan (lähettäjä, päivät, tila)
  - noutohetki ja lähde, jotta ketju rajapinnasta levylle on kirjattu
  - tiedostojen SHA-256 noutohetkellä

Tarkistussumma otetaan nimenomaan noudettaessa. archive.py laskee summat
vasta tilikauden arkistoa paketoitaessa, mikä todistaa vain sen, ettei
tiedosto ole muuttunut paketoinnin jälkeen - ei sitä, että se on se sama
tiedosto jonka Maventa lähetti.

Laskut kirjoitetaan hakemistoon <juuri>/<vuosi>/tositteet/verkkolaskut/,
josta archive.py poimii ne tilikausiarkistoon ilman lisätyötä: se kävelee
tositteet-hakemiston rekursiivisesti läpi.
"""

import datetime
import hashlib
import json
import os

from paths import atomic_write

SUBDIR = os.path.join("tositteet", "verkkolaskut")
# Laskujen liitteet: <SUBDIR>/liitteet/<laskun nimi>/<liite>.
ATTACHMENT_DIR = "liitteet"

# Kirjanpitolaki 2:10 §: tositteet kuusi vuotta sen kalenterivuoden lopusta,
# jonka aikana tilikausi päättyi. Kirjanpitokirjat kymmenen vuotta.
VOUCHER_RETENTION_YEARS = 6
BOOK_RETENTION_YEARS = 10


def retention_until(year, years=VOUCHER_RETENTION_YEARS):
    """Viimeinen päivä, jona tositetta on säilytettävä.

    Laskenta alkaa tilikauden PÄÄTTYMISVUODEN lopusta, ei tositteen
    päiväyksestä eikä tilikauden nimestä: 3.2.2025 päivätty lasku on
    säilytettävä 31.12.2031 asti, samoin kuin 30.12.2025 päivätty.

    Nimestä laskeminen menee pieleen aina kun tilikausi päättyy eri vuonna
    kuin miksi se on nimetty - esimerkiksi tilikausi "2024", joka päättyy
    31.3.2025 - ja virhe on siihen suuntaan, että aineisto hävitettäisiin
    vuotta liian aikaisin.
    """
    from fiscal_year import retention_deadline

    return retention_deadline(year, years)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def voucher_dir(root_dir, year):
    """<juuri>/<vuosi>/tositteet/verkkolaskut/, luodaan jos puuttuu."""
    path = os.path.join(root_dir, str(year), SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


def year_for(invoice_date, fallback_year=None):
    """Tilikausi, jolle tosite kuuluu.

    Ratkaisee laskun päiväys, ei noutopäivä: tammikuussa noudettu joulukuun
    lasku kuuluu edelliselle tilikaudelle.

    Tilikausi haetaan määritellyistä tilikausista eikä päiväyksen
    vuosiluvusta, koska tilikauden ei tarvitse olla kalenterivuosi: 15.3.2025
    voi kuulua tilikaudelle, joka alkoi 1.4.2024.
    """
    if invoice_date:
        from fiscal_year import label_for_date

        return label_for_date(invoice_date)
    if fallback_year:
        return str(fallback_year)
    raise ValueError("Laskulta puuttuu päiväys eikä varavuotta annettu.")


def _safe_stem(value, fallback="lasku"):
    keep = [c for c in str(value or "") if c.isalnum() or c in "-_. "]
    stem = "".join(keep).strip().replace(" ", "_")
    return stem[:80] or fallback


def _sender_label(meta):
    sender = meta.get("sender") if isinstance(meta, dict) else None
    return sender.get("name") if isinstance(sender, dict) else None


def _stem(meta):
    invoice_id = meta.get("id") if isinstance(meta, dict) else None
    number = meta.get("number") if isinstance(meta, dict) else None
    return f"{_safe_stem(number or invoice_id)}_{_safe_stem(_sender_label(meta), 'toimittaja')}"


def _sidecar_invoice_id(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data.get("invoice_id") if isinstance(data, dict) else None


def resolve_stem(target, meta):
    """Tiedostonimen runko, joka ei törmää toiseen laskuun.

    Sama lähettäjä voi käyttää samaa laskunumeroa kahdesti (uudelleenlähetys,
    hyvitys). Pelkkä numero + lähettäjä antaisi molemmille saman nimen, ja
    jälkimmäisen tiedostot jäisivät tallentamatta: arkisto pitää levyllä
    olevan tositteen. Silloin nimeen lisätään laskun id:n alku.
    """
    base = _stem(meta)
    invoice_id = meta.get("id") if isinstance(meta, dict) else None
    owner = _sidecar_invoice_id(os.path.join(target, f"{base}.json"))
    if not invoice_id or owner in (None, invoice_id):
        return base
    return f"{base}_{_safe_stem(str(invoice_id)[:8])}"


def is_archived(root_dir, meta, invoice_date=None, fallback_year=None):
    """Onko lasku jo arkistoitu: kuvailutiedosto samalla laskun id:llä ja
    sen luettelemat tiedostot paikallaan.

    Maventa ohjeistaa olemaan noutamatta samaa laskua uudelleen, ja sisällön
    nouto on se, josta vastaanotto laskutetaan. Puuttuva tai eri id:n
    kuvailutiedosto tarkoittaa, ettei laskua ole arkistoitu.
    """
    try:
        year = year_for(invoice_date, fallback_year)
    except ValueError:
        return False
    target = os.path.join(root_dir, str(year), SUBDIR)
    sidecar_path = os.path.join(target, f"{resolve_stem(target, meta)}.json")
    try:
        with open(sidecar_path, encoding="utf-8") as f:
            sidecar = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(sidecar, dict) or sidecar.get("invoice_id") != meta.get("id"):
        return False
    files = sidecar.get("sha256") or {}
    if not isinstance(files, dict) or not any(n.endswith(".xml") for n in files):
        return False
    if sidecar.get("missing_attachments"):
        return False
    # Liite, jota ei ole arkistoitu (esim. arkistoitu ennen liitteiden
    # tallennusta), tarkoittaa että tosite on vajaa.
    stored_ids = {a.get("file_id") for a in sidecar.get("attachments") or [] if isinstance(a, dict)}
    for f in meta.get("files") or []:
        if isinstance(f, dict) and (f.get("id") or f.get("file_id")) not in stored_ids:
            return False
    return all(os.path.isfile(os.path.join(target, *name.split("/"))) for name in files)


def _record(written, kind, path):
    if kind == "attachment":
        written["attachments"].append(path)
    else:
        written[kind] = path


def _attachment_name(filename, file_id, index):
    """Liitteen turvallinen tiedostonimi.

    Nimi tulee laskun lähettäjältä, joten siitä otetaan vain viimeinen
    osa (ei hakemistopolkuja) ja sallitut merkit; alkupisteet poistetaan,
    jottei nimestä tule piilotiedostoa tai '..'-viittausta.
    """
    base = os.path.basename(str(filename or "").replace("\\", "/"))
    keep = "".join(c for c in base if c.isalnum() or c in "-_. ").strip()
    keep = keep.replace(" ", "_").lstrip(".")[:120]
    return keep or f"liite_{_safe_stem(file_id, str(index))}"


def store_invoice(
    root_dir,
    meta,
    xml_bytes=None,
    pdf_bytes=None,
    invoice_date=None,
    fallback_year=None,
    source="maventa",
    fetched_at=None,
    overwrite=False,
    attachments=None,
    missing_attachments=None,
):
    """Tallentaa yhden saapuneen laskun tositteineen ja kuvailutietoineen.

    Palauttaa sanakirjan, jossa on kirjoitetut polut ja kuvailutiedot.
    Olemassa olevaa tositetta ei ylikirjoiteta ilman overwrite-lippua:
    kertaalleen arkistoitu tosite ei saa muuttua myöhemmällä ajolla.

    `attachments` on lista sanakirjoja {file_id, filename, data}: laskun
    liitteet (esim. erittely), jotka kuuluvat tositteeseen. Ne tallennetaan
    alihakemistoon liitteet/<laskun nimi>/, jottei kuittilista näytä niitä
    erillisinä kuitteina. `missing_attachments` kirjaa liitteet, joiden
    nouto epäonnistui; niiden takia lasku noudetaan seuraavalla kerralla
    uudelleen.
    """
    if xml_bytes is None and pdf_bytes is None:
        raise ValueError("Tositteesta ei ole tiedostoa tallennettavaksi.")

    year = year_for(invoice_date, fallback_year)
    target = voucher_dir(root_dir, year)

    invoice_id = meta.get("id") if isinstance(meta, dict) else None
    number = (meta or {}).get("number") if isinstance(meta, dict) else None
    sender_label = _sender_label(meta)
    stem = resolve_stem(target, meta)

    sidecar_path = os.path.join(target, f"{stem}.json")
    previous = {}
    if os.path.exists(sidecar_path):
        try:
            with open(sidecar_path, encoding="utf-8") as f:
                previous = json.load(f)
        except (OSError, ValueError):
            previous = {}

    stamp = fetched_at or datetime.datetime.now(datetime.UTC)

    entries = [(suffix, f"{stem}.{suffix}", data)
               for suffix, data in (("xml", xml_bytes), ("pdf", pdf_bytes))]
    attachment_records = []
    used_names = set()
    for index, item in enumerate(attachments or [], start=1):
        name = _attachment_name(item.get("filename"), item.get("file_id"), index)
        if name in used_names:
            name = f"{index}_{name}"
        used_names.add(name)
        rel = f"{ATTACHMENT_DIR}/{stem}/{name}"
        entries.append(("attachment", rel, item.get("data")))
        attachment_records.append(
            {"file_id": item.get("file_id"), "filename": item.get("filename"), "path": rel}
        )

    written = {"attachments": []}
    checksums = {}
    divergences = list(previous.get("later_fetch_differed") or [])
    for suffix, name, data in entries:
        if not data:
            continue
        path = os.path.join(target, *name.split("/"))

        if os.path.exists(path) and not overwrite:
            # Säilytettävä on se tiedosto, joka levyllä on - ei se, joka nyt
            # noudettiin. Tarkistussumma otetaan siksi levyltä: uuden datan
            # summa kuvaisi tavuja, joita ei tallennettu, ja verify_stored
            # ilmoittaisi eheästä arkistosta virheen.
            with open(path, "rb") as f:
                on_disk = f.read()
            _record(written, suffix, path)
            checksums[name] = sha256_bytes(on_disk)

            # Jos välittäjä tarjoaa nyt eri tavuja, arkistoitua tositetta ei
            # muuteta, mutta havainto kirjataan: se on tieto lähteestä, ei
            # tositteesta, ja katoaisi muuten kokonaan.
            if sha256_bytes(data) != checksums[name]:
                divergences.append(
                    {
                        "file": name,
                        "seen_at": stamp.isoformat(),
                        "sha256_offered": sha256_bytes(data),
                        "sha256_archived": checksums[name],
                    }
                )
            continue

        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write(path, data)
        _record(written, suffix, path)
        checksums[name] = sha256_bytes(data)

    # Alkuperäinen noutohetki on se, joka todistaa milloin tosite otettiin
    # haltuun. Myöhempi ajo ei saa korvata sitä omalla kellonajallaan.
    first_fetch = previous.get("fetched_at") or stamp.isoformat()

    sidecar = {
        "invoice_id": invoice_id,
        "invoice_number": number,
        "sender": sender_label,
        "invoice_date": invoice_date.isoformat() if invoice_date else None,
        "fiscal_year": year,
        "source": source,
        "fetched_at": first_fetch,
        "last_seen_at": stamp.isoformat(),
        "retention_until": retention_until(year).isoformat(),
        "sha256": checksums,
        "maventa_metadata": meta,
    }
    if attachment_records:
        sidecar["attachments"] = attachment_records
    if missing_attachments:
        sidecar["missing_attachments"] = list(missing_attachments)
    if divergences:
        sidecar["later_fetch_differed"] = divergences

    atomic_write(
        sidecar_path,
        json.dumps(sidecar, ensure_ascii=False, indent=2, sort_keys=True, default=str),
    )

    return {
        "year": year,
        "dir": target,
        "xml_path": written.get("xml"),
        "pdf_path": written.get("pdf"),
        "attachment_paths": written["attachments"],
        "sidecar_path": sidecar_path,
        "sidecar": sidecar,
    }


def archive_incoming(client, root_dir, fallback_year=None, overwrite=False, **params):
    """Noutaa saapuneet laskut Maventasta ja arkistoi ne tilikausittain.

    Yhden laskun virhe ei keskeytä muita: puuttuva liite tai rikkinäinen
    metadata kirjataan tulokseen ja nouto jatkuu. Puolittain onnistunut
    nouto on parempi kuin ei mitään, koska laskut voi noutaa uudelleen
    vain niin kauan kuin ne ovat Maventassa - eikä siitä ole takeita.

    XML on kirjauksen kannalta se tosite; PDF on kuvallinen liite, jonka
    puuttuminen ei ole virhe. Molemmat säilytetään, koska kuvallinen esitys
    on se, jonka ihminen tarkastuksessa lukee.
    """
    from maventa_client import MaventaError

    results = []
    for meta in client.list_incoming_invoices(**params):
        if not isinstance(meta, dict):
            results.append({"error": "laskun metatieto ei ole olio", "raw": meta})
            continue
        invoice_id = meta.get("id")
        if not invoice_id:
            results.append({"error": "laskulta puuttuu id", "raw": meta})
            continue

        from pydantic import ValidationError

        from maventa_client import invoice_from_metadata

        try:
            invoice_date = invoice_from_metadata(meta).invoice_date
        except ValidationError:
            # Unexpected metadata types (e.g. numeric invoice number) must not
            # stop the archive run; the fallback year applies. Bugs still raise.
            invoice_date = None

        if not overwrite and is_archived(root_dir, meta, invoice_date, fallback_year):
            results.append({"id": invoice_id, "skipped": True})
            continue

        xml_bytes = pdf_bytes = None
        errors = []
        try:
            xml_bytes = client.download_finvoice(invoice_id, invoice=meta)
        except MaventaError as e:
            errors.append(f"XML: {e}")
        try:
            pdf_bytes = client.download_pdf(invoice_id, invoice=meta)
        except MaventaError as e:
            errors.append(f"PDF: {e}")

        if xml_bytes is None and pdf_bytes is None:
            results.append({"id": invoice_id, "error": "; ".join(errors), "raw": meta})
            continue

        attachments = []
        missing = []
        for f in meta.get("files") or []:
            if not isinstance(f, dict):
                continue
            file_id = f.get("id") or f.get("file_id")
            filename = f.get("filename") or f.get("name")
            if not file_id:
                missing.append({"file_id": None, "filename": filename, "error": "liitteeltä puuttuu id"})
                errors.append(f"liite {filename}: id puuttuu")
                continue
            try:
                data = client.download_file(invoice_id, file_id)
            except MaventaError as e:
                missing.append({"file_id": file_id, "filename": filename, "error": str(e)})
                errors.append(f"liite {filename}: {e}")
                continue
            attachments.append({"file_id": file_id, "filename": filename, "data": data})

        try:
            stored = store_invoice(
                root_dir,
                meta,
                xml_bytes=xml_bytes,
                pdf_bytes=pdf_bytes,
                invoice_date=invoice_date,
                fallback_year=fallback_year,
                overwrite=overwrite,
                attachments=attachments,
                missing_attachments=missing,
            )
        except (OSError, ValueError) as e:
            # Levyvirhe yhden laskun kohdalla ei saa hukata muiden noutoa.
            results.append({"id": invoice_id, "error": str(e), "raw": meta})
            continue

        if errors:
            stored["warnings"] = errors
        stored["id"] = invoice_id
        results.append(stored)

    return results


def verify_stored(root_dir, year):
    """Tarkistaa, että arkistoidut tositteet vastaavat kuvailutietojaan.

    Palauttaa listan poikkeamista. Tyhjä lista tarkoittaa, että jokainen
    kuvailtu tiedosto on tallella ja tavulleen sama kuin noudettaessa.
    """
    target = os.path.join(root_dir, str(year), SUBDIR)
    problems = []
    if not os.path.isdir(target):
        return problems

    for name in sorted(os.listdir(target)):
        if not name.endswith(".json"):
            continue
        sidecar_path = os.path.join(target, name)
        try:
            with open(sidecar_path, encoding="utf-8") as f:
                sidecar = json.load(f)
        except (OSError, ValueError) as e:
            problems.append({"file": name, "problem": f"kuvailutietoa ei voi lukea: {e}"})
            continue

        for filename, expected in (sidecar.get("sha256") or {}).items():
            path = os.path.join(target, filename)
            if not os.path.exists(path):
                problems.append({"file": filename, "problem": "tosite puuttuu"})
                continue
            with open(path, "rb") as f:
                actual = sha256_bytes(f.read())
            if actual != expected:
                problems.append(
                    {
                        "file": filename,
                        "problem": "tarkistussumma ei täsmää",
                        "expected": expected,
                        "actual": actual,
                    }
                )
    return problems
