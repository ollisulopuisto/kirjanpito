import asyncio
import collections
import csv
import io
import json
import os
import re
import sqlite3
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import db
from carried_purchases import Settler
from carried_purchases import marker as carried_marker
from cost_center import (
    apply_cost_centers,
    export_cost_center_report_csv,
    summarize_by_cost_center,
    unknown_voucher_keys,
)
from csv_safety import (
    MARKER_COLUMN,
    MARKER_VALUE,
    escape_row,
    is_marked,
    row_marked,
    unescape_if_marked,
)
from exchange import ExchangeRateService
from financial_statement import export_statement_pdf, generate_statement
from fiscal_year import is_defined, period_for_label, previous_period
from journal_order import voucher_key
from paths import (
    find_statement_file as paths_find_statement_file,
)
from paths import (
    normalize_path,
    project_root,
    template_path,
)
from reports import (
    export_journal_pdf,
    export_ledger_pdf,
    export_pdf_reports,
    export_reports,
)
from tax_report import (
    calculate_tax_report,
    corporate_tax_rate,
    generate_tax_report_csv,
    generate_tax_report_pdf,
    shareholder_lines,
)
from vat_rate_review import generate_vat_review_csv, load_verified_vat_splits
from vat_report import (
    calculate_vat,
    generate_vat_report_csv,
    generate_vat_report_pdf,
    reduced_14_vat_rate_label,
    standard_vat_rate_label,
)

# Pankkitiliä koskevan korjaustositteen etuliite (säilyy rebuildissa).
CORRECTION_PREFIX = "KO"

def parse_decimal(val):
    if val is None:
        return Decimal("0.00")
    if isinstance(val, (int, Decimal)):
        return Decimal(val)
    if isinstance(val, float):
        return Decimal(str(val))
    val_str = str(val).strip().replace(",", ".").replace(" ", "")
    if not val_str or val_str == "nan":
        return Decimal("0.00")
    try:
        return Decimal(val_str)
    except InvalidOperation:
        return Decimal("0.00")


def get_tili_num(r):
    tili = r.get("Tili", "")
    if not tili:
        return ""
    parts = tili.split()
    return parts[0] if parts else ""


def load_chart_of_accounts(root_dir):
    accounts = {}
    tilikartta_path = template_path(root_dir, "tilikartta.csv")
    if not os.path.exists(tilikartta_path):
        return accounts
    with open(tilikartta_path, "r", encoding="utf-8") as f:
        first_line = f.readline()
        delimiter = ";" if ";" in first_line else ","
        f.seek(0)
        reader = csv.reader(f, delimiter=delimiter)
        for parts in reader:
            if len(parts) >= 2:
                num = parts[0].strip()
                name = parts[1].strip().strip('"')
                if num.isdigit():
                    accounts[num] = name
    return accounts


def company_address(config):
    """Postiosoite yhdelle riville laskuttajan tiedoista."""
    seller = config.get("laskuttaja") or {}
    street = (seller.get("katuosoite") or "").replace("\n", ", ")
    town = " ".join(x for x in (seller.get("postinumero"), seller.get("postitoimipaikka")) if x)
    return ", ".join(x for x in (street, town) if x)


def deep_merge(default, loaded):
    merged = {}
    for key, val in default.items():
        if key not in loaded:
            merged[key] = val
        elif isinstance(val, dict) and isinstance(loaded[key], dict):
            merged[key] = deep_merge(val, loaded[key])
        else:
            merged[key] = loaded[key]
    for key, val in loaded.items():
        if key not in merged:
            merged[key] = val
    return merged


def resolve_vat_rates(config, tx_date):
    """Palauttaa tapahtumapäivänä voimassa olevat verokannat.

    Avaimet ovat muotoa before_YYYY_MM_DD ja after_YYYY_MM_DD. Voimaan tulee
    viimeisin after-epookki, jonka päivämäärä on <= tapahtumapäivä; sitä
    aiemmille päiville käytetään before-epookkia.

    Aiemmin tässä oli kiinteä kahden haaran vertailu päivään 2024-09-01, joten
    taulukko ei voinut ilmaista alennetun kannan muutosta 14 %:sta 13,5 %:iin
    1.1.2026 lainkaan.
    """
    table = config.get("vat_rates", {}) or {}

    epochs = []
    for key, rates in table.items():
        m = re.match(r"^after_(\d{4})_(\d{2})_(\d{2})$", key)
        if m:
            epochs.append(
                (date(int(m.group(1)), int(m.group(2)), int(m.group(3))), rates)
            )
    epochs.sort(key=lambda pair: pair[0])

    current = None
    for start, rates in epochs:
        if tx_date >= start:
            current = rates
    if current is not None:
        return current

    for key, rates in table.items():
        if key.startswith("before_"):
            return rates
    return {}


# Kuinka suuri osuus summasta saa erottaa maksun laskusta. Ero on käytännössä
# aina osuus eikä kiinteä kulu: tippi, vero tai valuuttakurssi.
PAYMENT_TOLERANCE_SHARE = Decimal("0.30")

# Yläraja isoille summille. Kolmasosa tuhannen euron laskusta olisi mieletön
# haarukka, ja isoilla summilla ero on taas kiinteä pankkikulu.
PAYMENT_TOLERANCE_CAP = Decimal("15.00")


def payment_tolerance(amount, other=None):
    """Kuinka paljon maksu saa poiketa laskun summasta ollakseen sama tapahtuma.

    Kiinteä 15 euroa oli pienillä summilla katastrofaalinen: se hyväksyi minkä
    tahansa alle 15 euron maksun minkä tahansa alle 15 euron ostolaskun
    suoritukseksi. Niin kävi oikeasti - Googlen 0,38 euron pilvimaksu
    kiinnittyi Applen 9,99 euron iCloud-kulukorvaukseen.

    Pelkkä prosentti summasta taas oli liian tiukka. Käsin kirjattu tosite ja
    kortilta veloitettu summa eroavat toisistaan osuudella, ei sentillä:

      Kahvit w/Clive Thompson  10,37 EUR kirjattu, 11,81 veloitettu (+15,0 %)
      Sama toisella kupilla     5,17 EUR kirjattu,  5,98 veloitettu (+16,9 %)

    Molemmat ovat Squaren tippipainikkeita amerikkalaisessa kahvilassa. Sama
    kokoluokka syntyy verosta ja valuuttakurssista.

    Siksi haarukka on kolmasosa suuremmasta summasta, katossa entinen 15 euroa.
    Se päästää läpi tipin ja veron mutta ei kertaluokan eroa: 0,38 ja 9,99
    eivät mahdu samaan haarukkaan millään osuudella.
    """
    amount = abs(Decimal(str(amount)))
    if other is not None:
        amount = max(amount, abs(Decimal(str(other))))
    return min(
        PAYMENT_TOLERANCE_CAP,
        max(Decimal("0.05"), amount * PAYMENT_TOLERANCE_SHARE),
    )


def word_in(word, text):
    """Osuuko sana kokonaisena sanana, ei osajonona.

    Osajonovertailu yhdisti "cloud"in sanaan "iCloud" ja liitti Googlen
    pilvimaksun Applen tilaukseen. Selitteessä on kymmeniä sanoja, ja
    lyhyt osajono osuu ennemmin tai myöhemmin johonkin.
    """
    return re.search(rf"(?<![0-9a-zåäö]){re.escape(word)}(?![0-9a-zåäö])", text) is not None


def resolve_transaction_details(desc, is_outgoing, tx_date, config):
    rules = (
        config.get("outgoing_rules", [])
        if is_outgoing
        else config.get("incoming_rules", [])
    )
    default_acc = (
        config.get("default_outgoing_account", "8560 Rahaliikenteen kulut")
        if is_outgoing
        else config.get("default_incoming_account", "2941 Velat osakkaille")
    )

    matched_acc = default_acc
    vat_type = "none"
    is_reverse_charge = False

    haystack = merchant_key(desc)
    for rule in rules:
        if any(merchant_key(k) in haystack for k in rule["keywords"]):
            matched_acc = rule.get("account", default_acc)
            vat_type = rule.get("vat_type", "none")
            is_reverse_charge = rule.get("is_reverse_charge", False)

            # Check sub-rules if any
            if "sub_rules" in rule:
                for sub in rule["sub_rules"]:
                    if merchant_key(sub["keyword"]) in haystack:
                        matched_acc = sub.get("account", matched_acc)
                        if "vat_type" in sub:
                            vat_type = sub["vat_type"]
                        if "is_reverse_charge" in sub:
                            is_reverse_charge = sub["is_reverse_charge"]
                        break
            break

    # Resolve VAT rate based on date
    rates = resolve_vat_rates(config, tx_date)

    vat_rate = Decimal(str(rates.get(vat_type, 0.0)))

    return matched_acc, vat_rate, is_reverse_charge


# Eläkeyhtiöt kokonaisina sanoina. Alimerkkijonona "elo" osui sanaan
# "elokuu" ja "varma" sanaan "varmasti": elokuussa päivätty lasku tai
# "varmasti"-sana riitti käynnistämään eläkeluokittelun ja kelpuutti PDF:n
# eläkeyhtiön laskuksi. Yhtiön nimi on selitteessä ja laskulla aina
# erillisenä sanana ("Työeläkevakuutusyhtiö Elo"), joten sanaraja ei
# pudota yhtään oikeaa osumaa.
PENSION_INSURERS = re.compile(r"\b(varma|ilmarinen|elo)\b")


def check_pension_pdf_type(b_date, amount, desc, year_dir):
    """Onko eläkemaksu YEL (6100) vai TyEL (6130), laskun PDF:stä päätellen.

    Käy läpi kuitit/ ja tositteet/ ja etsii eläkeyhtiön laskun, jossa on
    tämä summa. Aiemmin jokainen kutsu purki jokaisen PDF:n alusta - se
    oli kolme neljäsosaa koko jälleenrakennuksen ajasta, vaikka kutsuja
    oli vain kuusi. Teksti tulee nyt pdf_text_cachesta, jonka puuttuvien
    tositteiden tarkistus on usein jo täyttänyt.

    Teksti on välimuistissa pienillä kirjaimilla. Haettavat ovat
    avainsanoja ja summia, joihin kirjainkoolla ei ole merkitystä, joten
    tulos on sama kuin alkuperäisellä isojen kirjainten vertailulla.
    """
    import pdf_text_cache

    amt_str = f"{abs(amount):.2f}".replace(".", ",")
    amt_dot = f"{abs(amount):.2f}"

    cache = pdf_text_cache.load()
    changed = False
    result = None
    try:
        for d in (os.path.join(year_dir, "kuitit"), os.path.join(year_dir, "tositteet")):
            if not os.path.exists(d):
                continue
            for root, _, files in os.walk(d):
                for f in files:
                    if not f.endswith(".pdf"):
                        continue
                    text, fresh = pdf_text_cache.text_of(os.path.join(root, f), cache)
                    changed = changed or fresh
                    if text is None:
                        continue
                    # Laskussa on oltava juuri tämän maksun summa. Ehdossa oli
                    # aiemmin kovakoodattuna myös 203,38 - kuukauden YEL-maksu -
                    # jolloin yksi YEL-lasku kelpasi minkä tahansa eläkemaksun
                    # perusteeksi ja olisi tehnyt TyEL-maksustakin YEL-maksun.
                    if PENSION_INSURERS.search(text) and (
                        amt_str in text or amt_dot in text
                    ):
                        if "yel" in text and "tyel" not in text:
                            result = "6100 YEL-maksut"
                        elif "tyel" in text:
                            result = "6130 TyEL-maksut"
                        if result:
                            return result
    finally:
        if changed:
            pdf_text_cache.save(cache)
    return result


def merchant_key(text):
    """Selite vertailumuodossa: tähden ympäriltä välit pois.

    Korttitapahtuman kauppiastunnus tulee Wiseltä kahdella tavalla, eikä
    kumpikaan ole väärin: "Google*Cloud Mxxwml" ja "Google *Cloud Qnqjfv"
    ovat sama kauppias. Ilman normalisointia sääntö osuu toiseen ja jättää
    toisen oletustilille - niin kävi kesäkuun pilvimaksulle, joka jäi
    yksin tilille 8560 muiden mentyä tilille 7660.

    Sama vaihtelu näkyy muillakin ("Anthropic* Claude Sub"), joten
    muunnelmien luetteloiminen sääntöihin olisi loputon työ.
    """
    return re.sub(r"\s*\*\s*", "*", (text or "").lower())


def resolve_vat_category(desc, config):
    for rule in config.get("outgoing_rules", []):
        if any(k.lower() in desc.lower() for k in rule["keywords"]) and "vat_category" in rule:
            return rule["vat_category"]
    # Fallback to the old hardcoded list to preserve compatibility with untagged rules
    desc_lower = desc.lower()
    if any(
        k in desc_lower
        for k in [
            "hetzner",
            "google workspace",
            "gsuite",
            "google toukokuu",
            "g-suite",
            "github",
        ]
    ):
        return "eu_service"
    elif "bloomsbury" in desc_lower:
        return "noneu_goods"
    else:
        return "noneu_service"


def read_prior_journal(path):
    """Edellisen vuoden päiväkirja riveinä. Suojaus puretaan vain merkityltä
    (omalta) tiedostolta."""
    with open(path, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter=";")
        # Rivikohtainen merkki: päiväkirjassa on käsin kirjoitettuja ja
        # ohjelman lisäämiä rivejä sekaisin.
        return [
            {k: unescape_if_marked(v, row_marked(raw_row)) for k, v in raw_row.items()}
            for raw_row in reader
        ]


def read_prior_ledger(path):
    """Edellisen vuoden pääkirja riveinä.

    Pakolliset sarakkeet tarkistetaan ennen rivien lukua: puuttuva sarake ei
    saa muuttua nollasaldoksi vaan nostaa virheen.
    """
    rows = []
    with open(path, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter=";")
        missing = [
            c
            for c in ("Tilin numero", "Debet €", "Kredit €", "Saldo €")
            if c not in (reader.fieldnames or [])
        ]
        if missing:
            raise ValueError(f"pääkirjasta puuttuu sarake: {', '.join(missing)}")
        marked = is_marked(reader.fieldnames)
        for raw_row in reader:
            row = {k: unescape_if_marked(v, marked) for k, v in raw_row.items()}
            rows.append(
                {
                    "Tilin numero": (row.get("Tilin numero") or "").strip(),
                    "Tilin nimi": (row.get("Tilin nimi") or "").strip(),
                    "Pvm": (row.get("Pvm") or "").strip(),
                    "Tosite": (row.get("Tosite") or "").strip(),
                    "Selite": (row.get("Selite") or "").strip(),
                    "Debet": parse_decimal(row.get("Debet €")),
                    "Kredit": parse_decimal(row.get("Kredit €")),
                    "Saldo": parse_decimal(row.get("Saldo €")),
                }
            )
    return rows


