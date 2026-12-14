"""sales_invoice_drafts: keskeneräiset myyntilaskut."""

import datetime

import sales_invoice_drafts as drafts


def test_save_update_and_delete(tmp_path):
    root = str(tmp_path)
    assert drafts.load_drafts(root) == []

    first = drafts.save_draft({"rivit": []}, root_dir=root, now=datetime.datetime(2026, 12, 1, 10))
    second = drafts.save_draft({"rivit": [{"kuvaus": "x"}]}, root_dir=root,
                               now=datetime.datetime(2026, 12, 2, 10))
    assert [d["id"] for d in drafts.load_drafts(root)] == [second["id"], first["id"]]

    updated = drafts.save_draft({"rivit": [], "paiva": "2026-12-03"}, draft_id=first["id"], root_dir=root,
                                now=datetime.datetime(2026, 12, 3, 10))
    loaded = drafts.load_drafts(root)
    assert len(loaded) == 2 and loaded[0]["id"] == first["id"] == updated["id"]
    assert loaded[0]["paiva"] == "2026-12-03"

    assert drafts.delete_draft(first["id"], root) is True
    assert drafts.delete_draft(first["id"], root) is False
    assert [d["id"] for d in drafts.load_drafts(root)] == [second["id"]]


def test_broken_file_means_no_drafts(tmp_path):
    (tmp_path / drafts.DRAFTS_FILE).write_text("{ rikki", encoding="utf-8")
    assert drafts.load_drafts(str(tmp_path)) == []
