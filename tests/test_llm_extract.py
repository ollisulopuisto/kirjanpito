"""Kolmas taso: Claude lukee sivun kuvana.

Rajapintaa ei kutsuta testeissä lainkaan - asiakas on aina valeobjekti.
Tärkein testi ei ole onnistunut luku vaan se, ETTEI tositetta lähetetä
ulos ilman nimenomaista lupaa.
"""

import os
import sys
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import anthropic
import httpx
import pytest

import llm_extract
import pdf_parser
from models import IncomingInvoice


class FakeResponse:
    def __init__(self, parsed_output, stop_reason="end_turn"):
        self.parsed_output = parsed_output
        self.stop_reason = stop_reason


class FakeMessages:
    def __init__(self, response, calls):
        self._response = response
        self._calls = calls

    def parse(self, **kwargs):
        self._calls.append(kwargs)
        return self._response


class FakeClient:
    def __init__(self, response):
        self.calls = []
        self.messages = FakeMessages(response, self.calls)


FIELDS = llm_extract.LlmInvoiceFields(
    supplier_name="Lookinno Oy",
    supplier_y_tunnus="2553791-2",
    invoice_number="12810",
    invoice_date="2025-03-20",
    due_date="2025-04-03",
    total_amount="396.25",
    iban="FI37 5984 5120 0062 32",
    reference_number="671820135665",
    currency="EUR",
)


def a_pdf(tmp_path):
    p = tmp_path / "kuitti.pdf"
    p.write_bytes(b"%PDF-1.4\n%fake\n")
    return str(p)


# --------------------------------------------------------------------------
# Tietosuoja: mitään ei lähetetä ilman lupaa
# --------------------------------------------------------------------------


def test_the_llm_tier_is_off_by_default(monkeypatch, tmp_path):
    """Tosite ei saa lähteä ulkopuoliseen palveluun vahingossa.

    Tasot 1 ja 2 pysyvät koneella; vain tämä lähettää dokumentin ulos, ja
    se vaatii nimenomaisen allow_llm=True.
    """
    called = []
    monkeypatch.setattr(
        llm_extract, "extract_fields", lambda *a, **k: called.append(1) or FIELDS
    )
    import pdf_text

    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(pdf_text, "ocr_words", lambda p, **k: [])
    monkeypatch.setattr(pdf_text, "ocr_text", lambda p, **k: "")

    pdf_parser.parse_pdf_invoice(a_pdf(tmp_path))  # allow_llm oletuksena False
    assert called == [], "tosite lähetettiin ulos ilman lupaa"


def test_nothing_is_sent_when_the_local_tiers_already_succeeded(monkeypatch, tmp_path):
    """Lupa ei riitä: kysytään vain jos jotain olennaista puuttuu.

    Portti testataan suoraan, koska parse_pdf_invoice asettaa supplier_namen
    ehdoitta - valmiiksi täytetty olio ei siis säilyisi jäsennyksen läpi.
    """
    called = []
    monkeypatch.setattr(
        llm_extract, "extract_fields", lambda *a, **k: called.append(1) or FIELDS
    )
    monkeypatch.setattr(llm_extract, "looks_incomplete", lambda invoice: False)

    import pdf_text

    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(pdf_text, "ocr_words", lambda p, **k: [])
    monkeypatch.setattr(pdf_text, "ocr_text", lambda p, **k: "")

    pdf_parser.parse_pdf_invoice(a_pdf(tmp_path), allow_llm=True)
    assert called == []


def test_the_llm_is_consulted_when_something_is_missing(monkeypatch, tmp_path):
    """Vastinpari edelliselle: portin auetessa kysytään ja tulos otetaan."""
    monkeypatch.setattr(llm_extract, "extract_fields", lambda *a, **k: FIELDS)

    import pdf_text

    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(pdf_text, "ocr_words", lambda p, **k: [])
    monkeypatch.setattr(pdf_text, "ocr_text", lambda p, **k: "")

    invoice = pdf_parser.parse_pdf_invoice(a_pdf(tmp_path), allow_llm=True)
    assert invoice.supplier_name == "Lookinno Oy"
    assert invoice.total_amount == Decimal("396.25")
    assert invoice.text_source.endswith("+llm")


