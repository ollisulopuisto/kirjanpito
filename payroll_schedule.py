"""Työnantajan erillisilmoitus automaattisesti kuun vaihteen jälkeen.

launchd tai cron ajaa tämän päivittäin. Päättyneeltä kuukaudelta, jolta on
lähetetty palkkatietoilmoitus, lähtee erillisilmoitus kuun 3. päivästä alkaen
(määräpäivä on 5.). Palkattomasta kuukaudesta ei lähde mitään.

Lähetystä ei toisteta automaattisesti, jos edellisen tulos jäi epäselväksi:
tulorekisteri on voinut ottaa ilmoituksen vastaan, vaikka vastaus katosi.
Silloin tulee työpöytäilmoitus, ja ihminen tarkistaa tilanteen.
"""

import datetime as dt
from decimal import Decimal

import payroll_taxes
import tulorekisteri

SEND_DAY = 3


def _summaries(log, label):
    return [e for e in log if e.get("type") == "erillisilmoitus" and e.get("month") == label]


def run(today: dt.date, send=None, check=None) -> list[tuple[bool, str]]:
    """Lähettää puuttuvat ilmoitukset. Palauttaa (onnistuiko, viesti) -rivit."""
    send = send or tulorekisteri.send_payer_summary
    check = check or _check_connection
    out = []
    for m in payroll_taxes.load(today.year):
        if (m.year, m.month) >= (today.year, today.month):
            continue
        if (today.year * 12 + today.month) - (m.year * 12 + m.month) == 1 and today.day < SEND_DAY:
            continue
        label = f"{m.year}-{m.month:02d}"
        earlier = _summaries(tulorekisteri.load_log(m.year), label)
        if m.report_sent:
            sent = [e for e in earlier if e.get("sent")][-1]
            if Decimal(str(sent["sotu"])) != m.sotu:
                out.append((False, (f"Erillisilmoitus {m.label}: ilmoitettu {sent['sotu']} €, mutta palkoista "
                                   f"laskettu {m.sotu} €. Korjaa ilmoitus tulorekisterissä.")))
            continue
        if earlier:
            out.append((False, (f"Erillisilmoitus {m.label} ei mennyt varmasti läpi. Tarkista tulorekisteristä "
                               "ja lähetä tarvittaessa ohjelmasta (t).")))
            continue
        try:
            check()
        except (tulorekisteri.TulorekisteriError, OSError, ValueError) as exc:
            out.append((False, f"Erillisilmoitus {m.label}: ei yhteyttä, yritetään huomenna uudelleen. {exc}"))
            continue
        try:
            _, status, _ = send(m.year, m.month, m.sotu, True)
        except (tulorekisteri.TulorekisteriError, OSError, ValueError) as exc:
            # Merkintä estää automaattisen uusinnan, ks. moduulin kuvaus.
            tulorekisteri.append_log(m.year, {
                "type": "erillisilmoitus", "month": label, "sotu": str(m.sotu), "sent": False, "error": str(exc),
            })
            out.append((False, f"Erillisilmoitus {m.label} epäonnistui: {exc}. Tarkista tulorekisteristä."))
            continue
        if status.ok:
            out.append((True, f"Erillisilmoitus {m.label} lähetetty, sairausvakuutusmaksu {m.sotu} €."))
        else:
            out.append((False, f"Tulorekisteri ei hyväksynyt erillisilmoitusta {m.label} (tila {status.status})."))
    return out


def _check_connection():
    with tulorekisteri.Client(*tulorekisteri._cert()) as client:
        client.echo()


def main() -> int:
    from wise_schedule import _notify

    now = dt.datetime.now()
    results = run(now.date())
    for ok, text in results:
        print(f"{now:%Y-%m-%d %H:%M} {text}")
        _notify(text, "Kirjanpito: tulorekisteri" if ok else "Kirjanpito: virhe")
    if not results:
        print(f"{now:%Y-%m-%d %H:%M} ei lähetettäviä erillisilmoituksia")
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
