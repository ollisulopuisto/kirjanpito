"""API-tunnusten lataus .env-tiedostosta.

Toteutettu ilman ulkoista riippuvuutta, jotta projektin saa ajoon uudella
koneella pelkällä git clone + uv sync -komennolla. Oikea ympäristömuuttuja
voittaa aina .env-tiedoston.

Tunnuksia EI koskaan tallenneta versionhallintaan: .gitignore sulkee pois
.env-tiedostot, keys/-hakemiston ja *.pem-avaimet.

Versionhallinnasta sulkeminen ei kuitenkaan riitä, jos projektikansio on
pilvisynkronoitu. Tämä kirjanpito asuu Dropboxissa, jolloin projektin juuressa
oleva .env päätyy Dropboxin palvelimille, sen versiohistoriaan (satadaskin
päivää taaksepäin) ja mukaan jokaiseen kansion jakolinkkiin. Salaisuutta ei
saa takaisin poistamalla tiedoston, koska vanhat versiot ovat yhä haettavissa.

Siksi .env etsitään useasta paikasta ja pilvisynkronoidun kansion ulkopuolinen
sijainti on ensisijainen. Maventan integraatiosopimuksen kohta 5 vaatii, että
avaimet säilytetään salattuna "or otherwise protected in a way that ensures
access for authorized persons only": synkronoinnin ulkopuolella, oikeuksin
0600, FileVault-levyllä täyttää jälkimmäisen ehdon.
"""

import os

from paths import project_root

ENV_OVERRIDE = "KIRJANPITO_ENV"

# Wisen SCA-allekirjoituksen yksityisavain; sama säilytysvaatimus kuin .env.
KEY_PATH_VAR = "WISE_PRIVATE_KEY_PATH"

# Enable Bankingin sovellustunnus ja allekirjoitusavain. Avain voi tulla
# joko tiedostona tai suoraan ympäristömuuttujana: Vercelillä ei ole
# pysyvää levyä, joten siellä polkua ei voi käyttää.
EB_APP_ID_VAR = "ENABLE_BANKING_APPLICATION_ID"
EB_KEY_PATH_VAR = "ENABLE_BANKING_PRIVATE_KEY_PATH"
EB_KEY_INLINE_VAR = "ENABLE_BANKING_PRIVATE_KEY"

# Kansiot, joiden sisältö lähtee koneelta ulos itsestään.
SYNCED_DIR_MARKERS = (
    "/dropbox/",
    "/onedrive/",
    "/google drive/",
    "/googledrive/",
    "/library/mobile documents/",  # iCloud Drive
    "/icloud drive/",
    "/sync.com/",
    "/pcloud/",
)


class MissingCredential(RuntimeError):
    """Pakollinen tunnus puuttuu ympäristöstä ja .env-tiedostosta."""


def env_search_paths():
    """Paikat, joista .env etsitään, ensisijainen ensin.

    Projektin juuri on viimeisenä tarkoituksella: se on ainoa näistä, joka
    voi olla pilvisynkronoitu. Se on silti mukana, jotta olemassa olevat
    asennukset ja .env.example-ohje toimivat ennallaan.
    """
    paths = []
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        paths.append(os.path.abspath(os.path.expanduser(override)))
    paths.append(
        os.path.join(
            os.path.expanduser(
                os.environ.get("XDG_CONFIG_HOME") or "~/.config"
            ),
            "kirjanpito",
            ".env",
        )
    )
    paths.append(os.path.join(project_root(), ".env"))
    return paths


def default_env_path():
    """Ensimmäinen olemassa oleva sijainti, muuten projektin juuri.

    Kun mitään ei ole vielä luotu, palautetaan juuri, jotta virheilmoitus
    ohjaa samaan paikkaan kuin .env.example.
    """
    for path in env_search_paths():
        if os.path.exists(path):
            return path
    return os.path.join(project_root(), ".env")


def is_cloud_synced(path):
    """Onko polku pilvisynkronoidussa kansiossa."""
    lowered = os.path.abspath(path).lower().replace(os.sep, "/") + "/"
    return any(marker in lowered for marker in SYNCED_DIR_MARKERS)


