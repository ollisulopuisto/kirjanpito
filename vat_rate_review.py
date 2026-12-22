import csv
import io
import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from csv_safety import escape_row
from paths import atomic_write

_CENT = Decimal("0.01")
RATE_FIELDS = {"25.5": "301_standard", "24": "301_standard", "14": "301_14",
                "13.5": "301_14", "10": "301_10", "0": None}


def load_verified_vat_splits(path):
    """Read optional, operator-verified source invoice splits for this year."""
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate VAT evidence key: {key}")
            result[key] = value
        return result

    try:
        with open(path, encoding="utf-8") as handle:
            entries = json.load(handle, object_pairs_hook=unique_pairs)
    except FileNotFoundError:
        return {}
    if not isinstance(entries, dict):
        raise TypeError("VAT evidence must map voucher IDs to invoice splits")
    return entries


def _money(value):
    if not isinstance(value, str):
        raise TypeError("Use a decimal string for evidence amounts")
    amount = Decimal(value)
    if not amount.is_finite() or amount.quantize(_CENT) != amount:
        raise ValueError("Use finite cent amounts in VAT evidence")
    return amount


def verified_allocation(entry, dates, net, tax):
    if not isinstance(entry, dict):
        return None
    source = entry.get("source")
    parts = entry.get("vat_by_rate")
    if (not isinstance(source, str) or not source.strip() or len(dates) != 1
            or not next(iter(dates)) or entry.get("date") != next(iter(dates))
            or not isinstance(parts, dict) or not parts or parts.keys() - RATE_FIELDS.keys()):
        return None
    try:
        if _money(entry.get("net")) != net:
            return None
        amounts = {rate: _money(value) for rate, value in parts.items()}
        if sum(amounts.values()) != tax or amounts.get("0", 0) != 0:
            return None
        if any(amount and (amount > 0) != (tax > 0) for amount in amounts.values()):
            return None
    except (TypeError, ValueError, InvalidOperation):
        return None
    return [(RATE_FIELDS[rate], value) for rate, value in amounts.items() if value]


def possible_vat_rates(net, tax):
    return [rate for rate in RATE_FIELDS if (net * Decimal(rate) / 100).quantize(
        _CENT, rounding=ROUND_HALF_UP) == tax]


def generate_vat_review_csv(review, path):
    """Write a local review list, never touching the journal inputs."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    writer.writerow(["Tosite", "Pvm", "Veroton myynti", "Kirjattu ALV",
                     "Nykyinen ALV-luokka", "Mahdolliset yhden verokannan prosentit", "Syy"])
    for row in review:
        writer.writerow(escape_row(row))
    atomic_write(path, output.getvalue(), mode=0o600)
