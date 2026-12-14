import json
from datetime import date
from decimal import Decimal

import httpx
import pytest

from vero_client import VeroAuthError, VeroClient, VeroError, VeroNoAccess
from vero_tax_account import (
    classify_code,
    classify_text,
    from_api,
    read_omavero_csv,
    reconcile,
)


def _client(handler, **kw):
    kw.setdefault("environment", "sandbox")
    kw.setdefault("sandbox_key", "sb")
    return VeroClient("1234567-1", transport=httpx.MockTransport(handler), sleep=lambda s: None, **kw)


def test_transactions_request_shape_and_headers():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"BusinessId": "1234567-1", "Transactions": [
            {"TransactionType": "PIDIG", "TaxType": "VAT", "Amount": -45.55,
             "FilingPeriod": "2025-12-31", "DueDate": "2026-05-12", "PostedDate": "2026-06-17",
             "EffectiveDate": "2026-06-16"}]})

    with _client(handler) as c:
        tx = c.get_transactions(date(2026, 1, 1), date(2026, 12, 31), tax_types=["VAT"])
    assert seen["path"] == "/Financial/Payment/GetTransactions/v1"
    assert seen["headers"]["Ocp-Apim-Subscription-Key"] == "sb"
    assert seen["headers"]["User-Agent"].startswith("kirjanpito/")
    body = seen["body"]
    assert body["BusinessId"] == "1234567-1" and body["TaxTypes"] == ["VAT"]
    assert body["TimePeriod"]["Type"] == 1 and body["IncludePayments"] is True
    (event,) = from_api(tx)
    assert event.kind == "interest" and event.account.startswith("9540")
    assert event.amount == Decimal("-45.55")


def test_production_requires_certificate_and_software_key():
    with pytest.raises(VeroAuthError):
        VeroClient("1234567-1", environment="production")
    with pytest.raises(VeroAuthError):
        VeroClient("1234567-1", environment="production", software_key="k")
    with pytest.raises(VeroAuthError):
        VeroClient("1234567-1", environment="sandbox")


def test_retries_500_then_raises_no_access_on_1040():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(500, json={"ErrorText": "temporary"})
        return httpx.Response(400, json={"ErrorCode": "1040", "ErrorText": "No access"})

    with _client(handler) as c, pytest.raises(VeroNoAccess):
        c.get_balance_specification()
    assert len(calls) == 2


def test_400_validation_error_is_reported():
    def handler(request):
        return httpx.Response(400, json={"ErrorCode": "1005", "ErrorText": "Request message validation error."})

    with _client(handler) as c, pytest.raises(VeroError, match="1005"):
        c.get_balance_specification(date(2026, 12, 4))


@pytest.mark.parametrize("code,kind", [
    ("Maksu", "payment"), ("PYCCA", "payment"), ("PIDIG", "interest"), ("RNDIM", "interest"),
    ("PIDPF", "penalty"), ("PIDPV", "penalty"), ("RNDPL", "penalty"), ("RNDTG", "tax"),
    ("CVDTT", "tax"), ("PICIG", "credit_interest"), ("RNDPI", "other"),
])
def test_classify_api_codes(code, kind):
    assert classify_code(code) == kind


@pytest.mark.parametrize("text,kind", [
    ("Maksu", "payment"), ("Viivästyskorko verolle", "interest"),
    ("Huojennettu viivästyskorko (jäännösvero)", "interest"),
    ("Myöhästymismaksu (yli 45 pv)", "penalty"), ("Veronkorotus", "penalty"),
    ("Vero (ilmoitus)", "tax"), ("Jäännösvero", "tax"), ("Hyvityskorko", "credit_interest"),
])
def test_classify_omavero_texts(text, kind):
    assert classify_text(text) == kind


