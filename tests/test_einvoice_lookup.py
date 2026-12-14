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


def test_ytj_registers_parses_active_entries_and_ignores_erroneous_or_non_vat():
    from datetime import date

    ytj = {
        "totalResults": 1,
        "companies": [{
            "businessId": {"value": "1234567-1"},
            "registeredEntries": [
                {
                    "register": "1", "type": "1", "registrationDate": "2015-01-12",
                    "descriptions": [{"languageCode": "2", "description": "Registrerad"},
                                     {"languageCode": "1", "description": "Rekisterissä"}],
                },
                {
                    "register": "5", "type": "55", "registrationDate": "2015-02-01",
                    "descriptions": [{"languageCode": "1", "description": "Rekisterissä"}],
                },
                {
                    "register": "6", "type": "35", "registrationDate": "2015-01-12",
                    "descriptions": [{"languageCode": "1", "description": "Ei katso olevansa alv-velvollinen"}],
                },
                {
                    "register": "6", "type": "80", "registrationDate": "2016-01-01",
                    "descriptions": [{"languageCode": "1", "description": "Liiketoiminnasta arvonlisäverovelvollinen"}],
                },
                {
                    "register": "7", "type": "41", "registrationDate": "2016-03-01", "endDate": "2018-06-30",
                    "descriptions": [{"languageCode": "1", "description": "Rekisterissä"}],
                },
                {
                    "register": "7", "type": "99", "registrationDate": "2019-01-01",
                    "descriptions": [{"languageCode": "1", "description": "Aiheeton rivi"}],
                },
            ],
        }],
    }
    http, _ = client(ytj=ytj)

    regs = lookup.ytj_registers("FI12345671", http=http, on_date=date(2026, 12, 14))

    assert regs == {
        "kaupparekisteri": {"voimassa": True, "alkaen": "2015-01-12", "kuvaus": "Rekisterissä"},
        "ennakkoperintarekisteri": {"voimassa": True, "alkaen": "2015-02-01", "kuvaus": "Rekisterissä"},
        "alv_rekisteri": {
            "voimassa": True,
            "alkaen": "2016-01-01",
            "kuvaus": "Liiketoiminnasta arvonlisäverovelvollinen",
        },
        "tyonantajarekisteri": {"voimassa": False, "alkaen": None, "kuvaus": None},
    }
    # Inclusive date boundaries on start/end dates, and non-VAT code 6_35 stays False in 2015
    regs_2015 = lookup.ytj_registers("1234567-1", http=http, on_date="2015-12-31")
    assert regs_2015["alv_rekisteri"] == {"voimassa": False, "alkaen": None, "kuvaus": None}
    regs_end = lookup.ytj_registers("1234567-1", http=http, on_date=date(2018, 6, 30))
    assert regs_end["tyonantajarekisteri"]["voimassa"] is True


def test_ytj_registers_distinguishes_unknown_company_from_failures():
    from datetime import date

    http_empty, _ = client(ytj={"totalResults": 0, "companies": []})
    assert lookup.ytj_registers("1234567-1", http=http_empty, on_date=date(2026, 12, 14)) is None

    http_down, _ = client(fail=("avoindata.prh.fi",))
    with pytest.raises(lookup.ClientLookupError):
        lookup.ytj_registers("1234567-1", http=http_down)

    http_bad, seen = client()
    with pytest.raises(lookup.ClientLookupError):
        lookup.ytj_registers("1234567-9", http=http_bad)
    assert seen == []


@pytest.mark.parametrize("bad_ytj", [
    {"totalResults": 1, "companies": []},
    {"totalResults": 1, "companies": [{"businessId": {"value": "7654321-0"}, "registeredEntries": []}]},
    {"companies": "not-a-list"},
    {"totalResults": 1, "companies": [{"registeredEntries": []}]},
    {"companies": [{"businessId": {"value": "1234567-1"}, "registeredEntries": [
        {"register": "7", "type": "777", "registrationDate": "2020-01-01"},
    ]}]},
    {"companies": [{"businessId": {"value": "1234567-1"}, "registeredEntries": [
        {"register": "5", "type": "55"},
    ]}]},
    {"companies": [{"businessId": {"value": "1234567-1"}, "registeredEntries": [
        {"register": "5", "type": "55", "registrationDate": "2022-05-01", "endDate": "2022-04-30"},
    ]}]},
])
def test_ytj_registers_fails_closed_on_malformed_or_unknown_entries(bad_ytj):
    http, _ = client(ytj=bad_ytj)
    with pytest.raises(lookup.ClientLookupError):
        lookup.ytj_registers("1234567-1", http=http, on_date="2026-12-14")
