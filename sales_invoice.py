"""Myyntilaskun tekeminen: numero, viite, PDF, Finvoice ja oma kappale.

Palikat olivat ennestään olemassa mutta niillä ei ollut kutsujaa: models.py
tunsi SalesInvoicen, finvoice_builder osasi tehdä siitä verkkolaskun ja
maventa_client osasi lähettää sen. Laskua ei silti voinut tehdä muuten kuin
kirjoittamalla Pythonia. Tämä moduuli on se puuttuva pää: JSON sisään,
valmis lasku ulos.

MITÄ SYNTYY

  <tilikausi>/tositteet/myyntilaskut/<numero>_<asiakas>.pdf   luettava lasku
  <tilikausi>/tositteet/myyntilaskut/<numero>_<asiakas>.xml   Finvoice 3.0
  <tilikausi>/tositteet/myyntilaskut/<numero>_<asiakas>.json  kuvailutiedot

Hakemisto on tositteet/-puun alla tarkoituksella: archive.py kävelee sen
rekursiivisesti läpi, joten lähetetyt laskut päätyvät tilikausiarkistoon
ilman erillistä sääntöä. Kirjanpitolaki vaatii tositteen myös lähtevästä
laskusta, eikä verkkolaskuoperaattori ole lain tarkoittama arkisto.

NUMERO JA VIITE

Laskunumeron on oltava juokseva (AVL 209 e §). Seuraava numero luetaan jo
tallennetuista laskuista, ei laskurista tiedostossa: laskuri voi kadota,
tallennetut laskut eivät. Viitenumero johdetaan laskunumerosta 7-3-1
-tarkisteella, jolloin sama lasku antaa aina saman viitteen.

MITÄ TÄMÄ EI TEE

Ei kirjaa vientejä eikä lähetä mitään. Tallennettu lasku on tosite, jonka
kirjaaminen (myyntisaamiset / myynti / ALV-velka) ja lähettäminen
Maventaan ovat erillisiä päätöksiä.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation

from models import SalesInvoice, SalesInvoiceRow
from paths import atomic_write, project_root

SUBDIR = os.path.join("tositteet", "myyntilaskut")

# Viitenumeron tarkisteen painot oikealta vasemmalle.
_VIITE_WEIGHTS = (7, 3, 1)

DEFAULT_PAYMENT_DAYS = 14
DEFAULT_NOTICE_DAYS = 8


class SalesInvoiceError(ValueError):
    """Laskua ei voi muodostaa annetuilla tiedoilla."""


# -- numero ja viite -------------------------------------------------------


def reference_number(base):
    """Kotimainen viitenumero perusosasta, tarkiste mukaan lukien.

    Perusosaksi käy laskun numero. Etunollat karsitaan, koska pankki ei
    niitä säilytä, ja liian lyhyt perusosa täydennetään: virallinen
    vähimmäispituus on neljä merkkiä tarkisteen kanssa.
    """
    digits = re.sub(r"\D", "", str(base or "")).lstrip("0")
    if not digits:
        raise SalesInvoiceError(f"Viitteen perusosasta {base!r} ei saa numeroita.")
    if len(digits) < 3:
        digits = digits.rjust(3, "1")
    if len(digits) > 19:
        raise SalesInvoiceError("Viitteen perusosa on yli 19 numeroa.")

    total = sum(
        _VIITE_WEIGHTS[i % 3] * int(ch) for i, ch in enumerate(reversed(digits))
    )
    return digits + str((10 - total % 10) % 10)


def invoice_dir(root_dir, year, create=True):
    """<juuri>/<tilikausi>/tositteet/myyntilaskut/."""
    path = os.path.join(root_dir, str(year), SUBDIR)
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def existing_numbers(root_dir, year):
    """Jo tallennettujen laskujen numerot tältä tilikaudelta."""
    directory = invoice_dir(root_dir, year, create=False)
    if not os.path.isdir(directory):
        return []
    numbers = []
    for name in os.listdir(directory):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(directory, name), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        number = data.get("invoice_number")
        if number:
            numbers.append(str(number))
    return numbers


def next_invoice_number(root_dir, year):
    """Seuraava juokseva numero muodossa <vuosi><järjestysluku>.

    Vuosiluku alussa pitää numerot kasvavina tilikaudesta toiseen ja tekee
    laskusta tunnistettavan ilman erillistä hakua.
    """
    prefix = str(year)
    highest = 0
    for number in existing_numbers(root_dir, year):
        digits = re.sub(r"\D", "", number)
        if digits.startswith(prefix) and len(digits) > len(prefix):
            try:
                highest = max(highest, int(digits[len(prefix):]))
            except ValueError:
                continue
    return f"{prefix}{highest + 1:03d}"


# -- syötteen luku ---------------------------------------------------------


def load_config(root_dir):
    path = os.path.join(root_dir, "rebuild_config.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def seller_settings(config):
    """Myyjän tiedot rebuild_config.json:sta.

    Pankkitiedot ovat avaimen "laskuttaja" alla, koska niitä ei tarvita
    jälleenrakennuksessa. Nimi ja Y-tunnus luetaan siitä, mitä tiedostossa
    jo on, jotta samaa tietoa ei ylläpidetä kahdessa paikassa.
    """
    seller = dict(config.get("laskuttaja") or {})
    seller.setdefault("nimi", config.get("company_name"))
    seller.setdefault("y_tunnus", config.get("business_id"))
    seller.setdefault("postitoimipaikka", config.get("kotipaikka"))
    return seller


def _decimal(value, field):
    try:
        return Decimal(str(value).replace(",", ".").strip())
    except (InvalidOperation, AttributeError, TypeError):
        raise SalesInvoiceError(f"Kentän {field} arvo {value!r} ei ole luku.")


def _date(value, field):
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise SalesInvoiceError(f"Kentän {field} arvo {value!r} ei ole VVVV-KK-PP.")


def build_invoice(data, config=None, root_dir=None, today=None):
    """SalesInvoice JSON-muotoisesta kuvauksesta.

    Puuttuva laskunumero, viite ja eräpäivä täydennetään: numero juoksevana,
    viite numerosta johdettuna ja eräpäivä maksuajasta. Myyjän tiedot tulevat
    rebuild_config.json:sta, jotta ne eivät ole joka laskussa käsin.
    """
    root_dir = root_dir or project_root()
    config = load_config(root_dir) if config is None else config
    seller = seller_settings(config)
    today = today or datetime.date.today()

    for field in ("nimi", "y_tunnus", "iban"):
        if not seller.get(field):
            raise SalesInvoiceError(
                f"Myyjän {field} puuttuu. Lisää rebuild_config.json:iin lohko "
                '"laskuttaja": {"iban": "FI...", "bic": "...", "ovt": "0037..."} '
                "sekä company_name ja business_id."
            )

    customer = data.get("asiakas") or {}
    if not customer.get("nimi"):
        raise SalesInvoiceError("Asiakkaan nimi puuttuu (asiakas.nimi).")

    rows_in = data.get("rivit") or []
    if not rows_in:
        raise SalesInvoiceError("Laskulla ei ole yhtään riviä (rivit).")

    # Yleinen kanta, jos riviltä ei muuta sanota. Osuutena kirjoitettu 0.255
    # kelpaa myös, koska jälleenrakennuksen konfiguraatiossa kannat ovat siinä
    # muodossa ja sekaannus olisi muuten hiljainen.
    default_vat = _decimal(data.get("alv", "25.5"), "alv")
    if Decimal(0) < default_vat < Decimal(1):
        default_vat = default_vat * 100

    rows = []
    for index, row in enumerate(rows_in, start=1):
        if not row.get("kuvaus"):
            raise SalesInvoiceError(f"Rivin {index} kuvaus puuttuu.")
        rows.append(
            SalesInvoiceRow(
                description=str(row["kuvaus"]),
                quantity=_decimal(row.get("maara", 1), f"rivi {index} maara"),
                unit_price=_decimal(row["hinta"], f"rivi {index} hinta")
                if "hinta" in row
                else _decimal(row.get("yksikkohinta"), f"rivi {index} hinta"),
                unit=str(row.get("yksikko", "kpl")),
                vat_rate=_decimal(row["alv"], f"rivi {index} alv")
                if "alv" in row
                else default_vat,
                vat_exemption_reason=str(row.get("alv_peruste") or "").strip() or None,
                discount_percent=_decimal(row["ale_pros"], f"rivi {index} alennus-%")
                if str(row.get("ale_pros") or "").strip() else None,
                discounted_price=_decimal(row["ale_hinta"], f"rivi {index} alennettu hinta")
                if str(row.get("ale_hinta") or "").strip() else None,
                note=str(row.get("selite") or "").strip() or None,
            )
        )

    # EN 16931 vaatii jokaiselle riville ALV-luokan (BR-CO-04). Nollarivi ilman
    # perustetta ei saa luokkaa, ja operaattori hylkää laskun vasta lähetettäessä.
    for index, row in enumerate(rows, start=1):
        if row.vat_rate == 0 and not row.vat_exemption_reason:
            raise SalesInvoiceError(
                f"Rivin {index} ({row.description}) ALV on 0 %: anna verottomuuden "
                "peruste (alv_peruste), esim. \"Veroton, AVL 45 §\"."
            )

    invoice_date = _date(data["paiva"], "paiva") if data.get("paiva") else today
    year = _fiscal_year(invoice_date)
    number = str(data.get("laskun_numero") or next_invoice_number(root_dir, year))

    if data.get("erapaiva"):
        due = _date(data["erapaiva"], "erapaiva")
    else:
        days = int(data.get("maksuaika_paivia") or seller.get("maksuaika_paivia")
                   or DEFAULT_PAYMENT_DAYS)
        due = invoice_date + datetime.timedelta(days=days)

    return SalesInvoice(
        invoice_number=number,
        invoice_date=invoice_date,
        due_date=due,
        seller_name=seller["nimi"],
        seller_y_tunnus=seller["y_tunnus"],
        seller_iban=str(seller["iban"]).replace(" ", ""),
        seller_bic=seller.get("bic"),
        seller_ovt=seller.get("ovt"),
        seller_operator=seller.get("operaattori"),
        seller_street=seller.get("katuosoite"),
        seller_postcode=seller.get("postinumero"),
        seller_city=seller.get("postitoimipaikka"),
        buyer_name=customer["nimi"],
        buyer_email=customer.get("email"),
        buyer_y_tunnus=customer.get("y_tunnus"),
        buyer_ovt=customer.get("ovt"),
        buyer_operator=customer.get("operaattori"),
        buyer_street=customer.get("katuosoite"),
        buyer_postcode=customer.get("postinumero"),
        buyer_city=customer.get("postitoimipaikka"),
        buyer_country_code=customer.get("maa", "FI"),
        buyer_reference=str(data.get("asiakkaan_viite") or customer.get("asiakkaan_viite") or "").strip()
        or None,
        reference_number=data.get("viite") or reference_number(number),
        payment_notice_days=int(seller.get("huomautusaika_paivia") or DEFAULT_NOTICE_DAYS),
        late_interest_percent=_decimal(seller["viivastyskorko"], "viivastyskorko")
        if seller.get("viivastyskorko") not in (None, "")
        else None,
        currency=str(data.get("valuutta", "EUR")).upper(),
        rows=rows,
    )


def _fiscal_year(day):
    """Resolve fiscal label; only a genuinely absent label uses calendar year."""
    from fiscal_year import label_for_date

    return label_for_date(day) or str(day.year)


def validate(invoice):
    """Huomiot, jotka eivät estä laskun tekemistä mutta kannattaa tietää."""
    from fi_validate import is_valid_iban, is_valid_reference, is_valid_ytunnus

    warnings = []
    if not is_valid_iban(invoice.seller_iban):
        warnings.append(f"Myyjän IBAN {invoice.seller_iban} ei läpäise tarkistetta.")
    if not is_valid_ytunnus(invoice.seller_y_tunnus):
        warnings.append(f"Myyjän Y-tunnus {invoice.seller_y_tunnus} ei ole kelvollinen.")
    if invoice.buyer_y_tunnus and not is_valid_ytunnus(invoice.buyer_y_tunnus):
        warnings.append(f"Ostajan Y-tunnus {invoice.buyer_y_tunnus} ei ole kelvollinen.")
    if invoice.reference_number and not is_valid_reference(invoice.reference_number):
        warnings.append(f"Viitenumero {invoice.reference_number} ei läpäise tarkistetta.")
    if invoice.total <= Decimal("0.00"):
        warnings.append("Laskun loppusumma ei ole positiivinen.")
    # Verkkolaskussa (EN 16931) molempien osapuolten postiosoite on pakollinen.
    if not (invoice.seller_street and invoice.seller_postcode and invoice.seller_city):
        warnings.append(
            "Myyjän postiosoite puuttuu: lisää rebuild_config.json:n laskuttaja-lohkoon "
            "katuosoite, postinumero ja postitoimipaikka."
        )
    if not (invoice.buyer_street and invoice.buyer_postcode and invoice.buyer_city):
        warnings.append(
            "Ostajan postiosoite puuttuu; verkkolaskuoperaattori voi pidättää laskun. "
            "Hae osoite asiakkaalle Y-tunnuksella."
        )
    return warnings


# -- tallennus -------------------------------------------------------------


def _safe_stem(value, fallback="asiakas"):
    keep = [c for c in str(value or "") if c.isalnum() or c in "-_. "]
    return "".join(keep).strip().replace(" ", "_")[:60] or fallback


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()


def _set_aside_orphans(*paths, stamp=None):
    stamp = (stamp or datetime.datetime.now(datetime.UTC)).strftime("%Y%m%dT%H%M%S")
    for path in paths:
        if os.path.exists(path):
            os.replace(path, f"{path}.keskeytynyt-{stamp}")


def _render_pdf_atomically(invoice, pdf_path, seller=None, notes=None):
    """PDF väliaikaistiedostoon ja vasta valmiina paikalleen."""
    from sales_invoice_pdf import render_invoice_pdf

    directory, name = os.path.split(pdf_path)
    temporary = os.path.join(directory, f".{name}.part")
    try:
        render_invoice_pdf(invoice, temporary, seller=seller, notes=notes)
        os.replace(temporary, pdf_path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def save_invoice(invoice, root_dir=None, config=None, notes=None, xml=True,
                 overwrite=False, created_at=None):
    """Kirjoittaa laskun PDF:nä, Finvoicena ja kuvailutietoina.

    Olemassa olevaa laskua ei ylikirjoiteta ilman overwrite-lippua: lähetetty
    lasku on tosite, eikä tosite muutu jälkikäteen. Sama sääntö on
    retention.store_invoice():ssa saapuville laskuille.
    """
    from finvoice_builder import build_finvoice
    from retention import retention_until

    root_dir = root_dir or project_root()
    config = load_config(root_dir) if config is None else config
    seller = seller_settings(config)
    year = _fiscal_year(invoice.invoice_date)
    retention_date = retention_until(year).isoformat()
    target = invoice_dir(root_dir, year)

    stem = f"{_safe_stem(invoice.invoice_number, 'lasku')}_{_safe_stem(invoice.buyer_name)}"
    pdf_path = os.path.join(target, f"{stem}.pdf")
    xml_path = os.path.join(target, f"{stem}.xml")
    sidecar_path = os.path.join(target, f"{stem}.json")

    if not overwrite:
        if os.path.exists(sidecar_path):
            raise SalesInvoiceError(
                f"{sidecar_path} on jo olemassa. Anna eri laskunumero tai overwrite=True."
            )
        # Kuvailutiedosto kirjoitetaan viimeisenä, joten PDF tai XML ilman sitä
        # on kesken katkenneen tallennuksen jäänne. next_invoice_number lukee
        # numerot kuvailutiedostoista ja antaisi saman numeron uudelleen, ja
        # ilman tätä tallennus kieltäytyisi siitä pysyvästi. Jäänteitä ei
        # poisteta vaan siirretään sivuun tarkastettaviksi.
        _set_aside_orphans(pdf_path, xml_path, stamp=created_at)

    _render_pdf_atomically(invoice, pdf_path, seller=seller, notes=notes)
    written = {"pdf": pdf_path}
    if xml:
        atomic_write(xml_path, build_finvoice(invoice))
        written["xml"] = xml_path

    stamp = created_at or datetime.datetime.now(datetime.UTC)
    sidecar = {
        "invoice_number": invoice.invoice_number,
        "invoice_date": invoice.invoice_date.isoformat(),
        "due_date": invoice.due_date.isoformat(),
        "buyer": invoice.buyer_name,
        "buyer_email": invoice.buyer_email,
        "buyer_y_tunnus": invoice.buyer_y_tunnus,
        "buyer_reference": invoice.buyer_reference,
        "reference_number": invoice.reference_number,
        "currency": invoice.currency,
        "net_total": str(invoice.net_total),
        "vat_total": str(invoice.vat_total),
        "total": str(invoice.total),
        "fiscal_year": year,
        "created_at": stamp.isoformat(),
        "sha256": {
            os.path.basename(path): _sha256(path) for path in written.values()
        },
        "sent": None,
    }
    if notes:
        sidecar["notes"] = notes
    sidecar["retention_until"] = retention_date

    atomic_write(sidecar_path, json.dumps(sidecar, ensure_ascii=False, indent=2, sort_keys=True))

    return {
        "year": year,
        "dir": target,
        "pdf_path": pdf_path,
        "xml_path": written.get("xml"),
        "sidecar_path": sidecar_path,
        "sidecar": sidecar,
    }


def mark_invoice_sent(sidecar_path, sent_info=None):
    """Mark an invoice JSON sidecar as sent."""
    if sent_info is None:
        sent_info = datetime.datetime.now(datetime.UTC).isoformat()
    try:
        with open(sidecar_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["sent"] = sent_info
        atomic_write(
            sidecar_path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
        )
        return True
    except (OSError, ValueError, TypeError):
        return False


def _finvoice_template(xml_path, *, include_rows=True):
    """Ostajan tiedot ja rivit omasta Finvoicesta, tai (None, [])."""
    import xml.etree.ElementTree as ET

    from finvoice_parser import _first, _iter, _local, _text

    try:
        with open(xml_path, "rb") as handle:
            source = handle.read()
        if b"<!DOCTYPE" in source.upper():
            return None, []
        root = ET.fromstring(source)
    except (OSError, ET.ParseError):
        return None, []
    buyer_el = _first(root, "BuyerPartyDetails")
    buyer = None
    if buyer_el is not None:
        buyer = {
            "nimi": _text(buyer_el, "BuyerOrganisationName") or "",
            "y_tunnus": _text(buyer_el, "BuyerPartyIdentifier") or "",
            # Vanhoissa omissa laskuissa tunnus oli virheellisesti ostajalohkon sisällä.
            "ovt": _text(root, "BuyerOrganisationUnitNumber") or "",
            "operaattori": _text(root, "ToIntermediator") or "",
            "katuosoite": _text(buyer_el, "BuyerStreetName") or "",
            "postinumero": _text(buyer_el, "BuyerPostCodeIdentifier") or "",
            "postitoimipaikka": _text(buyer_el, "BuyerTownName") or "",
        }
        country = _text(buyer_el, "CountryCode")
        if country and country != "FI":
            buyer["maa"] = country
    rows = []
    if not include_rows:
        return buyer, rows
    exempt_reason = None
    for spec in _iter(root):
        if _local(spec.tag) == "VatSpecificationDetails" and _text(spec, "VatCode") == "E":
            exempt_reason = _text(spec, "VatFreeText")
    for el in _iter(root):
        if _local(el.tag) != "InvoiceRow":
            continue
        quantity_el = _first(el, "InvoicedQuantity", "DeliveredQuantity")
        rows.append({
            "kuvaus": _text(el, "ArticleName") or "",
            "maara": (_text(el, "InvoicedQuantity", "DeliveredQuantity") or "1").replace(",", "."),
            "yksikko": (quantity_el.get("QuantityUnitCode") if quantity_el is not None else None)
            or "kpl",
            "hinta": (_text(el, "UnitPriceAmount") or "0").replace(",", "."),
            "alv": (_text(el, "RowVatRatePercent") or "25.5").replace(",", "."),
        })
        if _text(el, "RowFreeText"):
            rows[-1]["selite"] = _text(el, "RowFreeText")
        if _text(el, "RowDiscountPercent"):
            rows[-1]["ale_pros"] = _text(el, "RowDiscountPercent").replace(",", ".")
        elif _text(el, "RowDiscountAmount") and _text(el, "UnitPriceNetAmount"):
            rows[-1]["ale_hinta"] = _text(el, "UnitPriceNetAmount").replace(",", ".")
        if _text(el, "RowVatCode") == "E" and exempt_reason:
            rows[-1]["alv_peruste"] = exempt_reason
    return buyer, rows


def _invoice_buyer(data, buyer):
    buyer = buyer or {}
    buyer["nimi"] = buyer.get("nimi") or str(data.get("buyer") or "")
    buyer["y_tunnus"] = buyer.get("y_tunnus") or str(data.get("buyer_y_tunnus") or "")
    buyer["email"] = str(data.get("buyer_email") or "")
    return {key: value for key, value in buyer.items() if value}


def invoice_buyer(sidecar_path, data):
    """Lue ostaja Finvoicesta ja jo luetuista laskun kuvailutiedoista."""
    buyer, _ = _finvoice_template(os.path.splitext(sidecar_path)[0] + ".xml", include_rows=False)
    return _invoice_buyer(data, buyer)


def invoice_template(sidecar_path):
    """Tallennetun laskun tiedot uuden laskun pohjaksi.

    Palauttaa {"asiakas", "rivit", "maksuaika_paivia", "huomautus",
    "laskun_numero"}. Omista laskuista ostaja ja rivit luetaan Finvoicesta;
    Kitsasista tuoduilla on vain PDF, joten niistä saadaan ostaja kuvailu-
    tiedoista ja rivit jäävät tyhjiksi.
    """
    with open(sidecar_path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise SalesInvoiceError("Laskutiedosto ei ole JSON-olio.")
    buyer, rows = _finvoice_template(os.path.splitext(sidecar_path)[0] + ".xml")
    buyer = _invoice_buyer(data, buyer)
    days = None
    try:
        days = (
            datetime.date.fromisoformat(data["due_date"])
            - datetime.date.fromisoformat(data["invoice_date"])
        ).days
    except (KeyError, TypeError, ValueError):
        pass
    return {
        "asiakas": buyer,
        "rivit": rows,
        "maksuaika_paivia": days if days and days > 0 else None,
        "huomautus": data.get("notes") or None,
        "asiakkaan_viite": data.get("buyer_reference") or None,
        "laskun_numero": str(data.get("invoice_number") or ""),
    }



# -- komentorivi -----------------------------------------------------------

EXAMPLE = {
    "asiakas": {
        "nimi": "Asiakas Oy",
        "y_tunnus": "1234560-4",
        "ovt": "003712345678",
        "katuosoite": "Esimerkkikatu 1",
        "postinumero": "00100",
        "postitoimipaikka": "Helsinki",
    },
    "paiva": "2026-09-08",
    "maksuaika_paivia": 14,
    "huomautus": "Huomautusaika 8 päivää. Viivästyskorko korkolain mukainen.",
    "rivit": [
        {"kuvaus": "Konsultointi, elokuu", "maara": 10, "yksikko": "h",
         "hinta": "100.00", "alv": "25.5"},
        {"kuvaus": "Kirja", "maara": 1, "yksikko": "kpl",
         "hinta": "29.00", "alv": "14"},
    ],
}


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Tekee myyntilaskun PDF:nä ja Finvoice-XML:nä."
    )
    ap.add_argument("json", nargs="?", help="laskun kuvaus JSON-tiedostona")
    ap.add_argument("--esimerkki", action="store_true",
                    help="tulostaa mallitiedoston ja lopettaa")
    ap.add_argument("--root", help="kirjanpidon juurihakemisto")
    ap.add_argument("--ei-xml", action="store_true", dest="no_xml",
                    help="vain PDF, ei Finvoice-sanomaa")
    ap.add_argument("--korvaa", action="store_true", dest="overwrite",
                    help="ylikirjoittaa saman numeron laskun")
    args = ap.parse_args(argv)

    if args.esimerkki:
        print(json.dumps(EXAMPLE, ensure_ascii=False, indent=2))
        return 0

    if not args.json:
        ap.error("anna laskun kuvaustiedosto tai --esimerkki")

    with open(args.json, encoding="utf-8") as f:
        data = json.load(f)

    root_dir = args.root or project_root()
    try:
        invoice = build_invoice(data, root_dir=root_dir)
        for warning in validate(invoice):
            print(f"HUOM  {warning}", file=sys.stderr)
        result = save_invoice(
            invoice,
            root_dir=root_dir,
            notes=data.get("huomautus"),
            xml=not args.no_xml,
            overwrite=args.overwrite,
        )
    except SalesInvoiceError as e:
        raise SystemExit(f"VIRHE: {e}")

    print(f"Lasku {invoice.invoice_number} asiakkaalle {invoice.buyer_name}")
    print(f"  summa      {invoice.total} {invoice.currency}")
    print(f"  viite      {invoice.reference_number}")
    print(f"  eräpäivä   {invoice.due_date.strftime('%d.%m.%Y')}")
    print(f"  PDF        {result['pdf_path']}")
    if result["xml_path"]:
        print(f"  Finvoice   {result['xml_path']}")
    print(f"  kuvailu    {result['sidecar_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
