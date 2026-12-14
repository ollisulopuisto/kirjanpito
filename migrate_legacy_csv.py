"""Kertaluonteinen siirto: vanhat suojatut vientitiedostot merkittyiksi.

Ennen merkkisaraketta (csv_safety.MARKER_COLUMN) kirjoitetut viennit, eli
wise_sync-tiliotteet ja siivotut päiväkirja- ja pääkirjatiedostot, sisältävät
escape_cell-funktion lisäämiä heittomerkkejä mutta ei merkkiä. Lukijat jättävät
merkittömät tiedostot rauhaan, koska pankin lataamassa tiedostossa heittomerkit
ovat aitoja. Tämä komento lisää merkkisarakkeen ja säilyttää alkuperäisen
.bak-tiedostona. Solut jäävät levyllä suojatuiksi (merkki tarkoittaa, että
lukija purkaa suojauksen), joten tiedostoa ei voi avata kaavoina.

    python migrate_legacy_csv.py --migrate-legacy <tiedosto tai kansio> [...]

Kansiosta käsitellään rekursiivisesti vain tiedostot statement_*.csv sekä
pääkirja_cleaned.csv ja päiväkirja_cleaned.csv (myös ilman ääkkösiä). Muut
raportit, kuten tuloslaskelma ja tase, jäävät rauhaan. Ajaa vain tiedostoille, jotka ohjelma on itse kirjoittanut:
pankin lataamia tiedostoja ei pidä siirtää. Jo merkitty tiedosto ohitetaan
(komento on idempotentti). Olemassa oleva .bak-tiedosto estää siirron.
"""

import argparse
import csv
import os
import shutil
import sys
import unicodedata

from csv_safety import MARKER_COLUMN, MARKER_VALUE, is_marked, unescape_cell


def _delimiter(header_line):
    return ";" if header_line.count(";") > header_line.count(",") else ","


