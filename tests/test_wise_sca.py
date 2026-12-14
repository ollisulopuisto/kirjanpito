"""Tiliotteen vahva tunnistautuminen (SCA).

wise_client.py:n kuvaus sanoi, että RSA-allekirjoitukset koskevat vain
maksamista eivätkä kuulu lukevaan polkuun. Ensimmäinen oikea kutsu osoitti
sen vääräksi: profiilit ja saldot tulevat pelkällä tunnuksella, mutta
tiliote vastaa 403:lla ja otsakkeilla

    x-2fa-approval-result: REJECTED
    x-2fa-approval: <kertakäyttöinen haaste>

Kyse ei ole tunnuksen oikeuksista vaan vahvasta tunnistautumisesta. Haaste
allekirjoitetaan ja pyyntö uusitaan.
"""

import os
import sys
from datetime import date

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wise_client import ScaRequired, WiseAuthError, WiseClient

CHALLENGE = "eb050843-11e1-4cfd-946b-b9309e7ed0d4"
STATEMENT = {"transactions": [{"referenceNumber": "TRANSFER-1"}]}


def sca_transport(record):
    """Vastaa 403 + haaste, kunnes pyynnössä on kelvollinen allekirjoitus."""

    def handler(request):
        record.append(dict(request.headers))
        if request.headers.get("x-signature"):
            if request.headers.get("x-2fa-approval") != CHALLENGE:
                return httpx.Response(403, json={})
            return httpx.Response(200, json=STATEMENT)
        return httpx.Response(
            403,
            headers={"x-2fa-approval-result": "REJECTED", "x-2fa-approval": CHALLENGE},
        )

    return httpx.MockTransport(handler)


def a_client(transport, signer=None):
    return WiseClient(
        token="t", profile_id="1", transport=transport, signer=signer, max_retries=1
    )


def get_statement(client):
    return client.get_statement(
        balance_id=900, currency="EUR",
        interval_start=date(2026, 7, 1), interval_end=date(2026, 7, 31),
    )


def test_a_challenge_is_signed_and_the_request_retried():
    seen = []
    with a_client(sca_transport(seen), signer=lambda c: f"signed:{c}") as client:
        assert get_statement(client) == STATEMENT

    assert len(seen) == 2, "pyyntö olisi pitänyt uusia kerran"
    assert "x-signature" not in seen[0]
    assert seen[1]["x-2fa-approval"] == CHALLENGE
    assert seen[1]["x-signature"] == f"signed:{CHALLENGE}"


def test_the_challenge_is_what_gets_signed():
    """Allekirjoitettava on Wisen antama haaste, ei mikään muu."""
    signed = []
    with a_client(sca_transport([]), signer=lambda c: signed.append(c) or "sig") as client:
        get_statement(client)
    assert signed == [CHALLENGE]


def test_without_a_key_the_error_says_what_is_missing():
    """Tunnus on kunnossa; puuttuva asia on avainpari.

    Siksi ScaRequired eikä WiseAuthError - korjaus on eri.
    """
    with a_client(sca_transport([])) as client, pytest.raises(ScaRequired) as excinfo:
        get_statement(client)
    message = str(excinfo.value)
    assert "WISE_PRIVATE_KEY_PATH" in message
    assert "julkinen" in message


def test_a_rejected_signature_is_not_retried_forever():
    """Väärä avain ei parane yrittämällä uudelleen."""
    def handler(request):
        return httpx.Response(
            403,
            headers={"x-2fa-approval-result": "REJECTED", "x-2fa-approval": CHALLENGE},
        )

    with a_client(httpx.MockTransport(handler), signer=lambda c: "wrong") as client, pytest.raises(ScaRequired) as excinfo:
        get_statement(client)
    assert "rekisteröity" in str(excinfo.value)


def test_a_plain_403_without_a_challenge_is_still_an_auth_error():
    """Ilman haastetta kyse on tunnuksesta, ei tunnistautumisesta."""
    def handler(request):
        return httpx.Response(403, json={})

    with a_client(httpx.MockTransport(handler), signer=lambda c: "sig") as client, pytest.raises(WiseAuthError):
        get_statement(client)


def test_endpoints_that_do_not_need_sca_are_untouched():
    """Profiilit ja saldot tulevat pelkällä tunnuksella."""
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json=[{"id": 1, "type": "business"}])

    with a_client(httpx.MockTransport(handler), signer=lambda c: "sig") as client:
        assert client.get_profiles() == [{"id": 1, "type": "business"}]
    assert seen == ["/v1/profiles"]
