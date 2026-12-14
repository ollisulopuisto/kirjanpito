"""check_dups: päiväkirjan kaksoiskirjausten etsintä."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from check_dups import find_near_duplicates, get_amt, load_vouchers

HEADER = "Pvm;Tosite;Selite;Debet €;Kredit €\n"


def _write_journal(tmp_path, rows):
    path = tmp_path / "päiväkirja.csv"
    path.write_text(HEADER + "".join(rows), encoding="utf-8")
    return str(path)


def _row(pvm, tosite, selite, debet="", kredit=""):
    return f"{pvm};{tosite};{selite};{debet};{kredit}\n"


def test_groups_rows_by_voucher_keeping_order(tmp_path):
    path = _write_journal(
        tmp_path,
        [
            _row("02.01.2025", "T1/25", "Ensimmäinen", kredit="10,00"),
            _row("02.01.2025", "T1/25", "Ensimmäinen", debet="10,00"),
            _row("05.01.2025", "T2/25", "Toinen", kredit="20,00"),
        ],
    )

    vouchers = load_vouchers(path)

    assert list(vouchers) == ["T1/25", "T2/25"]
    assert len(vouchers["T1/25"]["rows"]) == 2
    assert vouchers["T1/25"]["date"] == "02.01.2025"


def test_get_amt_sums_credits_with_comma_decimals():
    rows = [{"Kredit €": "10,50"}, {"Kredit €": ""}, {"Kredit €": "0,05"}]
    assert get_amt(rows) == 10.55


def test_same_amount_within_two_weeks_is_flagged(tmp_path):
    path = _write_journal(
        tmp_path,
        [
            _row("02.01.2025", "T1/25", "Palkka", kredit="100,00"),
            _row("10.01.2025", "T2/25", "Palkka", kredit="100,00"),
        ],
    )

    duplicates = find_near_duplicates(load_vouchers(path))

    assert len(duplicates) == 1
    amt, first, second = duplicates[0]
    assert amt == 100.0
    assert first["tosite"] == "T1/25"
    assert second["tosite"] == "T2/25"


def test_same_amount_over_two_weeks_apart_is_not_flagged(tmp_path):
    path = _write_journal(
        tmp_path,
        [
            _row("02.01.2025", "T1/25", "Palkka", kredit="100,00"),
            _row("30.01.2025", "T2/25", "Palkka", kredit="100,00"),
        ],
    )

    assert find_near_duplicates(load_vouchers(path)) == []


def test_zero_amounts_and_bad_dates_are_skipped(tmp_path):
    path = _write_journal(
        tmp_path,
        [
            _row("02.01.2025", "T1/25", "Nolla"),
            _row("03.01.2025", "T2/25", "Nolla"),
            _row("eipvm", "T3/25", "Rikki", kredit="5,00"),
            _row("04.01.2025", "T4/25", "Rikki", kredit="5,00"),
        ],
    )

    assert find_near_duplicates(load_vouchers(path)) == []


def test_only_adjacent_pairs_are_reported(tmp_path):
    """Kolmen saman summan ketjusta raportoidaan vain peräkkäiset parit."""
    path = _write_journal(
        tmp_path,
        [
            _row("01.01.2025", "T1/25", "Toisto", kredit="7,00"),
            _row("05.01.2025", "T2/25", "Toisto", kredit="7,00"),
            _row("09.01.2025", "T3/25", "Toisto", kredit="7,00"),
        ],
    )

    pairs = [(a["tosite"], b["tosite"]) for _, a, b in find_near_duplicates(load_vouchers(path))]

    assert pairs == [("T1/25", "T2/25"), ("T2/25", "T3/25")]


def test_malformed_signed_date_is_skipped_not_parsed(tmp_path):
    """Regression (Devin on #57): the fast date path accepted '+1.01.2025'
    because int('+1') succeeds, pairing it as a false duplicate; the old
    strptime-only path rejected it."""
    path = _write_journal(
        tmp_path,
        [
            _row("+1.01.2025", "T1/25", "Virheellinen", kredit="100,00"),
            _row("05.01.2025", "T2/25", "Palkka", kredit="100,00"),
        ],
    )

    assert find_near_duplicates(load_vouchers(path)) == []
