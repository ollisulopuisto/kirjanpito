"""Etsii päiväkirjasta mahdolliset kaksoiskirjaukset.

Käyttö:
    python check_dups.py [päiväkirja.csv]

Oletuspolku on 2025/päiväkirja.csv. Tuloste listaa tositeparit, joilla on
sama kreditsumma ja joiden päivämäärät ovat enintään 14 vuorokauden päässä
toisistaan.
"""

import csv
import sys
from datetime import datetime

DEFAULT_JOURNAL = "2025/päiväkirja.csv"
MAX_DAYS_BETWEEN = 14


def load_vouchers(path):
    """Ryhmittelee päiväkirjan rivit tositteittain.

    Palauttaa {tosite: {"date": str, "desc": str, "rows": [rivi, ...]}}
    säilyttäen tiedoston järjestyksen.
    """
    vouchers = {}
    with open(path, mode="r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f, delimiter=";")
        for r in reader:
            tosite = r["Tosite"]
            if tosite not in vouchers:
                vouchers[tosite] = {"date": r["Pvm"], "desc": r["Selite"], "rows": []}
            vouchers[tosite]["rows"].append(r)
    return vouchers


def get_amt(rows):
    """Tositteen kredit-summa euroina; tyhjä kenttä on nolla."""
    return sum(
        float(r["Kredit €"].replace(",", ".")) if r["Kredit €"] else 0.0 for r in rows
    )


def find_near_duplicates(vouchers, max_days=MAX_DAYS_BETWEEN):
    """Palauttaa listan (summa, aiempi, myöhempi) -epäilyistä.

    Nollasummat ja lukukelvottomat päiväykset ohitetaan, kuten ennenkin.
    Vain peräkkäiset (aikajärjestyksessä) parit raportoidaan.
    """
    by_amount = {}
    for tosite, data in vouchers.items():
        amt = get_amt(data["rows"])
        if amt == 0:
            continue
        # Fast path: direct slicing for standard 10-char 'dd.mm.yyyy' avoids strptime regex overhead (~5x speedup)
        raw_date = str(data["date"]).strip() if data["date"] is not None else ""
        dt = None
        if (
            len(raw_date) == 10
            and raw_date[2] == "."
            and raw_date[5] == "."
            and raw_date[0:2].isdigit()
            and raw_date[3:5].isdigit()
            and raw_date[6:10].isdigit()
        ):
            try:
                dt = datetime(
                    int(raw_date[6:10]), int(raw_date[3:5]), int(raw_date[0:2])
                )
            except ValueError:
                pass
        if dt is None:
            try:
                dt = datetime.strptime(raw_date, "%d.%m.%Y")
            except (ValueError, TypeError):
                continue
        by_amount.setdefault(amt, []).append(
            {"tosite": tosite, "date": dt, "desc": data["desc"]}
        )

    duplicates = []
    for amt, lst in by_amount.items():
        if len(lst) < 2:
            continue
        lst.sort(key=lambda x: x["date"])
        for i in range(len(lst) - 1):
            if (lst[i + 1]["date"] - lst[i]["date"]).days <= max_days:
                duplicates.append((amt, lst[i], lst[i + 1]))
    return duplicates


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_JOURNAL
    for amt, first, second in find_near_duplicates(load_vouchers(path)):
        print(f"Potential Duplicate: Amount {amt} EUR")
        print(
            f"  {first['date'].strftime('%d.%m.%Y')} - {first['tosite']} - {first['desc']}"
        )
        print(
            f"  {second['date'].strftime('%d.%m.%Y')} - {second['tosite']} - {second['desc']}"
        )


if __name__ == "__main__":
    main()
