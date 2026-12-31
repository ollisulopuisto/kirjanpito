"""Siirtyvät ostot: kulu on jo kirjattu velaksi, maksu ja lasku tulevat myöhemmin.

Kun osto kirjataan tilausvahvistuksesta, sama kulu voisi kirjautua toiseen
kertaan kahta reittiä: tiliotteen maksusta (toimittajasääntö tekee siitä uuden
kulun, usein seuraavalla tilikaudella) ja myöhemmin saapuvasta laskusta.
Rekisteriin merkityn oston maksut kirjataan velan kuittaukseksi, enintään
kirjatun summan verran, ja laskun kirjaaminen vaatii vahvistuksen.
"""

import csv
import json
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from paths import atomic_write, normalize_path

REGISTRY_FILE = "siirtyvat_ostot.json"
DEFAULT_DAYS = 60
LIABILITY_ACCOUNTS = ("2871", "2941")
ZERO = Decimal("0.00")


def registry_path(root):
    return os.path.join(root, REGISTRY_FILE)


def load(root) -> list[dict]:
    """Rekisterin ostot. Rikkinäinen tiedosto on virhe: hiljainen ohitus tuplaisi kulut."""
    path = registry_path(root)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise TypeError(f"{REGISTRY_FILE}: odotettiin listaa")
    for e in data:
        if not isinstance(e, dict) or not isinstance(e.get("hakusanat"), list):
            raise TypeError(f"{REGISTRY_FILE}: virheellinen merkintä")
        try:
            str(e["vuosi"]), str(e["tosite"]), str(e["tili"])
            date.fromisoformat(e["pvm"])
            date.fromisoformat(e["voimassa"])
            if Decimal(e["summa"]) <= 0:
                raise ValueError("summan on oltava positiivinen")
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError(f"{REGISTRY_FILE}: virheellinen merkintä {e.get('tosite')}: {exc}") from exc
    return data


def find(entries, year, tosite):
    return next((e for e in entries if str(e["vuosi"]) == str(year) and e["tosite"] == tosite), None)


def _save(root, entries):
    atomic_write(registry_path(root), json.dumps(entries, ensure_ascii=False, indent=2) + "\n")


def register(root, year, tosite, day, amount, account, keywords, order_number="", valid_until=None):
    keywords = [k.strip() for k in keywords if k.strip()]
    if not keywords:
        raise ValueError("Anna vähintään yksi hakusana.")
    if any(len(k) < 3 for k in keywords):
        raise ValueError("Hakusanassa on oltava vähintään kolme merkkiä.")
    valid_until = valid_until or day + timedelta(days=DEFAULT_DAYS)
    if valid_until < day:
        raise ValueError("Viimeinen päivä on ennen tositteen päivää.")
    entries = load(root)
    old = find(entries, year, tosite)
    entry = {
        "vuosi": str(year), "tosite": tosite, "pvm": day.isoformat(), "summa": str(amount),
        "tili": account, "hakusanat": keywords, "tilausnumero": order_number.strip(),
        "voimassa": valid_until.isoformat(), "ohita": (old or {}).get("ohita", []),
    }
    _save(root, [e for e in entries if e is not old] + [entry])
    return entry


def unregister(root, year, tosite):
    entries = load(root)
    old = find(entries, year, tosite)
    if old is not None:
        _save(root, [e for e in entries if e is not old])


def liability_of(rows):
    """(velkatili, summa), jos tosite on maksamaton osto ilman pankkiriviä, muuten None."""
    from rebuild_accounting import parse_decimal

    total, account = ZERO, None
    for r in rows:
        tili = (r.get("Tili") or "").strip()
        if tili.startswith("19"):
            return None
        if tili[:4] in LIABILITY_ACCOUNTS:
            account = account or tili
            total += parse_decimal(r.get("Kredit €")) - parse_decimal(r.get("Debet €"))
    return (account, total) if account and total > 0 else None


def suggest(rows):
    """(hakusanat, tilausnumero) tositteen selitteestä."""
    text = next((r.get("Selite") or "" for r in rows if r.get("Selite")), "")
    order = re.search(r"\btilaus\s+([\w-]*\d[\w-]*)", text, re.IGNORECASE)
    if "amazon" in text.lower():
        return ["Amazon", "Amzn"], order.group(1) if order else ""
    word = re.search(r"[^\W\d_]{3,}", text)
    return [word.group(0)] if word else [], order.group(1) if order else ""


