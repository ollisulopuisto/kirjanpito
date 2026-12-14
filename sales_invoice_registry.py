"""Local client and product/service register used by the sales invoice GUI."""

import json
import os
import uuid

REGISTRY_FILE = "myyntilasku_rekisteri.json"


def registry_path(root_dir=None):
    if root_dir is None:
        from paths import project_root

        root_dir = project_root()
    return os.path.join(root_dir, REGISTRY_FILE)


def load_registry(root_dir=None):
    """Return the local register, creating no file until the first save."""
    path = registry_path(root_dir)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    clients = data.get("clients", []) if isinstance(data, dict) else []
    items = data.get("items", []) if isinstance(data, dict) else []
    return {
        "clients": clients if isinstance(clients, list) else [],
        "items": items if isinstance(items, list) else [],
    }


def save_registry(registry, root_dir=None):
    path = registry_path(root_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(registry, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temp_path, path)


def _clean(record):
    return {key: str(value).strip() if value is not None else "" for key, value in record.items()}


def _check_client(clients, client, own_id=None):
    if not client.get("nimi"):
        raise ValueError("Asiakkaan nimi puuttuu.")
    key = (client["nimi"].casefold(), client.get("y_tunnus", "").casefold())
    for saved in clients:
        if own_id and saved.get("id") == own_id:
            continue
        saved_key = (
            str(saved.get("nimi", "")).casefold(),
            str(saved.get("y_tunnus", "")).casefold(),
        )
        if saved_key == key:
            raise ValueError("Saman niminen asiakas samalla Y-tunnuksella on jo rekisterissä.")


def _check_item(items, item, own_id=None):
    if not item.get("kuvaus"):
        raise ValueError("Tuotteen tai palvelun nimi puuttuu.")
    if not item.get("hinta"):
        raise ValueError("Veroton yksikköhinta puuttuu.")
    key = item["kuvaus"].casefold()
    if any(
        str(saved.get("kuvaus", "")).casefold() == key
        for saved in items
        if not (own_id and saved.get("id") == own_id)
    ):
        raise ValueError("Samanniminen tuote tai palvelu on jo rekisterissä.")


def _update(kind, record_id, fields, check, root_dir):
    registry = load_registry(root_dir)
    saved = next((row for row in registry[kind] if row.get("id") == record_id), None)
    if saved is None:
        raise ValueError("Tietuetta ei löydy rekisteristä.")
    updated = {**saved, **_clean(fields), "id": record_id}
    check(registry[kind], updated, own_id=record_id)
    saved.clear()
    saved.update({key: value for key, value in updated.items() if value != "" or key == "id"})
    save_registry(registry, root_dir)
    return saved


def add_client(client, root_dir=None):
    """Save a customer record and return it with a stable local ID."""
    client = _clean(client)
    registry = load_registry(root_dir)
    _check_client(registry["clients"], client)
    client["id"] = uuid.uuid4().hex
    registry["clients"].append(client)
    save_registry(registry, root_dir)
    return client


def update_client(client_id, fields, root_dir=None):
    """Muuttaa asiakkaan tietoja. Tyhjäksi jätetty kenttä poistetaan."""
    return _update("clients", client_id, fields, _check_client, root_dir)


def add_item(item, root_dir=None):
    """Save a product/service record and return it with a stable local ID."""
    item = _clean(item)
    registry = load_registry(root_dir)
    _check_item(registry["items"], item)
    item["id"] = uuid.uuid4().hex
    registry["items"].append(item)
    save_registry(registry, root_dir)
    return item


def update_item(item_id, fields, root_dir=None):
    """Muuttaa tuotteen tai palvelun tietoja."""
    return _update("items", item_id, fields, _check_item, root_dir)


CLIENT_FIELDS = (
    "nimi", "email", "y_tunnus", "ovt", "operaattori", "katuosoite", "postinumero",
    "postitoimipaikka", "maa",
)


def _norm(value):
    return str(value or "").strip().casefold()


def _y_key(value):
    return _norm(value).replace(" ", "")


def find_client(clients, client):
    """Rekisterin asiakas, joka on sama kuin `client`, tai None.

    Y-tunnus ratkaisee, kun se on molemmilla. Muuten nimi, kunhan
    Y-tunnukset eivät ole ristiriidassa: Kitsasista tuodussa laskussa
    tunnusta ei ole, eikä se saa tehdä samasta yrityksestä kahta asiakasta.
    """
    name, y_tunnus = _norm(client.get("nimi")), _y_key(client.get("y_tunnus"))
    for saved in clients:
        saved_y = _y_key(saved.get("y_tunnus"))
        if y_tunnus and saved_y:
            if y_tunnus == saved_y:
                return saved
            continue
        if name and _norm(saved.get("nimi")) == name:
            return saved
    return None


def _merge_client(registry, client):
    """Lisää tai täydentää asiakkaan muistissa. (asiakas, muuttuiko)."""
    client = {
        key: str(client.get(key) or "").strip()
        for key in CLIENT_FIELDS
        if str(client.get(key) or "").strip()
    }
    if not client.get("nimi"):
        return None, False
    saved = find_client(registry["clients"], client)
    if saved is None:
        client["id"] = uuid.uuid4().hex
        registry["clients"].append(client)
        return client, True
    changed = False
    for key, value in client.items():
        if not str(saved.get(key) or "").strip():
            saved[key] = value
            changed = True
    return saved, changed


def ensure_client(client, root_dir=None):
    """Palauttaa rekisterin asiakkaan, lisäten tai täydentäen sen tarvittaessa.

    Olemassa olevan asiakkaan tietoja ei ylikirjoiteta, vain tyhjät kentät
    täytetään: käsin korjattu osoite ei saa palata vanhan laskun mukaiseksi.
    """
    registry = load_registry(root_dir)
    saved, changed = _merge_client(registry, client)
    if saved is None:
        raise ValueError("Asiakkaan nimi puuttuu.")
    if changed:
        save_registry(registry, root_dir)
    return saved


def import_sent_invoice_clients(root_dir=None):
    """Lisää kaikkien tilikausien lähetettyjen myyntilaskujen ostajat rekisteriin.

    Palauttaa uusien asiakkaiden nimet. Tiedosto kirjoitetaan vain, jos
    jotain lisättiin tai täydennettiin.
    """
    from sales_invoice import SUBDIR, invoice_buyer

    if root_dir is None:
        from paths import project_root

        root_dir = project_root()
    try:
        years = sorted(name for name in os.listdir(root_dir) if name.isdigit() and len(name) == 4)
    except OSError:
        return []
    registry = load_registry(root_dir)
    before = {id(client) for client in registry["clients"]}
    dirty = False
    for year in years:
        directory = os.path.join(root_dir, year, SUBDIR)
        try:
            names = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
        except OSError:
            continue
        for name in names:
            path = os.path.join(directory, name)
            try:
                with open(path, encoding="utf-8") as handle:
                    data = json.load(handle)
                if not isinstance(data, dict) or not data.get("sent"):
                    continue
                buyer = invoice_buyer(path, data)
            except (OSError, ValueError):
                continue
            _, changed = _merge_client(registry, buyer)
            dirty = dirty or changed
    if dirty:
        save_registry(registry, root_dir)
    return [client["nimi"] for client in registry["clients"] if id(client) not in before]


def last_invoiced(root_dir=None):
    """{(y_tunnus tai nimi): viimeisin laskupäivä} kaikilta tilikausilta."""
    from sales_invoice import SUBDIR

    if root_dir is None:
        from paths import project_root

        root_dir = project_root()
    latest = {}
    try:
        years = [name for name in os.listdir(root_dir) if name.isdigit() and len(name) == 4]
    except OSError:
        return latest
    for year in years:
        directory = os.path.join(root_dir, year, SUBDIR)
        try:
            names = [name for name in os.listdir(directory) if name.endswith(".json")]
        except OSError:
            continue
        for name in names:
            try:
                with open(os.path.join(directory, name), encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            day = str(data.get("invoice_date") or "")
            for key in (_y_key(data.get("buyer_y_tunnus")), _norm(data.get("buyer"))):
                if key and day > latest.get(key, ""):
                    latest[key] = day
    return latest


def sort_clients(clients, root_dir=None):
    """Viimeksi laskutetut ensin, sitten loput aakkosjärjestyksessä."""
    latest = last_invoiced(root_dir)

    def used(client):
        return max(latest.get(_y_key(client.get("y_tunnus")), ""), latest.get(_norm(client.get("nimi")), ""))

    named = sorted(clients, key=lambda c: _norm(c.get("nimi")))
    return sorted(named, key=used, reverse=True)


def sort_items(items):
    return sorted(items, key=lambda i: _norm(i.get("kuvaus")))
