import os
import sys
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from parsers import parse_wise_api_response
from wise_client import WiseAuthError, WiseClient, WiseError

PROFILES = [
    {"id": 111, "type": "personal", "fullName": "Matti Esimerkki"},
    {"id": 222, "type": "business", "fullName": "Vikasietotila Oy"},
]

BALANCES = [
    {"id": 900, "currency": "EUR", "type": "STANDARD",
     "amount": {"value": 216.78, "currency": "EUR"}},
    {"id": 901, "currency": "USD", "type": "STANDARD",
     "amount": {"value": 0.0, "currency": "USD"}},
]

STATEMENT = {
    "accountHolder": {"type": "BUSINESS", "businessName": "Vikasietotila Oy"},
    "transactions": [
        {
            "type": "DEBIT",
            "date": "2025-06-15T10:30:00.000Z",
            "amount": {"value": -542.60, "currency": "EUR"},
            "totalFees": {"value": 0.0, "currency": "EUR"},
            "details": {
                "type": "CARD",
                "description": "Card transaction of 542.60 EUR issued by Smartech.ee TALLINN",
                "merchant": {"name": "Smartech.ee", "city": "TALLINN"},
            },
            "runningBalance": {"value": 1000.00, "currency": "EUR"},
            "referenceNumber": "CARD_TRANSACTION-3208594483",
        },
        {
            "type": "CREDIT",
            "date": "2025-07-01T00:00:00.000Z",
            "amount": {"value": 1250.00, "currency": "EUR"},
            "totalFees": {"value": 5.00, "currency": "EUR"},
            "details": {
                "type": "DEPOSIT",
                "description": "Received money from ACME OY with reference 1234567",
                "senderName": "ACME OY",
                "paymentReference": "1234567",
            },
            "runningBalance": {"value": 2250.00, "currency": "EUR"},
            "referenceNumber": "BALANCE-9988776655",
        },
    ],
    "endOfStatementBalance": {"value": 2250.00, "currency": "EUR"},
}


def make_client(handler, **kwargs):
    return WiseClient(
        token="test-token",
        profile_id=222,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


# --------------------------------------------------------------------------
# HTTP client
# --------------------------------------------------------------------------


def test_get_profiles_sends_bearer_token():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json=PROFILES)

    profiles = make_client(handler).get_profiles()

    assert seen["url"] == "https://api.wise.com/v1/profiles"
    assert seen["auth"] == "Bearer test-token"
    assert [p["id"] for p in profiles] == [111, 222]


def test_get_business_profile_id():
    client = make_client(lambda r: httpx.Response(200, json=PROFILES))
    assert client.get_business_profile_id() == 222


def test_get_balances_uses_v4_endpoint():
    """v3 borderless-accounts is deprecated; balances live on v4."""
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json=BALANCES)

    balances = make_client(handler).get_balances()

    assert seen["url"] == "https://api.wise.com/v4/profiles/222/balances?types=STANDARD"
    assert balances[0]["currency"] == "EUR"


def test_get_statement_uses_v1_balance_statements_endpoint():
    """The plan specified /v3/.../borderless-accounts/...; the real path is
    /v1/profiles/{id}/balance-statements/{balanceId}/statement.json."""
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json=STATEMENT)

    make_client(handler).get_statement(
        balance_id=900,
        currency="EUR",
        interval_start=datetime(2025, 1, 1, tzinfo=UTC),
        interval_end=datetime(2025, 12, 31, 23, 59, 59, tzinfo=UTC),
    )

    url = seen["url"]
    assert "/v1/profiles/222/balance-statements/900/statement.json" in url
    assert "currency=EUR" in url
    assert "intervalStart=2025-01-01T00%3A00%3A00.000Z" in url
    assert "intervalEnd=2025-12-31T23%3A59%3A59.000Z" in url
    assert "type=COMPACT" in url


def test_get_statement_accepts_plain_dates():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json=STATEMENT)

    make_client(handler).get_statement(
        balance_id=900,
        currency="EUR",
        interval_start=date(2025, 1, 1),
        interval_end=date(2025, 12, 31),
    )
    assert "intervalStart=2025-01-01T00%3A00%3A00.000Z" in seen["url"]
    assert "intervalEnd=2025-12-31T23%3A59%3A59.999Z" in seen["url"]


def test_401_raises_auth_error():
    client = make_client(lambda r: httpx.Response(401, json={"error": "unauthorized"}))
    with pytest.raises(WiseAuthError):
        client.get_profiles()


def test_retries_on_429_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=PROFILES)

    client = make_client(handler, max_retries=3, backoff=0)
    assert len(client.get_profiles()) == 2
    assert calls["n"] == 3


def test_gives_up_after_max_retries():
    client = make_client(
        lambda r: httpx.Response(503), max_retries=2, backoff=0
    )
    with pytest.raises(WiseError):
        client.get_profiles()


def test_profile_id_required_for_balances():
    client = WiseClient(
        token="t", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[]))
    )
    with pytest.raises(WiseError):
        client.get_balances()


# --------------------------------------------------------------------------
# Statement -> Pankkitapahtuma mapping
# --------------------------------------------------------------------------


