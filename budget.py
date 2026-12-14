from datetime import datetime
from decimal import Decimal, InvalidOperation


def parse_decimal(val):
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val
    if isinstance(val, (int, float)):
        return Decimal(str(val))
    val_str = str(val).strip().replace(",", ".").replace(" ", "")
    if not val_str or val_str.lower() == "nan":
        return Decimal("0.00")
    try:
        return Decimal(val_str)
    except InvalidOperation:
        return Decimal("0.00")


def parse_date(date_str):
    for fmt in ("%d.%m.%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str.strip(), fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Cannot parse date {date_str}")


def get_category_from_account(acc_num_str):
    if not acc_num_str:
        return None
    acc_num_str = acc_num_str.split()[0]
    if not acc_num_str.isdigit():
        return None
    num = int(acc_num_str)
    if 3000 <= num < 4000:
        return "LIIKEVAIHTO"
    elif 4000 <= num < 5000:
        return "MATERIAALIT JA PALVELUT"
    elif 5000 <= num < 7000:
        return "HENKILÖSTÖKULUT"
    elif 7000 <= num < 9000:
        return "LIIKETOIMINNAN MUUT KULUT"
    return None


def calculate_budget_comparison(ledger_rows, budget_config):
    """
    Compares monthly actual figures from the ledger against the budget configuration.
    Returns a list of dicts with monthly comparisons.
    """
    if not ledger_rows:
        return []

    # 1. Parse ledger entries and identify all unique years
    parsed_rows = []
    years = set()
    for row in ledger_rows:
        pvm_str = row.get("Pvm", "")
        if not pvm_str:
            continue
        try:
            dt = parse_date(pvm_str)
        except ValueError:
            continue

        years.add(dt.year)
        acc_num = row.get("Tilin numero", "")
        if not acc_num:
            # Maybe the account is in the "Tili" field (e.g. "3000 Myynti")
            tili_val = row.get("Tili", "")
            if tili_val:
                acc_num = tili_val.split()[0]

        category = get_category_from_account(acc_num)
        if not category:
            continue

        # Debet and Kredit keys can be "Debet" / "Kredit" or "Debet €" / "Kredit €"
        deb = parse_decimal(row.get("Debet") or row.get("Debet €"))
        kred = parse_decimal(row.get("Kredit") or row.get("Kredit €"))

        parsed_rows.append(
            {
                "year": dt.year,
                "month": dt.month,
                "category": category,
                "debit": deb,
                "credit": kred,
            }
        )

    if not years:
        return []

    categories = [
        "LIIKEVAIHTO",
        "MATERIAALIT JA PALVELUT",
        "HENKILÖSTÖKULUT",
        "LIIKETOIMINNAN MUUT KULUT",
    ]

    results = []

    # 2. Loop through each year and month (1-12) to calculate comparison
    for year in sorted(years):
        for month in range(1, 13):
            month_str = f"{year}-{month:02d}"

            # Filter rows for this year & month
            month_rows = [
                r for r in parsed_rows if r["year"] == year and r["month"] == month
            ]

            for cat in categories:
                cat_rows = [r for r in month_rows if r["category"] == cat]

                # Calculate actual value based on normal sign of the category
                # LIIKEVAIHTO: Credit - Debit
                # Expenses: Debit - Credit
                actual = Decimal("0.00")
                for r in cat_rows:
                    if cat == "LIIKEVAIHTO":
                        actual += r["credit"] - r["debit"]
                    else:
                        actual += r["debit"] - r["credit"]

                budget_val = parse_decimal(budget_config.get(cat, Decimal("0.00")))
                ero = actual - budget_val

                if budget_val != Decimal("0.00"):
                    # Calculate variance percentage and round to 2 decimal places
                    ero_percent = (ero / budget_val) * Decimal("100.00")
                    ero_percent = ero_percent.quantize(Decimal("0.01"))
                else:
                    ero_percent = Decimal("0.00")

                results.append(
                    {
                        "Kuukausi": month_str,
                        "Kategoria": cat,
                        "Toteutunut": actual.quantize(Decimal("0.01")),
                        "Budjetti": budget_val.quantize(Decimal("0.01")),
                        "Ero": ero.quantize(Decimal("0.01")),
                        "Ero %": ero_percent,
                    }
                )

    return results


def export_budget_report(comparison_results, filepath):
    """
    Exports budget comparison results to a CSV file.
    """
    import csv

    from csv_safety import escape_row

    with open(filepath, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(
            ["Kuukausi", "Kategoria", "Toteutunut", "Budjetti", "Ero", "Ero %"]
        )
        for row in comparison_results:
            # Kuukausi ja Kategoria voivat sisältää syötteitä tai kaavoja,
            # escape_row estää solujen tulkitsemisen kaavoiksi taulukkolaskennassa.
            writer.writerow(
                escape_row(
                    [
                        row["Kuukausi"],
                        row["Kategoria"],
                        f"{row['Toteutunut']:.2f}".replace(".", ","),
                        f"{row['Budjetti']:.2f}".replace(".", ","),
                        f"{row['Ero']:.2f}".replace(".", ","),
                        f"{row['Ero %']:.2f}".replace(".", ","),
                    ]
                )
            )
