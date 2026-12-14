"""Viimeinen oljenkorsi laskun lukemiseen: Claude lukee sivun kuvana.

Tämä on kolmas ja viimeinen taso. Järjestys on:

  1. PDF:n tekstikerros ja sanojen sijainnit   (pdf_text, invoice_fields)
  2. Paikallinen OCR                            (RapidOCR, ei verkkoyhteyttä)
  3. Tämä moduuli                               (Anthropicin rajapinta)

TIETOSUOJA: toisin kuin kaksi ensimmäistä tasoa, tämä LÄHETTÄÄ TOSITTEEN
ULKOPUOLISEEN PALVELUUN. Kuitilla on toimittajan nimi, summat ja tilinumero.
Siksi taso on oletuksena pois päältä: parse_pdf_invoice(..., allow_llm=True)
kytkee sen päälle nimenomaisesti, eikä sitä koskaan kutsuta vahingossa.

Kustannus on käytännössä olematon tällä volyymilla: Claude Opus 5 maksaa
5 $ / miljoona syötetokenia ja 25 $ / miljoona vastaustokenia, ja yksi kuitti
on muutama tuhat tokenia - muutaman kymmenen kuitin vuosivauhdilla puhutaan
senteistä. Kalleinta on se, että tosite lähtee ulos, ei raha.

PDF lähetetään sellaisenaan document-lohkona: rajapinta osaa lukea myös
kuvamuotoisen PDF:n, joten sivua ei tarvitse rasteroida itse.
"""

import base64
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field

# Claude Opus 5. Mallin tunnus on täsmälleen tämä - päivämääräpäätettä ei
# lisätä.
DEFAULT_MODEL = "claude-opus-5"

# Rajapinta lukee enintään tämän kokoisen pyynnön (32 MB).
MAX_PDF_BYTES = 30 * 1024 * 1024

PROMPT = """Lue tästä suomalaisesta ostolaskusta tai kuitista kentät.

Palauta vain se, minkä NÄET dokumentissa. Jos kenttää ei ole näkyvissä, jätä
se tyhjäksi (null) - älä päättele, arvaa tai laske sitä. Väärä arvo on
kirjanpidossa pahempi kuin puuttuva arvo.

Tarkennuksia:
- total_amount on MAKSETTAVA loppusumma, ei veroton summa eikä rivikohtainen
  välisumma. Tilisiirtolomakkeen EUR-ruutu on luotettavin lähde.
- supplier_y_tunnus on LASKUN LÄHETTÄJÄN Y-tunnus muodossa 1234567-8.
  Laskulla on usein myös vastaanottajan Y-tunnus; älä ota sitä.
- reference_number on viitenumero, ei laskun numero.
- Päivämäärät muodossa VVVV-KK-PP.
- Rahamäärät pisteellä desimaalierottimena: 396.25
"""


class LlmInvoiceFields(BaseModel):
    """Kentät sellaisina kuin malli ne palauttaa - kaikki merkkijonoina.

    Merkkijonot muunnetaan vasta jäsennyksen jälkeen, jotta mallin
    palauttama outo arvo ei kaada koko lukua vaan jää pois yhtenä kenttänä.
    """

    supplier_name: str | None = Field(None, description="Laskun lähettäjän nimi")
    supplier_y_tunnus: str | None = Field(None, description="Lähettäjän Y-tunnus, 1234567-8")
    invoice_number: str | None = Field(None, description="Laskun numero")
    invoice_date: str | None = Field(None, description="Laskun päiväys, VVVV-KK-PP")
    due_date: str | None = Field(None, description="Eräpäivä, VVVV-KK-PP")
    total_amount: str | None = Field(None, description="Maksettava summa, esim. 396.25")
    vat_amount: str | None = Field(None, description="Arvonlisäveron määrä")
    iban: str | None = Field(None, description="Saajan IBAN")
    reference_number: str | None = Field(None, description="Viitenumero")
    currency: str | None = Field(None, description="Valuutta, esim. EUR")


