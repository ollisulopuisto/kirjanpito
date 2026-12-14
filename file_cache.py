"""Tiedostosta johdetun tiedon säilytys levyllä.

Sama kuvio tarvitaan kahdesti: kuitista luetut laskutiedot ja tositteesta
luettu PDF-teksti. Molemmissa työ on kallista, tulos riippuu pelkästään
tiedoston tavuista, ja sama työ toistuu joka ajolla.

Avaimena on muokkausaika ja koko, ei sisällön tiiviste. Tiivisteen
laskeminen vaatisi tiedoston lukemisen, mikä on juuri se kustannus, jota
vältetään. Muokkausaika ja koko yhdessä erehtyvät vain, jos tiedosto
korvataan tarkalleen yhtä pitkällä sisällöllä aikaleimaa muuttamatta;
näissä kansioissa tiedostot tulevat ja menevät, niitä ei muokata
paikallaan.

Välimuistissa saa olla vain tiedostosta johdettua tietoa. Kaikki, mikä
voi muuttua ilman että tiedosto muuttuu - kirjanpidon osumat, kirjaukset,
ohitukset - kuuluu laskettavaksi joka kerta, tai välimuisti näyttäisi
vanhentunutta tilaa eikä virhe näkyisi virheenä.
"""

import json
import os


def store_path(name):
    """Välimuistitiedoston sijainti projektin juuressa.

    Ei tilikauden kansioon: lähdekansiot ovat yhteisiä tilikausille, eikä
    tiedostosta luettu tieto kuulu millekään yksittäiselle tilikaudelle.
    """
    from paths import project_root

    return os.path.join(project_root(), name)


def file_key(path):
    """[muokkausaika, koko] tai None jos tiedostoa ei voi lukea."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def load(path):
    """Välimuisti sanakirjana. Puuttuva tai rikki = tyhjä.

    Rikkinäinen välimuisti ei ole virhe vaan tyhjä välimuisti: se
    rakennetaan seuraavalla ajolla uudelleen, eikä siinä ole mitään, mitä
    ei saisi menettää.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(entries, path):
    """Välimuisti levylle. Epäonnistuminen ei saa kaataa kutsujaa.

    Kirjoitus väliaikaistiedostoon ja vaihto os.replacella, koska samaa
    välimuistia käyttää sekä sovellus että jälleenrakennuksen aliprosessi.
    Suoraan kirjoitettuna toinen voisi lukea puolikkaan tiedoston. Puolikas
    luettaisiin kyllä tyhjänä välimuistina eikä virheenä, mutta kaikki
    työ tehtäisiin silloin turhaan uudelleen.
    """
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entries, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def get(entries, path):
    """Tiedoston tiedot välimuistista, tai None jos ne ovat vanhentuneet."""
    hit = entries.get(path)
    if not isinstance(hit, dict):
        return None
    if hit.get("key") != file_key(path):
        return None
    return hit.get("data")


def put(entries, path, data):
    """Tiedoston tiedot välimuistiin. Poistunut tiedosto jätetään väliin."""
    key = file_key(path)
    if key is None:
        return
    entries[path] = {"key": key, "data": data}


def prune(entries, seen, root):
    """Poistaa rivit tiedostoilta, joita ei enää ole annetussa kansiossa.

    Ilman siivousta välimuisti kasvaisi ikuisesti: lähdekansiot tyhjenevät
    sitä mukaa kuin aineistoa käsitellään, eikä poistuneen tiedoston rivi
    osuisi enää koskaan.

    Siivous rajataan juuri käytyyn kansioon. Kansio voi olla
    tilikausikohtainen, ja koko välimuistin siivoaminen yhden kansion
    perusteella hävittäisi toisen tilikauden rivit joka vaihdolla -
    jolloin välimuistista ei olisi hyötyä juuri siinä tilanteessa, jota
    varten se tehtiin.
    """
    prefix = os.path.join(os.path.abspath(root), "")
    for path in [
        p for p in entries if p not in seen and os.path.abspath(p).startswith(prefix)
    ]:
        del entries[path]