def test_an_api_failure_does_not_break_the_rebuild(monkeypatch, tmp_path):
    """Varamekanismi ei saa kaataa kirjanpidon rakentamista."""
    def boom(*a, **k):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))

    monkeypatch.setattr(llm_extract, "extract_fields", boom)

    import pdf_text

    monkeypatch.setattr(pdf_text, "embedded_text", lambda p: "")
    monkeypatch.setattr(pdf_text, "ocr_words", lambda p, **k: [])
    monkeypatch.setattr(pdf_text, "ocr_text", lambda p, **k: "")

    invoice = pdf_parser.parse_pdf_invoice(a_pdf(tmp_path), allow_llm=True)
    assert invoice is not None
    assert invoice.supplier_name is None


def test_incompleteness_is_judged_on_the_fields_bookkeeping_needs():
    assert llm_extract.looks_incomplete(IncomingInvoice()) is True
    assert llm_extract.looks_incomplete(
        IncomingInvoice(supplier_name="X", due_date=date(2026, 1, 1))
    ) is True  # summa puuttuu


# --------------------------------------------------------------------------
# Pyynnön muoto
# --------------------------------------------------------------------------


def test_the_pdf_is_sent_as_a_document_block(tmp_path):
    """Kuvamuotoinenkin PDF menee sellaisenaan - sivua ei rasteroida itse."""
    client = FakeClient(FakeResponse(FIELDS))
    llm_extract.extract_fields(a_pdf(tmp_path), client=client)

    (call,) = client.calls
    assert call["model"] == "claude-opus-5"
    blocks = call["messages"][0]["content"]
    assert blocks[0]["type"] == "document"
    assert blocks[0]["source"]["media_type"] == "application/pdf"
    assert blocks[1]["type"] == "text"
    assert call["output_format"] is llm_extract.LlmInvoiceFields


def test_no_sampling_parameters_are_sent(tmp_path):
    """temperature, top_p ja top_k palauttavat 400:n Claude Opus 5:llä."""
    client = FakeClient(FakeResponse(FIELDS))
    llm_extract.extract_fields(a_pdf(tmp_path), client=client)

    (call,) = client.calls
    for forbidden in ("temperature", "top_p", "top_k"):
        assert forbidden not in call


def test_a_refusal_yields_nothing_rather_than_garbage(tmp_path):
    client = FakeClient(FakeResponse(None, stop_reason="refusal"))
    assert llm_extract.extract_fields(a_pdf(tmp_path), client=client) is None


def test_a_missing_file_is_reported(tmp_path):
    with pytest.raises(FileNotFoundError):
        llm_extract.extract_fields(str(tmp_path / "ei-ole.pdf"), client=FakeClient(None))


# --------------------------------------------------------------------------
# Tulosten hyväksyminen
# --------------------------------------------------------------------------


def test_only_empty_fields_are_filled():
    """Tekstikerroksesta tai viivakoodista saatu arvo on luotettavampi."""
    invoice = IncomingInvoice(
        supplier_name="Viivakoodista Oy",
        total_amount=Decimal("100.00"),
    )
    llm_extract.fill_invoice(invoice, FIELDS)

    assert invoice.supplier_name == "Viivakoodista Oy"
    assert invoice.total_amount == Decimal("100.00")
    # Tyhjät täydentyvät.
    assert invoice.invoice_number == "12810"
    assert invoice.due_date == date(2025, 4, 3)


def test_checksummed_identifiers_must_validate():
    """Kuvasta luettu numerosarja menee helposti yhden merkin väärin.

    Väärä viite ohjaa maksun väärään kohteeseen, joten tarkisteeton arvo
    hylätään mieluummin kuin kirjataan.
    """
    bad = llm_extract.LlmInvoiceFields(
        supplier_y_tunnus="2553791-3",       # tarkiste väärin
        iban="FI37 5984 5120 0062 33",       # tarkiste väärin
        reference_number="671820135666",     # tarkiste väärin
    )
    invoice = IncomingInvoice()
    llm_extract.fill_invoice(invoice, bad)

    assert invoice.supplier_y_tunnus is None
    assert invoice.iban is None
    assert invoice.reference_number is None