def test_parse_statement_maps_core_fields():
    txs = parse_wise_api_response(STATEMENT, account_id="100000002")
    assert len(txs) == 2

    card = txs[0]
    assert card.id == "CARD_TRANSACTION-3208594483"
    assert card.date == date(2025, 6, 15)
    assert card.amount == Decimal("-542.60")
    assert card.currency == "EUR"
    assert card.merchant == "Smartech.ee"
    assert card.account_id == "100000002"
    # EUR needs no conversion
    assert card.amount_eur == Decimal("-542.60")

    deposit = txs[1]
    assert deposit.payee_name == "ACME OY"
    assert deposit.reference == "1234567"
    assert deposit.amount == Decimal("1250.00")


def test_parse_statement_always_sets_description():
    """Pankkitapahtuma.description is required; a statement entry without a
    description must still parse rather than raise ValidationError."""
    payload = {
        "transactions": [
            {
                "type": "DEBIT",
                "date": "2025-03-01T00:00:00.000Z",
                "amount": {"value": -10.0, "currency": "EUR"},
                "details": {"type": "CARD"},
                "referenceNumber": "X-1",
            }
        ]
    }
    (tx,) = parse_wise_api_response(payload)
    assert tx.description


def test_parse_statement_uses_decimal_not_float():
    (tx,) = parse_wise_api_response(
        {
            "transactions": [
                {
                    "date": "2025-03-01T00:00:00.000Z",
                    "amount": {"value": 0.1, "currency": "EUR"},
                    "details": {"description": "x"},
                    "referenceNumber": "X-2",
                }
            ]
        }
    )
    assert tx.amount == Decimal("0.10")
    assert tx.amount * 3 == Decimal("0.30")


def test_parse_statement_non_eur_leaves_amount_eur_unset():
    (tx,) = parse_wise_api_response(
        {
            "transactions": [
                {
                    "date": "2025-03-01T00:00:00.000Z",
                    "amount": {"value": -25.0, "currency": "USD"},
                    "details": {"description": "USD purchase"},
                    "referenceNumber": "X-3",
                }
            ]
        }
    )
    assert tx.currency == "USD"
    assert tx.amount_eur is None


def test_parse_statement_tolerates_missing_optional_blocks():
    """parse_wise (CSV) crashes on absent optional columns; the API parser
    must not repeat that."""
    payload = {
        "transactions": [
            {"date": "2025-03-01T00:00:00.000Z",
             "amount": {"value": 1.0, "currency": "EUR"},
             "referenceNumber": "X-4"},
            {"date": "2025-03-02T00:00:00.000Z",
             "amount": {"value": 2.0, "currency": "EUR"},
             "details": None,
             "referenceNumber": "X-5"},
        ]
    }
    txs = parse_wise_api_response(payload)
    assert [t.id for t in txs] == ["X-4", "X-5"]


def test_parse_statement_skips_entries_without_usable_data():
    payload = {
        "transactions": [
            {"date": "not-a-date", "amount": {"value": 1.0, "currency": "EUR"},
             "referenceNumber": "BAD"},
            {"date": "2025-03-02T00:00:00.000Z", "amount": {},
             "referenceNumber": "ALSO-BAD"},
            {"date": "2025-03-03T00:00:00.000Z",
             "amount": {"value": 3.0, "currency": "EUR"},
             "referenceNumber": "GOOD"},
        ]
    }
    txs = parse_wise_api_response(payload)
    assert [t.id for t in txs] == ["GOOD"]


def test_parse_statement_empty_payload():
    assert parse_wise_api_response({}) == []
    assert parse_wise_api_response({"transactions": []}) == []


def test_parse_statement_synthesises_id_when_reference_missing():
    (tx,) = parse_wise_api_response(
        {
            "transactions": [
                {
                    "date": "2025-03-01T00:00:00.000Z",
                    "amount": {"value": -7.5, "currency": "EUR"},
                    "details": {"description": "no reference number"},
                }
            ]
        }
    )
    assert tx.id  # must be stable and non-empty for dedup against CSV imports


# --------------------------------------------------------------------------
# Jars: what the API still gives without SCA
# --------------------------------------------------------------------------

JARS = [
    {"id": 910, "currency": "EUR", "type": "SAVINGS", "name": "ALV",
     "amount": {"value": 212.36, "currency": "EUR"}},
]


def test_get_all_balances_includes_jars():
    """types=STANDARD hides jars, and the ALV jar holds real money."""
    seen = []

    def handler(request):
        seen.append(request.url.params.get("types"))
        return httpx.Response(200, json=JARS if seen[-1] == "SAVINGS" else BALANCES)

    balances = make_client(handler).get_all_balances()

    assert seen == ["STANDARD", "SAVINGS"]
    assert [b["id"] for b in balances] == [900, 901, 910]
    assert next(b for b in balances if b["type"] == "SAVINGS")["name"] == "ALV"


def test_get_all_balances_labels_the_type_when_the_api_omits_it():
    def handler(request):
        if request.url.params.get("types") == "SAVINGS":
            return httpx.Response(200, json=[{"id": 910, "currency": "EUR",
                                              "amount": {"value": 1.0}}])
        return httpx.Response(200, json=[])

    jar = make_client(handler).get_all_balances()[0]

    assert jar["type"] == "SAVINGS"


