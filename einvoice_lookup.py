"""Asiakkaan tiedot Y-tunnuksella: nimi ja osoite YTJ:stä, verkkolaskuosoite
verkkolaskuosoite.fi:stä.

YTJ (PRH:n avoin data) on virallinen ja maksuton rajapinta. Verkkolasku-
osoitteistolla ei ole avointa rajapintaa; tässä käytetään samaa hakua, jota
sen oma verkkosivu käyttää. Haku tehdään yksi asiakas kerrallaan käyttäjän
pyynnöstä, mikä vastaa selaimella tehtyä hakua. Rajapinta ei ole
dokumentoitu ja voi muuttua: virhe ei saa estää asiakkaan tallentamista,
vaan kentät täytetään silloin käsin.
"""

import httpx

from fi_validate import is_valid_ytunnus

YTJ_URL = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies"
VLO_URL = "https://verkkolaskuosoite.fi/server/Public/"
TIMEOUT = 10.0


class ClientLookupError(Exception):
    """Haku epäonnistui; viesti on käyttäjälle näytettävä."""


def normalise_ytunnus(value):
    """"FI12345678", "1234567 8" ja "1234567-8" -> "1234567-8"."""
    digits = "".join(ch for ch in str(value or "").upper().removeprefix("FI") if ch.isdigit())
    if len(digits) == 7:
        digits = "0" + digits
    return f"{digits[:7]}-{digits[7:]}" if len(digits) == 8 else str(value or "").strip()


def _get(http, url, params=None):
    try:
        response = http.get(url, params=params)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ClientLookupError(f"Haku osoitteesta {url} epäonnistui: {exc}") from exc


def _city(postoffices):
    """Suomenkielinen postitoimipaikka, muuten ensimmäinen."""
    offices = postoffices or []
    chosen = next((p for p in offices if str(p.get("languageCode")) == "1"), None)
    chosen = chosen or (offices[0] if offices else {})
    return str(chosen.get("city") or "").title()


def _street(address):
    if address.get("postOfficeBox"):
        return f"PL {address['postOfficeBox']}"
    parts = [address.get("street"), address.get("buildingNumber")]
    street = " ".join(str(p) for p in parts if p)
    extra = " ".join(str(address.get(k)) for k in ("entrance", "apartmentNumber") if address.get(k))
    street = f"{street} {extra}".strip()
    if address.get("co"):
        street = f"c/o {address['co']}, {street}".strip(", ")
    return street


def ytj_company(y_tunnus, http):
    """{"nimi", "katuosoite", "postinumero", "postitoimipaikka"} tai {}."""
    data = _get(http, YTJ_URL, {"businessId": y_tunnus})
    companies = data.get("companies") if isinstance(data, dict) else None
    if not companies:
        return {}
    company = companies[0]
    names = [n for n in company.get("names") or [] if not n.get("endDate")]
    # Tyyppi 1 on toiminimi; rinnakkais- ja aputoiminimet tulevat sen jälkeen.
    names.sort(key=lambda n: str(n.get("type") or "9"))
    result = {"nimi": str(names[0].get("name") or "")} if names else {}
    # Laskulle postiosoite (tyyppi 2), jos sellainen on; muuten käyntiosoite.
    addresses = sorted(company.get("addresses") or [], key=lambda a: 0 if a.get("type") == 2 else 1)
    if addresses:
        address = addresses[0]
        result.update({
            "katuosoite": _street(address),
            "postinumero": str(address.get("postCode") or ""),
            "postitoimipaikka": _city(address.get("postOffices")),
        })
    return {key: value for key, value in result.items() if value}


def _identifier(values, prefix):
    for value in values or []:
        if str(value).upper().startswith(prefix + ":"):
            return str(value).split(":", 1)[1]
    return None


def einvoice_addresses(y_tunnus, http):
    """Vastaanottavat verkkolaskuosoitteet: [{"osoite", "operaattori", "nimi"}]."""
    found = _get(http, VLO_URL + "organizations", {"countryCode": "FI", "searchText": y_tunnus})
    if not isinstance(found, list):
        return []
    match = next(
        (org for org in found if _identifier(org.get("identifier"), "BUSINESSID") == y_tunnus),
        None,
    )
    if match is None or match.get("id") is None:
        return []
    detail = _get(http, VLO_URL + f"organization/{int(match['id'])}", {"countryCode": "FI"})
    addresses = []
    for row in (detail or {}).get("organizationEaddress") or []:
        if row.get("directionOfAddress") not in (None, "RECEIVE"):
            continue
        if row.get("contextOfAddress") not in (None, "EINVOICE"):
            continue
        address = None
        for value in row.get("identifier") or []:
            scheme, _, ident = str(value).partition(":")
            if ident:
                address = ident
                if scheme.upper() == "OVT":
                    break
        if not address:
            continue
        addresses.append({
            "osoite": address,
            "operaattori": str(row.get("serviceId") or ""),
            "nimi": str(row.get("name") or "").strip(),
            "ensisijainen": bool(row.get("primaryAddress")),
        })
    addresses.sort(key=lambda a: (not a["ensisijainen"], a["nimi"], a["osoite"]))
    return addresses


def lookup_client(y_tunnus, http=None):
    """Hakee asiakkaan tiedot Y-tunnuksella.

    Palauttaa {"asiakas": {...}, "verkkolaskuosoitteet": [...], "virheet": [...]}.
    Kumpikin lähde voi epäonnistua erikseen; toisen tiedot palautetaan silti.
    """
    y_tunnus = normalise_ytunnus(y_tunnus)
    if not is_valid_ytunnus(y_tunnus):
        raise ClientLookupError("Anna kelvollinen Y-tunnus, esim. 1234567-8.")
    own = http is None
    http = http or httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "kirjanpito"})
    errors = []
    try:
        try:
            client = ytj_company(y_tunnus, http)
        except ClientLookupError as exc:
            client, _ = {}, errors.append(f"YTJ: {exc}")
        try:
            addresses = einvoice_addresses(y_tunnus, http)
        except ClientLookupError as exc:
            addresses, _ = [], errors.append(f"Verkkolaskuosoitteisto: {exc}")
    finally:
        if own:
            http.close()
    if errors and not client and not addresses:
        raise ClientLookupError(" ".join(errors))
    client["y_tunnus"] = y_tunnus
    return {"asiakas": client, "verkkolaskuosoitteet": addresses, "virheet": errors}