def test_valid_identifiers_are_accepted():
    invoice = IncomingInvoice()
    llm_extract.fill_invoice(invoice, FIELDS)

    assert invoice.supplier_y_tunnus == "2553791-2"
    assert invoice.iban == "FI3759845120006232"
    assert invoice.reference_number == "671820135665"


def test_unparseable_values_are_skipped_not_guessed():
    junk = llm_extract.LlmInvoiceFields(
        invoice_date="joskus keväällä",
        total_amount="noin neljäsataa",
    )
    invoice = IncomingInvoice()
    llm_extract.fill_invoice(invoice, junk)

    assert invoice.invoice_date is None
    assert invoice.total_amount == Decimal("0.00")


def test_fill_tolerates_no_result():
    invoice = IncomingInvoice(supplier_name="X")
    assert llm_extract.fill_invoice(invoice, None).supplier_name == "X"


def test_internal_llm_error_is_not_a_successful_partial_invoice(monkeypatch, tmp_path):
    def broken(*args, **kwargs):
        raise RuntimeError("synthetic extraction bug")

    monkeypatch.setattr(llm_extract, "extract_fields", broken)
    monkeypatch.setattr("pdf_text.embedded_text", lambda path: "")
    monkeypatch.setattr("pdf_text.ocr_words", lambda path, **kwargs: [])
    monkeypatch.setattr("pdf_text.ocr_text", lambda path, **kwargs: "")
    with pytest.raises(RuntimeError, match="synthetic extraction bug"):
        pdf_parser.parse_pdf_invoice(a_pdf(tmp_path), allow_llm=True)


def test_availability_does_not_hide_internal_config_error(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic config bug")

    monkeypatch.setattr("config.load_dotenv", broken)
    with pytest.raises(RuntimeError, match="synthetic config bug"):
        llm_extract.is_available()

@pytest.mark.parametrize("error", [PermissionError("unreadable"), UnicodeError("bad encoding")])
def test_unreadable_credentials_mean_llm_unavailable(monkeypatch, error):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def unreadable(*args, **kwargs):
        raise error

    monkeypatch.setattr("config.load_dotenv", unreadable)
    assert not llm_extract.is_available()


@pytest.mark.parametrize("error", [PermissionError("synthetic unreadable PDF"), ValueError("synthetic logic error")])
def test_pdf_fallback_only_tolerates_expected_input_errors(monkeypatch, tmp_path, error):
    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(llm_extract, "extract_fields", broken)
    monkeypatch.setattr("pdf_text.embedded_text", lambda path: "")
    monkeypatch.setattr("pdf_text.ocr_words", lambda path, **kwargs: [])
    monkeypatch.setattr("pdf_text.ocr_text", lambda path, **kwargs: "")
    if isinstance(error, OSError):
        invoice = pdf_parser.parse_pdf_invoice(a_pdf(tmp_path), allow_llm=True)
        assert invoice.supplier_name is None
        assert "+llm" not in invoice.text_source
    else:
        with pytest.raises(ValueError, match="synthetic logic error"):
            pdf_parser.parse_pdf_invoice(a_pdf(tmp_path), allow_llm=True)


def test_invalid_llm_response_keeps_deterministic_fields(monkeypatch, tmp_path):
    from pydantic import BaseModel, ValidationError

    class RequiredNumber(BaseModel):
        amount: int

    def invalid_response(*args, **kwargs):
        RequiredNumber(amount="not a number")

    monkeypatch.setattr(llm_extract, "extract_fields", invalid_response)
    monkeypatch.setattr("pdf_text.embedded_text", lambda path: "")
    monkeypatch.setattr("pdf_text.ocr_words", lambda path, **kwargs: [])
    monkeypatch.setattr("pdf_text.ocr_text", lambda path, **kwargs: "")
    with pytest.raises(ValidationError):
        invalid_response()
    invoice = pdf_parser.parse_pdf_invoice(a_pdf(tmp_path), allow_llm=True)
    assert invoice.supplier_name is None
    assert "+llm" not in invoice.text_source
