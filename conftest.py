"""Vahti: testit eivät saa koskea oikeaan kirjanpitoaineistoon.

Rakennus kirjoittaa pääkirjan, päiväkirjan, raportit ja tietokannan. Jos
testi ajaa sen hiekkalaatikon ohi, se ylikirjoittaa oikean tilikauden -
mahdollisesti lukitun ja jo ilmoitetun. Vahinko ei näy virheenä vaan
hiljaa muuttuneena aineistona, ja se huomataan vasta kun luvut eivät
täsmää.

Sama vika on korjattu kerran ennenkin (ks. test_accounting.py:n
make_sandbox), mikä on juuri syy vahtiin: yksittäisen testin korjaus ei
estä seuraavaa. Vahti tarttuu jokaiseen testiin erikseen ja nimeää
syyllisen heti, eikä vasta ajon lopussa.

Vertailu on kaksivaiheinen. Jokaisen testin ympärillä luetaan pelkkä
stat, joka on halpa; tiiviste lasketaan vain jos stat muuttui. Pelkkä
aikaleima ei riitä tuomioksi, koska rakennus voi kirjoittaa saman
sisällön uudelleen - se on turha kirjoitus mutta ei vahinko - ja pelkkä
tiiviste joka testille maksaisi koko ajossa enemmän kuin vahti on
arvoinen.
"""

import hashlib
import os
import tempfile

import pytest

from paths import project_root

# Tiedostot, joiden muuttuminen kesken testiajon on aina vika. Raportit ja
# välimuistit jätetään pois: ne syntyvät uudelleen eikä niissä ole mitään,
# mitä ei saisi menettää.
WATCHED_NAMES = (
    "päiväkirja.csv",
    "päiväkirja_cleaned.csv",
    "pääkirja_cleaned.csv",
    "tase_cleaned.csv",
    "tuloslaskelma_cleaned.csv",
)


def _year_dirs(root):
    """Tilikausikansiot, esim. 2025 ja 2026."""
    try:
        names = os.listdir(root)
    except OSError:
        return []
    return [
        os.path.join(root, n)
        for n in names
        if len(n) == 4 and n.isdigit() and os.path.isdir(os.path.join(root, n))
    ]


# Oikea datajuuri ennen kuin testit eristävät ympäristön: vartija valvoo
# sitä, myös kun juuri on asetettu ~/.config/kirjanpito/.env:ssä.
_REAL_ROOT = project_root()
# CI-ajureilla (GitHub Actions) XDG_CONFIG_HOME on asetettu valmiiksi; vain
# testin itse vaihtama arvo saa ohjata juuren.
_SESSION_XDG = os.environ.get("XDG_CONFIG_HOME")
def _seed_test_root():
    """Uusi väliaikainen juuri koodin mukana tulevin pohjin, kuten ennen koodin hakemistossa.

    Joka testille oma: yhteinen juuri vuotaisi testin kirjoittamat tiedostot seuraaville.
    """
    import shutil

    root = tempfile.mkdtemp(prefix="kirjanpito-test-root-")
    code_dir = os.path.dirname(os.path.abspath(__file__))
    for name, target in (
        ("tilikartta.csv", "tilikartta.csv"),
        ("rebuild_config.json", "rebuild_config.json"),
        ("rebuild_config.example.json", "rebuild_config.json"),
    ):
        src, dst = os.path.join(code_dir, name), os.path.join(root, target)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copyfile(src, dst)
    return root


def watched_paths(root=None):
    root = root or _REAL_ROOT
    paths = [os.path.join(root, "accounting.db")]
    for year_dir in _year_dirs(root):
        paths += [os.path.join(year_dir, name) for name in WATCHED_NAMES]
    return [p for p in paths if os.path.exists(p)]


def stamp(paths):
    """{polku: (koko, muokkausaika)} - halpa tarkistus joka testille.

    Puuttuva tiedosto jätetään pois eikä merkitä Nonella: sen poistuminen
    näkyy avaimen katoamisena, ja poistuminen on sekin vahinko.
    """
    out = {}
    for path in paths:
        try:
            st = os.stat(path)
        except OSError:
            continue
        out[path] = (st.st_size, st.st_mtime_ns)
    return out


def digest(path):
    """Tiedoston sisällön tiiviste, tai None jos sitä ei ole."""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def fingerprint(paths):
    """{polku: (koko, tiiviste)} - tarkka vertailu, vain kun stat muuttui."""
    out = {}
    for path in paths:
        try:
            size = os.stat(path).st_size
        except OSError:
            continue
        out[path] = (size, digest(path))
    return out


