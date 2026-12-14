"""Kitsasilla tehdyt myyntilaskut (PDF) Myyntilaskut-välilehdelle.

Välilehti ja maksujen sovitus lukevat laskun tiedot JSON-sivutiedostosta
(sales_invoice.py kirjoittaa sen omille laskuille). Kitsasin laskuista on
vain PDF, joten tämä kirjoittaa niille saman muotoisen sivutiedoston.

Summa, viite ja eräpäivä luetaan virtuaaliviivakoodista, koska se on
koneluettava eikä riipu taitosta. Ostaja, päivämäärä, numero, y-tunnus ja
ALV-erittely luetaan tekstistä (pdftotext -layout).

    python import_sales_pdfs.py 2026          # näytä mitä tehtäisiin
    python import_sales_pdfs.py 2026 --write  # kirjoita sivutiedostot
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from decimal import Decimal

BARCODE_RE = re.compile(r"Virtuaaliviivakoodi\s+([45]\d{45,53})\b")
FIELD_RE = {
    "invoice_date": re.compile(r"Laskun päivämäärä\s+(\d{2}\.\d{2}\.\d{4})"),
    "invoice_number": re.compile(r"Laskun numero\s+(\S+)"),
    "buyer_y_tunnus": re.compile(r"Asiakkaan y-tunnus\s+(\d{7}-\d)"),
}
# Yhteenvetorivi: "ALV 25,5 %   2 720,00 €   693,60 €   3 413,60 €"
VAT_LINE_RE = re.compile(r"^\s*ALV\s+([\d,]+)\s*%\s+([\d\s]+,\d{2})\s*€\s+([\d\s]+,\d{2})\s*€\s+([\d\s]+,\d{2})\s*€")
# Oikean palstan kenttänimet, jotka eivät kuulu ostajan nimeen.
RIGHT_LABELS = ("Laskun", "Toimitus", "Asiakkaan", "Viivästys", "Huomautus", "Eräpäivä")


def _money(text: str) -> Decimal:
    return Decimal(text.replace(" ", "").replace(" ", "").replace(",", "."))


def decode_barcode(code: str) -> dict:
    """Pankkiviivakoodi versio 4 (kotimainen viite) tai 5 (RF-viite), luettuna lopusta.

    4 + IBAN + euro 6 + sentit 2 + varalla 3 + viite 20 + eräpäivä VVKKPP
    5 + IBAN + euro 6 + sentit 2 + RF-tarkiste 2 + viite 21 + eräpäivä VVKKPP

    IBANin numero-osa on suomalaisella tilillä 16 merkkiä, mutta Wisen
    belgialaisella 14 (koodi 52 merkkiä 54:n sijaan), joten kentät luetaan
    lopusta ja IBAN on se, mitä alkuun jää.
    """
    if code[:1] not in ("4", "5") or not code.isdigit() or len(code) < 46:
        raise ValueError(f"Tuntematon virtuaaliviivakoodi: {code}")
    due, body = code[-6:], code[1:-6]
    if code[0] == "4":
        reference, body = body[-20:].lstrip("0"), body[:-23]
    else:
        reference, body = f"RF{body[-23:-21]}{body[-21:].lstrip('0')}", body[:-23]
    amount = Decimal(int(body[-8:-2])) + Decimal(int(body[-2:])) / 100
    due_date = None if due == "000000" else dt.date(2000 + int(due[:2]), int(due[2:4]), int(due[4:]))
    return {"iban_digits": body[:-8], "total": amount, "reference_number": reference, "due_date": due_date}


def _buyer(lines: list[str]) -> str:
    """Ostajan nimi: ensimmäinen vasemman palstan rivi myyjän nimiotsikon jälkeen."""
    for line in lines[1:8]:
        left = re.split(r"\s{3,}", line.strip())[0] if line.strip() else ""
        if left and not left.startswith(RIGHT_LABELS):
            return left
    return ""


def parse_text(text: str) -> dict:
    lines = text.splitlines()
    barcode = BARCODE_RE.search(text)
    if not barcode:
        raise ValueError("Virtuaaliviivakoodia ei löytynyt")
    data = decode_barcode(barcode.group(1))
    for key, rx in FIELD_RE.items():
        m = rx.search(text)
        data[key] = m.group(1) if m else None
    if not data["invoice_date"] or not data["invoice_number"]:
        raise ValueError("Laskun päivämäärä tai numero puuttuu")
    data["invoice_date"] = dt.datetime.strptime(data["invoice_date"], "%d.%m.%Y").date()
    data["buyer"] = _buyer(lines)
    vat_rows = []
    for line in lines:
        m = VAT_LINE_RE.match(line)
        if m:
            vat_rows.append((m.group(1), _money(m.group(2)), _money(m.group(3)), _money(m.group(4))))
    vat = sum((r[2] for r in vat_rows), Decimal(0))
    data["vat_total"] = vat
    data["net_total"] = data["total"] - vat
    data["vat_rates"] = [r[0].replace(",", ".") for r in vat_rows]
    data["margin_scheme"] = "Margin. tavarat" in text or "Voittomarginaalijärjestelmä" in text
    return data


def pdf_text(path: str) -> str:
    return subprocess.run(
        ["pdftotext", "-layout", path, "-"], check=True, capture_output=True, text=True
    ).stdout


def sidecar(pdf_path: str, parsed: dict) -> dict:
    from retention import retention_until

    with open(pdf_path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    year = str(parsed["invoice_date"].year)
    return {
        "buyer": parsed["buyer"],
        "buyer_email": None,
        "buyer_y_tunnus": parsed["buyer_y_tunnus"],
        "currency": "EUR",
        "due_date": parsed["due_date"].isoformat() if parsed["due_date"] else None,
        "fiscal_year": year,
        "invoice_date": parsed["invoice_date"].isoformat(),
        "invoice_number": parsed["invoice_number"],
        "margin_scheme": parsed["margin_scheme"],
        "net_total": f"{parsed['net_total']:.2f}",
        "reference_number": parsed["reference_number"],
        "retention_until": retention_until(year).isoformat(),
        "sent": "Kitsas (tuotu PDF:stä)",
        "sha256": {os.path.basename(pdf_path): digest},
        "source": "kitsas",
        "total": f"{parsed['total']:.2f}",
        "vat_rates": parsed["vat_rates"],
        "vat_total": f"{parsed['vat_total']:.2f}",
    }


def candidates(directory: str) -> list[str]:
    """PDF:t, joilla ei ole samannimistä sivutiedostoa eikä niitä mainita olemassa olevissa."""
    names = set(os.listdir(directory))
    covered = set()
    for name in names:
        if name.endswith(".json"):
            try:
                with open(os.path.join(directory, name), encoding="utf-8") as f:
                    covered.update((json.load(f).get("sha256") or {}).keys())
            except (OSError, ValueError, AttributeError):
                continue
    return sorted(
        (n for n in names if n.lower().endswith(".pdf") and n not in covered
         and os.path.splitext(n)[0] + ".json" not in names),
        key=lambda n: (len(n), n),
    )


def main(argv=None) -> int:
    from paths import project_root

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("year")
    ap.add_argument("--write", action="store_true", help="Kirjoita sivutiedostot")
    args = ap.parse_args(argv)
    directory = os.path.join(project_root(), str(args.year), "tositteet", "myyntilaskut")
    failed = 0
    for name in candidates(directory):
        path = os.path.join(directory, name)
        try:
            data = sidecar(path, parse_text(pdf_text(path)))
        except (ValueError, subprocess.CalledProcessError) as e:
            print(f"OHITETTU {name}: {e}")
            failed += 1
            continue
        print(f"{data['invoice_number']:>4} {data['invoice_date']} {data['buyer'][:32]:<32} "
              f"{data['total']:>9} € (ALV {data['vat_total']}) viite {data['reference_number']} "
              f"erä {data['due_date']}")
        if args.write:
            out = os.path.join(directory, os.path.splitext(name)[0] + ".json")
            with open(out, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
                f.write("\n")
    if not args.write:
        print("\nEi kirjoitettu. Kirjoita: --write")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
