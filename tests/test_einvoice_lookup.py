"""einvoice_lookup: YTJ ja verkkolaskuosoitteisto, ilman verkkoa."""

import httpx
import pytest

import einvoice_lookup as lookup

YTJ = {"companies": [{
    "names": [
        {"name": "Vanha Nimi Oy", "type": "1", "endDate": "2020-01-01"},
        {"name": "Aputoiminimi", "type": "3"},
        {"name": "Esimerkki Oy", "type": "1"},
    ],
    "addresses": [
        {"type": 1, "street": "Käyntikatu", "buildingNumber": "1", "postCode": "00100",
         "postOffices": [{"city": "HELSINGFORS", "languageCode": "2"},
                         {"city": "HELSINKI", "languageCode": "1"}]},
        {"type": 2, "street": "Postikatu", "buildingNumber": "2", "entrance": "B",
         "postCode": "00200", "postOffices": [{"city": "HELSINKI", "languageCode": "1"}]},
    ],
}]}
SEARCH = [
    {"id": 1, "identifier": ["BUSINESSID:7654321-0"], "name": "Väärä Oy"},
    {"id": 42, "identifier": ["BUSINESSID:1234567-1"], "name": "Esimerkki Oy"},
]
DETAIL = {"organizationEaddress": [
    {"identifier": ["OVT:003712345678"], "serviceId": "E204503", "name": "Esimerkki Oy",
     "contextOfAddress": "EINVOICE", "directionOfAddress": "RECEIVE", "primaryAddress": True},
    {"identifier": ["OVT:003712345678001"], "serviceId": "OKOYFIHH", "name": "Lähettävä",
     "contextOfAddress": "EINVOICE", "directionOfAddress": "SEND"},
]}


def client(ytj=YTJ, search=SEARCH, detail=DETAIL, fail=()):
    seen = []

    def handler(request):
        seen.append(request.url)
        host = request.url.host
        if host in fail:
            return httpx.Response(503)
        if host == "avoindata.prh.fi":
            assert request.url.params["businessId"] == "1234567-1"
            return httpx.Response(200, json=ytj)
        if request.url.path.endswith("/organizations"):
            return httpx.Response(200, json=search)
        assert request.url.path.endswith("/organization/42")
        return httpx.Response(200, json=detail)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_lookup_combines_ytj_and_einvoice_address():
    http, _ = client()

    result = lookup.lookup_client("FI12345671", http=http)

    assert result["asiakas"] == {
        "nimi": "Esimerkki Oy",
        "katuosoite": "Postikatu 2 B",
        "postinumero": "00200",
        "postitoimipaikka": "Helsinki",
        "y_tunnus": "1234567-1",
    }
    assert result["verkkolaskuosoitteet"] == [{
        "osoite": "003712345678", "operaattori": "E204503", "nimi": "Esimerkki Oy",
        "ensisijainen": True,
    }]
    assert result["virheet"] == []


def test_one_source_failing_still_returns_the_other():
    http, _ = client(fail=("verkkolaskuosoite.fi",))

    result = lookup.lookup_client("1234567-1", http=http)

    assert result["asiakas"]["nimi"] == "Esimerkki Oy"
    assert result["verkkolaskuosoitteet"] == []
    assert result["virheet"] and "Verkkolaskuosoitteisto" in result["virheet"][0]


def test_both_failing_is_an_error():
    http, _ = client(fail=("verkkolaskuosoite.fi", "avoindata.prh.fi"))

    with pytest.raises(lookup.ClientLookupError):
        lookup.lookup_client("1234567-1", http=http)


def test_invalid_business_id_makes_no_requests():
    http, seen = client()

    with pytest.raises(lookup.ClientLookupError):
        lookup.lookup_client("1234567-9", http=http)
    assert seen == []


def test_unknown_company_returns_nothing_but_the_id():
    http, _ = client(ytj={"companies": []}, search=[])

    result = lookup.lookup_client("1234567-1", http=http)

    assert result == {"asiakas": {"y_tunnus": "1234567-1"}, "verkkolaskuosoitteet": [], "virheet": []}