def get_voucher_total_amount(rows):
    total = Decimal("0.00")
    for r in rows:
        deb_str = r.get("Debet €", "").replace(",", ".").replace(" ", "")
        total += parse_decimal(deb_str) if deb_str else Decimal("0.00")
    return total


def find_statement_file(year_dir, account_id):
    """Yhden tilin tuorein tiliote.

    Haku on paths.pyssä, koska sama haku tarvitaan myös main.py:ssä.
    Kahtena kappaleena ne ehtivät erota: tämä osasi katsoa
    tiliotteet/ajantasaiset/-hakemistoon, main.py ei, ja
    täsmäytysnäkymä jäi ilman pankkiaineistoa.
    """
    return paths_find_statement_file(year_dir, account_id)



def pair_own_transfers(bank_txs, registry, own_names, own_ibans, max_days=5):
    """Siirrot omien pankkien välillä: {(kirjanpitotili, tunniste)}.

    Pankkien tunnisteet eivät ole samoja (Holvin UUID, Wisen TRANSFER-...),
    joten pari tunnistetaan summasta, päivästä ja vastapuolesta: summat
    vastakkaiset, päivät enintään max_days erillään, ja jommassakummassa
    rivissä vastapuolena oma yritys tai oma IBAN. Saman pankin tilien
    siirrot (Wisen jarit) hoitaa jo yhteinen tunniste, joten pareja haetaan
    vain eri pankkien käyttötilien väliltä.
    """
    names = [n.lower() for n in own_names if n]
    ibans = {i.replace(" ", "").upper() for i in own_ibans if i}

    def mentions_self(tx):
        text = " ".join(
            str(tx.get(k) or "") for k in ("Description", "Payer Name", "Payee Name")
        ).lower()
        acct = str(tx.get("Payee Account Number") or "").replace(" ", "").upper()
        return any(n in text for n in names) or (acct and acct in ibans)

    checking = [a for a in registry if a.role == "checking"]
    legs = []
    for a in checking:
        for tx in bank_txs.get(a.ledger, []):
            try:
                amount = Decimal(str(tx.get("Amount") or "0"))
                day = parse_date(tx["Date"])
            except (InvalidOperation, ValueError, KeyError):
                continue
            legs.append((a, (tx.get("TransferWise ID") or "").strip(), amount, day, mentions_self(tx)))

    candidates = []
    for i, (a1, id1, amt1, d1, self1) in enumerate(legs):
        if amt1 >= 0:
            continue
        for a2, id2, amt2, d2, self2 in legs[:i] + legs[i + 1:]:
            if a2.bank == a1.bank or amt1 + amt2 != 0 or not (self1 or self2):
                continue
            gap = abs((d2 - d1).days)
            if gap <= max_days:
                candidates.append((gap, d1, a1.ledger, id1, a2.ledger, id2))

    paired, used = set(), set()
    for _, _, l1, id1, l2, id2 in sorted(candidates):
        if (l1, id1) in used or (l2, id2) in used:
            continue
        used.update({(l1, id1), (l2, id2)})
        paired.update({(l1, id1), (l2, id2)})
    return paired


def find_original_sub_voucher(
    b_date,
    b_amt,
    b_desc,
    b_id,
    b_fee,
    b_ref,
    orig_sub_vouchers,
    matched_sub_vouchers,
    bank_accounts,
    year,
    own_account,
    fx_accounts=(),
):
    # 0. Match by Payment Reference (e.g. "KL16" matches voucher code "KL16/25")
    if b_ref:
        ref_clean = b_ref.strip().upper()
        for sub_key, rows in orig_sub_vouchers.items():
            if sub_key in matched_sub_vouchers:
                continue
            v_code = sub_key[0]  # Tosite code, e.g. "KL16/25"
            v_prefix = v_code.split("/")[0].upper()
            if ref_clean == v_prefix or (ref_clean + f"/{year[-2:]}") == v_code.upper():
                v_touches_bank = any(get_tili_num(r) in bank_accounts for r in rows)
                if not v_touches_bank:
                    liab_sum = Decimal("0.00")
                    for r in rows:
                        if get_tili_num(r) in ["2871", "2941"]:
                            kred = parse_decimal(r.get("Kredit €"))
                            deb = parse_decimal(r.get("Debet €"))
                            if kred > Decimal("0.00"):
                                liab_sum += kred - deb
                    if abs(abs(b_amt) - liab_sum) < Decimal("5.00"):
                        return sub_key
                else:
                    pankki_sum = sum(
                        (
                            parse_decimal(r.get("Debet €"))
                            - parse_decimal(r.get("Kredit €"))
                        )
                        for r in rows
                        if get_tili_num(r) == own_account
                    )
                    if abs(abs(b_amt) - abs(pankki_sum)) < Decimal("5.00"):
                        return sub_key

    # 1. Match by ID
    if b_id:
        for sub_key, rows in orig_sub_vouchers.items():
            if sub_key in matched_sub_vouchers:
                continue
            has_id = False
            for r in rows:
                selite = r.get("Selite", "")
                if (
                    b_id in selite
                    or b_id.replace("CARD-", "") in selite
                    or b_id.replace("TRANSFER-", "") in selite
                ):
                    has_id = True
                    break
            if has_id:
                v_sum = get_voucher_total_amount(rows)
                if abs(abs(b_amt) - v_sum) < Decimal("15.00"):
                    pvm = rows[0].get("Pvm")
                    if pvm:
                        try:
                            l_date = parse_date(pvm)
                            if abs((b_date - l_date).days) <= 10:
                                # Look for a better amount match in the same tosite
                                best_key = sub_key
                                for alt_key, alt_rows in orig_sub_vouchers.items():
                                    if (
                                        alt_key[0] == sub_key[0]
                                        and alt_key not in matched_sub_vouchers
                                    ):
                                        alt_sum = get_voucher_total_amount(alt_rows)
                                        if abs(abs(b_amt) - alt_sum) < abs(
                                            abs(b_amt)
                                            - get_voucher_total_amount(
                                                orig_sub_vouchers[best_key]
                                            )
                                        ):
                                            best_key = alt_key
                                return best_key
                        except ValueError:
                            pass

    # 2. Match by exact bank sum for 1910 (taking fee into account)
    net_b_amt = (b_amt + b_fee) if b_amt < Decimal("0.00") else (b_amt - b_fee)
    for sub_key, rows in orig_sub_vouchers.items():
        if sub_key in matched_sub_vouchers:
            continue
        if any(get_tili_num(r) in fx_accounts for r in rows):
            continue
        pankki_rows = [r for r in rows if get_tili_num(r) == own_account]
        if not pankki_rows:
            continue
        pankki_sum = Decimal("0.00")
        for r in pankki_rows:
            deb = parse_decimal(r.get("Debet €"))
            kred = parse_decimal(r.get("Kredit €"))
            pankki_sum += deb - kred

        pvm = rows[0]["Pvm"]
        if pvm:
            try:
                l_date = parse_date(pvm)
                if abs((b_date - l_date).days) <= 15 and (abs(net_b_amt - pankki_sum) < Decimal("0.02") or abs(b_amt - pankki_sum) < Decimal("0.02")):
                    return sub_key
            except ValueError:
                pass

    # 3. Match by base amount for purchase invoices (vouchers that credit 2871/2941 but have no bank line)
    if b_amt < Decimal("0.00"):
        target_amount = -b_amt
        for sub_key, rows in orig_sub_vouchers.items():
            if sub_key in matched_sub_vouchers:
                continue
            v_touches_bank = False
            for r in rows:
                if get_tili_num(r) in bank_accounts:
                    v_touches_bank = True
                    break
            if v_touches_bank:
                continue

            has_liab_credit = False
            liab_sum = Decimal("0.00")
            for r in rows:
                tili = get_tili_num(r)
                if tili in ["2871", "2941"]:
                    kred = parse_decimal(r.get("Kredit €"))
                    deb = parse_decimal(r.get("Debet €"))
                    if kred > Decimal("0.00"):
                        has_liab_credit = True
                        liab_sum += kred - deb

            if has_liab_credit and abs(target_amount - liab_sum) < payment_tolerance(target_amount, liab_sum):
                pvm = rows[0]["Pvm"]
                if pvm:
                    try:
                        l_date = parse_date(pvm)
                        if -5 <= (b_date - l_date).days <= 30:
                            v_desc = rows[0]["Selite"].lower()
                            b_desc_clean = b_desc.lower()
                            words = [
                                w
                                for w in re.split(r"\W+", b_desc_clean)
                                if len(w) >= 4
                                and w
                                not in [
                                    "card",
                                    "transaction",
                                    "issued",
                                    "transfer",
                                    "wise",
                                ]
                            ]
                            matching_word = False
                            for w in words:
                                if word_in(w, v_desc):
                                    matching_word = True
                                    break
                            if matching_word or abs((b_date - l_date).days) <= 2:
                                return sub_key
                    except ValueError:
                        pass

    # 4. Match by base amount for sales invoices (vouchers that debit 1701 but have no bank line)
    if b_amt > Decimal("0.00"):
        target_amount = b_amt
        for sub_key, rows in orig_sub_vouchers.items():
            if sub_key in matched_sub_vouchers:
                continue
            v_touches_bank = False
            for r in rows:
                if get_tili_num(r) in bank_accounts:
                    v_touches_bank = True
                    break
            if v_touches_bank:
                continue

            has_1701_debit = False
            receivable_sum = Decimal("0.00")
            for r in rows:
                tili = get_tili_num(r)
                if tili == "1701":
                    kred = parse_decimal(r.get("Kredit €"))
                    deb = parse_decimal(r.get("Debet €"))
                    if deb > Decimal("0.00"):
                        has_1701_debit = True
                        receivable_sum += deb - kred

            if has_1701_debit and abs(target_amount - receivable_sum) < payment_tolerance(target_amount, receivable_sum):
                pvm = rows[0]["Pvm"]
                if pvm:
                    try:
                        l_date = parse_date(pvm)
                        if -5 <= (b_date - l_date).days <= 45:
                            v_desc = rows[0]["Selite"].lower()
                            b_desc_clean = b_desc.lower()
                            words = [
                                w
                                for w in re.split(r"\W+", b_desc_clean)
                                if len(w) >= 4
                                and w
                                not in [
                                    "card",
                                    "transaction",
                                    "issued",
                                    "transfer",
                                    "wise",
                                    "received",
                                    "money",
                                    "from",
                                ]
                            ]
                            matching_word = False
                            for w in words:
                                if word_in(w, v_desc):
                                    matching_word = True
                                    break
                            if matching_word or abs((b_date - l_date).days) <= 2:
                                return sub_key
                    except ValueError:
                        pass
    return None


def parse_date(date_str):
    """Parses date string into datetime.date object.

    Optimized fast path: direct slicing and integer conversion for the 3 standard
    10-character date formats (DD.MM.YYYY, YYYY-MM-DD, DD-MM-YYYY) avoids expensive
    datetime.strptime() parsing and exception-driven format cycling.
    Yields an ~8-10x speedup for typical date parsing calls.
    Falls back to datetime.strptime for backwards compatibility.
    """
    s = date_str.strip()
    if len(s) == 10:
        try:
            if s[2] == "." and s[5] == ".":
                return date(int(s[6:10]), int(s[3:5]), int(s[0:2]))
            elif s[4] == "-" and s[7] == "-":
                return date(int(s[0:4]), int(s[5:7]), int(s[8:10]))
            elif s[2] == "-" and s[5] == "-":
                return date(int(s[6:10]), int(s[3:5]), int(s[0:2]))
        except ValueError:
            pass
    for fmt in ("%d.%m.%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Cannot parse date {date_str}")


def parse_datetime(dt_str):
    """Parses datetime string into datetime.datetime object.

    Optimized fast path: direct integer extraction for standard timestamp and
    date formats avoids expensive datetime.strptime() overhead and exception-driven
    fallback cascades in sorting keys and reconciliation loops (~20x speedup).
    Falls back to datetime.strptime for backwards compatibility.
    """
    s = dt_str.strip()
    n = len(s)
    if n >= 19:
        try:
            if s[10] == " ":
                if s[2] == "-" and s[5] == "-":
                    year, month, day = int(s[6:10]), int(s[3:5]), int(s[0:2])
                elif s[4] == "-" and s[7] == "-":
                    year, month, day = int(s[0:4]), int(s[5:7]), int(s[8:10])
                else:
                    year = 0

                if year and s[13] == ":" and s[16] == ":":
                    hour, minute, second = int(s[11:13]), int(s[14:16]), int(s[17:19])
                    if n == 19:
                        return datetime(year, month, day, hour, minute, second)
                    elif s[19] == ".":
                        frac = s[20:]
                        if frac.isdigit() and 1 <= len(frac) <= 6:
                            microsecond = int(frac.ljust(6, "0"))
                            return datetime(year, month, day, hour, minute, second, microsecond)
        except ValueError:
            pass
    elif n == 10:
        try:
            if s[2] == "." and s[5] == ".":
                return datetime(int(s[6:10]), int(s[3:5]), int(s[0:2]))
            elif s[4] == "-" and s[7] == "-":
                return datetime(int(s[0:4]), int(s[5:7]), int(s[8:10]))
            elif s[2] == "-" and s[5] == "-":
                return datetime(int(s[6:10]), int(s[3:5]), int(s[0:2]))
        except ValueError:
            pass

    for fmt in [
        "%d-%m-%Y %H:%M:%S.%f",
        "%d-%m-%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%d-%m-%Y",
        "%d.%m.%Y",
        "%Y-%m-%d",
    ]:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise ValueError(f"Cannot parse datetime {dt_str}")


def format_amount(val):
    if abs(val) < Decimal("0.001"):
        return ""
    return f"{val:.2f}".replace(".", ",")


