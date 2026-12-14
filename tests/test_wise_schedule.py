"""Wise-luonnos ajastetaan eräpäivää edeltävälle arkipäivälle."""
from datetime import date

import dashboard
import wise_schedule


def test_draft_day_is_previous_weekday():
    # ti 22.12.2026 -> ma 21.12.
    assert wise_schedule.draft_day(date(2026, 12, 22), date(2026, 12, 9)) == date(2026, 12, 21)
    # ma 4.1.2027 -> pe 1.1.
    assert wise_schedule.draft_day(date(2027, 1, 4), date(2026, 12, 9)) == date(2027, 1, 1)


def test_draft_day_never_in_the_past():
    assert wise_schedule.draft_day(date(2026, 12, 10), date(2026, 12, 10)) == date(2026, 12, 10)
    assert wise_schedule.draft_day(date(2026, 12, 1), date(2026, 12, 10)) == date(2026, 12, 10)


def test_schedule_shows_as_scheduled_on_due_date(tmp_path):
    wise_schedule.schedule(str(tmp_path), "a.xml", date(2026, 12, 22), date(2026, 12, 21), today=date(2026, 12, 9))
    assert dashboard.load_scheduled(str(tmp_path)) == {"a.xml": date(2026, 12, 22)}
    assert wise_schedule.pending(str(tmp_path)) == {"a.xml": date(2026, 12, 21)}


def test_bank_schedule_is_not_a_wise_schedule(tmp_path):
    dashboard.set_scheduled(str(tmp_path), "b.xml", date(2026, 12, 22))
    assert wise_schedule.pending(str(tmp_path)) == {}


def test_mark_created_stops_pending(tmp_path):
    wise_schedule.schedule(str(tmp_path), "a.xml", date(2026, 12, 22), date(2026, 12, 21))
    wise_schedule.mark_created(str(tmp_path), "a.xml", 123)
    assert wise_schedule.pending(str(tmp_path)) == {}
    assert dashboard.load_scheduled(str(tmp_path)) == {"a.xml": date(2026, 12, 22)}


def test_due_items_only_on_or_after_draft_day(tmp_path):
    src = str(tmp_path)
    wise_schedule.schedule(src, "a.xml", date(2026, 12, 22), date(2026, 12, 21))
    items = [
        {"source_dir": src, "file": "a.xml"},
        {"source_dir": src, "file": "other.xml"},
    ]
    assert wise_schedule.due_items(items, date(2026, 12, 20)) == []
    assert wise_schedule.due_items(items, date(2026, 12, 21)) == [items[0]]
    assert wise_schedule.due_items(items, date(2026, 12, 28)) == [items[0]]


def test_unscheduling_removes_wise_schedule(tmp_path):
    wise_schedule.schedule(str(tmp_path), "a.xml", date(2026, 12, 22), date(2026, 12, 21))
    dashboard.set_scheduled(str(tmp_path), "a.xml", None)
    assert wise_schedule.pending(str(tmp_path)) == {}


def _item(src, **kw):
    base = {"source_dir": src, "file": "a.xml", "supplier": "Elisa Oyj", "iban": "FI8780001770229798",
            "amount": 31.98, "currency": "EUR", "reference": "806021787496",
            "invoice_number": "90512885428", "due_date": date(2026, 12, 22)}
    base.update(kw)
    return base


def test_create_due_creates_once_on_draft_day(tmp_path):
    src = str(tmp_path)
    wise_schedule.schedule(src, "a.xml", date(2026, 12, 22), date(2026, 12, 21))
    made, remembered = [], []

    def create(*args):
        made.append(args)
        return {"transfer_id": 555}

    items = [_item(src)]
    assert wise_schedule.create_due(items, date(2026, 12, 20), create, lambda *a: remembered.append(a)) == []
    out = wise_schedule.create_due(items, date(2026, 12, 21), create, lambda *a: remembered.append(a))
    assert [r["transfer_id"] for r in out] == [555] and not out[0]["late"]
    assert made == [("Elisa Oyj", "FI8780001770229798", 31.98, "806021787496", "90512885428")]
    assert len(remembered) == 1
    # Toinen ajo samana päivänä ei luo uutta.
    assert wise_schedule.create_due(items, date(2026, 12, 21), create, lambda *a: None) == []
    assert len(made) == 1


def test_create_due_skips_invoice_with_manual_draft(tmp_path):
    src = str(tmp_path)
    wise_schedule.schedule(src, "a.xml", date(2026, 12, 22), date(2026, 12, 21))
    made = []
    out = wise_schedule.create_due([_item(src, wise_draft={"id": 9})], date(2026, 12, 21),
                                   lambda *a: made.append(a), lambda *a: None)
    assert out == [] and made == []
    assert wise_schedule.pending(src) == {}


def test_create_due_flags_late_and_reports_errors(tmp_path):
    from wise_client import WiseError

    src = str(tmp_path)
    wise_schedule.schedule(src, "a.xml", date(2026, 12, 22), date(2026, 12, 21))

    def boom(*a):
        raise WiseError("nope")

    out = wise_schedule.create_due([_item(src)], date(2026, 12, 28), boom, lambda *a: None)
    assert out[0]["error"] == "nope" and out[0]["late"]
    assert "epäonnistui" in wise_schedule.message(out[0])
    # Virheen jälkeen ajastus jää odottamaan seuraavaa ajoa.
    assert wise_schedule.pending(src) == {"a.xml": date(2026, 12, 21)}
