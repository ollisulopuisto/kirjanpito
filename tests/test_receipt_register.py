import datetime as dt
from decimal import Decimal

import receipt_ledger as rl

REC = {"tosite": "OL7/26", "checksum": "c1", "fingerprint": "f1", "ids": ["720230326267", "IE9700053D"],
       "summa": "9.99", "pvm": "2026-12-06", "toimittaja": rl._supplier("Apple Distribution International")}


def test_reprint_with_different_bytes_matches_on_amount_and_document_id():
    assert rl.find_booked([REC], "other", "other", ["720230326267"], Decimal("9.99"), None, "") == ["OL7/26"]


def test_next_months_subscription_is_not_the_same_receipt():
    # Sama summa ja myyjä, yhteinen vain Applen ALV-numero ja asiakasnumero; kuukautta myöhemmin.
    assert rl.find_booked([REC], "x", "y", ["IE9700053D", "115101366176"], Decimal("9.99"),
                          dt.date(2027, 1, 6), "Apple Distribution International") == []


def test_vat_number_alone_is_never_a_document_id():
    assert rl.find_booked([REC], "x", "y", ["IE9700053D"], Decimal("9.99"), None, "") == []


def test_same_supplier_within_three_days_matches_without_ids():
    assert rl.find_booked([REC], None, None, [], Decimal("9.99"), dt.date(2026, 12, 8),
                          "Apple Distribution International Ltd") == ["OL7/26"]
    assert rl.find_booked([REC], None, None, [], Decimal("9.98"), dt.date(2026, 12, 6),
                          "Apple Distribution International") == []


def test_identical_file_or_text_matches_regardless_of_amount():
    assert rl.find_booked([REC], "c1") == ["OL7/26"]
    assert rl.find_booked([REC], None, "f1") == ["OL7/26"]


def test_move_to_booked_only_from_inbox(tmp_path):
    inbox = tmp_path / "kuitit"
    inbox.mkdir()
    f = inbox / "a.pdf"
    f.write_bytes(b"x")
    moved = rl.move_to_booked(str(f), str(inbox))
    assert moved == str(inbox / "kirjatut" / "a.pdf") and not f.exists()
    g = inbox / "a.pdf"
    g.write_bytes(b"y")
    assert rl.move_to_booked(str(g), str(inbox)).endswith("a (2).pdf")
    outside = tmp_path / "b.pdf"
    outside.write_bytes(b"z")
    assert rl.move_to_booked(str(outside), str(inbox)) is None and outside.exists()