def load_closing_balances(ledger_path):
    balances = {}
    if not os.path.exists(ledger_path):
        return balances

    final_saldos = {}
    with open(ledger_path, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter=";")
        for row in reader:
            acc_num = row["Tilin numero"].strip()
            acc_name = row["Tilin nimi"].strip()
            saldo_str = row["Saldo €"]
            saldo = parse_decimal(saldo_str)
            final_saldos[acc_num] = {"name": acc_name, "saldo": saldo}

    prior_year_revenue = Decimal("0.00")
    prior_year_expenses = Decimal("0.00")
    prior_year_financial = Decimal("0.00")

    for acc_num, info in final_saldos.items():
        saldo = info["saldo"]
        if acc_num.startswith(("1", "2")):
            balances[acc_num] = info
        elif acc_num.startswith("3"):
            prior_year_revenue += saldo
        elif (
            acc_num.startswith(("4", "5", "6", "7", "8"))
        ):
            prior_year_expenses += saldo
        elif acc_num.startswith("9"):
            prior_year_financial += saldo

    net_profit = prior_year_revenue - prior_year_expenses + prior_year_financial

    # Roll over 2371 to 2251 (if present as a real account in ledger)
    if "2371" in balances:
        val = balances.pop("2371")
        net_profit += val["saldo"]

    if "2251" in balances:
        balances["2251"]["saldo"] += net_profit
    else:
        balances["2251"] = {
            "name": "Edellisten tilikausien voitto/tappio",
            "saldo": net_profit,
        }

    return balances


FEE_ACCOUNT = "8560 Rahaliikenteen kulut"


def settlement_lines(date_str, tosite, desc, b_amt, fee, counter_acc, is_purchase,
                     bank_account):
    """Vientirivit laskulle, joka maksettiin tai jonka maksu saatiin Wisen kautta.

    Alkuperäisellä tositteella ei ole pankkiriviä - lasku on kirjattu velaksi
    (2871/2941) tai saamiseksi (1701) - joten maksutapahtuma rakennetaan tässä
    tiliotteen riviltä.

    Wise vähentää palkkion itse tapahtumasta, joten pankin liike ja laskun
    summa eivät ole sama luku. Palkkio on aina kulu meille, kumpaan suuntaan
    raha liikkuukin:

        maksu ulos   pankki -100, velka  95, palkkio 5   (velka = |b_amt| - fee)
        maksu sisään pankki +100, saaminen 105, palkkio 5 (saaminen = |b_amt| + fee)

    Myyntisaamisen puoli hyvitettiin aiemmin summalla b_amt - fee, vaikka
    palkkio veloitettiin erikseen tilille 8560. Tosite meni tällöin epätasapainoon
    tasan 2 x fee verran. Haara ei ole vielä osunut oikeaan aineistoon - yksikään
    tosite tilikausilla 2025 ja 2026 ei koske sekä tiliä 1701 että 8560 - joten
    kirjanpito ei ole siitä vääristynyt, mutta ensimmäinen Wisen kautta maksettu
    myyntilasku olisi kaatanut täsmäytyksen.

    Palautuksissa (raha liikkuu odottamattomaan suuntaan) palkkiota ei kirjata
    lainkaan. Tosite pysyy tasapainossa, mutta mahdollinen palkkio jää kulukirjaamatta.
    """
    zero = Decimal("0.00")

    def row(account, selite, debet, kredit):
        return {
            "Pvm": date_str,
            "Tosite": tosite,
            "Tili": account,
            "Selite": selite,
            "Debet €": debet,
            "Kredit €": kredit,
        }

    def fee_row():
        return row(FEE_ACCOUNT, f"Wise fee for {desc}", fee, zero)

    if is_purchase:
        if b_amt > zero:
            # Palautus ostolaskusta: raha tulee takaisin, velka pienenee.
            return [
                row(bank_account, desc, b_amt, zero),
                row(counter_acc, desc, zero, b_amt),
            ]
        lines = [
            row(bank_account, desc, zero, -b_amt),
            row(counter_acc, desc, -b_amt - fee, zero),
        ]
        if fee > zero:
            lines.append(fee_row())
        return lines

    if b_amt > zero:
        lines = [
            row(bank_account, desc, b_amt, zero),
            row(counter_acc, desc, zero, b_amt + fee),
        ]
        if fee > zero:
            lines.append(fee_row())
        return lines

    # Palautus myyntilaskusta: raha lähtee takaisin, saaminen palautuu.
    return [
        row(bank_account, desc, zero, -b_amt),
        row(counter_acc, desc, -b_amt, zero),
    ]


def resolve_previous_period(year, root_dir, periods=None):
    """Edellinen tilikausi ja rakennetaanko se: (nimi, rakennetaanko).

    Nimi tulee tilikausien rajapaivien jarjestyksesta. Maarittelemattomassa
    asennuksessa palataan vanhaan arvaukseen year - 1, jotta kayttaytyminen
    sailyy ennallaan.

    Rakennetaan vain jos edellisen tilikauden hakemisto on olemassa. Tama
    ehto on se, joka rajaa rekursion: ilman sita puuttuva hakemisto johti
    main():n kutsuun yha varhaisemmille vuosille, eika ensimmaisella
    tilikaudella ollut mitaan mika olisi pysayttanyt ketjun.
    """
    prev_period = previous_period(year, periods)
    if prev_period is not None:
        prev_year = prev_period.label
    elif is_defined(year, periods):
        prev_year = None  # maaritelty ja ensimmainen: edellista ei ole
    else:
        prev_year = str(int(year) - 1) if str(year).isdigit() else None

    if prev_year is None:
        return None, False
    return prev_year, os.path.isdir(os.path.join(root_dir, prev_year))


def _p_start(label):
    """Tilikauden ensimmainen paiva suomalaisittain."""
    return period_for_label(str(label)).start.strftime("%d.%m.%Y")


def _p_end(label):
    """Tilikauden viimeinen paiva suomalaisittain."""
    return period_for_label(str(label)).end.strftime("%d.%m.%Y")


ACCOUNT_NAMES = {}
root_dir = project_root()


