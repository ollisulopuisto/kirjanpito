"""Myyntilaskun muodostus Finvoice 3.0 -XML:ksi (integraation Step 5).

Sama rakenne, jonka finvoice_parser osaa lukea: rakennettu lasku pyöräytetään
testeissä jäsentimen läpi, jotta oma tuotos kelpaa myös vastaanottajalle.

Kaikki teksti menee ElementTreen kautta, joten &, < ja > eivät riko sanomaa.
"""

import xml.etree.ElementTree as ET
from decimal import Decimal

FINVOICE_VERSION = "3.0"


def _fmt_date(d):
    return d.strftime("%Y%m%d")


def _fmt_amount(value):
    """Finvoicen summa: desimaalipilkku, kaksi desimaalia ("1234,50")."""
    return f"{Decimal(value).quantize(Decimal('0.01')):.2f}".replace(".", ",")


def _fmt_unit(value):
    """Yksikköhinta: 2–5 desimaalia pilkulla ("12,50", "0,335")."""
    text = f"{Decimal(value).quantize(Decimal('0.00001')):f}"
    whole, _, frac = text.partition(".")
    frac = frac.rstrip("0").ljust(2, "0")
    return f"{whole},{frac}"


def _fmt_decimal(value, places):
    """Määrä tai prosentti desimaalipilkulla, turhat nollat pois ("25,5", "10")."""
    text = f"{Decimal(value).quantize(Decimal(1).scaleb(-places)):f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _sub(parent, tag, text=None, **attrib):
    el = ET.SubElement(parent, tag, {k: v for k, v in attrib.items() if v is not None})
    if text is not None:
        el.text = str(text)
    return el


# Yleisimmät yksiköt UN/ECE Rec 20 -koodeiksi; tuntematon on "kappale" (C62).
_UNIT_CODES = {
    "kpl": "C62", "kpl.": "C62", "h": "HUR", "t": "HUR", "tunti": "HUR", "min": "MIN",
    "pv": "DAY", "päivä": "DAY", "vk": "WEE", "kk": "MON", "kuukausi": "MON", "v": "ANN",
    "km": "KMT", "m": "MTR", "kg": "KGM", "g": "GRM", "l": "LTR", "sivu": "C62",
}


def _unit_code(unit):
    return _UNIT_CODES.get(str(unit or "").strip().casefold(), "C62")


def _scheme(identifier):
    """OVT-tunnuksen tunnistetyyppi (ISO 6523 0037) kuten Kitsasin laskuissa."""
    return "0037" if str(identifier).startswith("0037") else None


def _vat_id(y_tunnus):
    """ALV-tunniste Y-tunnuksesta: 1234567-1 -> FI12345671."""
    digits = "".join(ch for ch in str(y_tunnus or "") if ch.isdigit())
    return f"FI{digits}" if len(digits) == 8 else None


def _vat_code(rate, exempt_reasons):
    """EN 16931 -verokoodi: S verollinen, E veroton perusteineen.

    Nollakanta ilman perustetta ei kelpaa (BR-47, BR-CO-04): ilman koodia
    operaattori hylkää laskun, joten virhe nostetaan jo tässä.
    """
    if Decimal(rate) > 0:
        return "S"
    if not exempt_reasons:
        raise ValueError("ALV 0 % ilman verottomuuden perustetta: EN 16931 vaatii ALV-luokan.")
    return "E"


