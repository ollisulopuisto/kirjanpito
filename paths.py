"""Keskitetty polkujen selvitys.

Kaikki moduulit hakevat datahakemistot tämän kautta, jotta projektin voi
kloonata ja ajaa mistä tahansa hakemistosta millä tahansa koneella.
Juurihakemiston voi ylikirjoittaa ympäristömuuttujalla KIRJANPITO_ROOT,
jolloin koodi ja kirjanpitodata voivat olla eri paikoissa.
"""

import os
import tempfile
import unicodedata

ENV_ROOT = "KIRJANPITO_ROOT"


def normalize_path(path: str) -> str:
    """Palauttaa polun siinä Unicode-muodossa, joka löytyy levyltä.

    macOS tallentaa tiedostonimet NFD-muodossa, Linux yleensä NFC-muodossa,
    joten "pääkirja.csv" eroaa tavutasolla koneiden välillä.
    """
    nfc = unicodedata.normalize("NFC", path)
    if os.path.exists(nfc):
        return nfc
    nfd = unicodedata.normalize("NFD", path)
    if os.path.exists(nfd):
        return nfd
    return nfc


CODE_DIR = os.path.dirname(os.path.abspath(__file__))


def config_dir() -> str:
    """~/.config/kirjanpito (tai $XDG_CONFIG_HOME/kirjanpito)."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return os.path.join(os.path.expanduser(config_home), "kirjanpito")


def cache_dir() -> str:
    """Uudelleen haettava välimuisti, ~/.cache/kirjanpito: ei koodin eikä kirjanpidon hakemistoon."""
    cache_home = os.environ.get("XDG_CACHE_HOME") or "~/.cache"
    return os.path.join(os.path.expanduser(cache_home), "kirjanpito")


def template_path(root: str, name: str) -> str:
    """Oma tiedosto datajuuresta, muuten koodin mukana tuleva pohja (vain luettavaksi)."""
    own = normalize_path(os.path.join(root, name))
    if os.path.exists(own):
        return own
    shipped = normalize_path(os.path.join(CODE_DIR, name))
    return shipped if os.path.exists(shipped) else own


def _default_root() -> str:
    """Datajuuri, kun mitään ei ole asetettu: ~/.config/kirjanpito, luodaan tarvittaessa."""
    root = config_dir()
    os.makedirs(root, exist_ok=True)
    return root


def _root_from_user_env() -> str | None:
    """KIRJANPITO_ROOT käyttäjän ~/.config/kirjanpito/.env-tiedostosta.

    Juurta ei voi lukea juuren omasta .env:stä (kehä), mutta käyttäjäkohtainen
    asetustiedosto toimii myös launchd-ajoissa, joilla ei ole shellin ympäristöä.
    """
    env_file = os.path.join(config_dir(), ".env")
    try:
        with open(env_file, encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and key.strip() == ENV_ROOT:
                    value = value.strip().strip("'\"")
                    return value or None
    except OSError:
        pass
    return None


def project_root() -> str:
    """Hakemisto, jossa tilikartta.csv, accounting.db ja tilikausikansiot ovat.

    Lähteet: ympäristömuuttuja KIRJANPITO_ROOT, sitten sama avain
    ~/.config/kirjanpito/.env:ssä, muuten ~/.config/kirjanpito. Ei koskaan
    koodin hakemisto: git-työkopioon ei kirjoiteta mitään.
    """
    override = os.environ.get(ENV_ROOT) or _root_from_user_env()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return _default_root()


def root_for_data_dir(data_dir_path: str) -> str:
    """Tilikausikansion (esim. "v6" tai "2025") perusteella päätelty juuri.

    Polku absolutisoidaan ensin: os.path.dirname("v6") on "", mikä juurruttaisi
    projektin nykyiseen työhakemistoon tilikausikansion emon sijaan.
    """
    return os.path.dirname(os.path.abspath(os.path.expanduser(data_dir_path)))


def data_dir(year) -> str:
    """Tilikauden hakemisto, esim. <juuri>/2025."""
    return normalize_path(os.path.join(project_root(), str(year)))


def db_path() -> str:
    return os.path.join(project_root(), "accounting.db")


def tilikartta_path() -> str:
    return template_path(project_root(), "tilikartta.csv")


def rebuild_config_path() -> str:
    return os.path.join(project_root(), "rebuild_config.json")


ENV_RECEIPTS = "KIRJANPITO_KUITIT"


def receipt_inbox(year) -> str:
    """Hakemisto, josta kirjaamattomia kuitteja luetaan.

    Lähteet paremmuusjärjestyksessä:

      1. ympäristömuuttuja KIRJANPITO_KUITIT (myös komentoriviltä annettu,
         joka asettaa sen)
      2. .env-tiedoston KIRJANPITO_KUITIT
      3. tilikauden oma kuitit-kansio

    Kuitit kertyvät tyypillisesti pilvilevyn kansioon, joka on kirjanpidon
    ulkopuolella, eikä sitä jaksa antaa joka käynnistyksellä uudelleen -
    siksi .env. Kirjattaessa kuitti kopioidaan joka tapauksessa tilikauden
    tositteet-kansioon tositenumerolla nimettynä, joten lähdekansio saa olla
    yhteinen kaikille tilikausille.
    """
    override = os.environ.get(ENV_RECEIPTS)
    if not override:
        # Tuonti vasta täällä: config lukee paths.project_rootin, joten
        # moduulitasolla tämä olisi kehäriippuvuus.
        from config import load_dotenv

        # load_dotenv käyttää setdefaultia, joten oikea ympäristömuuttuja
        # voittaa .env-tiedoston myös silloin kun se on tyhjä merkkijono.
        override = load_dotenv().get(ENV_RECEIPTS)

    if override and override.strip():
        return normalize_path(
            os.path.abspath(os.path.expanduser(override.strip()))
        )
    return normalize_path(os.path.join(data_dir(year), "kuitit"))


def vouchers_dir(year) -> str:
    """Tilikauden tositteet-hakemisto, esim. <juuri>/2026/tositteet."""
    return normalize_path(os.path.join(data_dir(year), "tositteet"))


STATEMENT_SUBDIRS = (
    ("tiliotteet", "ajantasaiset"),
    ("tiliotteet",),
    (),
)


def statement_dirs(year_dir) -> list:
    """Tiliotehakemistot paremmuusjärjestyksessä.

    Ajantasaiset ensin, sitten tiliotteet-kansio, viimeisenä tilikauden
    juuri. Sama järjestys kaikille lukijoille: kun järjestys oli kahdessa
    paikassa, ne ehtivät erota toisistaan.
    """
    return [
        os.path.join(year_dir, *parts) if parts else year_dir
        for parts in STATEMENT_SUBDIRS
    ]


def _statement_rank(path):
    """Saman hakemiston sisällä: pisin nimi, tasapelissä uusin tiedosto.

    Pisin nimi on tarkoituksellinen: yhdistetyn tiliotteen nimi on pidempi
    kuin osatiliotteen, ja yhdistetty on se, joka halutaan.
    """
    return (len(os.path.basename(path)), os.path.getmtime(path))


def find_statements(year_dir) -> dict:
    """Tuorein tiliote kultakin tililtä, {saldotunnus: polku}.

    Saman tilin tiliote voi olla useassa hakemistossa yhtä aikaa - vanha
    kopio juuressa, tuore ajantasaisissa - ja molempien lukeminen
    kahdentaisi jokaisen tapahtuman. Siksi tilikohtaisesti valitaan yksi.

    Hakemistojärjestys ratkaisee ensin, eikä vasta tasapelissä: kun kaikki
    ehdokkaat lajiteltiin yhdessä nimen ja aikaleiman mukaan, juureen
    unohtunut vanha kopio voitti ajantasaisen aina kun nimet sattuivat
    olemaan yhtä pitkiä - ja ne ovat yhtä pitkiä aina, koska päivämäärä
    on kiinteän mittainen.
    """
    import re

    best = {}
    if not year_dir or not os.path.isdir(year_dir):
        return best
    for sdir in statement_dirs(year_dir):
        if not os.path.isdir(sdir):
            continue
        here = {}
        for name in os.listdir(sdir):
            if not name.startswith("statement_") or not name.endswith(".csv"):
                continue
            match = re.match(r"statement_(\d+)_", name)
            if not match:
                continue
            account_id = match.group(1)
            if account_id in best:
                continue  # Parempi hakemisto on jo antanut tämän tilin.
            path = normalize_path(os.path.join(sdir, name))
            if account_id not in here or _statement_rank(path) > _statement_rank(
                here[account_id]
            ):
                here[account_id] = path
        best.update(here)
    return best


def find_statement_file(year_dir, account_id):
    """Yhden tilin tuorein tiliote, tai None."""
    return find_statements(year_dir).get(str(account_id))


def atomic_write(path, data, mode=None) -> None:
    """Kirjoittaa tiedoston kokonaan tai ei lainkaan.

    Data kirjoitetaan ensin väliaikaistiedostoon samaan hakemistoon ja
    vaihdetaan paikalleen os.replace:lla, joka on atominen samalla
    tiedostojärjestelmällä. Kaatuminen kesken jättää vanhan tiedoston
    ehjäksi - ei puolikasta JSONia tai tositetta, jota myöhempi nouto
    pitäisi jo arkistoituna.

    Olemassa olevan tiedoston oikeudet säilyvät; uusi saa umaskin mukaiset.
    `mode` pakottaa oikeudet. Väliaikaistiedosto on luotaessa 0600, joten
    salaisuus ei ole hetkeäkään muiden luettavissa.
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    directory = os.path.dirname(os.path.abspath(path))
    if mode is not None:
        pass
    elif os.path.exists(path):
        mode = os.stat(path).st_mode & 0o777
    else:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask

    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise

    # Hakemiston fsync, jotta nimenvaihto säilyy myös virtakatkossa.
    # Kaikki alustat eivät salli hakemiston avaamista; se ei ole virhe.
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)
