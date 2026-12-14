"""Muistutus tiliotteiden noutamisesta.

Wise ei anna hakea tiliotteita rajapinnasta suomalaisella yritystilillä:
henkilökohtainen API-tunnus on rajattu tarjouksiin, saajiin, siirtoihin ja
niiden seurantaan, ja tiliotteet sekä maksaminen on sallittu vain Yhdysvaltain,
Kanadan, Australian, Uuden-Seelannin, Singaporen ja Malesian tileille.
Tiliotteet ladataan siis edelleen käsin.

Tämä moduuli ei yritä korvata tiliotetta. Se vain vastaa kysymykseen
"kannattaako nyt käydä lataamassa", laskemalla kuinka monta tapahtumaa
Wisessä on viimeisimmän ladatun tiliotteen jälkeen.

Miksi ei enempää: aktiviteettirajapinta on käyttöliittymän syöte, ei
kirjanpitoaineistoa. Summat ovat muotoiltuja merkkijonoja ("1 EUR") ilman
suuntaa, otsikoissa on HTML:ää ja suunta on pääteltävissä vain kuvakkeen
nimestä. Sellaisesta kirjanpidon rakentaminen tarkoittaisi esitysasun
jäsentämistä, ja Wise voi muuttaa sanamuotoja milloin tahansa. Pahin
seuraus ei olisi kaatuminen vaan hiljaa puuttumaan jäävä tapahtuma.

Laskemiseen syöte kuitenkin kelpaa: tapahtumien lukumäärä ja päivämäärät
ovat rakenteista dataa, eikä väärä tulos voi turmella kirjanpitoa - se voi
vain kehottaa lataamaan turhaan tai jättää kehottamatta.
"""

import datetime
import os
import re

DATE_IN_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})")

# Tilat, joissa raha ei ole liikkunut eikä tapahtuma siis päädy tiliotteelle.
# Peruttu tai maksamatta jäänyt siirto on Wisen syötteessä näkyvä tapahtuma
# mutta ei pankkitapahtuma; ilman tätä muistutus kehottaisi lataamaan
# tiliotteet, joilla ei ole mitään uutta.
NON_MONETARY_STATUSES = frozenset({
    "CANCELLED",
    "REJECTED",
    "REFUNDED",
    "REQUIRES_ATTENTION",
})
# Tiliotteen oma päiväysmuoto. Tiedostonimessä päivä on ISO-muodossa mutta
# rivillä suomalaisittain päinvastoin - näitä ei saa sekoittaa.
ROW_DATE = "%d-%m-%Y"


def statement_files(root_dir, year):
    """Kaikki tilikauden tiliotetiedostot, hakemistopuu läpi käyden.

    Haku on rekursiivinen, koska tiliotteita on ainakin kolmessa paikassa
    (tiliotteet/, tiliotteet/arkisto/, tiliotteet/ajantasaiset/). Kiinteä
    lista hakemistoja jätti uusimmat huomaamatta ja toimi vain siksi, että
    sama päivä sattui olemaan myös arkistossa.
    """
    found = []
    year_dir = os.path.join(root_dir, str(year))
    for dirpath, _dirnames, filenames in os.walk(year_dir):
        for name in filenames:
            if name.startswith(("statement_", "tilitapahtumat")):
                found.append(os.path.join(dirpath, name))
    return sorted(found)


def last_transaction_date(path):
    """Viimeisin tapahtumapäivä tiliotteen sisällä, tai None.

    Tiedoston sisältö on totuus; tiedostonimi on vain arvaus siitä. Nimi voi
    luvata jakson, jolla ei ole yhtään tapahtumaa, tai olla uudelleennimetty.
    """
    import csv as _csv

    latest = None
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            for row in _csv.DictReader(f):
                raw = (row.get("Date") or "").strip()
                if not raw:
                    continue
                try:
                    day = datetime.datetime.strptime(raw, ROW_DATE).date()
                except ValueError:
                    continue
                if latest is None or day > latest:
                    latest = day
    except (OSError, UnicodeDecodeError):
        return None
    return latest


def last_exported_date(root_dir, year):
    """Viimeisin päivä, joka on jo ladatulla tiliotteella, tai None.

    Ensisijaisesti tiliotteiden sisällöstä: se kertoo, mihin asti tapahtumia
    todella on. Nimestä luettu jakson loppu on varamekanismi tyhjille
    tiliotteille - valuutalle, jolla ei ole ollut liikettä, jää pelkkä
    otsikkorivi, ja silloin nimi on ainoa tieto siitä että jakso on haettu.
    """
    latest = None
    for path in statement_files(root_dir, year):
        day = last_transaction_date(path)
        if day is None:
            for match in DATE_IN_NAME.findall(os.path.basename(path)):
                try:
                    named = datetime.date.fromisoformat(match)
                except ValueError:
                    continue
                if day is None or named > day:
                    day = named
        if day is not None and (latest is None or day > latest):
            latest = day
    return latest


