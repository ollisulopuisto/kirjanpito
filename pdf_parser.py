import os
import re
from datetime import date
from decimal import Decimal
from typing import Any

from models import IncomingInvoice


def decode_virtual_barcode(barcode: str) -> dict[str, Any]:
    """
    Decodes a Finnish Virtuaaliviivakoodi (54 digits), versions 4 and 5.

    Shared prefix:
    - [0]: Version (4 or 5)
    - [1:17]: IBAN without 'FI' prefix (16 digits)
    - [17:23]: Euros (6 digits)
    - [23:25]: Cents (2 digits)

    Version 4 (kotimainen viite):
    - [25:28]: Reserved (3 digits, "000")
    - [28:48]: Reference number (20 digits, left padded with 0s)

    Version 5 (RF-viite, ISO 11649):
    - [25:27]: RF check digits (2 digits)
    - [27:48]: Reference body (21 digits, left padded with 0s)
      The reference is reassembled as "RF" + check digits + body.

    Both:
    - [48:54]: Due date YYMMDD (6 digits, e.g. 260814 -> 2026-08-14)

    Version 5 was previously accepted but decoded with the version 4 layout,
    which starts the reference one digit late and drops the RF prefix, so
    every RF-referenced invoice yielded a wrong reference number.
    """
    clean_code = re.sub(r"\s+", "", barcode)
    if len(clean_code) != 54 or not clean_code.isdigit():
        raise ValueError(f"Invalid virtuaaliviivakoodi length/format: {len(clean_code)}")

    version = clean_code[0]
    if version not in ("4", "5"):
        raise ValueError(f"Unsupported virtuaaliviivakoodi version: {version}")

    iban = "FI" + clean_code[1:17]
    euros = int(clean_code[17:23])
    cents = int(clean_code[23:25])
    total_amount = Decimal(f"{euros}.{cents:02d}")

    if version == "5":
        rf_check = clean_code[25:27]
        ref_raw = clean_code[27:48].lstrip("0")
        reference_number = f"RF{rf_check}{ref_raw or '0'}"
    else:
        ref_raw = clean_code[28:48].lstrip("0")
        reference_number = ref_raw if ref_raw else "0"

    due_str = clean_code[48:54]
    due_date = None
    if due_str != "000000":
        try:
            year = 2000 + int(due_str[0:2])
            month = int(due_str[2:4])
            day = int(due_str[4:6])
            due_date = date(year, month, day)
        except ValueError:
            pass

    return {
        "iban": iban,
        "total_amount": total_amount,
        "reference_number": reference_number,
        "due_date": due_date,
    }