def describe_changes(before, after):
    """Muutokset ihmisen luettavaksi, tyhjä lista jos mitään ei tapahtunut."""
    lines = []
    for path in sorted(set(before) | set(after)):
        was, now = before.get(path), after.get(path)
        if was == now:
            continue
        name = os.path.relpath(path, project_root())
        if was is None:
            lines.append(f"  {name}: luotiin ({now[0]} tavua)")
        elif now is None:
            lines.append(f"  {name}: poistettiin")
        elif was[0] == now[0]:
            # Sama koko, eri sisältö: ilman tätä rivi lukisi "77067 ->
            # 77067 tavua" eikä kertoisi mitään.
            lines.append(f"  {name}: sisältö muuttui ({now[0]} tavua)")
        else:
            lines.append(f"  {name}: {was[0]} -> {now[0]} tavua")
    return lines


# Sisällön perustaso otetaan kerran istunnon alussa. Testin jälkeen sitä ei
# voisi enää laskea: tiedosto on jo muuttunut.
_baseline = {"content": None, "stat": None}


@pytest.fixture(autouse=True)
def ignore_users_data_root():
    """Käyttäjän ~/.config/kirjanpito/.env:n KIRJANPITO_ROOT ei saa ohjata testejä oikeaan dataan.

    Ilman monkeypatch-fixturea: muuten testin monkeypatch purettaisiin vasta
    datavartijan jälkeen, ja vartija näkisi testin paikkaaman os.path.existsin.
    """
    import paths

    real, real_default = paths._root_from_user_env, paths._default_root
    # Testi, joka asettaa oman XDG_CONFIG_HOMEn, saa lukea sen. Muuten
    # oletusjuuri on väliaikainen: ei käyttäjän ~/.config/kirjanpitoa.
    def test_set_xdg():
        return os.environ.get("XDG_CONFIG_HOME") not in (None, _SESSION_XDG)

    paths._root_from_user_env = lambda: real() if test_set_xdg() else None
    test_root = _seed_test_root()
    # load_dotenv kirjoittaa .env-arvot os.environiin; ilman palautusta
    # KIRJANPITO_ROOT vuotaisi seuraaviin testeihin ja osoittaisi oikeaan dataan.
    saved_env = dict(os.environ)
    for key in ("KIRJANPITO_ROOT", "KIRJANPITO_KUITIT"):
        os.environ.pop(key, None)
    paths._default_root = lambda: real_default() if test_set_xdg() else test_root
    yield
    paths._root_from_user_env, paths._default_root = real, real_default
    os.environ.clear()
    os.environ.update(saved_env)
    import shutil

    shutil.rmtree(test_root, ignore_errors=True)


@pytest.fixture(autouse=True)
def real_accounting_data_is_untouched():
    if _baseline["content"] is None:
        paths = watched_paths()
        _baseline["content"] = fingerprint(paths)
        _baseline["stat"] = stamp(paths)

    yield

    now_stat = stamp(watched_paths())
    if now_stat == _baseline["stat"]:
        return  # Mitään ei kirjoitettu; tiivistettä ei tarvita.

    # Stat muuttui. Vasta sisältö ratkaisee, oliko kyse vahingosta.
    now_content = fingerprint(watched_paths())
    changes = describe_changes(_baseline["content"], now_content)

    # Perustaso siirretään nykytilaan, jottei sama muutos toistu jokaisessa
    # seuraavassa testissä ja hukuta oikeaa syyllistä.
    _baseline["content"] = now_content
    _baseline["stat"] = now_stat

    if changes:
        pytest.fail(
            "Testi kirjoitti oikeaan kirjanpitoaineistoon:\n"
            + "\n".join(changes)
            + "\n\nRakennus kuuluu hiekkalaatikkoon: kopioi tilikausi "
            "tmp_pathiin ja paikkaa rebuild_accounting.root_dir siihen "
            "(ks. test_accounting.py:n make_sandbox).",
            pytrace=False,
        )



def _use_example_config_in_a_fresh_checkout():
    """Ilman omaa rebuild_config.json:ia testit lukevat esimerkkikonfiguraatiota.

    Vain projektin juuressa: testit, jotka vaihtavat juuren väliaikaiseksi,
    näkevät puuttuvan konfiguraation kuten ennenkin.
    """
    import paths

    repo = os.path.dirname(os.path.abspath(__file__))
    original = paths.rebuild_config_path

    def rebuild_config_path():
        path = original()
        if os.path.dirname(path) == repo and not os.path.exists(path):
            return os.path.join(repo, "rebuild_config.example.json")
        return path

    paths.rebuild_config_path = rebuild_config_path


_use_example_config_in_a_fresh_checkout()
