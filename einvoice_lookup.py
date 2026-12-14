"""Asiakkaan tiedot Y-tunnuksella: nimi ja osoite YTJ:stä, verkkolaskuosoite
verkkolaskuosoite.fi:stä.

YTJ (PRH:n avoin data) on virallinen ja maksuton rajapinta. Verkkolasku-
osoitteistolla ei ole avointa rajapintaa; tässä käytetään samaa hakua, jota
sen oma verkkosivu käyttää. Haku tehdään yksi asiakas kerrallaan käyttäjän
pyynnöstä, mikä vastaa selaimella tehtyä hakua. Rajapinta ei ole
dokumentoitu ja voi muuttua: virhe ei saa estää asiakkaan tallentamista,
vaan kentät täytetään silloin käsin.
"""

from datetime import date

import httpx

from fi_validate import is_valid_ytunnus

YTJ_URL = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies"
VLO_URL = "https://verkkolaskuosoite.fi/server/Public/"
TIMEOUT = 10.0

# PRH YTJ v3: REK (rekisteri) -> (avain, voimassa olevat REK_KDI-koodit, ei-rekisteröidyt/aiheettomat koodit).
YTJ_REGISTER_SPECS = {
    "1": ("kaupparekisteri", {"1"}, {"0", "2", "3", "4"}),
    "5": ("ennakkoperintarekisteri", {"55"}, {"99"}),
    "6": (
        "alv_rekisteri",
        {"80", "82", "83", "84", "85", "86", "87", "88", "P84", "V80"},
        {"32", "35", "99"},
    ),
    "7": ("tyonantajarekisteri", {"41", "42"}, {"99"}),
}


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


def _iso_date(raw, label):
    if not isinstance(raw, str) or not raw.strip():
        raise ClientLookupError(f"YTJ-rekisterimerkinnästä puuttuu {label}.")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ClientLookupError(f"Virheellinen YTJ-päivämäärä ({label}): {raw!r}") from exc


def _entry_description(descriptions):
    items = [d for d in (descriptions or []) if isinstance(d, dict) and d.get("description")]
    chosen = next((d for d in items if str(d.get("languageCode")) == "1"), None)
    chosen = chosen or (items[0] if items else None)
    return str(chosen["description"]).strip() if chosen else None


def parse_ytj_registers(entries, on_date=None):
    """Jäsentää YTJ v3:n registeredEntries-listan rekisterikohtaiseksi tilaksi päivälle on_date."""
    if on_date is None:
        ref = date.today()
    elif isinstance(on_date, date):
        ref = on_date
    else:
        ref = _iso_date(on_date, "tarkistuspäivä")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise ClientLookupError("YTJ palautti kelvottoman registeredEntries-rakenteen.")

    active = {name: [] for name, _, _ in YTJ_REGISTER_SPECS.values()}
    for row in entries:
        if not isinstance(row, dict):
            raise ClientLookupError("YTJ palautti kelvottoman rekisteririvin.")
        reg = str(row.get("register") or "")
        if reg not in YTJ_REGISTER_SPECS:
            continue
        name, active_codes, inactive_codes = YTJ_REGISTER_SPECS[reg]
        code = str(row.get("type") or "")
        if code in inactive_codes:
            continue
        if code not in active_codes:
            raise ClientLookupError(f"Tuntematon YTJ REK_KDI -koodi {reg}_{code}; tarkista ytj.fi.")
        start = _iso_date(row.get("registrationDate"), "registrationDate")
        end_raw = row.get("endDate")
        end = _iso_date(end_raw, "endDate") if end_raw not in (None, "") else None
        if end is not None and end < start:
            raise ClientLookupError(f"YTJ-rekisterimerkinnän päättymispäivä {end} on ennen alkua {start}.")
        if start <= ref and (end is None or ref <= end):
            active[name].append((start, code, _entry_description(row.get("descriptions"))))

    result = {}
    for name, _, _ in YTJ_REGISTER_SPECS.values():
        matches = sorted(active[name], key=lambda item: (item[0], item[1]))
        if matches:
            start, _, desc = matches[0]
            result[name] = {"voimassa": True, "alkaen": start.isoformat(), "kuvaus": desc}
        else:
            result[name] = {"voimassa": False, "alkaen": None, "kuvaus": None}
    return result


def _select_ytj_company(data, y_tunnus, strict_id=False):
    if not isinstance(data, dict) or not isinstance(data.get("companies"), list):
        raise ClientLookupError("YTJ palautti odottamattoman vastausmuodon.")
    companies = data["companies"]
    if not companies:
        total = data.get("totalResults")
        if total not in (None, 0):
            raise ClientLookupError(f"YTJ ilmoitti {total} tulosta, mutta lista oli tyhjä.")
        return None
    matched = []
    for item in companies:
        if not isinstance(item, dict):
            raise ClientLookupError("YTJ palautti kelvottoman yritystietueen.")
        bid = item.get("businessId")
        bid_val = bid.get("value") if isinstance(bid, dict) else None
        if bid_val:
            if normalise_ytunnus(bid_val) == y_tunnus:
                matched.append(item)
        elif not strict_id:
            matched.append(item)
    if not matched:
        raise ClientLookupError(f"YTJ-vastaus ei sisältänyt haettua Y-tunnusta {y_tunnus}.")
    if len(matched) > 1:
        raise ClientLookupError(f"YTJ palautti useita yrityksiä samalla Y-tunnuksella {y_tunnus}.")
    return matched[0]


def ytj_registers(y_tunnus, http=None, on_date=None):
    """Yrityksen rekisteritilat YTJ:stä päivälle on_date, tai None jos Y-tunnusta ei löydy.

    Virheellinen tai tavoittamaton YTJ-vastaus nostaa aina ClientLookupErrorin,
    jottei verkkovirhettä koskaan tulkita rekisteröimättömyydeksi.
    """
    y_tunnus = normalise_ytunnus(y_tunnus)
    if not is_valid_ytunnus(y_tunnus):
        raise ClientLookupError("Anna kelvollinen Y-tunnus, esim. 1234567-8.")
    own = http is None
    http = http or httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "kirjanpito"})
    try:
        data = _get(http, YTJ_URL, {"businessId": y_tunnus})
        company = _select_ytj_company(data, y_tunnus, strict_id=True)
        if company is None:
            return None
        return parse_ytj_registers(company.get("registeredEntries"), on_date=on_date)
    finally:
        if own:
            http.close()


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