def _activity_date(activity):
    stamp = (activity or {}).get("createdOn") or ""
    try:
        return datetime.datetime.fromisoformat(stamp).date()
    except ValueError:
        return None


def activities_since(client, profile_id, since, max_pages=10, page_size=100,
                     until=None):
    """Tapahtumat, jotka ovat syntyneet annetun päivän JÄLKEEN.

    Sivutus katkaistaan heti kun vastaan tulee tapahtuma, joka on rajapäivänä
    tai sitä ennen: aktiviteetit tulevat uusin ensin, joten sen jälkeen ei
    voi tulla uudempia.

    until rajaa yläpäästä. Ilman sitä päättyneen tilikauden tarkistus laskisi
    mukaan kaiken seuraavankin vuoden liikenteen ja kehottaisi ikuisesti
    lataamaan tiliotteita kaudelle, joka on jo suljettu.
    """
    collected = []
    cursor = None
    for _ in range(max_pages):
        params = {"size": page_size}
        if cursor:
            params["nextCursor"] = cursor
        payload = client.get_activities(profile_id, **params)
        activities = (payload or {}).get("activities") or []
        if not activities:
            break

        stop = False
        for activity in activities:
            day = _activity_date(activity)
            if day is None:
                continue
            if day <= since:
                stop = True
                break
            if until is not None and day > until:
                continue
            if (activity.get("status") or "").upper() in NON_MONETARY_STATUSES:
                continue
            collected.append(activity)

        cursor = (payload or {}).get("cursor")
        if stop or not cursor:
            break
    return collected


def summarise(activities):
    """Tapahtumat tyypeittäin, uusin päivä mukana."""
    by_type = {}
    newest = None
    for activity in activities:
        kind = activity.get("type") or "TUNTEMATON"
        by_type[kind] = by_type.get(kind, 0) + 1
        day = _activity_date(activity)
        if day and (newest is None or day > newest):
            newest = day
    return {"count": len(activities), "by_type": by_type, "newest": newest}


def check(client, profile_id, root_dir, year, today=None):
    """Kannattaako tiliotteet käydä lataamassa.

    Palauttaa sanakirjan, jossa on viimeisin ladattu päivä, uusien
    tapahtumien määrä ja ihmiselle tarkoitettu viesti.
    """
    today = today or datetime.date.today()
    since = last_exported_date(root_dir, year)
    if since is None:
        return {
            "since": None,
            "count": None,
            "message": (
                f"Tilikaudelta {year} ei löydy yhtään ladattua tiliotetta. "
                f"Lataa tiliotteet Wisen käyttöliittymästä."
            ),
        }

    from fiscal_year import period_for_label

    period = period_for_label(str(year))
    activities = activities_since(client, profile_id, since, until=period.end)
    summary = summarise(activities)
    days = (today - since).days

    if summary["count"] == 0:
        closed = period.end < today
        message = (
            f"Ei uusia tapahtumia tilikaudella {year}. Viimeisin tiliote kattaa "
            f"{since:%d.%m.%Y}"
            + (f"; tilikausi päättyi {period.end:%d.%m.%Y}." if closed
               else f" ({days} vrk sitten); lataamiseen ei ole aihetta.")
        )
    else:
        kinds = ", ".join(
            f"{kind} {n}" for kind, n in sorted(summary["by_type"].items())
        )
        message = (
            f"{summary['count']} uutta tapahtumaa {since:%d.%m.%Y} jälkeen "
            f"({kinds}). Lataa tiliotteet Wisestä ja aja jälleenrakennus."
        )

    return {"since": since, "days": days, **summary, "message": message}


def main(argv=None):
    """Komentoriviltä: kertoo kannattaako tiliotteet käydä lataamassa.

    Paluuarvo 0 kun ei ole uutta, 1 kun on. Näin tämän voi ketjuttaa
    (esim. `wise_watch.py || notify`) ilman tulosteen jäsentämistä.
    """
    import argparse

    ap = argparse.ArgumentParser(
        description="Muistutus Wise-tiliotteiden lataamisesta (vain luku)."
    )
    ap.add_argument("--year", default=None, help="tilikausi, oletus kuluva")
    ap.add_argument("--quiet", action="store_true", help="tulosta vain jos on uutta")
    args = ap.parse_args(argv)

    from config import MissingCredential, get_secret, load_dotenv
    from fiscal_year import label_for_date
    from paths import project_root
    from wise_client import WiseClient, WiseError

    load_dotenv()
    try:
        token = get_secret("WISE_API_TOKEN")
    except MissingCredential as e:
        raise SystemExit(f"{e}")

    year = args.year or label_for_date(datetime.date.today())
    try:
        with WiseClient(token=token) as client:
            result = check(client, client.get_business_profile_id(),
                           project_root(), year)
    except WiseError as e:
        raise SystemExit(f"Wise-kutsu epäonnistui: {e}")

    if result.get("count"):
        print(result["message"])
        return 1
    if not args.quiet:
        print(result["message"])
    return 0


if __name__ == "__main__":
    import sys as _sys

    _sys.exit(main())