def build_finvoice(invoice) -> str:
    """Palauttaa Finvoice 3.0 -sanoman merkkijonona."""
    currency = invoice.currency or "EUR"
    root = ET.Element("Finvoice", {"Version": FINVOICE_VERSION})

    # --- Reititys ---
    # Kehys vain, kun molempien osapuolten osoite ja operaattori tiedetään:
    # puolikas kehys on skeeman vastainen, ja ilman sitä operaattori hakee
    # reitin osoitteistostaan.
    if all((invoice.seller_ovt, invoice.seller_operator, invoice.buyer_ovt, invoice.buyer_operator)):
        frame = _sub(root, "MessageTransmissionDetails")
        sender = _sub(frame, "MessageSenderDetails")
        _sub(sender, "FromIdentifier", invoice.seller_ovt, SchemeID=_scheme(invoice.seller_ovt))
        _sub(sender, "FromIntermediator", invoice.seller_operator)
        receiver = _sub(frame, "MessageReceiverDetails")
        _sub(receiver, "ToIdentifier", invoice.buyer_ovt, SchemeID=_scheme(invoice.buyer_ovt))
        _sub(receiver, "ToIntermediator", invoice.buyer_operator)
        message = _sub(frame, "MessageDetails")
        _sub(message, "MessageIdentifier", f"{invoice.seller_y_tunnus}-{invoice.invoice_number}")
        _sub(message, "MessageTimeStamp", f"{invoice.invoice_date.isoformat()}T00:00:00")
        _sub(message, "SpecificationIdentifier", "EN16931")

    # --- Myyjä ---
    # OrganisationUnitNumber on PartyDetailsin sisar eikä lapsi.
    seller = _sub(root, "SellerPartyDetails")
    _sub(seller, "SellerPartyIdentifier", invoice.seller_y_tunnus)
    _sub(seller, "SellerOrganisationName", invoice.seller_name)
    if _vat_id(invoice.seller_y_tunnus):
        _sub(seller, "SellerOrganisationTaxCode", _vat_id(invoice.seller_y_tunnus))
    # EN 16931 vaatii myyjän postiosoitteen maakoodeineen (BR-08, BR-09).
    # Skeemassa katu, kaupunki ja postinumero ovat pakollisia, joten
    # puutteellista osoitetta ei kirjoiteta; validate() varoittaa siitä.
    street_lines = [line.strip() for line in str(invoice.seller_street or "").splitlines() if line.strip()]
    if street_lines and invoice.seller_city and invoice.seller_postcode:
        seller_addr = _sub(seller, "SellerPostalAddressDetails")
        for line in street_lines[:3]:
            _sub(seller_addr, "SellerStreetName", line)
        _sub(seller_addr, "SellerTownName", invoice.seller_city)
        _sub(seller_addr, "SellerPostCodeIdentifier", invoice.seller_postcode)
        _sub(seller_addr, "CountryCode", invoice.seller_country_code or "FI")
    if invoice.seller_ovt:
        _sub(root, "SellerOrganisationUnitNumber", invoice.seller_ovt)

    # Tilitieto vaatii skeemassa BIC:n; ilman sitä IBAN on silti EpiDetailsissä.
    if invoice.seller_bic:
        seller_info = _sub(root, "SellerInformationDetails")
        account = _sub(seller_info, "SellerAccountDetails")
        _sub(account, "SellerAccountID", invoice.seller_iban,
             IdentificationSchemeName="IBAN")
        _sub(account, "SellerBic", invoice.seller_bic, IdentificationSchemeName="BIC")

    # --- Ostaja ---
    buyer = _sub(root, "BuyerPartyDetails")
    if invoice.buyer_y_tunnus:
        _sub(buyer, "BuyerPartyIdentifier", invoice.buyer_y_tunnus)
    _sub(buyer, "BuyerOrganisationName", invoice.buyer_name)
    if _vat_id(invoice.buyer_y_tunnus):
        _sub(buyer, "BuyerOrganisationTaxCode", _vat_id(invoice.buyer_y_tunnus))
    if invoice.buyer_street and invoice.buyer_city and invoice.buyer_postcode:
        addr = _sub(buyer, "BuyerPostalAddressDetails")
        _sub(addr, "BuyerStreetName", invoice.buyer_street)
        _sub(addr, "BuyerTownName", invoice.buyer_city)
        _sub(addr, "BuyerPostCodeIdentifier", invoice.buyer_postcode)
        _sub(addr, "CountryCode", invoice.buyer_country_code)
    if invoice.buyer_ovt:
        _sub(root, "BuyerOrganisationUnitNumber", invoice.buyer_ovt)

    # --- Laskun tiedot ---
    details = _sub(root, "InvoiceDetails")
    _sub(details, "InvoiceTypeCode", "INV01")
    _sub(details, "InvoiceTypeCodeUN", "380")
    _sub(details, "InvoiceTypeText", "LASKU")
    _sub(details, "OriginCode", "Original")
    _sub(details, "InvoiceNumber", invoice.invoice_number)
    _sub(details, "InvoiceDate", _fmt_date(invoice.invoice_date), Format="CCYYMMDD")
    if invoice.buyer_reference:
        _sub(details, "BuyerReferenceIdentifier", invoice.buyer_reference[:70])
    _sub(details, "RowsTotalVatExcludedAmount", _fmt_amount(invoice.net_total),
         AmountCurrencyIdentifier=currency)
    _sub(details, "InvoiceTotalVatExcludedAmount", _fmt_amount(invoice.net_total),
         AmountCurrencyIdentifier=currency)
    _sub(details, "InvoiceTotalVatAmount", _fmt_amount(invoice.vat_total),
         AmountCurrencyIdentifier=currency)
    _sub(details, "InvoiceTotalVatIncludedAmount", _fmt_amount(invoice.total),
         AmountCurrencyIdentifier=currency)

    exempt_reasons = invoice.vat_exemption_reasons()
    for rate, (net, vat) in sorted(invoice.vat_breakdown().items()):
        spec = _sub(details, "VatSpecificationDetails")
        _sub(spec, "VatBaseAmount", _fmt_amount(net), AmountCurrencyIdentifier=currency)
        _sub(spec, "VatRatePercent", _fmt_decimal(rate, 2))
        code = _vat_code(rate, exempt_reasons)
        if code:
            _sub(spec, "VatCode", code)
        _sub(spec, "VatRateAmount", _fmt_amount(vat), AmountCurrencyIdentifier=currency)
        if code == "E":
            _sub(spec, "VatFreeText", "; ".join(exempt_reasons)[:70])

    terms = _sub(details, "PaymentTermsDetails")
    if invoice.payment_notice_days:
        notice = _sub(terms, "FreeText")
        _sub(notice, "Header", "Huomautusaika")
        _sub(notice, "Value", f"{invoice.payment_notice_days} pv")
    _sub(terms, "InvoiceDueDate", _fmt_date(invoice.due_date), Format="CCYYMMDD")
    fine = _sub(terms, "PaymentOverDueFineDetails")
    if invoice.late_interest_percent is None:
        _sub(fine, "PaymentOverDueFineFreeText", "Viivästyskorko korkolain mukaan")
    else:
        _sub(fine, "PaymentOverDueFineFreeText", "Viivästyskorko")
        _sub(fine, "PaymentOverDueFinePercent", _fmt_decimal(invoice.late_interest_percent, 3))

    # --- Rivit ---
    for position, row in enumerate(invoice.rows, start=1):
        r = _sub(root, "InvoiceRow")
        _sub(r, "ArticleName", row.description)
        _sub(r, "InvoicedQuantity", _fmt_decimal(row.quantity, 4), QuantityUnitCode=row.unit,
             QuantityUnitCodeUN=_unit_code(row.unit))
        _sub(r, "UnitPriceAmount", _fmt_unit(row.unit_price),
             AmountCurrencyIdentifier=currency)
        # Nettohinta (BT-146) on EN 16931:ssä pakollinen myös ilman alennusta.
        if row.discounted_price is not None:
            net_price = row.discounted_price
        elif row.discount and row.quantity:
            net_price = row.net / row.quantity
        else:
            net_price = row.unit_price
        _sub(r, "UnitPriceNetAmount", _fmt_unit(net_price), AmountCurrencyIdentifier=currency)
        _sub(r, "RowPositionIdentifier", str(position))
        if row.note:
            _sub(r, "RowFreeText", row.note[:512])
        if row.discount:
            if row.discount_percent and row.discounted_price is None:
                _sub(r, "RowDiscountPercent", _fmt_decimal(row.discount_percent, 3))
            _sub(r, "RowDiscountAmount", _fmt_amount(row.discount), AmountCurrencyIdentifier=currency)
            _sub(r, "RowDiscountBaseAmount", _fmt_amount(row.gross), AmountCurrencyIdentifier=currency)
        _sub(r, "RowVatRatePercent", _fmt_decimal(row.vat_rate, 2))
        code = _vat_code(row.vat_rate, [row.vat_exemption_reason] if row.vat_exemption_reason else [])
        if code:
            _sub(r, "RowVatCode", code)
        _sub(r, "RowVatAmount", _fmt_amount(row.vat), AmountCurrencyIdentifier=currency)
        _sub(r, "RowVatExcludedAmount", _fmt_amount(row.net),
             AmountCurrencyIdentifier=currency)
        _sub(r, "RowAmount", _fmt_amount(row.total), AmountCurrencyIdentifier=currency)

    # --- Maksuosoite ---
    epi = _sub(root, "EpiDetails")
    ident = _sub(epi, "EpiIdentificationDetails")
    _sub(ident, "EpiDate", _fmt_date(invoice.invoice_date), Format="CCYYMMDD")
    _sub(ident, "EpiReference", invoice.invoice_number)
    party = _sub(epi, "EpiPartyDetails")
    # Pankin tiedot -lohko on pakollinen, vaikka sen kentät eivät ole.
    bfi = _sub(party, "EpiBfiPartyDetails")
    if invoice.seller_bic:
        _sub(bfi, "EpiBfiIdentifier", invoice.seller_bic, IdentificationSchemeName="BIC")
    beneficiary = _sub(party, "EpiBeneficiaryPartyDetails")
    _sub(beneficiary, "EpiNameAddressDetails", invoice.seller_name)
    _sub(beneficiary, "EpiAccountID", invoice.seller_iban,
         IdentificationSchemeName="IBAN")

    instruction = _sub(epi, "EpiPaymentInstructionDetails")
    if invoice.reference_number:
        _sub(instruction, "EpiRemittanceInfoIdentifier", invoice.reference_number,
             IdentificationSchemeName="SPY")
    _sub(instruction, "EpiInstructedAmount", _fmt_amount(invoice.total),
         AmountCurrencyIdentifier=currency)
    _sub(instruction, "EpiCharge", "SLEV", ChargeOption="SLEV")
    _sub(instruction, "EpiDateOptionDate", _fmt_date(invoice.due_date),
         Format="CCYYMMDD")
    _sub(instruction, "EpiPaymentMeansCode", "58")  # SEPA-tilisiirto

    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body