def marker(entry):
    return f"(kuittaa {entry['tosite']})"


def _has_keyword(entry, text):
    text = text.lower()
    return any(k.lower() in text for k in entry["hakusanat"])


class Settler:
    """Kohdistaa yhden tilikauden maksut rekisterin ostoihin."""

    def __init__(self, root, year):
        self.year = str(year)
        self.entries = [e for e in load(root) if str(e["vuosi"]) <= self.year]
        self.left = {id(e): Decimal(e["summa"]) - self._used_earlier(root, e) for e in self.entries}
        self.settled = []

    def _used_earlier(self, root, entry):
        """Aiempina tilikausina kuitattu osuus luetaan niiden päiväkirjoista."""
        from rebuild_accounting import parse_decimal

        used = ZERO
        for name in os.listdir(root):
            path = normalize_path(os.path.join(root, name, "päiväkirja_cleaned.csv"))
            if not (name.isdigit() and str(entry["vuosi"]) <= name < self.year and os.path.exists(path)):
                continue
            with open(path, encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f, delimiter=";"):
                    if marker(entry) in (r.get("Selite") or "") and (r.get("Tili") or "")[:4] == entry["tili"][:4]:
                        used += parse_decimal(r.get("Debet €"))
        return used

    def vouchers(self):
        """Tämän tilikauden rekisteröidyt tositteet; muu täsmäytys ei saa käyttää niitä."""
        return {e["tosite"] for e in self.entries if str(e["vuosi"]) == self.year}

    def match(self, day, amount, text, tx_id=""):
        """Osto, jonka velkaa maksu (positiivinen, ilman palkkiota) kuittaa, tai None."""
        hits = [
            e for e in self.entries
            if e["pvm"] <= day.isoformat() <= e["voimassa"]
            and tx_id not in e.get("ohita", [])
            and _has_keyword(e, text)
            and ZERO < amount <= self.left[id(e)]
        ]
        if not hits:
            return None
        # Täsmälleen jäljellä oleva summa on varmin osuma, sitten vanhin osto.
        entry = min(hits, key=lambda e: (self.left[id(e)] != amount, e["pvm"], e["tosite"]))
        self.left[id(entry)] -= amount
        self.settled.append((entry, day, amount, tx_id))
        return entry

    def report(self, today=None):
        today = today or date.today()
        lines = []
        for e in self.entries:
            for entry, day, amount, tx_id in self.settled:
                if entry is e:
                    lines.append(f"  {day:%d.%m.%Y} {amount:.2f} € kuittaa {e['tosite']}, ei uutta kulua [{tx_id}]")
            left = self.left[id(e)]
            if left > 0:
                expired = today.isoformat() > e["voimassa"]
                lines.append(
                    f"  {'VAROITUS: ' if expired else ''}{e['tosite']}: maksamatta {left:.2f} € / {e['summa']} €"
                    + (f"; seuranta päättyi {date.fromisoformat(e['voimassa']):%d.%m.%Y}, tarkista" if expired else "")
                )
        return ["# Siirtyvät ostot", *lines] if lines else []


def document_text(path):
    """Laskun teksti tilausnumeron hakuun; lukukelvoton tiedosto ei estä kirjaamista."""
    from pdfminer.psexceptions import PSException
    from pdfplumber.utils.exceptions import PdfminerException

    try:
        if path.lower().endswith(".pdf"):
            from pdf_text import embedded_text

            return embedded_text(path)
        if path.lower().endswith(".xml"):
            with open(path, "rb") as f:
                return f.read().decode("utf-8", errors="replace")
    except (OSError, ValueError, PSException, PdfminerException):
        return ""
    return ""


def matches_invoice(entries, text, supplier, amount, day):
    """Ostot, joiden lasku tämä näyttää olevan: tilausnumero, tai toimittaja ja sopiva summa."""
    out = []
    for e in entries:
        order = e.get("tilausnumero") or ""
        by_order = order and re.search(rf"(?<![\w-]){re.escape(order)}(?![\w-])", text or "")
        by_supplier = (
            _has_keyword(e, supplier or "")
            and amount is not None and ZERO < amount <= Decimal(e["summa"])
            and (day is None or e["pvm"] <= day.isoformat() <= e["voimassa"])
        )
        if by_order or by_supplier:
            out.append(e["tosite"])
    return out


def parse_day(text):
    return datetime.strptime(text.strip(), "%d.%m.%Y").date()