def _as_date(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _as_decimal(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return Decimal(value.strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def is_available():
    """Onko rajapinta käytettävissä ilman että sitä tarvitsee kutsua."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return True
    try:
        from config import load_dotenv

        load_dotenv()
    except (OSError, UnicodeError):
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def extract_fields(pdf_path, model=DEFAULT_MODEL, client=None):
    """Lukee laskun kentät Claudella. Palauttaa LlmInvoiceFields tai None.

    Refusal returns None. File, API and response-validation errors propagate;
    parse_pdf_invoice tolerates those expected failures at the optional tier.
    Programming errors propagate rather than silently producing partial data.
    """
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    size = os.path.getsize(pdf_path)
    if size > MAX_PDF_BYTES:
        return None

    with open(pdf_path, "rb") as f:
        encoded = base64.standard_b64encode(f.read()).decode("utf-8")

    if client is None:
        import anthropic

        client = anthropic.Anthropic()

    response = client.messages.parse(
        model=model,
        max_tokens=4096,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": encoded,
                        },
                    },
                    {"type": "text", "text": PROMPT},
                ],
            }
        ],
        output_format=LlmInvoiceFields,
    )

    # Turvaluokittelija voi kieltäytyä; silloin content on tyhjä tai vajaa.
    if getattr(response, "stop_reason", None) == "refusal":
        return None

    return response.parsed_output


def fill_invoice(invoice, fields):
    """Täydentää tyhjiksi jääneet kentät mallin lukemilla arvoilla.

    Vain tyhjät kentät täytetään: tekstikerroksesta tai viivakoodista saatu
    arvo on aina luotettavampi kuin kuvasta luettu.
    """
    if fields is None:
        return invoice

    if not invoice.supplier_name and fields.supplier_name:
        invoice.supplier_name = fields.supplier_name.strip()
    if not invoice.invoice_number and fields.invoice_number:
        invoice.invoice_number = fields.invoice_number.strip()
    if (not invoice.currency or invoice.currency == "EUR") and (fields.currency and fields.currency.strip()):
        invoice.currency = fields.currency.strip().upper()

    # Tarkisteelliset tunnisteet hyväksytään vain jos tarkiste täsmää -
    # kuvasta luettu numerosarja menee helposti yhden merkin väärin.
    from fi_validate import is_valid_iban, is_valid_reference, is_valid_ytunnus

    if not invoice.supplier_y_tunnus and fields.supplier_y_tunnus:
        candidate = fields.supplier_y_tunnus.strip()
        if is_valid_ytunnus(candidate):
            invoice.supplier_y_tunnus = candidate
    if not invoice.iban and fields.iban:
        candidate = fields.iban.replace(" ", "").strip().upper()
        if is_valid_iban(candidate):
            invoice.iban = candidate
    if not invoice.reference_number and fields.reference_number:
        candidate = fields.reference_number.replace(" ", "").strip()
        if is_valid_reference(candidate):
            invoice.reference_number = candidate

    if not invoice.invoice_date:
        invoice.invoice_date = _as_date(fields.invoice_date)
    if not invoice.due_date:
        invoice.due_date = _as_date(fields.due_date)

    if not invoice.total_amount or invoice.total_amount == Decimal("0.00"):
        amount = _as_decimal(fields.total_amount)
        if amount is not None and amount > 0:
            invoice.total_amount = amount
    if invoice.vat_amount is None:
        invoice.vat_amount = _as_decimal(fields.vat_amount)

    return invoice


def looks_incomplete(invoice):
    """Kannattaako kolmatta tasoa yrittää lainkaan.

    Kysytään vain jos jokin kirjaukseen tarvittava perustieto puuttuu.
    """
    missing_total = not invoice.total_amount or invoice.total_amount == Decimal("0.00")
    return missing_total or not invoice.supplier_name or not invoice.due_date


__all__ = [
    "DEFAULT_MODEL",
    "LlmInvoiceFields",
    "extract_fields",
    "fill_invoice",
    "is_available",
    "looks_incomplete",
]