CSV = (
    "Kausi\tKirjauspäivä\tEräpäivä\tArvopäivä\tVerolaji\tTapahtuma\tMäärä, €\tSaldo, €\r\n"
    "\t\t\t12.11.2026\t\tMaksu\t0,3800\t\r\n"
    "31.10.2026\t06.11.2026\t12.11.2026\t12.11.2026\tTyönantajan sairausvakuutusmaksu\tVero (ilmoitus)\t-0,3800\t0,00\r\n"
    "31.12.2025\t16.06.2026\t03.11.2026\t12.02.2025\tYhteisön tulovero\tJäännösvero\t-2000,0000\t0,00\r\n"
    "31.12.2025\t01.09.2026\t03.11.2026\t12.02.2025\tYhteisön tulovero\tJäännösvero\t2000,0000\t0,00\r\n"
    "31.12.2025\t01.09.2026\t03.11.2026\t12.02.2025\tYhteisön tulovero\tMyöhästymismaksu\t-100,0000\t0,00\r\n"
    "31.12.2025\t17.06.2026\t12.05.2026\t16.06.2026\tArvonlisävero\tViivästyskorko verolle\t-45,5500\t0,00\r\n"
    "31.12.2025\t15.06.2026\t02.03.2026\t31.12.2025\tArvonlisävero\tVero (ilmoitus)\t-5000,0000\t0,00\r\n"
)


def test_omavero_csv_and_reconcile_against_ledger():
    events = read_omavero_csv(CSV.encode("utf-16"))
    assert len(events) == 7
    ledger = [
        {"Tosite": "AS1/26", "Tili": "2920 Verovelka", "Debet": "", "Kredit": "0,00"},
        {"Tosite": "OL3/26", "Tili": "2920 Verovelka", "Debet": "", "Kredit": "100,00"},
    ]
    r = reconcile(events, ledger, 2026)
    # Jäännösvero veloitettiin ja peruttiin; ALV-kauden vero ei kuulu tähän.
    assert r["charges"] == {
        "6300 Sairausvakuutusmaksut": Decimal("0.38"),
        "8770 Veronkorotukset, vähennyskelvottomat": Decimal("100.00"),
        "9540 Verojen viivästysseuraamukset": Decimal("45.55"),
    }
    assert r["missing"] == Decimal("45.93")


def test_environment_paths_match_portal_urls():
    from vero_client import environment_path

    p = "/Financial/Payment/GetTransactions/v1"
    assert environment_path(p, "production") == p
    assert environment_path(p, "verification") == "/Financial/Payment/Verification/GetTransactions/v1"
    assert environment_path(p, "test") == "/FIS/Financial/Payment/Test/GetTransactions/v1"
    assert environment_path("/Return/SAT/GetVATPeriods/v1", "verification") == "/Return/SAT/Verification/GetVATPeriods/v1"


def test_vat_periods_request_and_verification_url():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"FilingPeriod": [{"Period": "2026-12-31", "Frequency": "VATANN"}]})

    c = VeroClient("1234567-1", environment="verification", software_key="k", cert=("c", "k"),
                   transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with c:
        periods = c.get_vat_periods(2026)
    assert seen["url"] == "https://api.vero.fi/Return/SAT/Verification/GetVATPeriods/v1"
    assert seen["body"] == {"BusinessId": "1234567-1", "FilingYear": 2026}
    assert periods[0]["Frequency"] == "VATANN"


def test_reconcile_api_data_does_not_assume_opening_covers_earlier_periods():
    from datetime import date
    from decimal import Decimal

    from vero_tax_account import TaxEvent, reconcile

    events = [TaxEvent(date(2026, 6, 18), None, None, date(2025, 12, 31), "VAT", "penalty", "RNDPL",
                       Decimal(-135))]
    ledger = [
        {"Tili": "2920 Verotili", "Tosite": "AS1/26", "Kredit": "270,00", "Debet": ""},
        {"Tili": "2920 Verotili", "Tosite": "OL1/26", "Kredit": "135,00", "Debet": ""},
    ]
    assert reconcile(events, ledger, 2026)["missing"] == Decimal(-135)  # CSV-oletus
    r = reconcile(events, ledger, 2026, opening_covers_earlier=False)
    assert r["covered_by_opening"] == 0 and r["missing"] == 0


class _FakeVero:
    def get_balance_specification(self):
        return {"TotalDebt": 0.38, "TotalDueOnForecastDate": 0.0,
                "GeneralReferencePayments": 0.98, "SelfAssessedTaxPayments": 0,
                "UpcomingTaxes": [
                    {"TaxType": "VAT", "DueDate": "2027-03-01", "Amount": 2272.12},
                    {"TaxType": "SOC", "DueDate": "2026-12-14", "Period": "2026-11-30", "CurrentBalance": 0.38},
                ]}

    def get_transactions(self, start, end):
        return [{"TransactionType": "RNDPL", "TaxType": "VAT", "PostedDate": "2026-06-18",
                 "FilingPeriod": "2025-12-31", "Amount": -135}]


def test_fetch_status_and_cache(tmp_path):
    import vero_sync

    (tmp_path / "2026").mkdir()
    (tmp_path / "2026" / "päiväkirja_cleaned.csv").write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "18.06.2026;OL1/26;2920 Verotili;Myöhästymismaksu;;135,00\n",
        encoding="utf-8",
    )
    st = vero_sync.fetch_status(2026, str(tmp_path), client=_FakeVero())
    assert st["unused_payments"] == 0.98 and st["missing"] == 0
    assert st["upcoming"] == [
        {"tax_type": "VAT", "due": "2027-03-01", "amount": 2272.12},
        {"tax_type": "SOC", "due": "2026-12-14", "period": "2026-11-30", "amount": 0.38},
    ]
    path = tmp_path / "tila.json"
    vero_sync.save_status(st, str(path))
    loaded = vero_sync.load_status(str(path))
    assert loaded["charges"] == 135.0
    assert vero_sync.status_age_seconds(loaded) < 60
    assert vero_sync.status_age_seconds(None) is None


