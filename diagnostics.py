#!/usr/bin/env python3
"""Tarkistaa pääkirjan tunnettujen kirjanpitobugien varalta.

Käyttö:
    python diagnostics.py <pääkirja.csv> [--year 2025]

Skripti on vain lukeva: se ei muuta mitään tiedostoa. Jokainen tarkistus
vastaa yhtä koodista löydettyä vikaa, ja kertoo vaikuttiko se tähän
aineistoon vai ei.
"""

import argparse
import csv
import datetime
import re
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation

# Tilivälit, joihin tunnetut bugit osuvat.
TULOVEROT = (9900, 9999)      # reports.py pudottaa nämä tuloslaskelmasta
POISTOT = (6820, 6890)        # tax_report.py laskee nämä kahteen kertaan
RAHOITUSKULUT = (9300, 9690)  # tax_report.py kirjaa nämä tuotoiksi
ALENNETTU_14 = (8450, 7800)   # kirjat ja matkaliput: 14 % alkaen 1.1.2025
ALENNETTU_10 = (8460,)        # sanoma- ja aikakauslehdet pysyivät 10 %:ssa


def parse_amount(raw):
    """Palauttaa (Decimal, oliko_epäilyttävä_välilyönti)."""
    s = (raw or "").strip()
    suspicious = "\xa0" in s or re.search(r"\d[\s\xa0]\d", s) is not None
    s = s.replace("\xa0", "").replace(" ", "").replace(",", ".")
    if not s:
        return Decimal("0.00"), suspicious
    try:
        return Decimal(s), suspicious
    except InvalidOperation:
        return None, suspicious


def load(path):
    rows = []
    problems = []
    with open(path, encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter=";")
        cols = {c.strip(): c for c in (reader.fieldnames or [])}

        def col(*names):
            for n in names:
                if n in cols:
                    return cols[n]
            return None

        c_num = col("Tilin numero")
        c_name = col("Tilin nimi")
        c_date = col("Pvm")
        c_vou = col("Tosite")
        c_desc = col("Selite")
        c_deb = col("Debet €", "Debet")
        c_kre = col("Kredit €", "Kredit")
        if not (c_num and c_deb and c_kre):
            sys.exit(f"Tuntematon sarakerakenne: {reader.fieldnames}")

        for lineno, r in enumerate(reader, 2):
            num = (r.get(c_num) or "").strip()
            if not num.isdigit():
                continue
            d, sd = parse_amount(r.get(c_deb))
            k, sk = parse_amount(r.get(c_kre))
            if d is None or k is None:
                problems.append((lineno, num, r.get(c_deb), r.get(c_kre)))
                continue
            rows.append(
                {
                    "line": lineno,
                    "num": int(num),
                    "name": (r.get(c_name) or "").strip(),
                    "date": (r.get(c_date) or "").strip(),
                    "voucher": (r.get(c_vou) or "").strip(),
                    "desc": (r.get(c_desc) or "").strip(),
                    "deb": d,
                    "kre": k,
                    "suspicious": sd or sk,
                }
            )
    return rows, problems