def main(year=None, finalize=False, force=False):
    global ACCOUNT_NAMES

    if year is None:
        import argparse

        parser = argparse.ArgumentParser(
            description="Rebuild accounting for a given year."
        )
        parser.add_argument(
            "--year",
            type=str,
            default="2025",
            help="Fiscal year to process (e.g. 2025)",
        )
        parser.add_argument(
            "--finalize",
            action="store_true",
            help="Renumber vouchers sequentially chronologically",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Rebuild even if the fiscal year is locked (overwrites filed reports)",
        )
        args, _ = parser.parse_known_args()
        year = args.year
        finalize = args.finalize
        force = args.force

    print(f"Starting accounting reconstruction for year {year}...")

    ACCOUNT_NAMES = load_chart_of_accounts(root_dir)

    default_config = {
        # Omat pankkitilit lisätään täsmäytyksessä (bank_accounts.py).
        "sallitut_vastatilit": [
            1701,
            2801,
            1705,
            2901,
            2939,
            1777,
            2189,
        ],
        "incoming_rules": [],
        "outgoing_rules": [],
        "default_incoming_account": "2941 Velat osakkaille",
        "default_outgoing_account": "8560 Rahaliikenteen kulut",
        "vat_rates": {
            "before_2024_09_01": {
                "standard": 0.24,
                "reduced_14": 0.14,
                "reduced_10": 0.10,
                "none": 0.0,
            },
            # Alennettu kanta laski 14 %:sta 13,5 %:iin 1.1.2026. Sanoma- ja
            # aikakauslehdet (8460) pysyivät 10 %:ssa koko ajan.
            "after_2026_01_01": {
                "standard": 0.255,
                "reduced_14": 0.135,
                "reduced_10": 0.10,
                "none": 0.0,
            },
            "after_2024_09_01": {
                "standard": 0.255,
                "reduced_14": 0.14,
                "reduced_10": 0.10,
                "none": 0.0,
            },
        },
        "budget": {
            "LIIKEVAIHTO": 3000.0,
            "MATERIAALIT JA PALVELUT": 500.0,
            "HENKILÖSTÖKULUT": 1000.0,
            "LIIKETOIMINNAN MUUT KULUT": 800.0,
        },
    }

    config_path = normalize_path(os.path.join(root_dir, "rebuild_config.json"))
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            loaded_config = json.load(f)
            config = deep_merge(default_config, loaded_config)
    else:
        config = default_config

    year_dir = os.path.join(root_dir, year)
    os.makedirs(year_dir, exist_ok=True)

    lock_file_path = os.path.join(year_dir, "locked")
    if os.path.exists(lock_file_path):
        if not force:
            try:
                with open(lock_file_path, "r", encoding="utf-8") as f:
                    locked_at = f.read().strip() or "ajankohta tuntematon"
            except OSError:
                locked_at = "ajankohta tuntematon"
            raise SystemExit(
                f"Tilikausi {year} on lukittu {locked_at} eikä sitä rakenneta "
                f"uudelleen.\nLukitun kauden tilinpäätös ja veroilmoitus on jo "
                f"annettu, joten uudelleenajo ylikirjoittaisi ne raporteilla, "
                f"joita ei ole ilmoitettu.\nJos uudelleenajo on todella tarpeen: "
                f"rebuild_accounting.py --year {year} --force"
            )
        print(
            f"VAROITUS: tilikausi {year} on lukittu ({lock_file_path}); "
            "--force ohittaa lukituksen ja ylikirjoittaa raportit."
        )
        finalize = True

    verified_vat_splits = load_verified_vat_splits(os.path.join(year_dir, "alv_vahvistetut_kannat.json"))
    orig_journal_path = normalize_path(os.path.join(year_dir, "päiväkirja.csv"))
    new_journal_path = normalize_path(os.path.join(year_dir, "päiväkirja_cleaned.csv"))
    new_ledger_path = normalize_path(os.path.join(year_dir, "pääkirja_cleaned.csv"))

    # Avaavat saldot edelliselta tilikaudelta, jos sellainen on.
    #
    # Ehtona oli aiemmin year != "2025", eli taman yrityksen perustamisvuosi
    # oli kirjoitettu koodiin. Kenelle tahansa muulle se tarkoitti, etta
    # ensimmaiseltakin tilikaudelta etsittiin edellista: kun sita ei loytynyt,
    # koodi kutsui main():ia sille ja niin edelleen taaksepain. Vuodesta 2025
    # alkaen rekursio pysahtyi kovakoodattuun ehtoon, sita ennen ei mihinkaan.
    #
    # Edellinen tilikausi haetaan rajapaivien jarjestyksesta. Jos tilikausia
    # ei ole maaritelty lainkaan, palataan vanhaan arvaukseen year - 1, jotta
    # maarittelematon asennus toimii ennallaan.
    #
    # Edellinen kausi rakennetaan vain jos sen hakemisto on olemassa. Ilman
    # tata ehtoa puuttuva hakemisto johti main():n kutsuun yha varhaisemmille
    # vuosille - ensimmaisella tilikaudella loputtomasti taaksepain.
    opening_vouchers = []
    prev_year, prev_exists = resolve_previous_period(year, root_dir)
    if prev_exists:
        prev_year_dir = os.path.join(root_dir, prev_year)
        prev_ledger_path = normalize_path(
            os.path.join(prev_year_dir, "pääkirja_cleaned.csv")
        )

        if not os.path.exists(prev_ledger_path):
            print(
                f"Previous year's ledger {prev_ledger_path} not found. Rebuilding {prev_year} first..."
            )
            main(prev_year)

        balances = load_closing_balances(prev_ledger_path)

        tosite_code = f"AS1/{year[-2:]}"
        desc = f"Alkusaldot {year}"
        # Avaavat saldot kirjataan tilikauden ensimmaiselle paivalle, joka
        # ei valttamatta ole vuodenvaihde.
        date_str = period_for_label(year).start.strftime("%d.%m.%Y")

        lines = []
        for acc_num in sorted(balances.keys()):
            info = balances[acc_num]
            saldo = info["saldo"]
            if abs(saldo) < Decimal("0.001"):
                continue
            acc_name = info["name"]

            if acc_num.startswith("1"):
                if saldo > Decimal("0.00"):
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite_code,
                            "Tili": f"{acc_num} {acc_name}",
                            "Selite": desc,
                            "Debet": saldo,
                            "Kredit": Decimal("0.00"),
                        }
                    )
                else:
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite_code,
                            "Tili": f"{acc_num} {acc_name}",
                            "Selite": desc,
                            "Debet": Decimal("0.00"),
                            "Kredit": -saldo,
                        }
                    )
            elif acc_num.startswith("2"):
                if saldo > Decimal("0.00"):
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite_code,
                            "Tili": f"{acc_num} {acc_name}",
                            "Selite": desc,
                            "Debet": Decimal("0.00"),
                            "Kredit": saldo,
                        }
                    )
                else:
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite_code,
                            "Tili": f"{acc_num} {acc_name}",
                            "Selite": desc,
                            "Debet": -saldo,
                            "Kredit": Decimal("0.00"),
                        }
                    )
        if lines:
            opening_vouchers.append((tosite_code, lines))
            print(
                f"Generated opening balance voucher {tosite_code} with {len(lines)} rows."
            )

    # 1. Load all bank statements chronologically
    bank_txs = {}
    # Pankkitilit asetuksista (bank_accounts.py); oletuksena neljä Wise-tiliä.
    import bank_accounts as bank_registry

    registry = bank_registry.load(config)
    wise_accounts = {
        a.ledger: {"id": a.statement_id, "name": a.display, "account": a}
        for a in registry
    }

    for acc, info in wise_accounts.items():
        fname = find_statement_file(year_dir, info["id"])
        rows = []
        if fname:
            with open(fname, mode="r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                marked = is_marked(reader.fieldnames)
                grouped_rows = {}
                for raw_r in reader:
                    r = {k: unescape_if_marked(v, marked) for k, v in raw_r.items()}
                    tw_id = r.get("TransferWise ID", "")
                    if not tw_id:
                        rows.append(r)
                    else:
                        if tw_id not in grouped_rows:
                            grouped_rows[tw_id] = r
                        else:
                            existing = grouped_rows[tw_id]
                            # Amount
                            amt1 = (
                                Decimal(existing["Amount"])
                                if existing["Amount"]
                                else Decimal(0)
                            )
                            amt2 = Decimal(r["Amount"]) if r["Amount"] else Decimal(0)
                            existing["Amount"] = str(amt1 + amt2)

                            # Exchange To Amount
                            if (
                                "Exchange To Amount" in existing
                                and "Exchange To Amount" in r
                            ):
                                e_amt1 = (
                                    Decimal(existing["Exchange To Amount"])
                                    if existing["Exchange To Amount"]
                                    else Decimal(0)
                                )
                                e_amt2 = (
                                    Decimal(r["Exchange To Amount"])
                                    if r["Exchange To Amount"]
                                    else Decimal(0)
                                )
                                if e_amt1 or e_amt2:
                                    existing["Exchange To Amount"] = str(
                                        e_amt1 + e_amt2
                                    )

                            # Total fees
                            if "Total fees" in existing and "Total fees" in r:
                                f1 = (
                                    Decimal(existing["Total fees"])
                                    if existing["Total fees"]
                                    else Decimal(0)
                                )
                                f2 = (
                                    Decimal(r["Total fees"])
                                    if r["Total fees"]
                                    else Decimal(0)
                                )
                                if f1 or f2:
                                    existing["Total fees"] = str(f1 + f2)

                            # Keep earliest date
                            dt1 = parse_datetime(existing["Date Time"])
                            dt2 = parse_datetime(r["Date Time"])
                            if dt2 < dt1:
                                existing["Date Time"] = r["Date Time"]
                                existing["Date"] = r["Date"]

                rows.extend(grouped_rows.values())
            # Sort chronologically by Date Time
            rows.sort(key=lambda x: parse_datetime(x["Date Time"]))
            print(
                f"Loaded {len(rows)} transactions for account {acc} ({os.path.basename(fname)})"
            )
        else:
            print(
                f"Statement file for account {acc} (Wise ID {info['id']}) not found in {year_dir}."
            )
        bank_txs[acc] = rows

    # 2. Load original journal entries and group by Tosite
    orig_vouchers = {}
    if os.path.exists(orig_journal_path):
        with open(orig_journal_path, mode="r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f, delimiter=";")
            for raw_r in reader:
                marked = row_marked(raw_r)
                r = {k: unescape_if_marked(v, marked) for k, v in raw_r.items()}
                # Reclassify low-value assets to expense accounts
                tili_str = r["Tili"].strip()
                if tili_str.startswith("1201"):
                    r["Tili"] = "7680 Atk-laitehankinnat (< 3v. kalusto)"
                elif tili_str.startswith("1081"):
                    r["Tili"] = "7660 Atk-ohjelmistot, päivitykset ja ylläpito"
                elif year == "2025" and tili_str.startswith("2061"):
                    debet_val = r.get("Debet €", "").strip()
                    tosite_id = r.get("Tosite", "").strip()
                    if debet_val and debet_val not in ["", "0", "0,00", "0.00"] and tosite_id != "MT11/25":
                        r["Tili"] = "1755 Saamiset osakkailta ja omaisilta"
                tosite = r["Tosite"]
                orig_vouchers.setdefault(tosite, []).append(r)

    # Group into sub-vouchers
    orig_sub_vouchers = collections.defaultdict(list)
    bank_accounts = set(wise_accounts)
    fx_ledgers = tuple(a.ledger for a in registry if a.role == "fx")
    for tosite, rows in orig_vouchers.items():
        bank_rows = [r for r in rows if get_tili_num(r) in bank_accounts]
        if len(bank_rows) <= 1:
            orig_sub_vouchers[(tosite, "ALL")].extend(rows)
        else:
            for r in rows:
                key = (tosite, r["Pvm"].strip(), r["Selite"].strip())
                orig_sub_vouchers[key].append(r)

    print(
        f"Loaded {len(orig_vouchers)} original vouchers and grouped into {len(orig_sub_vouchers)} sub-vouchers."
    )

    # 3. Identify and separate non-bank vouchers
    non_bank_vouchers = {}
    for tosite, rows in orig_vouchers.items():
        # KO = korjaustosite pankkitilille tapahtumasta, jota tiliotteella ei
        # ole (esim. Wise Interest -rahaston tuotto säästötilillä). Säilytetään,
        # vaikka se koskee pankkitiliä; muut pankkitositteet syntyvät
        # tiliotteilta uudelleen.
        if str(tosite).startswith(CORRECTION_PREFIX):
            non_bank_vouchers[tosite] = rows
            continue
        touches_bank = False
        for r in rows:
            tili_num = get_tili_num(r)
            if tili_num in bank_accounts:
                touches_bank = True
                break
        if not touches_bank:
            non_bank_vouchers[tosite] = rows

    # Load Supporting Cast order details if present
    sc_orders_monthly = {}
    if os.path.exists(year_dir):
        for root_path, _, files_in_dir in os.walk(year_dir):
            for f_name in files_in_dir:
                if f_name.startswith("sc-") and f_name.endswith(".csv"):
                    from parsers import parse_supporting_cast_orders

                    sc_orders_monthly = parse_supporting_cast_orders(os.path.join(root_path, f_name))
                    print(f"Loaded Supporting Cast order details for {len(sc_orders_monthly)} months.")
                    break
            if sc_orders_monthly:
                break

    # Kertaluonteiset tositteet, joita ei ole pankissa eikä päiväkirjassa
    # (esim. omalla kortilla maksettu hankinta). Ne ovat konfiguraatiossa
    # tilikausittain, jotta tosite ei päädy väärälle tilikaudelle:
    #   "lisatositteet": {"2026": {"ML35/26": [{"Pvm": ..., "Tili": ..., ...}]}}
    for tosite, rows in (config.get("lisatositteet", {}).get(str(year)) or {}).items():
        non_bank_vouchers[tosite] = [{"Tosite": tosite, **row} for row in rows]
        print(f"Added one-off voucher {tosite} from configuration.")

    # 4. Generate clean bank transaction vouchers
    cleaned_vouchers = {}
    matched_sub_vouchers = set()
    carried = Settler(root_dir, year)
    # Siirtyvän oston maksut kohdistaa vain rekisteri: väljä summahaku voisi
    # liittää tositteeseen vieraan maksun.
    matched_sub_vouchers.update(k for k in orig_sub_vouchers if k[0] in carried.vouchers())


    # A. Säästötilit / jarit (rooli savings)
    for acct in (a for a in registry if a.role == "savings"):
        savings_vouchers_count = 0
        for i, tx in enumerate(bank_txs[acct.ledger]):
            amt = parse_decimal(tx["Amount"])
            date_str = parse_date(tx["Date"]).strftime("%d.%m.%Y")
            tosite = f"{acct.voucher_prefix}{i + 1:02d}/{year[-2:]}"
            desc = tx["Description"]

            lines = []
            if "Moved" in desc:
                continue
            elif "Interest" in desc or "Cashback" in desc:
                if abs(amt) > Decimal("0.001"):
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite,
                            "Tili": acct.ledger_label,
                            "Selite": desc,
                            "Debet €": amt,
                            "Kredit €": Decimal("0.00"),
                        }
                    )
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite,
                            "Tili": "9220 Korkotuotot pankkisaamisista",
                            "Selite": desc,
                            "Debet €": Decimal("0.00"),
                            "Kredit €": amt,
                        }
                    )
            else:
                is_outgoing = amt < Decimal("0.00")
                abs_amt = abs(amt)
                b_date = parse_date(tx["Date"])
                offset_acc, vat_rate, is_reverse_charge = resolve_transaction_details(
                    desc, is_outgoing, b_date, config
                )

                if not is_outgoing:
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite,
                            "Tili": acct.ledger_label,
                            "Selite": desc,
                            "Debet €": abs_amt,
                            "Kredit €": Decimal("0.00"),
                        }
                    )
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite,
                            "Tili": offset_acc,
                            "Selite": desc,
                            "Debet €": Decimal("0.00"),
                            "Kredit €": abs_amt,
                        }
                    )
                else:
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite,
                            "Tili": offset_acc,
                            "Selite": desc,
                            "Debet €": abs_amt,
                            "Kredit €": Decimal("0.00"),
                        }
                    )
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite,
                            "Tili": acct.ledger_label,
                            "Selite": desc,
                            "Debet €": Decimal("0.00"),
                            "Kredit €": abs_amt,
                        }
                    )

                    if vat_rate > Decimal("0.00"):
                        if is_reverse_charge:
                            vat = (abs_amt * vat_rate).quantize(Decimal("0.01"))
                            lines.append(
                                {
                                    "Pvm": date_str,
                                    "Tosite": tosite,
                                    "Tili": "1763 Arvonlisäverosaamiset",
                                    "Selite": desc,
                                    "Debet €": vat,
                                    "Kredit €": Decimal("0.00"),
                                }
                            )
                            lines.append(
                                {
                                    "Pvm": date_str,
                                    "Tosite": tosite,
                                    "Tili": "2939 Arvonlisäverovelka",
                                    "Selite": desc,
                                    "Debet €": Decimal("0.00"),
                                    "Kredit €": vat,
                                }
                            )
                        else:
                            expense_net = (abs_amt / (Decimal("1.00") + vat_rate)).quantize(
                                Decimal("0.01")
                            )
                            vat_amt = abs_amt - expense_net
                            lines[0]["Debet €"] = expense_net
                            lines.append(
                                {
                                    "Pvm": date_str,
                                    "Tosite": tosite,
                                    "Tili": "1763 Arvonlisäverosaamiset",
                                    "Selite": desc,
                                    "Debet €": vat_amt,
                                    "Kredit €": Decimal("0.00"),
                                }
                            )

            if lines:
                cleaned_vouchers[tosite] = lines
                savings_vouchers_count += 1

        print(f"Generated {savings_vouchers_count} vouchers for {acct.display} ({acct.ledger}).")

    # C. Valuuttatilit (rooli fx)
    for acct in (a for a in registry if a.role == "fx"):
        usd_vouchers_count = 0
        usd_eur_sum = Decimal("0.00")

        # Sort USD statement transactions chronologically by Date Time
        sorted_usd_txs = list(bank_txs[acct.ledger])
        sorted_usd_txs.sort(key=lambda x: parse_datetime(x["Date Time"]))

        # Run the exchange rate service
        exchange_service = ExchangeRateService()
        asyncio.run(exchange_service.fetch_all_rates())

        for i, tx in enumerate(sorted_usd_txs):
            b_date = parse_date(tx["Date"])
            date_str = b_date.strftime("%d.%m.%Y")
            tosite = f"{acct.voucher_prefix}{i + 1:02d}/{year[-2:]}"
            desc = tx["Description"]
            b_amt = Decimal(tx["Amount"])
            is_outgoing = b_amt < Decimal("0.00")

            # Convert amount to EUR
            rate = exchange_service.get_rate(b_date, acct.currency)
            if rate:
                eur_amt = (b_amt / rate).quantize(Decimal("0.01"))
            else:
                eur_amt = (b_amt / Decimal("1.08")).quantize(Decimal("0.01"))

            usd_eur_sum += eur_amt
            abs_eur_amt = abs(eur_amt)

            # Resolve offset account and ALV details
            offset_acc, vat_rate, is_reverse_charge = resolve_transaction_details(
                desc, is_outgoing, b_date, config
            )

            lines = []
            if not is_outgoing:
                # Incoming payment (e.g. refund, cashback)
                lines.append(
                    {
                        "Pvm": date_str,
                        "Tosite": tosite,
                        "Tili": acct.ledger_label,
                        "Selite": desc,
                        "Debet €": abs_eur_amt,
                        "Kredit €": Decimal("0.00"),
                    }
                )
                lines.append(
                    {
                        "Pvm": date_str,
                        "Tosite": tosite,
                        "Tili": offset_acc,
                        "Selite": desc,
                        "Debet €": Decimal("0.00"),
                        "Kredit €": abs_eur_amt,
                    }
                )
            else:
                # Outgoing payment
                lines.append(
                    {
                        "Pvm": date_str,
                        "Tosite": tosite,
                        "Tili": offset_acc,
                        "Selite": desc,
                        "Debet €": abs_eur_amt,
                        "Kredit €": Decimal("0.00"),
                    }
                )
                lines.append(
                    {
                        "Pvm": date_str,
                        "Tosite": tosite,
                        "Tili": acct.ledger_label,
                        "Selite": desc,
                        "Debet €": Decimal("0.00"),
                        "Kredit €": abs_eur_amt,
                    }
                )

                if vat_rate > Decimal("0.00"):
                    if is_reverse_charge:
                        vat = (abs_eur_amt * vat_rate).quantize(Decimal("0.01"))
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "1763 Arvonlisäverosaamiset",
                                "Selite": desc,
                                "Debet €": vat,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "2939 Arvonlisäverovelka",
                                "Selite": desc,
                                "Debet €": Decimal("0.00"),
                                "Kredit €": vat,
                            }
                        )
                    else:
                        # Extract local VAT (e.g. price includes VAT)
                        expense_net = (abs_eur_amt / (Decimal("1.00") + vat_rate)).quantize(
                            Decimal("0.01")
                        )
                        vat_amt = abs_eur_amt - expense_net
                        lines[0]["Debet €"] = expense_net
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "1763 Arvonlisäverosaamiset",
                                "Selite": desc,
                                "Debet €": vat_amt,
                                "Kredit €": Decimal("0.00"),
                            }
                        )

            if lines:
                cleaned_vouchers[tosite] = lines
                usd_vouchers_count += 1

        # Add final currency adjustment entry if there is a leftover EUR balance but USD balance is 0
        total_usd_amount = sum(Decimal(tx["Amount"]) for tx in sorted_usd_txs)
        if abs(total_usd_amount) < Decimal("0.001") and abs(usd_eur_sum) > Decimal("0.001"):
            adj_tosite = f"{acct.voucher_prefix}{len(sorted_usd_txs) + 1:02d}/{year[-2:]}"
            adj_date = parse_date(sorted_usd_txs[-1]["Date"]).strftime("%d.%m.%Y")
            adj_desc = "Valuuttakurssiero täsmäytys"

            lines = []
            if usd_eur_sum > Decimal("0.00"):
                lines.append(
                    {
                        "Pvm": adj_date,
                        "Tosite": adj_tosite,
                        "Tili": acct.ledger_label,
                        "Selite": adj_desc,
                        "Debet €": Decimal("0.00"),
                        "Kredit €": usd_eur_sum,
                    }
                )
                lines.append(
                    {
                        "Pvm": adj_date,
                        "Tosite": adj_tosite,
                        "Tili": "9620 Kurssitappiot",
                        "Selite": adj_desc,
                        "Debet €": usd_eur_sum,
                        "Kredit €": Decimal("0.00"),
                    }
                )
            else:
                lines.append(
                    {
                        "Pvm": adj_date,
                        "Tosite": adj_tosite,
                        "Tili": acct.ledger_label,
                        "Selite": adj_desc,
                        "Debet €": -usd_eur_sum,
                        "Kredit €": Decimal("0.00"),
                    }
                )
                lines.append(
                    {
                        "Pvm": adj_date,
                        "Tosite": adj_tosite,
                        "Tili": "9260 Valuuttakurssivoitot",
                        "Selite": adj_desc,
                        "Debet €": Decimal("0.00"),
                        "Kredit €": -usd_eur_sum,
                    }
                )

            cleaned_vouchers[adj_tosite] = lines
            usd_vouchers_count += 1
            print(
                f"Generated currency difference adjustment voucher {adj_tosite} for {usd_eur_sum:.2f} EUR."
            )

        print(f"Generated {usd_vouchers_count} vouchers for {acct.display} ({acct.ledger}).")

    # D. Käyttötilit (rooli checking)
    checking_vouchers_count = 0
    # Siirto päätililtä jariin näkyy molempien tiliotteissa samalla
    # tunnisteella. Tunniste kertoo vastatilin varmemmin kuin selite, jossa
    # on jarin nimi: nimen voi vaihtaa Wisessä milloin tahansa ("Moved 584.00
    # EUR to Podcast" meni kuluksi, vaikka raha siirtyi Bonustilille).
    jar_accounts = {a.ledger: a.ledger_label for a in registry if a.role == "savings"}
    jar_by_tw_id = {
        (t.get("TransferWise ID") or "").strip(): name
        for acc, name in jar_accounts.items()
        for t in bank_txs.get(acc, [])
        if (t.get("TransferWise ID") or "").strip()
    }
    transit = bank_registry.transit_account(config)
    own_transfers = pair_own_transfers(
        bank_txs,
        registry,
        [config.get("company_name", "")],
        [a.iban for a in registry] + [(config.get("laskuttaja") or {}).get("iban", "")],
    )
    for acct in (a for a in registry if a.role == "checking"):
        checking_vouchers_count = 0
        for idx, tx in enumerate(bank_txs[acct.ledger]):
            b_amt = parse_decimal(tx["Amount"])
            b_date = parse_date(tx["Date"])
            date_str = b_date.strftime("%d.%m.%Y")
            tosite = f"{acct.voucher_prefix}{idx + 1:03d}/{year[-2:]}"
            desc = tx["Description"]
            tw_id = tx["TransferWise ID"]
            pay_ref = tx.get("Payment Reference", "")
            fee = (
                parse_decimal(tx["Total fees"]) if tx.get("Total fees") else Decimal("0.00")
            )

            if (acct.ledger, tw_id.strip()) in own_transfers:
                # Oma siirto toiseen pankkiin: kumpikin pankki kirjaa oman
                # puolensa siirtotilin kautta, joka nollautuu parin myötä.
                bank_row = {"Pvm": date_str, "Tosite": tosite, "Selite": desc}
                if b_amt > 0:
                    lines = [
                        {**bank_row, "Tili": acct.ledger_label, "Debet €": b_amt, "Kredit €": Decimal("0.00")},
                        {**bank_row, "Tili": transit, "Debet €": Decimal("0.00"), "Kredit €": b_amt},
                    ]
                else:
                    lines = [
                        {**bank_row, "Tili": transit, "Debet €": -b_amt, "Kredit €": Decimal("0.00")},
                        {**bank_row, "Tili": acct.ledger_label, "Debet €": Decimal("0.00"), "Kredit €": -b_amt},
                    ]
                cleaned_vouchers[tosite] = lines
                checking_vouchers_count += 1
                continue

            if b_amt < 0:
                payee = f"{desc} {tx.get('Payee Name') or ''} {tx.get('Merchant') or ''}"
                purchase = carried.match(b_date, -b_amt - fee, payee, tw_id.strip())
                if purchase:
                    cleaned_vouchers[tosite] = settlement_lines(
                        date_str, tosite, f"{desc} {carried_marker(purchase)}", b_amt, fee,
                        purchase["tili"], is_purchase=True, bank_account=acct.ledger_label,
                    )
                    checking_vouchers_count += 1
                    continue

            # Match using the new checking-specific matcher
            matched_key = find_original_sub_voucher(
                b_date,
                b_amt,
                desc,
                tw_id,
                fee,
                pay_ref,
                orig_sub_vouchers,
                matched_sub_vouchers,
                bank_accounts,
                year,
                own_account=acct.ledger,
                fx_accounts=fx_ledgers,
            )
            lines = []

            if matched_key:
                matched_sub_vouchers.add(matched_key)
                orig_rows = orig_sub_vouchers[matched_key]

                # Check if it is a purchase invoice (no bank rows, credits 2871/2941)
                is_purchase_invoice = False
                has_bank_rows = False
                liab_acc = None
                for r in orig_rows:
                    t_num = get_tili_num(r)
                    if t_num in bank_accounts:
                        has_bank_rows = True
                    if t_num in ["2871", "2941"]:
                        kred = parse_decimal(r.get("Kredit €"))
                        if kred > Decimal("0.00"):
                            is_purchase_invoice = True
                            liab_acc = r["Tili"]

                # Check if it is a sales invoice (no bank rows, debits 1701)
                is_sales_invoice = False
                for r in orig_rows:
                    t_num = get_tili_num(r)
                    if t_num == "1701":
                        deb = parse_decimal(r.get("Debet €"))
                        if deb > Decimal("0.00"):
                            is_sales_invoice = True

                if not has_bank_rows and is_purchase_invoice and liab_acc:
                    lines.extend(
                        settlement_lines(
                            date_str, tosite, desc, b_amt, fee, liab_acc,
                            is_purchase=True,
                            bank_account=acct.ledger_label,
                        )
                    )

                elif not has_bank_rows and is_sales_invoice:
                    lines.extend(
                        settlement_lines(
                            date_str, tosite, desc, b_amt, fee,
                            "1701 Myyntisaamiset", is_purchase=False,
                            bank_account=acct.ledger_label,
                        )
                    )

                else:
                    # Standard bank voucher (has bank rows)
                    pankki_lines = []
                    offset_lines = []
                    for r in orig_rows:
                        t_num = get_tili_num(r)
                        if t_num == acct.ledger:
                            pankki_lines.append(r)
                        else:
                            offset_lines.append(r)

                    orig_pankki_amt = Decimal("0.00")
                    for r in pankki_lines:
                        deb = parse_decimal(r.get("Debet €"))
                        kred = parse_decimal(r.get("Kredit €"))
                        orig_pankki_amt += deb - kred

                    flip_signs = orig_pankki_amt * b_amt < Decimal("0.00")

                    if b_amt > Decimal("0.00"):
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": acct.ledger_label,
                                "Selite": desc,
                                "Debet €": b_amt,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                    else:
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": acct.ledger_label,
                                "Selite": desc,
                                "Debet €": Decimal("0.00"),
                                "Kredit €": -b_amt,
                            }
                        )

                    processed_offsets = []
                    offset_deb_sum = Decimal("0.00")
                    offset_kred_sum = Decimal("0.00")
                    for r in offset_lines:
                        deb = parse_decimal(r.get("Debet €"))
                        kred = parse_decimal(r.get("Kredit €"))

                        if flip_signs:
                            deb, kred = kred, deb

                        offset_deb_sum += deb
                        offset_kred_sum += kred
                        processed_offsets.append(
                            {
                                "Tili": r["Tili"],
                                "Selite": r["Selite"],
                                "Debet": deb,
                                "Kredit": kred,
                            }
                        )

                    if processed_offsets:
                        offset_net = offset_deb_sum - offset_kred_sum
                        required_offset_net = (
                            (abs(b_amt) - fee)
                            if b_amt < Decimal("0.00")
                            else -(b_amt + fee)
                        )
                        diff = required_offset_net - offset_net
                        processed_offsets[0]["Debet"] += diff

                    for r in processed_offsets:
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": r["Tili"],
                                "Selite": r["Selite"],
                                "Debet €": r["Debet"],
                                "Kredit €": r["Kredit"],
                            }
                        )

                    if fee > Decimal("0.00"):
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "8560 Rahaliikenteen kulut",
                                "Selite": f"Wise fee for {desc}",
                                "Debet €": fee,
                                "Kredit €": Decimal("0.00"),
                            }
                        )

            else:
                # Fallbacks
                if b_amt > Decimal("0.00"):
                    match_desc = f"{desc} Ref: {pay_ref}" if pay_ref else desc
                    if "stripe" in match_desc.lower() and sc_orders_monthly:
                        m_key = b_date.strftime("%Y-%m")
                        if m_key not in sc_orders_monthly:
                            p_year = b_date.year if b_date.month > 1 else b_date.year - 1
                            p_month = b_date.month - 1 if b_date.month > 1 else 12
                            m_key = f"{p_year:04d}-{p_month:02d}"

                        sc_info = sc_orders_monthly.get(m_key)
                        if sc_info:
                            m_gross = sc_info["gross"]
                            m_fees = sc_info["app_fee"] + sc_info["proc_fee"]
                            m_net = m_gross - m_fees
                            ratio = b_amt / m_net if m_net > Decimal("0.00") else Decimal("1.0")
                            gross = (m_gross * ratio).quantize(Decimal("0.01"))
                        else:
                            gross = (b_amt * Decimal("1.18")).quantize(Decimal("0.01"))

                        vat_rate = Decimal("0.255") if b_date >= date(2024, 9, 1) else Decimal("0.24")
                        sales_alv0 = (gross / (Decimal("1.00") + vat_rate)).quantize(Decimal("0.01"))
                        alv_amt = gross - sales_alv0
                        fees_amt = gross - b_amt

                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": acct.ledger_label,
                                "Selite": desc,
                                "Debet €": b_amt,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "8560 Rahaliikenteen kulut",
                                "Selite": f"Stripe/SC provisiot ({m_key})",
                                "Debet €": fees_amt,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "3000 Myynti",
                                "Selite": f"Stripe/SC bruttomyynti ({m_key})",
                                "Debet €": Decimal("0.00"),
                                "Kredit €": sales_alv0,
                            }
                        )
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "2939 Arvonlisäverovelka",
                                "Selite": f"Stripe/SC ALV 25.5% ({m_key})",
                                "Debet €": Decimal("0.00"),
                                "Kredit €": alv_amt,
                            }
                        )
                    else:
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": acct.ledger_label,
                                "Selite": desc,
                                "Debet €": b_amt,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                        offset_acc, _, _ = resolve_transaction_details(
                            match_desc, False, b_date, config
                        )
                        offset_acc = jar_by_tw_id.get(tw_id, offset_acc)
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": offset_acc,
                                "Selite": desc,
                                "Debet €": Decimal("0.00"),
                                "Kredit €": b_amt,
                            }
                        )

                else:
                    payment_amt = -b_amt
                    lines.append(
                        {
                            "Pvm": date_str,
                            "Tosite": tosite,
                            "Tili": acct.ledger_label,
                            "Selite": desc,
                            "Debet €": Decimal("0.00"),
                            "Kredit €": payment_amt,
                        }
                    )

                    match_desc = f"{desc} Ref: {pay_ref}" if pay_ref else desc
                    offset_acc, vat_rate, is_reverse_charge = resolve_transaction_details(
                        match_desc, True, b_date, config
                    )
                    if tw_id in jar_by_tw_id:
                        offset_acc = jar_by_tw_id[tw_id]
                        vat_rate, is_reverse_charge = Decimal(0), False

                    if PENSION_INSURERS.search(match_desc.lower()):
                        p_acc = check_pension_pdf_type(b_date, payment_amt, match_desc, year_dir)
                        if p_acc:
                            offset_acc = p_acc

                    net_expense = payment_amt - fee

                    if is_reverse_charge:
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": offset_acc,
                                "Selite": desc,
                                "Debet €": net_expense,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                        vat_amt = (net_expense * vat_rate).quantize(Decimal("0.01"))
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "1763 Arvonlisäverosaamiset",
                                "Selite": desc,
                                "Debet €": vat_amt,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "2939 Arvonlisäverovelka",
                                "Selite": desc,
                                "Debet €": Decimal("0.00"),
                                "Kredit €": vat_amt,
                            }
                        )
                    elif vat_rate > Decimal("0.00"):
                        expense_net = (net_expense / (Decimal("1.00") + vat_rate)).quantize(
                            Decimal("0.01")
                        )
                        vat_amt = net_expense - expense_net
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": offset_acc,
                                "Selite": desc,
                                "Debet €": expense_net,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "1763 Arvonlisäverosaamiset",
                                "Selite": desc,
                                "Debet €": vat_amt,
                                "Kredit €": Decimal("0.00"),
                            }
                        )
                    else:
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": offset_acc,
                                "Selite": desc,
                                "Debet €": net_expense,
                                "Kredit €": Decimal("0.00"),
                            }
                        )

                    if fee > Decimal("0.00"):
                        lines.append(
                            {
                                "Pvm": date_str,
                                "Tosite": tosite,
                                "Tili": "8560 Rahaliikenteen kulut",
                                "Selite": f"Wise fee for {desc}",
                                "Debet €": fee,
                                "Kredit €": Decimal("0.00"),
                            }
                        )

            if lines:
                cleaned_vouchers[tosite] = lines
                checking_vouchers_count += 1

        print(f"Generated {checking_vouchers_count} vouchers for {acct.display} ({acct.ledger}).")

    for line in carried.report():
        print(line)

    # --- SMART DEDUPLICATION FOR NON-BANK VOUCHERS ---
    def get_pl_impact(rows):
        exclude = set(bank_accounts) | {"2871", "2941", "1777"}
        impacts = collections.defaultdict(Decimal)
        desc = ""
        for r in rows:
            tili = get_tili_num(r)
            if not desc and r.get("Selite"):
                desc = r["Selite"].strip().lower()
            if tili not in exclude:
                deb = parse_decimal(r.get("Debet €", r.get("Debet", "0")))
                kred = parse_decimal(r.get("Kredit €", r.get("Kredit", "0")))
                impacts[tili] += deb - kred
        return (
            desc,
            tuple(sorted([(k, v) for k, v in impacts.items() if v != Decimal("0.00")])),
        )

    safe_impacts = []

    for tosite, rows in non_bank_vouchers.items():
        if (tosite, "ALL") in matched_sub_vouchers:
            dt = parse_date(rows[0]["Pvm"])
            safe_impacts.append((dt, get_pl_impact(rows)))

    for tosite, rows in cleaned_vouchers.items():
        dt = parse_date(rows[0]["Pvm"])
        safe_impacts.append((dt, get_pl_impact(rows)))

    filtered_non_bank_vouchers = {}
    dropped_duplicates = []

    for tosite, rows in non_bank_vouchers.items():
        if (tosite, "ALL") in matched_sub_vouchers:
            filtered_non_bank_vouchers[tosite] = rows
            continue

        impact = get_pl_impact(rows)
        if not impact[1]:  # No accounts impacted
            filtered_non_bank_vouchers[tosite] = rows
            continue

        dt = parse_date(rows[0]["Pvm"])

        is_duplicate = False
        for safe_dt, safe_imp in safe_impacts:
            # Check date within 14 days and exact same P&L impact
            if impact[1] == safe_imp[1] and abs((dt - safe_dt).days) <= 14:
                # Require descriptions to be somewhat similar (e.g., both contain same core word, or one is subset)
                desc1 = impact[0]
                desc2 = safe_imp[0]

                # Strip out 'card transaction of...' if present
                def clean_desc(d):
                    if "issued by" in d:
                        d = d.split("issued by")[-1].strip()
                    if "card transaction of" in d:
                        d = d.replace("card transaction of", "").strip()
                    # remove common small words and currencies
                    d = d.replace(" eur ", " ").replace(" usd ", " ")
                    return d.strip()

                cd1 = clean_desc(desc1)
                cd2 = clean_desc(desc2)

                # Check if descriptions match meaningfully (must be > 5 chars and one is in the other)
                if len(cd1) > 4 and len(cd2) > 4 and (cd1 in cd2 or cd2 in cd1):
                    is_duplicate = True
                    break

        if is_duplicate:
            dropped_duplicates.append(tosite)
        else:
            filtered_non_bank_vouchers[tosite] = rows

    print(
        f"Smart cleanup dropped {len(dropped_duplicates)} duplicate manual vouchers: {', '.join(dropped_duplicates)}"
    )
    non_bank_vouchers = filtered_non_bank_vouchers
    # -------------------------------------------------

    # 5. Combine preserved non-bank vouchers and newly generated bank vouchers
    final_journal = []

    # Add opening balances first
    for tosite, rows in opening_vouchers:
        for r in rows:
            final_journal.append(
                {
                    "Pvm": r["Pvm"],
                    "Tosite": tosite,
                    "Tili": r["Tili"].strip(),
                    "Selite": r["Selite"].strip(),
                    "Debet": r["Debet"],
                    "Kredit": r["Kredit"],
                }
            )

    # Add non-bank vouchers
    for tosite, rows in non_bank_vouchers.items():
        for r in rows:
            deb = parse_decimal(r.get("Debet €"))
            kred = parse_decimal(r.get("Kredit €"))
            final_journal.append(
                {
                    "Pvm": r["Pvm"],
                    "Tosite": tosite,
                    "Tili": r["Tili"].strip(),
                    "Selite": r["Selite"].strip(),
                    "Debet": deb,
                    "Kredit": kred,
                    # Valinnainen sarake päiväkirja.csv:ssä; voittaa säännöt
                    "Kustannuspaikka": (r.get("Kustannuspaikka") or "").strip(),
                }
            )

    # Palkkojen verot veloitetaan verotililtä eräpäivänä (tulorekisterin lokista)
    try:
        import payroll_taxes

        final_journal.extend(
            payroll_taxes.clearing_vouchers(payroll_taxes.load(int(year)), int(year), date.today())
        )
    except (ValueError, OSError) as e:
        print(f"Palkkojen verojen veloitukset ohitettiin: {e}")

    # Add newly generated bank vouchers
    for tosite, rows in cleaned_vouchers.items():
        for r in rows:
            final_journal.append(
                {
                    "Pvm": r["Pvm"],
                    "Tosite": r["Tosite"],
                    "Tili": r["Tili"].strip(),
                    "Selite": r["Selite"].strip(),
                    "Debet": r["Debet €"],
                    "Kredit": r["Kredit €"],
                }
            )

    # Load overrides if any
    overrides = {}
    overrides_path = normalize_path(os.path.join(year_dir, "rebuild_overrides.json"))
    if not os.path.exists(overrides_path):
        overrides_path = normalize_path(
            os.path.join(root_dir, "rebuild_overrides.json")
        )
    if os.path.exists(overrides_path):
        with open(overrides_path, "r", encoding="utf-8") as f:
            overrides = json.load(f)
        if not isinstance(overrides, dict) or any(
            not isinstance(rows, dict) for rows in overrides.values()
        ):
            raise TypeError("Override data must map voucher IDs to row overrides.")
        print(f"Loaded overrides for {len(overrides)} vouchers.")

    # Apply overrides
    journal_by_tosite = collections.defaultdict(list)
    for row in final_journal:
        journal_by_tosite[row["Tosite"]].append(row)

    for tosite, rows in journal_by_tosite.items():
        if tosite in overrides:
            tosite_overrides = overrides[tosite]
            for idx, r in enumerate(rows):
                idx_str = str(idx)
                if idx_str in tosite_overrides:
                    ov = tosite_overrides[idx_str]
                    if isinstance(ov, dict):
                        if ov.get("Tili"):
                            r["Tili"] = ov["Tili"]
                        if ov.get("Selite"):
                            r["Selite"] = ov["Selite"]
                        if ov.get("Kustannuspaikka"):
                            r["Kustannuspaikka"] = ov["Kustannuspaikka"]
                    else:
                        r["Tili"] = ov

    # Tositetason kustannuspaikka (TUI:n "k"): overrides[tosite]["Kustannuspaikka"]
    # koskee kaikkia tositteen rivejä, joilla ei ole omaa rivikohtaista arvoa.
    for tosite, rows in journal_by_tosite.items():
        tosite_cc = overrides.get(tosite, {}).get("Kustannuspaikka")
        if isinstance(tosite_cc, str) and tosite_cc.strip():
            for r in rows:
                if not (r.get("Kustannuspaikka") or "").strip():
                    r["Kustannuspaikka"] = tosite_cc.strip()

    # Kustannuspaikat ratkaistaan ennen uudelleennumerointia, jotta
    # cost_centers.vouchers-avaimet vastaavat alkuperäisiä tositetunnuksia.
    apply_cost_centers(final_journal, config)
    for stale_key in unknown_voucher_keys(final_journal, config):
        print(
            f"VAROITUS: cost_centers.vouchers viittaa tositteeseen {stale_key}, "
            "jota ei löydy. Pankkitapahtumista rakennettujen tositteiden "
            "numerot (T001/vv) voivat siirtyä; käytä säännöissä date/amount-ehtoja."
        )

    # Sort final journal
    def get_journal_sort_key(item):
        dt = parse_date(item["Pvm"])
        tosite = item["Tosite"]
        m = re.search(r"\d+", tosite)
        val = int(m.group()) if m else 0
        return (dt, tosite[:3], val)

    final_journal.sort(key=get_journal_sort_key)

    # VAT evidence and review use the original voucher IDs, even on finalize.
    vat_journal = final_journal
    if finalize:
        # Group rows by current Tosite
        tosite_to_rows = collections.defaultdict(list)
        for row in final_journal:
            tosite_to_rows[row["Tosite"]].append(row)

        # Determine representative date for each Tosite (min date among rows)
        tosite_dates = {}
        for tosite, rows in tosite_to_rows.items():
            # Sorting above already validated every journal date.
            dates = [parse_date(r["Pvm"]) for r in rows]
            tosite_dates[tosite] = min(dates) if dates else date(int(year), 1, 1)

        # Sort current tositteet:
        # 1. Opening balance vouchers (starting with "AS") first
        # 2. All other vouchers chronologically by min date
        # 3. If dates are equal, sort by old tosite name
        def get_tosite_sort_key(tosite):
            dt = tosite_dates[tosite]
            is_opening = 0 if tosite.startswith("AS") else 1
            m = re.search(r"\d+", tosite)
            val = int(m.group()) if m else 0
            return (is_opening, dt, tosite[:3], val)

        sorted_tositteet = sorted(tosite_to_rows.keys(), key=get_tosite_sort_key)

        # Renumber sequentially starting from 1.
        #
        # Alkusaldotositteen tunnus säilytetään sellaisenaan: vat_report.py ja
        # financial_statement.py tunnistavat alkusaldot nimenomaan AS-etuliitteestä
        # ja jättävät ne pois ALV-ilmoituksesta ja tuloslaskelmasta. Aiemmin
        # uudelleennumerointi muutti AS1/26 -> 1/26, jolloin etuliite katosi ja
        # edellisen tilikauden ALV-saldot ilmoitettiin uudelleen. Vuodelle 2026
        # se olisi nostanut kohtaa 308 5 303,95 eurolla eli koko vuoden 2025
        # ALV-positiolla.
        new_journal = []
        seq = 0
        for old_tosite in sorted_tositteet:
            if old_tosite.startswith("AS"):
                new_tosite = old_tosite
            else:
                seq += 1
                new_tosite = f"{seq}/{year[-2:]}"
            for r in tosite_to_rows[old_tosite]:
                new_journal.append({**r, "Tosite": new_tosite})

        final_journal = new_journal
        print(
            f"Finalized accounting: renumbered {len(sorted_tositteet)} vouchers sequentially."
        )

    print(f"Total rows in clean journal: {len(final_journal)}")

    # 6. Write to clean daybook CSV file
    with open(new_journal_path, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(
            [
                "Pvm",
                "Tosite",
                "Tili",
                "Selite",
                "Debet €",
                "Kredit €",
                "Kustannuspaikka",
                MARKER_COLUMN,
            ]
        )
        for item in final_journal:
            # Selite tulee tositteelta eli viime kädessä laskun lähettäjältä.
            # escape_row estää sen tulkitsemisen kaavaksi taulukkolaskennassa.
            writer.writerow(
                escape_row(
                    [
                        item["Pvm"],
                        item["Tosite"],
                        item["Tili"],
                        item["Selite"],
                        format_amount(item["Debet"]),
                        format_amount(item["Kredit"]),
                        item.get("Kustannuspaikka") or "",
                        MARKER_VALUE,
                    ]
                )
            )

    print(f"Successfully wrote clean daybook to {new_journal_path}")

    raportit_dir = normalize_path(os.path.join(year_dir, "raportit"))
    os.makedirs(raportit_dir, exist_ok=True)

    journal_pdf_path = normalize_path(os.path.join(raportit_dir, "päiväkirja.pdf"))
    company_name = config.get("company_name", "Esimerkki Yritys Oy")
    business_id = config.get("business_id", "1234567-8")
    export_journal_pdf(
        final_journal,
        journal_pdf_path,
        str(year),
        company_name=company_name,
        business_id=business_id,
    )
    print(f"Successfully wrote clean daybook PDF to {journal_pdf_path}")

    # Write directly to SQLite database
    db_path = os.path.join(root_dir, "accounting.db")
    db.init_db(db_path)

    # Group final_journal entries by Tosite
    vouchers_in_rebuild = collections.defaultdict(list)
    for row in final_journal:
        vouchers_in_rebuild[row["Tosite"]].append(row)

    for tosite, entries in vouchers_in_rebuild.items():
        db.insert_voucher_and_entries(db_path, year, tosite, entries)

    # Prune any database vouchers for this year that are no longer in this rebuild
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        with conn:
            cursor = conn.cursor()
            cursor.execute("SELECT tosite FROM vouchers WHERE year = ?", (year,))
            db_tositteet = [r[0] for r in cursor.fetchall()]

            for db_tosite in db_tositteet:
                if db_tosite not in vouchers_in_rebuild:
                    conn.execute(
                        "DELETE FROM vouchers WHERE year = ? AND tosite = ?",
                        (year, db_tosite),
                    )
    finally:
        conn.close()

    print(f"Successfully wrote clean daybook directly to SQLite database at {db_path}")

    # 7. Post clean journal lines to the ledger
    ledger_rows = []
    by_account = collections.defaultdict(list)
    for row in final_journal:
        tili_num = get_tili_num(row)
        by_account[tili_num].append(row)

    for acc_num in sorted(by_account.keys()):
        acc_name = ACCOUNT_NAMES.get(acc_num, "Tuntematon tili")
        rows = by_account[acc_num]

        # Saman päivän tositteet numerojärjestykseen, ei tekstijärjestykseen:
        # tekstinä "10/25" tulee ennen "9/25", ja juokseva saldo laskettaisiin
        # päivän sisällä väärin päin.
        rows.sort(key=lambda x: (parse_date(x["Pvm"]), voucher_key(x["Tosite"])))

        balance = Decimal("0.00")
        for r in rows:
            deb_val = r["Debet"]
            kred_val = r["Kredit"]

            if (
                acc_num.startswith(("1", "7", "8", "4", "5", "6"))
            ):
                balance += deb_val - kred_val
            else:
                balance += kred_val - deb_val

            ledger_rows.append(
                {
                    "Tilin numero": acc_num,
                    "Tilin nimi": acc_name,
                    "Pvm": r["Pvm"],
                    "Tosite": r["Tosite"],
                    "Selite": r["Selite"],
                    "Debet": deb_val,
                    "Kredit": kred_val,
                    "Saldo": balance,
                }
            )

    with open(new_ledger_path, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(
            [
                "Tilin numero",
                "Tilin nimi",
                "Pvm",
                "Tosite",
                "Selite",
                "Debet €",
                "Kredit €",
                "Saldo €",
                MARKER_COLUMN,
            ]
        )
        for item in ledger_rows:
            writer.writerow(
                escape_row(
                    [
                        item["Tilin numero"],
                        item["Tilin nimi"],
                        item["Pvm"],
                        item["Tosite"],
                        item["Selite"],
                        format_amount(item["Debet"]),
                        format_amount(item["Kredit"]),
                        format_amount(item["Saldo"]),
                        MARKER_VALUE,
                    ]
                )
            )

    print(f"Successfully wrote clean ledger to {new_ledger_path}")

    ledger_pdf_path = normalize_path(os.path.join(raportit_dir, "pääkirja.pdf"))
    export_ledger_pdf(
        ledger_rows,
        ledger_pdf_path,
        str(year),
        company_name=company_name,
        business_id=business_id,
    )
    print(f"Successfully wrote clean ledger PDF to {ledger_pdf_path}")

    # 8. Verification checks
    total_journal_debit = sum(x["Debet"] for x in final_journal)
    total_journal_credit = sum(x["Kredit"] for x in final_journal)
    print("\n================ VERIFICATION CHECKS ================")
    print(f"Journal Total Debet:  {total_journal_debit:.2f} €")
    print(f"Journal Total Kredit: {total_journal_credit:.2f} €")
    print(
        f"Journal Balances:     {abs(total_journal_debit - total_journal_credit) < Decimal('0.01')}"
    )

    for acc_num, info in wise_accounts.items():
        acc_name = info["name"]
        bank_txs_acc = bank_txs[acc_num]
        bank_end_bal = (
            parse_decimal(bank_txs_acc[-1]["Running Balance"])
            if bank_txs_acc
            else Decimal("0.00")
        )
        acc_ledger = [r for r in ledger_rows if r["Tilin numero"] == acc_num]
        ledger_end_bal = acc_ledger[-1]["Saldo"] if acc_ledger else Decimal("0.00")

        if info["account"].role == "fx":
            print(
                f"{acc_name} ({acc_num}) Reconciled: Bank = {bank_end_bal:.2f} {info["account"].currency} | Ledger = {ledger_end_bal:.2f} EUR (Expected 0.00 EUR)"
            )
        else:
            print(
                f"{acc_name} ({acc_num}) Reconciled: Bank = {bank_end_bal:.2f} € | Ledger = {ledger_end_bal:.2f} € (Difference = {bank_end_bal - ledger_end_bal:.2f} €)"
            )

    # 9. VAT return (ALV-ilmoitus)
    vat_review = []
    official_vat = calculate_vat(vat_journal, config, review=vat_review, verified_splits=verified_vat_splits)
    vat_review_path = os.path.join(raportit_dir, "alv_tarkistettavat.csv")
    generate_vat_review_csv(vat_review, vat_review_path)
    if vat_review:
        print(f"Tarkista ALV-erittely ({len(vat_review)} tositetta): {vat_review_path}")

    # Write to CSV
    vat_report_path = normalize_path(os.path.join(raportit_dir, "alv_cleaned.csv"))
    generate_vat_report_csv(official_vat, vat_report_path, str(year))
    generate_vat_report_csv(official_vat, normalize_path(os.path.join(year_dir, "alv_cleaned.csv")), str(year))
    print(f"Successfully wrote VAT report to {vat_report_path}")

    if config.get("cost_centers") or any(r.get("Kustannuspaikka") for r in final_journal):
        cc_summary = summarize_by_cost_center(final_journal)
        cc_csv_path = normalize_path(os.path.join(raportit_dir, "kustannuspaikat.csv"))
        export_cost_center_report_csv(cc_summary, cc_csv_path)
        print(f"Successfully wrote cost center report to {cc_csv_path}")
    else:
        # Poista edellisen ajon raportti, ettei vanhentunut tiedosto jää
        # näyttämään kustannuspaikkoja, joita konfiguraatio ei enää määritä.
        stale_cc = normalize_path(os.path.join(raportit_dir, "kustannuspaikat.csv"))
        if os.path.exists(stale_cc):
            os.remove(stale_cc)

    vat_pdf_path = normalize_path(os.path.join(raportit_dir, "alv.pdf"))
    company_name = config.get("company_name", "Esimerkki Yritys Oy")
    business_id = config.get("business_id", "1234567-8")
    generate_vat_report_pdf(
        official_vat,
        vat_pdf_path,
        str(year),
        company_name=company_name,
        business_id=business_id,
    )
    print(f"Successfully wrote VAT PDF report to {vat_pdf_path}")


    print(
        f"\n================ YEARLY VAT RETURN (ALV-ILMOITUS) {year} ================"
    )
    standard_rate_label = standard_vat_rate_label(year)
    reduced_14_label = reduced_14_vat_rate_label(year)

    print("\n# Vero kotimaan myynneistä verokannoittain")
    print(f"301_standard {standard_rate_label}:".ljust(65) + f"{official_vat.get('301_standard', Decimal('0.00')):10.2f} €")
    print(f"301_14       {reduced_14_label}:".ljust(65) + f"{official_vat.get('301_14', Decimal('0.00')):10.2f} €")
    print("301_10       10 %:n vero:".ljust(65) + f"{official_vat.get('301_10', Decimal('0.00')):10.2f} €")
    print("301          Vero kotimaan myynnistä yhteensä:".ljust(65) + f"{official_vat.get('301', Decimal('0.00')):10.2f} €")

    print("\n# Vero ostoista ja maahantuonneista")
    print("305          Vero tavaraostoista muista EU-maista:".ljust(65) + f"{official_vat.get('305', Decimal('0.00')):10.2f} €")
    print("306          Vero palveluostoista muista EU-maista:".ljust(65) + f"{official_vat.get('306', Decimal('0.00')):10.2f} €")
    print("304          Vero tavaroiden maahantuonneista EU:n ulkopuolelta:".ljust(65) + f"{official_vat.get('304', Decimal('0.00')):10.2f} €")
    print("318          Vero rakentamispalvelun ja metalliromun ostoista:".ljust(65) + f"{official_vat.get('318', Decimal('0.00')):10.2f} €")

    print("\n# Vähennettävä vero")
    print("307          Verokauden vähennettävä vero:".ljust(65) + f"{official_vat.get('307', Decimal('0.00')):10.2f} €")

    print("\n# Maksettava vero")
    print("308          Maksettava vero / Palautukseen oikeuttava vero:".ljust(65) + f"{official_vat.get('308', Decimal('0.00')):10.2f} €")

    print("\n# Myynnit, ostot ja maahantuonnit")
    print("309          0-verokannan alainen liikevaihto:".ljust(65) + f"{official_vat.get('309', Decimal('0.00')):10.2f} €")
    print("311          Tavaroiden myynnit muihin EU-maihin:".ljust(65) + f"{official_vat.get('311', Decimal('0.00')):10.2f} €")
    print("312          Palveluiden myynnit muihin EU-maihin:".ljust(65) + f"{official_vat.get('312', Decimal('0.00')):10.2f} €")
    print("313          Tavaraostot muista EU-maista:".ljust(65) + f"{official_vat.get('313', Decimal('0.00')):10.2f} €")
    print("314          Palveluostot muista EU-maista:".ljust(65) + f"{official_vat.get('314', Decimal('0.00')):10.2f} €")
    print("315          Tavaroiden maahantuonnit EU:n ulkopuolelta:".ljust(65) + f"{official_vat.get('315', Decimal('0.00')):10.2f} €")
    print("319          Rakentamispalvelun ja metalliromun myynnit (käänn.):".ljust(65) + f"{official_vat.get('319', Decimal('0.00')):10.2f} €")
    print("320          Rakentamispalvelun ja metalliromun ostot:".ljust(65) + f"{official_vat.get('320', Decimal('0.00')):10.2f} €")

    # 10. Profit and Loss
    total_revenue = Decimal("0.00")
    total_expenses = Decimal("0.00")
    interest_income = Decimal("0.00")
    for acc_num in sorted(by_account.keys()):
        rows = by_account[acc_num]
        acc_deb = sum(x["Debet"] for x in rows)
        acc_kred = sum(x["Kredit"] for x in rows)
        if acc_num.startswith("3"):
            total_revenue += acc_kred - acc_deb
        elif (
            acc_num.startswith(("4", "5", "6", "7", "8"))
        ):
            total_expenses += acc_deb - acc_kred
        elif acc_num.startswith("9"):
            interest_income += acc_kred - acc_deb

    net_profit = total_revenue - total_expenses + interest_income
    print(
        f"\n================ PROFIT & LOSS SUMMARY (TULOSLASKELMA) {year} ================"
    )
    print(f"Total Revenue (Turnover):   {total_revenue:.2f} €")
    print(f"Total Expenses (Costs):    {total_expenses:.2f} €")
    print(f"Financial Income (Interest): {interest_income:.2f} €")
    print(f"Net Profit (Tilikauden tulos): {net_profit:.2f} €")

    # 11. Balance Sheet
    C_BOLD = "\033[1m"
    C_RESET = "\033[0m"
    print(
        f"\n================ BALANCE SHEET (TASE) "
        f"{period_for_label(year).end.strftime('%d.%m.%Y')} ================"
    )
    print(f"{C_BOLD}ASSETS (VASTAAVAA):{C_RESET}")
    total_assets = Decimal("0.00")
    for acc_num in sorted(by_account.keys()):
        if acc_num.startswith("1"):
            rows = by_account[acc_num]
            acc_deb = sum(x["Debet"] for x in rows)
            acc_kred = sum(x["Kredit"] for x in rows)
            bal = acc_deb - acc_kred
            if abs(bal) > Decimal("0.001"):
                acc_name = ACCOUNT_NAMES.get(acc_num, "Tuntematon tili")
                print(f"  {acc_num} {acc_name:<40} : {bal:10.2f} €")
                total_assets += bal
    print(f"  {'YHTEENSÄ VASTAAVAA':<45} : {total_assets:10.2f} €")

    print(f"\n{C_BOLD}EQUITY & LIABILITIES (VASTATTAVAA):{C_RESET}")
    total_liabilities_equity = Decimal("0.00")
    for acc_num in sorted(by_account.keys()):
        if acc_num.startswith("2"):
            rows = by_account[acc_num]
            acc_deb = sum(x["Debet"] for x in rows)
            acc_kred = sum(x["Kredit"] for x in rows)
            bal = acc_kred - acc_deb
            if abs(bal) > Decimal("0.001"):
                acc_name = ACCOUNT_NAMES.get(acc_num, "Tuntematon tili")
                print(f"  {acc_num} {acc_name:<40} : {bal:10.2f} €")
                total_liabilities_equity += bal

    # Add tilikauden tulos to equity
    print(f"  2371 Tilikauden voitto/tappio                 : {net_profit:10.2f} €")
    total_liabilities_equity += net_profit
    print(f"  {'YHTEENSÄ VASTATTAVAA':<45} : {total_liabilities_equity:10.2f} €")
    print(
        f"  Balance Sheet Balances:                        {abs(total_assets - total_liabilities_equity) < Decimal('0.01')}"
    )

    # Export cleaned P&L and Balance Sheet reports to CSV
    # Tuloslaskelman laskenta on vain reports.py:ssä. Täällä oli aiemmin oma
    # kopio, joka luki kaikki tilit 9000-9899 rahoitustuotoiksi ja pudotti
    # tuloverot (9900-), eli se erosi muiden raporttien laskennasta.
    from reports import calculate_pl_from_journal_rows

    pl_data = calculate_pl_from_journal_rows(final_journal, ACCOUNT_NAMES)
    pl_tulos = pl_data["tulos"]

    # Calculate 3-column P&L comparison with prior year
    max_date_cur = None
    for r in final_journal:
        d = parse_date(r["Pvm"])
        if max_date_cur is None or d > max_date_cur:
            max_date_cur = d

    if max_date_cur:
        header_cur = f"{_p_start(year)} – {max_date_cur.strftime('%d.%m.%Y')}"
    else:
        header_cur = f"{_p_start(year)} – {_p_end(year)}"

    _prev = previous_period(year)
    prev_year_str = _prev.label if _prev else str(int(year) - 1)
    prev_year_dir = normalize_path(os.path.join(root_dir, prev_year_str))

    prev_journal_rows = []
    prev_journal_path = normalize_path(os.path.join(prev_year_dir, "päiväkirja_cleaned.csv"))
    if not os.path.exists(prev_journal_path):
        prev_journal_path = normalize_path(os.path.join(prev_year_dir, "paivakirja_cleaned.csv"))
    if not os.path.exists(prev_journal_path):
        prev_journal_path = normalize_path(os.path.join(prev_year_dir, "päiväkirja.csv"))
    if not os.path.exists(prev_journal_path):
        prev_journal_path = normalize_path(os.path.join(prev_year_dir, "paivakirja.csv"))

    if os.path.exists(prev_journal_path):
        try:
            prev_journal_rows = read_prior_journal(prev_journal_path)
        except (OSError, ValueError, csv.Error) as e:
            print(f"Note: Could not load prior year journal for P&L comparison: {e}")

    if prev_journal_rows:
        from reports import calculate_pl_from_journal_rows
        pl_data_prev_full = calculate_pl_from_journal_rows(prev_journal_rows, ACCOUNT_NAMES)
        header_prev_full = f"{_p_start(prev_year_str)} – {_p_end(prev_year_str)}"

        prev_ytd_rows = []
        if max_date_cur:
            for r in prev_journal_rows:
                try:
                    d_prev = parse_date(r["Pvm"])
                    if (d_prev.month < max_date_cur.month) or (
                        d_prev.month == max_date_cur.month and d_prev.day <= max_date_cur.day
                    ):
                        prev_ytd_rows.append(r)
                except ValueError as exc:
                    print(f"Note: Prior year row excluded from YTD comparison: {exc}")
            header_prev_ytd = (
                f"{_p_start(prev_year_str)} – "
                f"{max_date_cur.day:02d}.{max_date_cur.month:02d}.{prev_year_str}"
            )
        else:
            prev_ytd_rows = prev_journal_rows
            header_prev_ytd = f"{_p_start(prev_year_str)} – {_p_end(prev_year_str)}"

        pl_data_prev_ytd = calculate_pl_from_journal_rows(prev_ytd_rows, ACCOUNT_NAMES)

        pl_data["header_cur"] = header_cur
        pl_data["header_prev_ytd"] = header_prev_ytd
        pl_data["header_prev_full"] = header_prev_full
        pl_data["prev_ytd"] = pl_data_prev_ytd
        pl_data["prev_full"] = pl_data_prev_full


    bs_assets = {}
    bs_liabilities = {}
    bs_total_assets = Decimal("0.00")
    bs_total_liabilities = Decimal("0.00")

    for acc_num in sorted(by_account.keys()):
        if not acc_num.isdigit():
            continue
        num = int(acc_num)
        if num >= 3000:
            continue

        rows = by_account[acc_num]
        acc_deb = sum(x["Debet"] for x in rows)
        acc_kred = sum(x["Kredit"] for x in rows)
        acc_name = ACCOUNT_NAMES.get(acc_num, "Tuntematon tili")

        if 1000 <= num < 2000:
            val = acc_deb - acc_kred
            bs_assets[acc_num] = (val, acc_name)
            bs_total_assets += val
        elif 2000 <= num < 3000:
            val = acc_kred - acc_deb
            bs_liabilities[acc_num] = (val, acc_name)
            bs_total_liabilities += val

    bs_data = {
        "assets": bs_assets,
        "liabilities": bs_liabilities,
        "total_assets": bs_total_assets,
        "total_liabilities": bs_total_liabilities,
        "net_profit": pl_tulos,
    }

    raportit_dir = normalize_path(os.path.join(year_dir, "raportit"))
    os.makedirs(raportit_dir, exist_ok=True)

    pl_filepath = normalize_path(os.path.join(raportit_dir, "tuloslaskelma_cleaned.csv"))
    bs_filepath = normalize_path(os.path.join(raportit_dir, "tase_cleaned.csv"))
    # Also write to year_dir for backwards compatibility
    export_reports(ledger_rows, pl_data, bs_data, pl_filepath, bs_filepath)
    export_reports(ledger_rows, pl_data, bs_data, normalize_path(os.path.join(year_dir, "tuloslaskelma_cleaned.csv")), normalize_path(os.path.join(year_dir, "tase_cleaned.csv")))
    print(f"Successfully wrote clean P&L to {pl_filepath}")
    print(f"Successfully wrote clean Balance Sheet to {bs_filepath}")

    pl_pdf_path = normalize_path(os.path.join(raportit_dir, "tuloslaskelma.pdf"))
    bs_pdf_path = normalize_path(os.path.join(raportit_dir, "tase.pdf"))
    company_name = config.get("company_name", "Esimerkki Yritys Oy")
    business_id = config.get("business_id", "1234567-8")

    export_pdf_reports(
        pl_data,
        bs_data,
        pl_pdf_path,
        bs_pdf_path,
        str(year),
        company_name=company_name,
        business_id=business_id,
    )
    print(f"Successfully wrote clean P&L PDF to {pl_pdf_path}")
    print(f"Successfully wrote clean Balance Sheet PDF to {bs_pdf_path}")

    # 10. Financial Statement Generator (PMA)
    template_path = normalize_path(os.path.join(root_dir, "tilinpaatos_pohja.txt"))
    if not os.path.exists(template_path):
        default_template = (
            "# TILINPÄÄTÖS {{year}}\n"
            "# Yritys: {{company_name}}\n"
            "# Y-tunnus: {{business_id}}\n\n"
            "# TULOSLASKELMAN JA TASEEN TIIVISTELMÄ:\n"
            "VASTAAVAA (Assets): {{e1000..1999}}\n"
            "VASTATTAVAA (Liabilities & Equity): {{e2000..2999}}\n"
            "LIIKEVAIHTO (Revenue): {{t3000..3999}}\n"
            "MATERIAALIT JA PALVELUT: {{t4000..4999}}\n"
            "HENKILÖSTÖKULUT: {{t5000..6999}}\n"
            "LIIKETOIMINNAN MUUT KULUT: {{t7000..8999}}\n"
            "RAHOITUSTUOTOT JA -KULUT: {{t9000..9699}}\n"
            "TILINPÄÄTÖSSIIRROT: {{t9700..9899}}\n"
            "TULOVEROT: {{t9900..9999}}\n"
        )
        try:
            with open(template_path, "w", encoding="utf-8") as f:
                f.write(default_template)
        except OSError as exc:
            print(f"Note: Could not create financial statement template: {exc}")

    if os.path.exists(template_path):
        try:
            with open(template_path, "r", encoding="utf-8") as f:
                template_text = f.read()

            # Load prev year's ledger rows if exists
            _pp = previous_period(year)
            prev_year = _pp.label if _pp else str(int(year) - 1)
            prev_year_dir = normalize_path(os.path.join(root_dir, prev_year))
            prev_ledger_path = normalize_path(
                os.path.join(prev_year_dir, "pääkirja_cleaned.csv")
            )
            prev_ledger_rows = []
            if os.path.exists(prev_ledger_path):
                try:
                    prev_ledger_rows = read_prior_ledger(prev_ledger_path)
                except (OSError, ValueError, csv.Error) as e:
                    print(f"Error loading prev year ledger for tilinpäätös: {e}")

            statement_text = generate_statement(
                ledger_rows,
                template_text,
                config,
                str(year),
                company_name,
                business_id,
                prev_ledger_rows=prev_ledger_rows,
            )

            statement_out_path = normalize_path(
                os.path.join(raportit_dir, "tilinpaatos.txt")
            )
            with open(statement_out_path, "w", encoding="utf-8") as f:
                f.write(statement_text)
            print(
                f"Successfully generated Tilinpäätös text file to {statement_out_path}"
            )

            statement_pdf_path = normalize_path(
                os.path.join(raportit_dir, "tilinpaatos.pdf")
            )
            export_statement_pdf(
                statement_text,
                statement_pdf_path,
                str(year),
                company_name=company_name,
                business_id=business_id,
                address=company_address(config),
                kotipaikka=config.get("kotipaikka", ""),
            )
            print(f"Successfully generated Tilinpäätös PDF to {statement_pdf_path}")
        except (OSError, ValueError, InvalidOperation, csv.Error) as e:
            print(f"Error generating Tilinpäätös statement: {e}")

    if "budget" in config:
        from budget import calculate_budget_comparison, export_budget_report

        budget_comp = calculate_budget_comparison(ledger_rows, config["budget"])
        budget_filepath = normalize_path(
            os.path.join(raportit_dir, "budjettivertailu_cleaned.csv")
        )
        export_budget_report(budget_comp, budget_filepath)
        export_budget_report(budget_comp, normalize_path(os.path.join(year_dir, "budjettivertailu_cleaned.csv")))
        print(f"Successfully wrote clean budget comparison to {budget_filepath}")

    # 11. Corporate Tax Return (Veroilmoitus 6B)
    try:
        tax_report = calculate_tax_report(
            pl_data, bs_data, final_journal, shareholders=config.get("shareholders")
        )
        tax_csv_path = normalize_path(os.path.join(raportit_dir, "veroilmoitus_6b_cleaned.csv"))
        generate_tax_report_csv(tax_report, tax_csv_path)
        print(f"Successfully wrote corporate tax return CSV to {tax_csv_path}")

        tax_pdf_path = normalize_path(os.path.join(raportit_dir, "veroilmoitus_6b.pdf"))
        generate_tax_report_pdf(
            tax_report,
            tax_pdf_path,
            str(year),
            company_name=company_name,
            business_id=business_id,
        )
        print(f"Successfully wrote corporate tax return PDF to {tax_pdf_path}")


        print(
            f"\n================ CORPORATE TAX RETURN (VEROILMOITUS 6B) {year} ================"
        )
        print("\n# Tuloverolaskelma – Tuotot")
        print("Liikevaihto:".ljust(65) + f"{tax_report['liikevaihto']:10.2f} €")
        print("Korkotuotot:".ljust(65) + f"{tax_report['korkotuotot']:10.2f} €")
        print("Muut rahoitustuotot:".ljust(65) + f"{tax_report['muut_rahoitustuotot']:10.2f} €")
        print("Tuotot yhteensä:".ljust(65) + f"{tax_report['tuotot_yhteensa']:10.2f} €")

        print("\n# Tuloverolaskelma – Kulut")
        print("Ostot ja varastojen muutokset:".ljust(65) + f"{tax_report['materiaalit_palvelut']:10.2f} €")
        print("Palkat ja palkkiot:".ljust(65) + f"{tax_report['palkat_palkkiot']:10.2f} €")
        print("Eläkekulut:".ljust(65) + f"{tax_report['elakekulut']:10.2f} €")
        print("Muut henkilösivukulut:".ljust(65) + f"{tax_report['muut_henkilosivukulut']:10.2f} €")
        print("Poistot:".ljust(65) + f"{tax_report['poistot']:10.2f} €")
        print("Muut vähennyskelpoiset kulut:".ljust(65) + f"{tax_report['toiminnan_muut_kulut']:10.2f} €")
        print("Rahoituskulut:".ljust(65) + f"{tax_report['rahoituskulut']:10.2f} €")
        print("Saadut konserniavustukset (tuotto):".ljust(65) + f"{tax_report['saadut_konserniavustukset']:10.2f} €")
        print("Annetut konserniavustukset:".ljust(65) + f"{tax_report['annetut_konserniavustukset']:10.2f} €")
        print("Muut tilinpäätössiirrot (netto):".ljust(65) + f"{tax_report['tilinpaatossiirrot']:10.2f} €")
        if tax_report["tarkista_siirrot"]:
            print("VAROITUS: tilikaudella on tilinpäätössiirtoja; varmista verotuskäsittely tilintarkastajalta.")
        print("Vähennyskelpoiset kulut yhteensä:".ljust(65) + f"{tax_report['kulut_yhteensa']:10.2f} €")
        print("Vähennyskelvottomat kulut:".ljust(65) + f"{tax_report['vahennyskelvottomat_kulut']:10.2f} €")

        print("\n# Verotettava tulos / Tappio")
        print("Verotettava tulos:".ljust(65) + f"{tax_report['verotettava_tulos']:10.2f} €")
        tax_rate = corporate_tax_rate(year)
        print(f"Tulovero {tax_rate * 100:.0f} % ennen aiempien vuosien tappioita:".ljust(65) + f"{tax_report['verotettava_tulos'] * tax_rate:10.2f} €")
        print("Verotuksessa vahvistettava tappio:".ljust(65) + f"{tax_report['verotuksessa_vahvistettava_tappio']:10.2f} €")

        print("\n# Varallisuuslaskelma – Varat")
        print("Myyntisaamiset:".ljust(65) + f"{tax_report['myyntisaamiset']:10.2f} €")
        print("Siirtosaamiset:".ljust(65) + f"{tax_report['siirtosaamiset']:10.2f} €")
        print("Pankkisaamiset (Rahat ja pankkisaamiset):".ljust(65) + f"{tax_report['pankkisaamiset']:10.2f} €")
        print("Muut saamiset (esim. ALV-saamiset):".ljust(65) + f"{tax_report['muut_saamiset']:10.2f} €")
        print("Osakaslainat:".ljust(65) + f"{tax_report['osakaslainat']:10.2f} €")
        print("Varat yhteensä:".ljust(65) + f"{tax_report['varat_yhteensa']:10.2f} €")

        print("\n# Varallisuuslaskelma – Oma pääoma ja Velat")
        print("Tilikauden tappio (oma pääoma):".ljust(65) + f"{tax_report['tilikauden_tappio']:10.2f} €")
        print("Tilikauden voitto (oma pääoma):".ljust(65) + f"{tax_report['tilikauden_voitto']:10.2f} €")
        print("Oma pääoma yhteensä:".ljust(65) + f"{tax_report['oma_paaoma_yhteensa']:10.2f} €")
        print("Ostovelat:".ljust(65) + f"{tax_report['ostovelat']:10.2f} €")
        print("Siirtovelat:".ljust(65) + f"{tax_report['siirtovelat']:10.2f} €")
        print("Velat osakkaille:".ljust(65) + f"{tax_report['velat_osakkaille_6b']:10.2f} €")
        print("Muut velat (esim. ALV-velat):".ljust(65) + f"{tax_report['muut_velat']:10.2f} €")
        print("Velat yhteensä:".ljust(65) + f"{tax_report['velat_yhteensa']:10.2f} €")

        print("\n# Osakastiedot (omistus vähintään 10 %)")
        for label, value in shareholder_lines(tax_report):
            print(f"{label}:".ljust(45) + str(value))

        import shareholder_guard

        guard = shareholder_guard.warnings(shareholder_guard.journal_rows(final_journal), year, config)
        if guard:
            print("\n# VAROITUS: osakkaan nostot")
            for line in guard:
                print(f"  ! {line}")

        print("\n# OmaVeron lisäkysymykset ja selvitykset")
        print("Omistajanvaihdokset (> 50 %):".ljust(45) + tax_report['omistusmuutos_selite'])
        print("Päätös varojenjaosta / osingosta:".ljust(45) + tax_report['osingonjako_selite'])
        print("Hankittu/luovutettu omia osakkeita:".ljust(45) + tax_report['omat_osakkeet_selite'])
        print("Osakepääoman muutokset:".ljust(45) + tax_report['osakepaaoman_muutos_selite'])
        print("Luottolaitos tai vakuutuslaitos:".ljust(45) + tax_report['rahoituslaitos_selite'])
        print("Vain muuta kuin elinkeinotoimintaa:".ljust(45) + tax_report['muu_toiminta_selite'])
    except (OSError, ValueError, InvalidOperation, csv.Error) as e:
        print(f"Error generating Corporate Tax Return (6B): {e}")

    # Generate missing purchase receipts report
    try:
        from logic import Tasmauttaja
        from parsers import parse_ledger
        from reports import export_missing_receipts_report

        ledger_file = os.path.join(year_dir, "pääkirja_cleaned.csv")
        if os.path.exists(ledger_file):
            with open(ledger_file, "r", encoding="utf-8") as f:
                parsed_entries = parse_ledger(f)
            t_obj = Tasmauttaja(parsed_entries, [], [])

            expense_vids = set()
            for e in parsed_entries:
                if (6000 <= e.account_number < 9000 and e.account_number != 8560) and e.debit > Decimal(0):
                    expense_vids.add(e.voucher_id)

            raw_missing = t_obj.etsi_puuttuvat_pdf_tositteet(year_dir)
            # Viennit, joille kuittia ei tarvita (siirrot, viranomaiset,
            # kulukorvaukset). Yhtiökohtaiset lisäykset konfiguraatiossa:
            # "puuttuvat_kuitit_ohita": ["osakkaan nimi", "eläkevakuutusyhtiö"].
            missing_receipt_skip = ["moved ", "verohallinto", "wise charges", "wise assets"] + [
                str(k).lower() for k in config.get("puuttuvat_kuitit_ohita", [])
            ]
            filtered_missing = []
            for item in raw_missing:
                vid, pvm, amt, desc = item
                d_lower = desc.lower()
                if any(k in d_lower for k in missing_receipt_skip):
                    continue
                if vid in expense_vids:
                    acc_info = ""
                    for e in parsed_entries:
                        if e.voucher_id == vid and 6000 <= e.account_number < 9000:
                            acc_info = f"{e.account_number} {e.account_name}"
                            break
                    filtered_missing.append((vid, pvm, Decimal(str(amt)), acc_info, desc))

            missing_csv = os.path.join(raportit_dir, "puuttuvat_kuitit.csv")
            missing_pdf = os.path.join(raportit_dir, "puuttuvat_kuitit.pdf")
            export_missing_receipts_report(filtered_missing, missing_csv, missing_pdf, str(year), company_name=company_name)
            print(f"Successfully generated missing receipts report ({len(filtered_missing)} missing) to {missing_pdf}")
    except (OSError, ValueError, InvalidOperation, csv.Error) as e:
        print(f"Note: Could not generate missing receipts report: {e}")


    if finalize:
        lock_file_path = os.path.join(year_dir, "locked")
        if not os.path.exists(lock_file_path):
            from datetime import datetime
            with open(lock_file_path, "w", encoding="utf-8") as lf:
                lf.write(datetime.now().isoformat())
            print(f"Successfully locked fiscal year {year}.")


def _save_checks_from_cli(output: str) -> None:
    """Komentoriviltä ajetun rakennuksen tarkistukset talteen.

    TUI lukee tarkistukset tiedostosta <vuosi>/raportit/tarkistukset.txt ja
    rakentaa koko kirjanpidon uudelleen (5-10 s käynnistyksessä), jos tiedosto
    on pääkirjaa vanhempi. Ennen tätä vain TUI kirjoitti tiedoston, joten
    jokainen komentorivin rakennus hidasti seuraavan käynnistyksen.
    """
    if "VERIFICATION CHECKS" not in output:
        return
    m = re.search(r"Starting accounting reconstruction for year (\d{4})", output)
    if not m:
        return
    path = os.path.join(root_dir, m.group(1), "raportit", "tarkistukset.txt")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        from paths import atomic_write

        atomic_write(path, output)
    except OSError:
        pass


class _Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


if __name__ == "__main__":
    _captured = io.StringIO()
    _real_stdout = sys.stdout
    sys.stdout = _Tee(_real_stdout, _captured)
    try:
        main()
    finally:
        sys.stdout = _real_stdout
    _save_checks_from_cli(_captured.getvalue())
