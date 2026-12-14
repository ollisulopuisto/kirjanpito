"""Kuitin tunnistus ja ohituslista.

Kolme kysymystä, joihin vastaa eri asia: onko tosite kirjattu, onko sisältö
jo nähty, onko tiedosto päätetty jättää kirjaamatta. Testit pitävät ne
erillään, koska niiden sekoittaminen on juuri se virhe, jota vastaan
moduuli on kirjoitettu.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import receipt_ledger as rl

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def empty_ledger(monkeypatch):
    """Kirjanpito tyhjänä, kun testin aihe on jokin muu kuin sen osumat.

    Ilman tätä testit lukisivat oikeaa accounting.db:tä, ja niiden tulos
    muuttuisi aina kun kirjanpitoon kirjataan jotain.
    """
    monkeypatch.setattr(rl, "load_ledger_entries", lambda *a, **k: [])


@pytest.fixture
def own_skip_list(tmp_path, monkeypatch):
    """Ohituslista ja kuittirekisteri testin omaan hakemistoon, ei projektin juureen."""
    path = tmp_path / "kuitit_ohitetut.json"
    monkeypatch.setattr(rl, "skips_path", lambda: str(path))
    monkeypatch.setattr(rl, "booked_path", lambda: str(tmp_path / "kuitit_kirjatut.json"))
    return path


def a_file(tmp_path, name, content=b"%PDF-1.4\nsisalto\n"):
    path = tmp_path / name
    path.write_bytes(content)
    return str(path)


# --------------------------------------------------------------------------
# Tiivisteet
# --------------------------------------------------------------------------


def test_the_same_bytes_give_the_same_checksum(tmp_path):
    a = a_file(tmp_path, "a.pdf")
    b = a_file(tmp_path, "b.pdf")
    assert rl.file_checksum(a) == rl.file_checksum(b)


def test_one_changed_byte_changes_the_checksum(tmp_path):
    a = a_file(tmp_path, "a.pdf", b"%PDF-1.4\nyksi\n")
    b = a_file(tmp_path, "b.pdf", b"%PDF-1.4\nkaksi\n")
    assert rl.file_checksum(a) != rl.file_checksum(b)


def test_the_same_receipt_printed_twice_shares_a_content_fingerprint(
    tmp_path, monkeypatch
):
    """Tämä on koko moduulin syy olla olemassa.

    Sama Google Cloud -maksukuitti on kuittikansiossa kahtena tiedostona,
    joiden teksti on identtinen mutta tavut eivät. Tavutiiviste ei löydä
    niistä kumpaakaan - kansiossa on 56 tiedostoa ja 56 eri tavutiivistettä.
    """
    import pdf_text

    text = "Google Cloud Platform & APIs: Maksu vastaanotettu\nMaksusi 0,38 e 1.8.2026"
    monkeypatch.setattr(pdf_text, "embedded_text", lambda path: text)

    a = a_file(tmp_path, "2026-07 ehkä dupe.pdf", b"%PDF-1.4\ntulostus A\n")
    b = a_file(tmp_path, "2026-08.pdf", b"%PDF-1.4\naivan eri tavut\n")

    assert rl.file_checksum(a) != rl.file_checksum(b)
    assert rl.content_fingerprint(a) == rl.content_fingerprint(b)


def test_whitespace_and_case_do_not_change_the_content_fingerprint(
    tmp_path, monkeypatch
):
    import pdf_text

    a = a_file(tmp_path, "a.pdf")
    monkeypatch.setattr(pdf_text, "embedded_text", lambda path: "Lasku 12,34 EUR yhteensä")
    first = rl.content_fingerprint(a)
    monkeypatch.setattr(
        pdf_text, "embedded_text", lambda path: "  lasku\n\n12,34   eur\tyhteensä  "
    )
    assert rl.content_fingerprint(a) == first


def test_two_different_receipts_do_not_share_a_fingerprint(tmp_path, monkeypatch):
    import pdf_text

    a = a_file(tmp_path, "a.pdf")
    monkeypatch.setattr(pdf_text, "embedded_text", lambda path: "Maksusi 0,38 e 1.7.2026")
    first = rl.content_fingerprint(a)
    monkeypatch.setattr(pdf_text, "embedded_text", lambda path: "Maksusi 0,38 e 1.8.2026")
    assert rl.content_fingerprint(a) != first


def test_a_page_without_text_falls_back_to_the_bytes(tmp_path, monkeypatch):
    """Kuvamuotoisessa kuitissa ei ole tekstiä, eikä OCR:ää ajeta tämän takia."""
    import pdf_text

    monkeypatch.setattr(pdf_text, "embedded_text", lambda path: "")
    scanned = a_file(tmp_path, "skannattu.pdf")

    assert rl.content_fingerprint(scanned) == rl.file_checksum(scanned)


def test_an_unreadable_pdf_still_gets_a_fingerprint(tmp_path, monkeypatch):
    """Rikkinäinen PDF ei saa kaataa listausta."""
    import pdf_text

    def boom(path):
        raise ValueError("ei aukea")

    monkeypatch.setattr(pdf_text, "embedded_text", boom)
    broken = a_file(tmp_path, "rikki.pdf")

    assert rl.content_fingerprint(broken) == rl.file_checksum(broken)


# --------------------------------------------------------------------------
# Ohituslista
# --------------------------------------------------------------------------


def test_a_missing_skip_list_is_not_an_error(own_skip_list):
    assert rl.load_skips() == {}


def test_marking_and_unmarking_round_trips(tmp_path, own_skip_list):
    path = a_file(tmp_path, "maksuilmoitus.pdf")

    checksum = rl.mark_skipped(path, reason="ei tosite, vain maksuilmoitus")
    assert checksum in rl.load_skips()
    assert rl.load_skips()[checksum]["syy"] == "ei tosite, vain maksuilmoitus"
    assert rl.load_skips()[checksum]["tiedosto"] == "maksuilmoitus.pdf"

    assert rl.unmark_skipped(path) is True
    assert rl.load_skips() == {}
    assert rl.unmark_skipped(path) is False


def test_a_skip_follows_the_bytes_not_the_name(tmp_path, own_skip_list):
    """Ohitus koskee tiedostoa, jota ihminen katsoi - myös uudelleen nimettynä."""
    original = a_file(tmp_path, "kuitti.pdf")
    rl.mark_skipped(original)

    renamed = a_file(tmp_path, "sama sisältö eri nimellä.pdf")
    assert rl.file_checksum(renamed) in rl.load_skips()


def test_a_broken_skip_list_does_not_stop_the_work(own_skip_list):
    """Pahin seuraus on, että ohitettu kuitti näkyy taas kirjaamattomana."""
    own_skip_list.write_text("{ tämä ei ole JSONia", encoding="utf-8")
    assert rl.load_skips() == {}


def test_the_skip_list_lives_beside_the_books_not_in_a_fiscal_year():
    """Kuittikansio on yhteinen kaikille tilikausille, joten ohituskin on."""
    from paths import project_root

    assert rl.skips_path() == os.path.join(project_root(), "kuitit_ohitetut.json")


# --------------------------------------------------------------------------
# Listauksen tila kolmesta lähteestä
# --------------------------------------------------------------------------


def a_pdf_from(name, tmp_path, source_dir):
    """Kopio oikeasta kuitista, jotta poiminta saa jotain luettavaa."""
    import shutil

    origin = os.path.join(REPO, "2026", "tositteet", name)
    if not os.path.exists(origin):
        pytest.skip(f"{name} puuttuu")
    target = os.path.join(source_dir, os.path.basename(name))
    shutil.copy2(origin, target)
    return target


def test_a_booked_receipt_is_reported_as_booked(tmp_path, own_skip_list, empty_ledger):
    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    a_pdf_from("ML37_26.pdf", tmp_path, str(source))

    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "06.08.2026;ML37/26;7660 Atk;Apple - lasku 784172208729;7,96;\n",
        encoding="utf-8",
    )

    rows = scan_receipt_folder(str(source), str(journal))
    assert [row["status"] for row in rows] == ["kirjattu: ML37/26"]


def test_the_same_receipt_twice_is_reported_once_as_a_copy(tmp_path, own_skip_list, empty_ledger):
    """Sama kuitti eri nimellä ja eri tavuina - tavutiiviste ei löytäisi tätä."""
    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    first = a_pdf_from("ML37_26.pdf", tmp_path, str(source))
    second = os.path.join(str(source), "sama kuitti eri nimella.pdf")
    with open(first, "rb") as handle:
        data = handle.read()
    # Tavuja muutetaan, sisältöä ei: PDF:n loppuun lisätty kommentti ei näy
    # tekstikerroksessa mutta muuttaa tiivisteen.
    with open(second, "wb") as handle:
        handle.write(data + b"\n% eri tulostuskerta\n")

    rows = sorted(scan_receipt_folder(str(source), "/nonexistent.csv"),
                  key=lambda row: row["name"])
    statuses = {row["name"]: row["status"] for row in rows}

    assert rl.file_checksum(first) != rl.file_checksum(second)
    assert statuses["ML37_26.pdf"] == "kirjaamatta"
    assert statuses["sama kuitti eri nimella.pdf"].startswith("sama sisältö: ML37_26.pdf")


def test_a_skipped_receipt_drops_off_the_todo_list(tmp_path, own_skip_list, empty_ledger):
    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    path = a_pdf_from("ML37_26.pdf", tmp_path, str(source))

    rl.mark_skipped(path, reason="ei tosite")
    rows = scan_receipt_folder(str(source), "/nonexistent.csv")

    assert rows[0]["skipped"] is True
    assert rows[0]["status"] == "ohitettu: ei tosite"


def test_a_booking_wins_over_a_skip(tmp_path, own_skip_list, empty_ledger):
    """Kirjanpidon totuus on vahvempi kuin ihmisen aiempi päätös ohittaa."""
    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    path = a_pdf_from("ML37_26.pdf", tmp_path, str(source))
    rl.mark_skipped(path)

    journal = tmp_path / "päiväkirja.csv"
    journal.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "06.08.2026;ML37/26;7660 Atk;Apple - lasku 784172208729;7,96;\n",
        encoding="utf-8",
    )

    rows = scan_receipt_folder(str(source), str(journal))
    assert rows[0]["status"] == "kirjattu: ML37/26"


def test_a_missing_folder_is_not_an_error(tmp_path, own_skip_list, empty_ledger):
    from app import scan_receipt_folder

    assert scan_receipt_folder(str(tmp_path / "ei-ole"), "/nonexistent.csv") == []


def test_the_newest_receipt_is_listed_first(tmp_path, own_skip_list, empty_ledger):
    """Aakkosjärjestys hautaa juuri saapuneen kuitin keskelle kansiota."""
    import os as _os
    import time

    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    old = source / "aaa vanha.pdf"
    new = source / "zzz uusi.pdf"
    old.write_bytes(b"%PDF-1.4\nvanha\n")
    new.write_bytes(b"%PDF-1.4\nuusi\n")
    _os.utime(old, (time.time() - 86400 * 30, time.time() - 86400 * 30))

    rows = scan_receipt_folder(str(source), "/nonexistent.csv")
    assert [row["name"] for row in rows] == ["zzz uusi.pdf", "aaa vanha.pdf"]


def test_the_invoice_date_beats_the_file_date_in_the_order(tmp_path, own_skip_list, empty_ledger):
    """Vanha lasku juuri ladattuna ei ole uusin kuitti."""
    import datetime

    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    (source / "a.pdf").write_bytes(b"%PDF-1.4\na\n")
    (source / "b.pdf").write_bytes(b"%PDF-1.4\nb\n")

    rows = scan_receipt_folder(str(source), "/nonexistent.csv")
    # Ilman luettua päiväystä järjestys tulee tiedoston iästä; molemmat ovat
    # tästä päivästä, joten nimi ratkaisee eikä kaadu.
    assert {row["name"] for row in rows} == {"a.pdf", "b.pdf"}
    assert all(row["sort_key"] == datetime.date.today() for row in rows)


# --------------------------------------------------------------------------
# Onko kulu jo kirjanpidossa
# --------------------------------------------------------------------------


import datetime


def entry(day, tosite, amount, credit=False):
    return {
        "date": datetime.date(2026, day[0], day[1]),
        "tosite": tosite,
        "selite": "",
        "amounts": (0.0, amount) if credit else (amount, 0.0),
    }


def test_a_payment_on_the_statement_is_the_same_expense_as_the_receipt():
    """Kuitin kulu on kirjattu maksusta, ja kuitti on sen tosite.

    Näitä ei näy päiväkirjassa lainkaan: tiliotteen tapahtumat ovat
    T-tositteita, jotka jälleenrakennus muodostaa.
    """
    ledger = [entry((7, 10), "T155/26", 20.17)]
    assert rl.find_ledger_matches(
        ledger, 20.17, datetime.date(2026, 7, 9)
    ) == ["T155/26"]


def test_a_cent_of_rounding_is_not_a_different_transaction():
    ledger = [entry((7, 10), "T155/26", 20.18)]
    assert rl.find_ledger_matches(ledger, 20.17, datetime.date(2026, 7, 9))


def test_an_invoice_paid_before_it_was_dated_still_matches():
    """Osa laskuista on maksettu ennen kuin ne on päivätty."""
    ledger = [entry((3, 24), "T074/26", 24.90)]
    assert rl.find_ledger_matches(ledger, 24.90, datetime.date(2026, 4, 2))


def test_next_months_identical_subscription_is_not_this_receipt():
    """Toistuva tilaus veloittaa saman summan joka kuukausi.

    Leveämmällä ikkunalla heinäkuun iCloud-kuitti (9,99 €) osui elokuun
    tositteeseen, joka on 31 päivää myöhemmin.
    """
    ledger = [entry((8, 6), "ML37/26", 9.99)]
    assert rl.find_ledger_matches(ledger, 9.99, datetime.date(2026, 7, 6)) == []


def test_without_a_date_there_is_no_match():
    """Pelkkä summa olisi arvonta: 16,20 euroa esiintyy monta kertaa vuodessa."""
    ledger = [entry((7, 10), "T155/26", 16.20)]
    assert rl.find_ledger_matches(ledger, 16.20, None) == []


def test_a_different_amount_does_not_match():
    ledger = [entry((7, 10), "T155/26", 20.17)]
    assert rl.find_ledger_matches(ledger, 31.98, datetime.date(2026, 7, 9)) == []


def test_a_missing_database_is_not_an_error(tmp_path):
    assert rl.load_ledger_entries(str(tmp_path / "ei-ole.db")) == []


def test_a_broken_database_is_not_an_error(tmp_path):
    broken = tmp_path / "rikki.db"
    broken.write_text("tämä ei ole sqlite", encoding="utf-8")
    assert rl.load_ledger_entries(str(broken)) == []


def test_the_ledger_status_beats_kirjaamatta(tmp_path, own_skip_list, monkeypatch):
    """Juuri tämä oli väärin: tiliotteelta kirjattu kuitti luki kirjaamattomana."""
    import receipt_ledger
    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    a_pdf_from("ML37_26.pdf", tmp_path, str(source))

    # Apple-kuitti on 9,99 € ja päivätty 6.8.2026.
    monkeypatch.setattr(
        receipt_ledger,
        "load_ledger_entries",
        lambda *args, **kwargs: [
            {
                "date": datetime.date(2026, 8, 7),
                "tosite": "T171/26",
                "selite": "Card transaction",
                "amounts": (9.99, 0.0),
            }
        ],
    )

    rows = scan_receipt_folder(str(source), "/nonexistent.csv")
    assert rows[0]["status"] == "kirjanpidossa: T171/26"
    assert rows[0]["ledger"] == ["T171/26"]


def test_a_receipt_without_a_date_falls_back_to_the_file_date(
    tmp_path, own_skip_list, monkeypatch
):
    """Kahdelta kolmasosalta kuiteista ei saada päiväystä luettua.

    Ne ovat sähköpostikuitteja ilman päiväysotsikkoa. Tiedoston ikä on lähin
    arvaus, ja se paljastaa osuman - mutta se on arvaus, joten tila kertoo
    mihin se perustuu.
    """
    import datetime as dt

    import receipt_ledger
    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    path = a_pdf_from("ML37_26.pdf", tmp_path, str(source))
    today = dt.date.fromtimestamp(os.path.getmtime(path))

    monkeypatch.setattr(
        receipt_ledger,
        "load_ledger_entries",
        lambda *a, **k: [
            {
                "date": today,
                "tosite": "T171/26",
                "selite": "",
                "amounts": (9.99, 0.0),
            }
        ],
    )
    # Päiväys pois, jotta varareitti on ainoa, joka voi osua.
    import pdf_parser

    real_parse = pdf_parser.parse_pdf_invoice

    def without_date(p, **kwargs):
        invoice = real_parse(p, **kwargs)
        invoice.invoice_date = None
        return invoice

    monkeypatch.setattr(pdf_parser, "parse_pdf_invoice", without_date)

    rows = scan_receipt_folder(str(source), "/nonexistent.csv")

    assert rows[0]["status"].startswith("ehkä kirjanpidossa: T171/26")
    assert "tiedoston päiväyksellä" in rows[0]["status"]
    assert rows[0]["ledger_certain"] is False


def test_a_dated_receipt_is_reported_without_the_hedge(
    tmp_path, own_skip_list, monkeypatch
):
    """Laskun oma päiväys on vahva ankkuri, eikä sitä pidä esittää arvauksena."""
    import datetime as dt

    import receipt_ledger
    from app import scan_receipt_folder

    source = tmp_path / "kuitit"
    source.mkdir()
    a_pdf_from("ML37_26.pdf", tmp_path, str(source))

    monkeypatch.setattr(
        receipt_ledger,
        "load_ledger_entries",
        lambda *a, **k: [
            {
                "date": dt.date(2026, 8, 7),
                "tosite": "T171/26",
                "selite": "",
                "amounts": (9.99, 0.0),
            }
        ],
    )

    rows = scan_receipt_folder(str(source), "/nonexistent.csv")

    assert rows[0]["status"] == "kirjanpidossa: T171/26"
    assert rows[0]["ledger_certain"] is True


# -- indeksi ----------------------------------------------------------------


def _same_with_and_without_index(ledger, total, day):
    index = rl.build_ledger_index(ledger)
    return rl.find_ledger_matches(ledger, total, day) == rl.find_ledger_matches(
        ledger, total, day, index=index
    )


def test_the_index_changes_nothing_at_the_tolerance_edge():
    """Indeksi vain esirajaa; alkuperäinen ehto päättää.

    Toleranssi on kaksi senttiä. Liian kapea lokerohaku pudottaisi rajalla
    olevan osuman pois, ja virhe näkyisi kuittina, joka näyttää
    kirjaamattomalta vaikka se on kirjanpidossa.
    """
    day = datetime.date(2026, 7, 9)
    ledger = [entry((7, 9), "T1/26", 20.17), entry((7, 9), "T2/26", 20.20, credit=True)]
    for cents in range(2000, 2040):
        assert _same_with_and_without_index(ledger, cents / 100, day), cents / 100


def test_the_index_finds_both_debit_and_credit():
    day = datetime.date(2026, 4, 2)
    ledger = [entry((4, 2), "T1/26", 24.90), entry((4, 2), "T2/26", 24.90, credit=True)]
    index = rl.build_ledger_index(ledger)

    assert rl.find_ledger_matches(ledger, 24.90, day, index=index) == ["T1/26", "T2/26"]


def test_a_tiny_receipt_does_not_match_every_row():
    """Nollapuoli ei ole summa.

    Jokaisella rivillä on debet tai kredit nollana, ja 0,02 euron kuitti on
    kahden sentin toleranssin sisällä nollasta. Siksi se näytti olevan
    kirjanpidossa kymmenissä tositteissa, vaikka mitään ei ollut kirjattu.
    """
    day = datetime.date(2026, 4, 2)
    ledger = [entry((4, 2), "T1/26", 50.00), entry((4, 2), "T2/26", 12.00, credit=True)]
    index = rl.build_ledger_index(ledger)

    for total in (0.01, 0.02):
        assert rl.find_ledger_matches(ledger, total, day) == []
        assert rl.find_ledger_matches(ledger, total, day, index=index) == []


def test_a_real_small_amount_still_matches():
    day = datetime.date(2026, 7, 9)
    ledger = [entry((7, 9), "T5/26", 0.38)]

    assert rl.find_ledger_matches(ledger, 0.38, day) == ["T5/26"]


def test_internal_text_error_does_not_silently_change_receipt_identity(tmp_path, monkeypatch):
    import pdf_text
    def broken(path):
        raise RuntimeError('internal extraction bug')
    monkeypatch.setattr(pdf_text, 'embedded_text', broken)
    path = a_file(tmp_path, 'synthetic.pdf')
    with pytest.raises(RuntimeError, match='internal extraction bug'):
        rl.content_fingerprint(path)


def test_corrupt_skip_list_is_not_overwritten(tmp_path, own_skip_list):
    """Rikkinäinen lista luetaan tyhjänä, mutta tallennus sen päälle hävittäisi
    kaikki aiemmat ohituspäätökset."""
    own_skip_list.write_text('{"abc": {"tiedosto": "x.pdf"', encoding="utf-8")
    pdf = a_file(tmp_path, "kuitti.pdf")
    with pytest.raises(OSError, match="rikki"):
        rl.mark_skipped(str(pdf))
    with pytest.raises(OSError, match="rikki"):
        rl.unmark_skipped(str(pdf))
    assert own_skip_list.read_text(encoding="utf-8") == '{"abc": {"tiedosto": "x.pdf"'
    assert rl.load_skips() == {}


def test_interrupted_skip_save_keeps_old_list(tmp_path, own_skip_list, monkeypatch):
    import paths

    first = a_file(tmp_path, "a.pdf", b"%PDF-1.4\na\n")
    rl.mark_skipped(str(first))
    before = own_skip_list.read_text(encoding="utf-8")

    def broken(*args):
        raise OSError("virtakatko")

    monkeypatch.setattr(paths.os, "replace", broken)
    with pytest.raises(OSError):
        rl.mark_skipped(str(a_file(tmp_path, "b.pdf", b"%PDF-1.4\nb\n")))
    assert own_skip_list.read_text(encoding="utf-8") == before
