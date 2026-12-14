"""Kustannuspaikkojen (projektien/podcastien) kohdistus ja tulosraportointi."""

import collections
import csv
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from csv_safety import escape_row
from reports import calculate_pl_from_journal_rows


def _cfg(config: dict | None) -> dict:
    cc_cfg = (config or {}).get("cost_centers")
    return cc_cfg if isinstance(cc_cfg, dict) else {}


def _to_decimal(value) -> Decimal | None:
    """Tulkitsee summan (Decimal, luku tai suomalainen teksti), None jos mahdotonta."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value).replace("\xa0", "").replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return None


def _rule_matches(rule: dict, row: dict) -> bool:
    """Sääntö osuu, kun kaikki sen ehdot täyttyvät (JA).

    Ehdot: ``keywords`` (jokin avainsana Selitteessä), ``date`` (Pvm tarkasti,
    muodossa pp.kk.vvvv) ja ``amount`` (summa vastaa rivin debetiä tai kreditiä).
    Päivämäärä ja summa tunnistavat pankkitapahtuman riippumatta tositteen
    numerosta, joka voi muuttua, kun tiliotteelle tulee uusia tapahtumia.
    Säännöllä on oltava vähintään yksi ehto.
    """
    has_criterion = False

    keywords = rule.get("keywords")
    if isinstance(keywords, list):
        cleaned = [str(k or "").strip().lower() for k in keywords]
        cleaned = [k for k in cleaned if k]
        if cleaned:
            has_criterion = True
            text = str(row.get("Selite") or "").lower()
            if not any(k in text for k in cleaned):
                return False

    date_crit = str(rule.get("date") or "").strip()
    if date_crit:
        has_criterion = True
        if str(row.get("Pvm") or "").strip() != date_crit:
            return False

    amount_crit = _to_decimal(rule.get("amount"))
    if rule.get("amount") not in (None, "") and amount_crit is None:
        # Virheellinen summa ei saa höllentää sääntöä (esim. jättää vain avainsanaa).
        return False
    if amount_crit is not None:
        has_criterion = True
        amounts = {
            abs(a)
            for a in (_to_decimal(row.get("Debet")), _to_decimal(row.get("Kredit")))
            if a is not None
        }
        if abs(amount_crit) not in amounts:
            return False

    return has_criterion


def _match_rules(row: dict, cc_cfg: dict) -> str:
    """Ensimmäinen sääntö, jonka kaikki ehdot rivi täyttää."""
    rules = cc_cfg.get("rules")
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, dict):
            continue
        target = str(rule.get("cost_center") or "").strip()
        if target and _rule_matches(rule, row):
            return target
    return ""


def unknown_voucher_keys(journal_rows: list[dict], config: dict | None = None) -> list[str]:
    """``cost_centers.vouchers``-avaimet, joita vastaavaa tositetta ei ole päiväkirjassa.

    Tositenumerot voivat siirtyä, kun tiliotteelle tulee uusia tapahtumia, ja
    ohitus jää silloin hiljaa kohdistamatta tai osuu väärään tositteeseen.
    """
    voucher_map = _cfg(config).get("vouchers")
    if not isinstance(voucher_map, dict):
        return []
    present = {str(r.get("Tosite") or "").strip() for r in journal_rows}
    return sorted(str(k) for k in voucher_map if str(k).strip() not in present)


def resolve_cost_center(row: dict, config: dict | None = None) -> str:
    """Ratkaisee yksittäisen vientirivin kustannuspaikan.

    1. Rivin oma ``Kustannuspaikka``-arvo (esim. ``rebuild_overrides.json``).
    2. Konfiguraation tositekohtainen ohitus (``cost_centers.vouchers``).
    3. Konfiguraation säännöt (``cost_centers.rules``): avainsanat vain Selitteestä,
       sekä valinnaisesti ``date`` ja ``amount`` pankkitapahtuman tunnistamiseen.
    """
    explicit = (row.get("Kustannuspaikka") or "").strip()
    if explicit:
        return explicit

    cc_cfg = _cfg(config)
    tosite = (row.get("Tosite") or "").strip()
    voucher_map = cc_cfg.get("vouchers")
    if tosite and isinstance(voucher_map, dict) and tosite in voucher_map:
        return str(voucher_map[tosite]).strip()

    return _match_rules(row, cc_cfg)


def apply_cost_centers(journal_rows: list[dict], config: dict | None = None) -> list[dict]:
    """Asettaa jokaiselle riville ``Kustannuspaikka``-kentän tositetasolla.

    Kustannuspaikka kuuluu tositteelle kokonaisuutena: jos rivin oma arvo puuttuu,
    se perii tositteen muilta riveiltä ratkaistun arvon, mutta vain jos tositteella
    on täsmälleen yksi kustannuspaikka. Jos rivit osuvat eri kustannuspaikkoihin,
    kohdistamattomat rivit jäävät tyhjiksi (perintä riippuisi muuten rivijärjestyksestä).
    Tämä on kutsuttava ennen tositteiden uudelleennumerointia, jotta
    ``cost_centers.vouchers`` täsmää alkuperäisiin tositetunnuksiin.
    """
    by_tosite: dict[str, list[dict]] = collections.defaultdict(list)
    for row in journal_rows:
        by_tosite[row.get("Tosite") or ""].append(row)

    for rows in by_tosite.values():
        resolved = [resolve_cost_center(r, config) for r in rows]
        distinct = {c for c in resolved if c}
        voucher_cc = next(iter(distinct)) if len(distinct) == 1 else ""
        for row, own in zip(rows, resolved):
            row["Kustannuspaikka"] = own or voucher_cc
    return journal_rows


def summarize_by_cost_center(
    journal_rows: list[dict], account_names: dict | None = None
) -> dict[str, dict]:
    """Laskee tuloslaskelman (liikevaihto, kulut, rahoitus, tulos) kustannuspaikoittain."""
    grouped: dict[str, list[dict]] = collections.defaultdict(list)
    for row in journal_rows:
        cc = (row.get("Kustannuspaikka") or "").strip() or "Kohdistamaton"
        grouped[cc].append(row)

    summary: dict[str, dict] = {}
    for cc, rows in sorted(grouped.items()):
        pl = calculate_pl_from_journal_rows(rows, account_names=account_names)
        g = pl["groups"]
        revenue = g["LIIKEVAIHTO"]
        expenses = (
            g["MATERIAALIT JA PALVELUT"]
            + g["HENKILÖSTÖKULUT"]
            + g["LIIKETOIMINNAN MUUT KULUT"]
        )
        financial = g["RAHOITUSTUOTOT"] - g["RAHOITUSKULUT"] - g["TULOVEROT"]
        summary[cc] = {
            "revenue": revenue,
            "expenses": expenses,
            "financial": financial,
            "net_profit": pl["tulos"],
            "pl": pl,
        }
    return summary


def _money(value) -> str:
    """Desimaalipilkku ja kaksi desimaalia, kuten muissa raporteissa."""
    return f"{Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}".replace(
        ".", ","
    )


def export_cost_center_report_csv(summary: dict[str, dict], csv_path: str) -> None:
    """Vie kustannuspaikkakohtaisen tulosyhteenvedon CSV-tiedostoon."""
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Kustannuspaikka", "Liikevaihto €", "Kulut €", "Rahoitus €", "Tulos €"])
        for cc, data in summary.items():
            writer.writerow(
                escape_row(
                    [
                        cc,
                        _money(data['revenue']),
                        _money(data['expenses']),
                        _money(data['financial']),
                        _money(data['net_profit']),
                    ]
                )
            )