def test_withholding_percentage_request_and_input_checks():
    from vero_client import valid_hetu

    seen = []

    def handler(request):
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"WithholdingPercentages": [
            {"IncomeType": "000001", "WithholdingPercentage": 0.205, "ValidFrom": "2026-01-01"}]})

    c = VeroClient("1234567-1", environment="verification", software_key="k", cert=("c", "k"),
                   transport=httpx.MockTransport(handler), sleep=lambda s: None)
    today = date(2026, 12, 5)
    with c:
        rows = c.get_withholding_percentage(date(2026, 12, 6), "150261-7828", ["1", "000001"], today=today)
        assert rows[0]["WithholdingPercentage"] == 0.205
        assert seen == [("https://api.vero.fi/Return/IIT/Verification/GetWithholdingPercentage/v1", {
            "PaymentDate": "2026-12-06", "PayerId": "1234567-1",
            "PaymentRecipientId": "150261-7828", "IncomeTypes": ["000001"]})]
        # Virheellistä syötettä ei lähetetä lainkaan.
        for args in [
            (date(2026, 12, 4), "150261-7828", ["000001"]),   # menneisyys
            (date(2026, 12, 6), "150261-7829", ["000001"]),   # tarkiste
            (date(2026, 12, 6), "150261-782", ["000001"]),    # vajaa
            (date(2026, 12, 6), "150261-7828", []),           # ei tulotyyppiä
            (date(2026, 12, 6), "150261-7828", ["1"] * 11),   # liikaa
        ]:
            with pytest.raises(VeroError):
                c.get_withholding_percentage(*args, today=today)
    assert len(seen) == 1
    assert valid_hetu("020292X777P") and valid_hetu("010664-919M") and not valid_hetu("010664-919N")


@pytest.mark.parametrize("age", [10, 2 * 3600, 3 * 86400, 30 * 86400, None])
def test_home_vero_line_markup_parses_at_every_age(monkeypatch, age):
    """1-24 h ikäinen tila antoi värin "" -> "[]...[/]" kaatoi Etusivun päivityksen."""
    from types import SimpleNamespace

    from textual.content import Content

    import app as app_module
    import vero_sync

    st = {"year": 2026, "total_debt": 0, "unused_payments": 0.98, "missing": 0, "upcoming": []}
    monkeypatch.setattr(vero_sync, "load_status", lambda: st)
    monkeypatch.setattr(vero_sync, "status_age_seconds", lambda s: age)
    fake = SimpleNamespace(selected_year=2026)
    lines = app_module.BookkeepingApp._vero_api_lines(fake, lambda v: f"{v} €")
    for line in lines:
        Content.from_markup(line)