def secret_file_warnings(path, move_to=None):
    """Huomiot yhden salaisen tiedoston säilytyksestä.

    Tarkastukset ovat samat riippumatta siitä, onko kyse .env-tiedostosta
    vai yksityisavaimesta: pilvisynkronointi vie tiedoston koneelta ulos, ja
    liian avoimet oikeudet päästävät siihen käsiksi jokaisen, jolla on tili
    samalla koneella.
    """
    warnings = []
    if not path or not os.path.exists(path):
        return warnings

    if is_cloud_synced(path):
        target = move_to or "synkronoinnin ulkopuolelle"
        warnings.append(
            f"{path} on pilvisynkronoidussa kansiossa: sisältö päätyy "
            "palveluntarjoajalle ja sen versiohistoriaan, eikä sitä saa sieltä "
            f"pois tiedoston poistamalla. Siirrä tiedosto {target}."
        )

    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        return warnings
    if mode & 0o077:
        warnings.append(
            f"{path} on luettavissa muille (oikeudet {mode:03o}). "
            f"Korjaa: chmod 600 {path}"
        )
    return warnings


def secret_storage_warnings(path=None):
    """Huomiot .env-tiedoston säilytyksestä, tyhjä lista jos kunnossa.

    Tarkoitus on kertoa riski nimeltä silloin kun se on olemassa, ei estää
    ajoa: tunnukset toimivat kummassakin sijainnissa.
    """
    move_to = (
        "hakemistoon ~/.config/kirjanpito/.env tai osoita se "
        f"muuttujalla {ENV_OVERRIDE}"
    )
    if path is None:
        # Kaikki luettavat tiedostot, ei vain ensimmäinen: nyt kun ne kaikki
        # luetaan, myös pilvisynkronoidussa juuressa oleva .env voi sisältää
        # tunnuksia, ja juuri siitä pitää huomauttaa.
        warnings = []
        for candidate in env_search_paths():
            warnings.extend(secret_file_warnings(candidate, move_to=move_to))
        return warnings
    return secret_file_warnings(path, move_to=move_to)


def private_key_warnings(path=None):
    """Huomiot Wisen SCA-yksityisavaimen säilytyksestä.

    Avain on tunnuksia arvokkaampi: sillä allekirjoitetaan maksut, eikä sitä
    voi vaihtaa yhtä helposti kuin API-tunnusta. Silti .env.example ohjaa sen
    oletuksena projektin juureen, joka on juuri se paikka, jonka
    synkronoitumisesta tämä moduuli muuten varoittaa. Siksi avain
    tarkastetaan samoin kuin .env.
    """
    path = path or os.environ.get(KEY_PATH_VAR)
    if not path:
        return []
    path = os.path.abspath(os.path.expanduser(path))
    return secret_file_warnings(
        path,
        move_to=(
            "hakemistoon ~/.config/kirjanpito/keys/ ja osoita se muuttujalla "
            f"{KEY_PATH_VAR}"
        ),
    )


def storage_warnings(load=True):
    """Kaikki säilytyshuomiot: .env ja yksityisavain.

    Avaimen polku on .env-tiedostossa, joten se pitää lukea ensin. Tämä on
    se funktio, jota käyttöliittymien ja smoketestien kuuluu kutsua.
    """
    if load:
        load_dotenv()
    return secret_storage_warnings() + private_key_warnings()


def load_dotenv(path=None):
    """Lukee .env-tiedostot ympäristöön. Palauttaa luetut parit.

    Ilman polkua luetaan KAIKKI löytyvät sijainnit etsintäjärjestyksessä,
    ei vain ensimmäistä. Aiemmin luettiin vain ensimmäinen olemassa oleva,
    jolloin projektin juuressa oleva .env jäi hiljaa lukematta heti kun
    ~/.config/kirjanpito/.env oli olemassa - ja niin käy juuri sille, joka
    on säilyttänyt tunnuksensa oikein. Asetus katosi ilman virheilmoitusta.

    Tärkeysjärjestys säilyy: ensimmäisenä luettu voittaa, koska arvot
    asetetaan setdefaultilla. Pilvisynkronoitu juuri ei siis voi ohittaa
    ~/.config-hakemistossa olevaa tunnusta, vain täydentää puuttuvia.

    Oikea ympäristömuuttuja voittaa yhä kaikki tiedostot.
    """
    if path is None:
        loaded = {}
        for candidate in env_search_paths():
            for key, value in _read_env_file(candidate).items():
                loaded.setdefault(key, value)
                os.environ.setdefault(key, value)
        return loaded
    return _read_env_file(path, to_environment=True)