def hdr(n, title):
    print(f"\n{'=' * 68}\n{n}. {title}\n{'=' * 68}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger", help="pääkirja.csv")
    ap.add_argument("--year", type=int, default=None, help="tilikausi, esim. 2025")
    args = ap.parse_args()

    rows, problems = load(args.ledger)
    if not rows:
        sys.exit("Ei luettavia vientejä.")
    print(f"Luettu {len(rows)} vientiä tiedostosta {args.ledger}")

    findings = []

    # ---- 1. Päiväkirjan tasapaino, sekä kokonaisuutena että tositteittain ----
    hdr(1, "TASAPAINO (Wise-kulubugi tekee tositteista epätasapainoisia)")
    tot_d = sum(r["deb"] for r in rows)
    tot_k = sum(r["kre"] for r in rows)
    print(f"Debet {tot_d:>14,.2f}   Kredit {tot_k:>14,.2f}   erotus {tot_d - tot_k:>10,.2f}")

    per = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for r in rows:
        per[r["voucher"]][0] += r["deb"]
        per[r["voucher"]][1] += r["kre"]
    unbal = {v: (d, k) for v, (d, k) in per.items() if d != k}
    if unbal:
        findings.append(f"{len(unbal)} epätasapainoista tositetta")
        print(f"\n!! {len(unbal)} epätasapainoista tositetta:")
        for v, (d, k) in sorted(unbal.items())[:20]:
            print(f"   {v:<12} D {d:>10,.2f}  K {k:>10,.2f}  ero {d - k:>9,.2f}")
        if len(unbal) > 20:
            print(f"   ... ja {len(unbal) - 20} muuta")
    else:
        print("OK - jokainen tosite tasapainossa.")

    # ---- 2..4 Tilivälit, jotka laukaisevat raportointibugit ----
    def in_range(lo, hi):
        agg = defaultdict(lambda: [Decimal(0), Decimal(0), ""])
        for r in rows:
            if lo <= r["num"] <= hi:
                agg[r["num"]][0] += r["deb"]
                agg[r["num"]][1] += r["kre"]
                agg[r["num"]][2] = r["name"]
        return agg

    for n, (title, lo, hi, consequence) in enumerate(
        [
            ("TULOVEROT 9900-9999", *TULOVEROT,
             "reports.py / app.py pudottaa nämä tuloslaskelmasta -> tase ei täsmää"),
            ("POISTOT 6820-6890", *POISTOT,
             "tax_report.py laskee poistot kahdesti -> verotettava tulo liian pieni"),
            ("RAHOITUSKULUT 9300-9690", *RAHOITUSKULUT,
             "tax_report.py kirjaa nämä rahoitustuotoiksi -> 6B:n erittely väärin"),
        ],
        start=2,
    ):
        hdr(n, title)
        agg = in_range(lo, hi)
        if not agg:
            print("Ei vientejä -> tämä bugi EI vaikuta aineistoon.")
        else:
            s = Decimal(0)
            for a, (d, k, nm) in sorted(agg.items()):
                print(f"  {a} {nm:<38} netto {d - k:>12,.2f}")
                s += d - k
            print(f"\n!! Yhteensä {s:,.2f} EUR. Seuraus: {consequence}")
            findings.append(f"{title}: {s:,.2f} EUR")

    # ---- 5. Alennettujen ALV-kantojen tehollinen prosentti ----
    hdr(5, "ALENNETUT ALV-KANNAT (kirjat/matkaliput 14 % alk. 1.1.2025)")
    vouchers = defaultdict(list)
    for r in rows:
        vouchers[r["voucher"]].append(r)
    flagged = []
    for v, ls in sorted(vouchers.items()):
        base = sum(r["deb"] - r["kre"] for r in ls if r["num"] in ALENNETTU_14)
        if base <= 0:
            continue
        # ALV-tili tunnistetaan nimestä, ei kiinteästä numerosta.
        vat = sum(
            r["deb"] - r["kre"]
            for r in ls
            if "arvonlisävero" in r["name"].lower() or "alv" in r["name"].lower()
        )
        if base:
            rate = (vat / base * 100).quantize(Decimal("0.1"))
            if rate < Decimal("12.0"):
                flagged.append((v, ls[0]["date"], base, vat, rate))
    if flagged:
        findings.append(f"{len(flagged)} tositetta alennetulla kannalla < 12 %")
        print(f"!! {len(flagged)} tositetta, joissa tehollinen kanta alle 12 %:")
        for v, d, b, t, rate in flagged[:20]:
            print(f"   {v:<12} {d:<12} netto {b:>9,.2f}  alv {t:>8,.2f}  = {rate} %")
    else:
        print("OK - kirjat/matkaliput kirjattu 14 %:n kannalla (tai ilman ALV:tä).")
    print("Huom: 8460 Lehdet KUULUU 10 %:n kantaan myös 2025 - ei virhe.")

    # ---- 6. Hiljaa nollautuvat rahamäärät ----
    hdr(6, "VÄLILYÖNTI RAHAMÄÄRISSÄ (nollautuu hiljaa reports.py:ssä)")
    susp = [r for r in rows if r["suspicious"]]
    if susp:
        findings.append(f"{len(susp)} riviä epäilyttävällä välilyönnillä")
        print(f"!! {len(susp)} riviä:")
        for r in susp[:15]:
            print(f"   rivi {r['line']}: tili {r['num']} {r['voucher']}")
    else:
        print("OK - ei tuhaterotinta rahamäärissä.")
    if problems:
        findings.append(f"{len(problems)} parsimatonta riviä")
        print(f"!! {len(problems)} riviä joita ei voitu lukea lainkaan: {problems[:5]}")

    # ---- 7. Väärälle tilikaudelle kuuluvat viennit ----
    hdr(7, "TILIKAUDEN ULKOPUOLISET PÄIVÄT (kovakoodatut ML34-36/26 -tositteet)")
    if args.year:
        # Vertailu tehdään tilikauden rajapäiviin, ei päiväyksen vuosilukuun.
        # Vuosiluvun perusteella tarkistus menisi poikkeavalla tilikaudella
        # pieleen kahteen suuntaan: se merkitsisi virheiksi kauteen kuuluvat
        # viennit toiselta kalenterivuodelta ja päästäisi läpi kauden
        # ulkopuoliset viennit samalta kalenterivuodelta.
        from fiscal_year import period_for_label

        period = period_for_label(str(args.year))

        def outside(value):
            try:
                day = datetime.datetime.strptime(value, "%d.%m.%Y").date()
            except (ValueError, TypeError):
                return False  # lukukelvottomat päiväykset raportoidaan kohdassa 6
            return not period.contains(day)

        out = [r for r in rows if r["date"] and outside(r["date"])]
        if out:
            findings.append(f"{len(out)} vientiä tilikauden {args.year} ulkopuolelta")
            print(
                f"!! {len(out)} vientiä ei kuulu tilikaudelle {args.year} "
                f"({period.start.strftime('%d.%m.%Y')} - {period.end.strftime('%d.%m.%Y')}):"
            )
            seen = set()
            for r in out[:20]:
                key = (r["voucher"], r["date"])
                if key in seen:
                    continue
                seen.add(key)
                print(f"   {r['voucher']:<12} {r['date']}  tili {r['num']}  {r['desc'][:34]}")
        else:
            print(f"OK - kaikki viennit vuodelta {args.year}.")
    else:
        print("(anna --year <vuosi> tarkistaaksesi)")

    # ---- 8. Tilikauden tuloksen kahdennus ----
    hdr(8, "TILIKAUDEN TULOS 2371 (reports.py voi kahdentaa rivin)")
    n2371 = [r for r in rows if r["num"] == 2371]
    if n2371:
        print(f"2371 esiintyy pääkirjassa {len(n2371)} kertaa "
              f"(netto {sum(r['kre'] - r['deb'] for r in n2371):,.2f}).")
        print("-> reports.py lisää oman 2371-rivinsä ehdoitta: tarkista ettei tase")
        print("   sisällä tulosta kahdesti (financial_statement.py suojaa tältä).")
        findings.append("2371 jo pääkirjassa - kahdennusriski raporteissa")
    else:
        print("OK - 2371 ei pääkirjassa, kahdennusriskiä ei ole.")

    # ---- 9. Negatiiviset debet/kredit ----
    hdr(9, "NEGATIIVISET DEBET/KREDIT (tasauspakotus voi kirjoittaa näitä)")
    neg = [r for r in rows if r["deb"] < 0 or r["kre"] < 0]
    if neg:
        findings.append(f"{len(neg)} negatiivista debet/kredit-arvoa")
        print(f"!! {len(neg)} riviä:")
        for r in neg[:15]:
            print(f"   {r['voucher']:<12} tili {r['num']}  D {r['deb']}  K {r['kre']}")
    else:
        print("OK - ei negatiivisia arvoja.")

    # ---- Yhteenveto ----
    print(f"\n{'=' * 68}\nYHTEENVETO\n{'=' * 68}")
    if findings:
        print("Tarkistettavaa:")
        for f in findings:
            print(f"  - {f}")
        print("\nJos mikään näistä osuu jo ILMOITETTUUN tilikauteen, vertaa lukuja")
        print("jätettyyn veroilmoitukseen/ALV-ilmoitukseen ennen kuin korjaat mitään.")
    else:
        print("Yksikään tunnetuista bugeista ei osu tähän aineistoon.")
        print("Aiempia ilmoituksia ei tämän perusteella tarvitse korjata.")


if __name__ == "__main__":
    main()