def migrate_file(path):
    """Siirtää yhden tiedoston. Palauttaa "migrated", "already-marked" tai
    "empty". Nostaa FileExistsError, jos .bak on jo olemassa."""
    with open(path, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    bom = text.startswith("\ufeff")
    if bom:
        text = text[1:]
    if not text.strip():
        return "empty"
    delimiter = _delimiter(text.splitlines()[0])
    rows = list(csv.reader(text.splitlines(keepends=True), delimiter=delimiter))
    header = rows[0]
    if is_marked(header):
        return "already-marked"
    backup = path + ".bak"
    if os.path.exists(backup):
        raise FileExistsError(f"{backup} on jo olemassa; siirtoa ei tehdä")
    # Solut kirjoitetaan sellaisinaan: ne ovat jo suojattuja, ja merkki kertoo
    # lukijalle, että suojaus puretaan lukiessa. Tyhjät rivit säilyvät.
    out = [header + [MARKER_COLUMN]]
    for r in rows[1:]:
        out.append(r + [MARKER_VALUE] if r else r)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        if bom:
            f.write("\ufeff")
        csv.writer(f, delimiter=delimiter).writerows(out)
    shutil.copy2(path, backup)
    os.replace(tmp, path)
    return "migrated"


_GENERATED = {
    "pääkirja_cleaned.csv",
    "paakirja_cleaned.csv",
    "päiväkirja_cleaned.csv",
    "paivakirja_cleaned.csv",
}


def _is_generated_name(name):
    name = unicodedata.normalize("NFC", name)
    return name in _GENERATED or (
        name.startswith("statement_") and name.endswith(".csv")
    )


def _is_marker_backup(backup, current_rows, marker_idx):
    """Tosi, jos .bak on _ensure_marker_column:in ottama kopio: ei merkkisaraketta, ja
    sen tietueet ovat nykyisen päiväkirjan alkupään tietueet ilman merkkisolua."""
    try:
        with open(backup, "r", encoding="utf-8", newline="") as f:
            old = list(csv.reader(f.read().splitlines(keepends=True), delimiter=";"))
    except (OSError, UnicodeDecodeError):
        return False
    if not old or MARKER_COLUMN in old[0] or len(old) > len(current_rows):
        return False
    # Sarakkeet verrataan nimellä: päiväkirjaan on voitu lisätä valinnaisia
    # sarakkeita (esim. Kustannuspaikka) .bak:n ottamisen jälkeen, eikä sellainen
    # saa estää tunnistamista. Vanhan otsikon jokaisen sarakkeen on löydyttävä
    # nykyisestä.
    current_header = current_rows[0]
    try:
        positions = [current_header.index(name) for name in old[0]]
    except ValueError:
        return False
    for o, c in zip(old, current_rows):
        if len(o) != len(positions):
            if o:
                return False
            continue
        if o != [c[i] if i < len(c) else "" for i in positions]:
            return False
    return True


def migrate_journal(path):
    """Päiväkirjan rivikohtainen siirto. Palauttaa "migrated", "unchanged" tai "empty".

    Päiväkirjassa on käsin kirjoitettuja ja append_voucherin lisäämiä rivejä
    sekaisin, joten merkki on rivillä. Rivi saa merkin v1 vain, jos jokin sen
    solu näyttää ohjelman suojaamalta: yksi tai useampi heittomerkki, jonka
    jälkeen tulee kaavamerkki (= + - @ jne.). Solut jäävät sellaisinaan.
    Sama sääntö kuin unescape_cell: aito 'O'Connor tai 'Vendor ei ole suojaus.
    Jo merkityt rivit jätetään ennalleen (komento on idempotentti); .bak säilyy.

    Rajaus: käsin kirjoitettu solu, joka alkaa heittomerkillä ja kaavamerkillä,
    tulkitaan suojaukseksi. Sellainen on käytännössä aina taulukkolaskennan
    tapa kirjoittaa kaava tekstinä.
    """
    with open(path, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    if not text.strip():
        return "empty"
    crlf = "\r\n" in text
    rows = list(csv.reader(text.splitlines(keepends=True), delimiter=";"))
    header = rows[0]
    had_marker = MARKER_COLUMN in header
    if not had_marker:
        header = header + [MARKER_COLUMN]
        rows = [header] + [r + [""] if r else r for r in rows[1:]]
    idx = header.index(MARKER_COLUMN)
    before_marking = [list(r) for r in rows]
    changed = False
    for r in rows[1:]:
        if not r or len(r) <= idx or r[idx] == MARKER_VALUE:
            continue
        if any(unescape_cell(c) != c for i, c in enumerate(r) if i != idx):
            r[idx] = MARKER_VALUE
            changed = True
    if had_marker and not changed:
        return "unchanged"
    backup = path + ".bak"
    if os.path.exists(backup):
        # append_voucherin luoma .bak on alkuperäinen päiväkirja: se säilytetään
        # sellaisenaan. Muu .bak estää siirron.
        if not _is_marker_backup(backup, before_marking, idx):
            raise FileExistsError(f"{backup} on jo olemassa; siirtoa ei tehdä")
    else:
        shutil.copy2(path, backup)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        csv.writer(f, delimiter=";", lineterminator="\r\n" if crlf else "\n").writerows(
            rows
        )
    os.replace(tmp, path)
    return "migrated"


def find_files(targets):
    found = []
    for target in targets:
        if os.path.isdir(target):
            for base, _dirs, names in os.walk(target):
                for name in sorted(names):
                    if _is_generated_name(name):
                        found.append(os.path.join(base, name))
        else:
            found.append(target)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--migrate-legacy", nargs="+", metavar="PATH", default=[])
    parser.add_argument(
        "--migrate-journal",
        nargs="+",
        metavar="FILE",
        default=[],
        help="päiväkirjatiedostot: rivikohtainen merkki suojatuille riveille",
    )
    args = parser.parse_args(argv)
    status = 0
    if not args.migrate_legacy and not args.migrate_journal:
        parser.error("anna --migrate-legacy tai --migrate-journal")
    for path in args.migrate_journal:
        try:
            print(f"{migrate_journal(path)}: {path}")
        except (OSError, csv.Error) as e:
            print(f"virhe: {path}: {e}", file=sys.stderr)
            status = 1
    for path in find_files(args.migrate_legacy):
        try:
            print(f"{migrate_file(path)}: {path}")
        except (OSError, csv.Error) as e:
            print(f"virhe: {path}: {e}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