def parse_pdf_invoice(
    pdf_path: str,
    own_ytunnus: str | None = None,
    own_ibans=(),
    own_names=(),
    allow_ocr: bool = True,
    allow_llm: bool = False,
    profiles=None,
) -> IncomingInvoice:
    """Lukee ostolaskun tai kuitin PDF:stä.

    Lähteiden järjestys on luotettavuuden mukaan:

    1. Virtuaaliviivakoodi. Se on koneluettava ja tarkistesuojattu, joten
       siitä saadut IBAN, viite, summa ja eräpäivä ovat varmempia kuin
       mikään sivulta luettu teksti.
    2. Sanojen sijainnit. Otsikon arvo on sen oikealla puolella tai alla.
    3. Litteä teksti otsikon kanssa, kun sijainti ei auta.

    Skannattu kuitti ei sisällä tekstiä lainkaan, jolloin sivu luetaan
    paikallisella OCR:llä.

    allow_llm=True ottaa käyttöön kolmannen tason, jossa Claude lukee sivun
    kuvana. Se on oletuksena pois päältä, koska se on ainoa vaihe, joka
    LÄHETTÄÄ TOSITTEEN ULKOPUOLISEEN PALVELUUN; tasot 1 ja 2 pysyvät koneella.
    """
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    import invoice_fields as fields
    import invoice_profiles as profiles_mod
    from pdf_text import (
        MIN_TEXT_CHARS,
        embedded_text,
        ocr_text,
        ocr_words,
        words_with_positions,
    )

    full_text = embedded_text(pdf_path)
    words = []
    source = "text"
    if len(full_text) >= MIN_TEXT_CHARS:
        words = words_with_positions(pdf_path)
    elif allow_ocr:
        # Kuvamuotoinen kuitti. OCR antaa sanoille sijainnit siinä missä
        # tekstikerroskin, joten sama otsikko-arvo-päättely toimii: suomalaisilla
        # laskuilla arvo on tyypillisesti otsikon ALLA olevassa solussa, mitä
        # pelkkä teksti ei pysty ilmaisemaan.
        words = ocr_words(pdf_path)
        full_text = "\n".join(w["text"] for w in words) or ocr_text(pdf_path)
        source = "ocr"

    invoice = IncomingInvoice(file_path=pdf_path)
    invoice.text_source = source

    # Toimittajaprofiili valitaan ennen kenttien poimintaa, koska se voi
    # tuoda omat otsikkonsa ja lausekkeensa poiminnan käyttöön.
    profile = profiles_mod.match_profile(
        profiles if profiles is not None else profiles_mod.load_profiles(), full_text
    )
    invoice.profile_name = (profile or {}).get("name")

    # Osa generaattoreista kirjoittaa jokaisen merkin moneen kertaan.
    # Korjaus tehdään vasta profiilin tunnistuksen jälkeen, koska korjaus
    # on generaattorikohtainen.
    full_text = profiles_mod.repair_text(profile, full_text)
    words = profiles_mod.repair_words(profile, words)

    # 1. Virtuaaliviivakoodi
    # OCR pudottaa ja lisää välilyöntejä, joten viivakoodi etsitään myös
    # tiivistetystä tekstistä. \b ei kelpaa rajaksi tiivistetyssä muodossa,
    # koska numerosarja voi liittyä naapuritekstiin kiinni.
    barcode_match = re.search(r"\b([45]\d{53})\b", full_text) or re.search(
        r"(?<!\d)([45]\d{53})(?!\d)", re.sub(r"\s+", "", full_text)
    )
    if barcode_match:
        invoice.virtual_barcode = barcode_match.group(1)
        try:
            decoded = decode_virtual_barcode(barcode_match.group(1))
            invoice.iban = decoded.get("iban")
            invoice.total_amount = decoded.get("total_amount", Decimal("0.00"))
            invoice.reference_number = decoded.get("reference_number")
            if decoded.get("due_date"):
                invoice.due_date = decoded.get("due_date")
        except ValueError:
            pass

    # 2. Profiilin oma lauseke, jos sellainen on annettu
    def _from_profile(field):
        return profiles_mod.regex_value(profile, field, full_text)

    # 3. Loput kentät sijainneista ja tekstistä
    if not invoice.reference_number:
        invoice.reference_number = _from_profile("reference_number") or (
            fields.find_reference(words, full_text)
        )
    if not invoice.iban:
        invoice.iban = _from_profile("iban") or fields.find_iban(
            words, full_text, own_ibans=own_ibans
        )
    if not invoice.total_amount or invoice.total_amount == Decimal("0.00"):
        raw = _from_profile("total_amount")
        total = fields.parse_amount(raw) if raw else None
        if total is None:
            total = fields.find_total(
                words,
                full_text,
                labels=profiles_mod.labels_for(
                    profile, "total_amount", fields.TOTAL_LABELS
                ),
            )
        if total is not None:
            invoice.total_amount = total
    if not invoice.due_date:
        invoice.due_date = fields.find_date(
            words,
            profiles_mod.labels_for(profile, "due_date", fields.DUE_DATE_LABELS),
            full_text,
        )

    invoice.invoice_date = fields.find_date(
        words,
        profiles_mod.labels_for(profile, "invoice_date", fields.INVOICE_DATE_LABELS),
        full_text,
        exclude=(invoice.due_date,) if invoice.due_date else (),
    )
    if invoice.invoice_date is None:
        # Sähköpostikuitissa ei ole päiväysotsikkoa, vain otsikkorivin
        # lähetyspäivä. Vuosi puuttuu sieltäkin, joten se päätellään
        # tiedoston iästä - kuitti tallennetaan sinä päivänä tai sen jälkeen.
        try:
            saved_on = date.fromtimestamp(os.path.getmtime(pdf_path))
        except OSError:
            saved_on = None
        invoice.invoice_date = fields.find_email_date(full_text, saved_on)
    invoice.invoice_number = _from_profile("invoice_number") or (
        fields.find_invoice_number(
            words,
            full_text,
            labels=profiles_mod.labels_for(
                profile, "invoice_number", fields.INVOICE_NUMBER_LABELS
            ),
        )
    )
    # Valuutta. Ulkomainen tilauskuitti on dollareissa ("$48.00"), ja
    # eurona kirjattuna se olisi noin kymmenen prosenttia liikaa. Tämä ei
    # muunna mitään - se vain kieltäytyy väittämästä dollareita euroiksi.
    if not re.search(r"€|\bEUR\b", full_text) and re.search(
        r"\$|\bUSD\b", full_text
    ):
        invoice.currency = "USD"

    # Veroerittely vasta loppusumman jälkeen: erittely kelpuutetaan vain jos
    # se summautuu loppusummaan, joten summan on oltava jo tiedossa.
    vat = fields.find_vat(words, full_text, total=invoice.total_amount or None)
    invoice.vat_rate = vat.get("vat_rate")
    invoice.net_amount = vat.get("net_amount")
    invoice.vat_amount = vat.get("vat_amount")

    invoice.supplier_y_tunnus = fields.find_ytunnus(
        words, full_text, own_ytunnus=own_ytunnus
    )
    invoice.supplier_name = fields.find_supplier_name(words, own_names=own_names)

    # 4. Profiilin varmat arvot ohittavat heuristiikan.
    profiles_mod.apply_settings(invoice, profile)

    # 5. Viimeinen oljenkorsi: Claude lukee sivun kuvana. Vain jos kutsuja on
    # nimenomaisesti sallinut sen ja jos jotain olennaista yhä puuttuu.
    if allow_llm:
        from anthropic import APIError
        from pydantic import ValidationError

        import llm_extract

        if llm_extract.looks_incomplete(invoice):
            try:
                fields = llm_extract.extract_fields(pdf_path)
            except (APIError, OSError, ValidationError):
                # Expected API/input failures leave deterministic fields intact.
                # Internal bugs must surface rather than look like valid output.
                fields = None
            if fields is not None:
                llm_extract.fill_invoice(invoice, fields)
                invoice.text_source = f"{invoice.text_source}+llm"

    return invoice