def _read_env_file(path, to_environment=True):
    """Yhden tiedoston parit. Puuttuva tiedosto ei ole virhe."""
    loaded = {}
    if not os.path.exists(path):
        return loaded

    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            line = line.removeprefix("export ")
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if not key:
                continue
            loaded[key] = value
            if to_environment:
                os.environ.setdefault(key, value)
    return loaded


def get_secret(name, required=True, default=None):
    value = os.environ.get(name)
    if value is None or not value.strip():
        if required:
            raise MissingCredential(
                f"Tunnus {name} puuttuu. Lisää se .env-tiedostoon "
                f"({default_env_path()}) tai aseta ympäristömuuttujaksi. "
                "Mallin näet tiedostosta .env.example."
            )
        return default
    return value.strip()


def redact(value):
    """Näyttää tunnuksesta vain lopun lokitusta varten."""
    if not value:
        return "(ei asetettu)"
    tail = value[-4:] if len(value) > 4 else ""
    return f"{'*' * 8}{tail}"


def wise_settings(load=True):
    if load:
        load_dotenv()
    profile_id = get_secret("WISE_PROFILE_ID", required=False)
    try:
        profile_id = int(profile_id) if profile_id else None
    except ValueError:
        raise MissingCredential(
            f"WISE_PROFILE_ID pitää olla numero, oli {profile_id!r}."
        )
    # ~ pitää laajentaa tässä: avain avataan open()-kutsulla, joka ei tunne
    # kotipolkua, ja .env.example ohjaa kirjoittamaan polun ~-alkuisena.
    key_path = get_secret(KEY_PATH_VAR, required=False)
    return {
        "token": get_secret("WISE_API_TOKEN"),
        "profile_id": profile_id,
        "private_key_path": os.path.expanduser(key_path) if key_path else None,
    }


def enable_banking_settings(load=True):
    """Enable Bankingin sovellustunnus ja allekirjoitusavain.

    Avain palautetaan sisältönä eikä polkuna, koska EnableBankingClient
    ottaa PEM:n vastaan sellaisenaan - ja koska lähde voi olla tiedoston
    sijaan ympäristömuuttuja.

    Puuttuva avaintiedosto on virhe tässä eikä vasta JWT:tä
    allekirjoitettaessa: siellä oire olisi allekirjoituksen kaatuminen,
    mikä ohjaa epäilemään avainta eikä sen polkua.
    """
    if load:
        load_dotenv()

    application_id = get_secret(EB_APP_ID_VAR)

    inline = get_secret(EB_KEY_INLINE_VAR, required=False)
    if inline:
        # Ympäristömuuttuja on yksi rivi, joten rivinvaihdot ovat siinä
        # kirjaimellisina merkkipareina.
        return {
            "application_id": application_id,
            "private_key_path": None,
            "private_key_pem": inline.replace("\\n", "\n"),
        }

    key_path = get_secret(EB_KEY_PATH_VAR, required=False)
    if not key_path:
        raise MissingCredential(
            f"Aseta joko {EB_KEY_PATH_VAR} tai {EB_KEY_INLINE_VAR}. "
            f"Mallin näet tiedostosta .env.example."
        )

    key_path = os.path.expanduser(key_path)
    if not os.path.exists(key_path):
        raise MissingCredential(
            f"{EB_KEY_PATH_VAR} osoittaa tiedostoon jota ei ole: {key_path}"
        )

    with open(key_path, "r", encoding="utf-8") as f:
        pem = f.read()

    return {
        "application_id": application_id,
        "private_key_path": key_path,
        "private_key_pem": pem,
    }
