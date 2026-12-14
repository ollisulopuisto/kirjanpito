"""Finvoice 3.0 -verkkolaskun jäsennys IncomingInvoice-olioksi.

Nimiavaruudet vaihtelevat lähettäjittäin: osa käyttää oletusnimiavaruutta, osa
etuliitettä, osa ei kumpaakaan. Siksi elementit haetaan paikallisen nimen
perusteella koko puusta sen sijaan että luotettaisiin kiinteisiin polkuihin.

Syöte tulee verkkolaskuverkosta, eli sen sisällön valitsee lähettäjä.
ElementTree ei nouda ulkoisia entiteettejä, joten tiedostoja ei saa luetuksi
tätä kautta, mutta sisäiset entiteetit se laajentaa. Muutama sisäkkäinen
määrittely riittää täyttämään muistin, joten DOCTYPE hylätään ja sanomalle
on kokoraja. Kumpikin katkaisee noudon yhteen laskuun sen sijaan, että
kone jäätyisi.
"""

import re
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal, InvalidOperation

from models import IncomingInvoice

# Ostovelat. Malli käyttää oletuksena 2880:tä, jota ei ole tilikartassa.
OSTOVELAT = 2871

# Suurin hyväksytty sanoma. Liitteetön Finvoice on kilotavuja; kymmenen
# megatavua on kaukana kaikesta aidosta ja silti vaaraton lukea muistiin.
MAX_XML_BYTES = 10 * 1024 * 1024

_DOCTYPE = re.compile(r"<!DOCTYPE", re.IGNORECASE)
_DOCTYPE_BYTES = re.compile(rb"<!DOCTYPE", re.IGNORECASE)


def _local(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _iter(root):
    yield root
    for child in root:
        yield from _iter(child)


def _first(root, *names):
    """Ensimmäinen elementti, jonka paikallinen nimi on jokin annetuista."""
    wanted = set(names)
    for el in _iter(root):
        if _local(el.tag) in wanted:
            return el
    return None


def _text(root, *names):
    el = _first(root, *names)
    if el is None or el.text is None:
        return None
    value = el.text.strip()
    return value or None


def _decimal(root, *names):
    raw = _text(root, *names)
    if raw is None:
        return None
    raw = raw.replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def _date(root, *names):
    raw = _text(root, *names)
    if not raw:
        return None
    raw = raw.strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _currency(root, *names):
    el = _first(root, *names)
    if el is None:
        return None
    for key, value in el.attrib.items():
        if _local(key) == "AmountCurrencyIdentifier" and value:
            return value.strip()
    return None


def parse_finvoice(source) -> IncomingInvoice:
    """Jäsentää Finvoice 3.0 -XML:n. `source` on merkkijono tai tavuja."""
    if isinstance(source, bytes):
        if len(source) > MAX_XML_BYTES:
            raise ValueError(
                f"Finvoice-XML on {len(source)} tavua, raja on {MAX_XML_BYTES}."
            )
        # Tavut annetaan jäsentimelle sellaisinaan: se lukee merkistön
        # XML-esittelystä. Maventa palauttaa Finvoicen ISO-8859-15:nä, ja
        # UTF-8:na purkaminen muutti ääkköset korvausmerkeiksi.
        doctype_found = _DOCTYPE_BYTES.search(source) or _DOCTYPE_BYTES.search(
            source.replace(b"\x00", b"")
        )
    else:
        if len(source.encode("utf-8", errors="replace")) > MAX_XML_BYTES:
            raise ValueError(f"Finvoice-XML ylittää rajan {MAX_XML_BYTES} tavua.")
        doctype_found = _DOCTYPE.search(source)

    # Kelvollisessa Finvoicessa ei ole dokumenttityyppimäärittelyä. Sellainen
    # tarkoittaa entiteettejä, ja niiden laajentaminen on lähettäjän tapa
    # varata jäsentimen muisti.
    if doctype_found:
        raise ValueError(
            "Finvoice-XML sisältää DOCTYPE-määrittelyn; sanomaa ei jäsennetä."
        )

    try:
        root = ET.fromstring(source)
    except ET.ParseError as e:
        raise ValueError(f"Finvoice-XML:n jäsennys epäonnistui: {e}") from e

    total = _decimal(root, "InvoiceTotalVatIncludedAmount", "EpiInstructedAmount")
    net = _decimal(root, "InvoiceTotalVatExcludedAmount")
    vat = _decimal(root, "InvoiceTotalVatAmount")

    # Täydennetään puuttuva erä, jos kaksi kolmesta tiedetään.
    if total is None and net is not None and vat is not None:
        total = net + vat
    if net is None and total is not None and vat is not None:
        net = total - vat
    if vat is None and total is not None and net is not None:
        vat = total - net

    # IBAN: maksuosoite (Epi) menee myyjän tilitiedon edelle.
    iban = _text(root, "EpiAccountID") or _text(root, "SellerAccountID")
    bic = _text(root, "EpiBfiIdentifier") or _text(root, "SellerBic")

    return IncomingInvoice(
        supplier_name=_text(root, "SellerOrganisationName", "EpiNameAddressDetails"),
        supplier_y_tunnus=_text(root, "SellerPartyIdentifier", "SellerOrganisationTaxCode"),
        invoice_number=_text(root, "InvoiceNumber"),
        invoice_date=_date(root, "InvoiceDate"),
        due_date=_date(root, "InvoiceDueDate", "EpiDateOptionDate"),
        iban=iban,
        bic=bic,
        reference_number=_text(root, "EpiRemittanceInfoIdentifier"),
        total_amount=total if total is not None else Decimal("0.00"),
        net_amount=net,
        vat_amount=vat,
        vat_rate=_decimal(root, "VatRatePercent"),
        currency=_currency(
            root, "InvoiceTotalVatIncludedAmount", "EpiInstructedAmount"
        ) or "EUR",
        suggested_credit_account=OSTOVELAT,
    )
