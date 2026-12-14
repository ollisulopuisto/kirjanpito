import os
import sys
from decimal import Decimal

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stripe_client import StripeAuthError, StripeClient, StripeError


# Stripe palauttaa rahamäärät sentteinä kokonaislukuina.
def charge(id_, amount, fee, created):
    return {"id": id_, "type": "charge", "amount": amount, "fee": fee,
            "net": amount - fee, "currency": "eur", "created": created}


def app_fee(id_, amount, created):
    return {"id": id_, "type": "application_fee", "amount": -amount, "fee": 0,
            "net": -amount, "currency": "eur", "created": created}


# 2025-01-15 ja 2025-02-20 UTC
JAN = 1736899200
FEB = 1740009600

PAGE_1 = {
    "object": "list",
    "has_more": True,
    "data": [charge("txn_1", 999, 120, JAN), app_fee("fee_1", 40, JAN)],
}
PAGE_2 = {
    "object": "list",
    "has_more": False,
    "data": [charge("txn_2", 1999, 200, FEB)],
}


def make_client(handler, **kwargs):
    return StripeClient(
        api_key="sk_test_x", transport=httpx.MockTransport(handler), **kwargs
    )


def test_uses_bearer_auth_and_stripe_base_url():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"object": "list", "has_more": False, "data": []})

    make_client(handler).list_payouts()

    assert seen["url"].startswith("https://api.stripe.com/v1/payouts")
    assert seen["auth"] == "Bearer sk_test_x"


def test_balance_transactions_filtered_by_payout():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"object": "list", "has_more": False, "data": []})

    make_client(handler).list_balance_transactions(payout="po_123")

    assert "/v1/balance_transactions" in seen["url"]
    assert "payout=po_123" in seen["url"]


def test_pagination_follows_starting_after():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=PAGE_2 if "starting_after" in str(request.url) else PAGE_1)

    txs = make_client(handler).list_balance_transactions(payout="po_1")

    assert [t["id"] for t in txs] == ["txn_1", "fee_1", "txn_2"]
    assert "starting_after=fee_1" in seen[1]


def test_pagination_stops_at_max_pages():
    def handler(request):
        return httpx.Response(200, json={"object": "list", "has_more": True,
                                         "data": [charge("txn_x", 100, 10, JAN)]})

    txs = make_client(handler, max_pages=3).list_balance_transactions(payout="po_1")
    assert len(txs) == 3


def test_payout_breakdown_uses_decimal_euros_not_cent_floats():
    def handler(request):
        return httpx.Response(200, json={"object": "list", "has_more": False,
                                         "data": PAGE_1["data"]})

    b = make_client(handler).payout_breakdown("po_1")

    assert b["gross"] == Decimal("9.99")
    assert b["proc_fee"] == Decimal("1.20")
    assert b["app_fee"] == Decimal("0.40")
    assert b["net"] == Decimal("8.39")
    assert b["count"] == 1
    assert all(isinstance(v, Decimal) for v in
               (b["gross"], b["proc_fee"], b["app_fee"], b["net"]))


def test_monthly_totals_matches_supporting_cast_csv_shape():
    """Drop-in korvaus parse_supporting_cast_orders():lle, joten
    rebuild_accounting voi käyttää samaa kirjauslogiikkaa."""
    def handler(request):
        return httpx.Response(200, json=PAGE_2 if "starting_after" in str(request.url) else PAGE_1)

    monthly = make_client(handler).monthly_totals(2025)

    assert set(monthly) == {"2025-01", "2025-02"}
    jan = monthly["2025-01"]
    assert set(jan) >= {"date", "gross", "app_fee", "proc_fee", "count"}
    assert jan["gross"] == Decimal("9.99")
    assert jan["proc_fee"] == Decimal("1.20")
    assert jan["app_fee"] == Decimal("0.40")
    assert jan["count"] == 1
    assert monthly["2025-02"]["gross"] == Decimal("19.99")


def test_monthly_totals_tracks_latest_date_in_month():
    def handler(request):
        return httpx.Response(
            200,
            json={"object": "list", "has_more": False,
                  "data": [charge("a", 100, 0, JAN), charge("b", 100, 0, JAN + 86400)]},
        )

    monthly = make_client(handler).monthly_totals(2025)
    assert monthly["2025-01"]["date"] == "2025-01-16"
    assert monthly["2025-01"]["count"] == 2


def test_non_charge_types_do_not_inflate_gross():
    def handler(request):
        return httpx.Response(
            200,
            json={"object": "list", "has_more": False,
                  "data": [charge("c", 1000, 100, JAN),
                           {"id": "r", "type": "refund", "amount": -500, "fee": 0,
                            "net": -500, "currency": "eur", "created": JAN},
                           {"id": "p", "type": "payout", "amount": -900, "fee": 0,
                            "net": -900, "currency": "eur", "created": JAN}]},
        )

    b = make_client(handler).payout_breakdown("po_1")
    assert b["gross"] == Decimal("10.00")
    assert b["refunds"] == Decimal("5.00")
    # payout-rivi on rahansiirto pankkiin, ei tuotto eikä kulu
    assert b["count"] == 1


def test_401_raises_auth_error():
    client = make_client(lambda r: httpx.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(StripeAuthError):
        client.list_payouts()


def test_retries_on_429_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, json={})
        return httpx.Response(200, json={"object": "list", "has_more": False, "data": []})

    make_client(handler, max_retries=3, backoff=0).list_payouts()
    assert calls["n"] == 3


def test_error_body_message_is_surfaced():
    client = make_client(
        lambda r: httpx.Response(400, json={"error": {"message": "No such payout"}}),
        max_retries=1,
    )
    with pytest.raises(StripeError) as exc:
        client.list_payouts()
    assert "No such payout" in str(exc.value)


def test_missing_api_key_rejected_early():
    with pytest.raises(StripeAuthError):
        StripeClient(api_key="")
