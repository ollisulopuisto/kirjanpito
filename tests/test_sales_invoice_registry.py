"""sales_invoice_registry: paikallinen asiakas- ja tuoterekisteri."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sales_invoice_registry as registry


def test_missing_file_loads_empty(tmp_path):
    assert registry.load_registry(str(tmp_path)) == {"clients": [], "items": []}
    # Lataus ei saa luoda tiedostoa: tiedosto syntyy vasta tallennuksesta.
    assert not os.path.exists(registry.registry_path(str(tmp_path)))


def test_corrupted_json_loads_empty(tmp_path):
    path = registry.registry_path(str(tmp_path))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{ ei kelvollinen json")

    assert registry.load_registry(str(tmp_path)) == {"clients": [], "items": []}


def test_non_dict_json_loads_empty(tmp_path):
    path = registry.registry_path(str(tmp_path))
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(["ei", "sanakirja"], handle)

    assert registry.load_registry(str(tmp_path)) == {"clients": [], "items": []}


def test_add_client_assigns_id_and_persists(tmp_path):
    saved = registry.add_client({"nimi": "Esimerkki Oy", "y_tunnus": "1234567-8"}, str(tmp_path))

    assert saved["id"]
    loaded = registry.load_registry(str(tmp_path))
    assert loaded["clients"] == [saved]


def test_add_client_strips_whitespace_and_none(tmp_path):
    saved = registry.add_client({"nimi": "  Esimerkki Oy  ", "osoite": None}, str(tmp_path))

    assert saved["nimi"] == "Esimerkki Oy"
    assert saved["osoite"] == ""


def test_add_client_requires_name(tmp_path):
    with pytest.raises(ValueError, match="nimi puuttuu"):
        registry.add_client({"y_tunnus": "1234567-8"}, str(tmp_path))


def test_duplicate_client_is_rejected_case_insensitively(tmp_path):
    registry.add_client({"nimi": "Esimerkki Oy", "y_tunnus": "1234567-8"}, str(tmp_path))

    with pytest.raises(ValueError, match="jo rekisterissä"):
        registry.add_client({"nimi": "esimerkki oy", "y_tunnus": "1234567-8"}, str(tmp_path))


def test_same_name_with_different_business_id_is_allowed(tmp_path):
    registry.add_client({"nimi": "Esimerkki", "y_tunnus": "1111111-1"}, str(tmp_path))
    saved = registry.add_client({"nimi": "Esimerkki", "y_tunnus": "2222222-2"}, str(tmp_path))

    assert saved["id"]
    assert len(registry.load_registry(str(tmp_path))["clients"]) == 2


def test_add_item_requires_description_and_price(tmp_path):
    with pytest.raises(ValueError, match="nimi puuttuu"):
        registry.add_item({"hinta": "10,00"}, str(tmp_path))
    with pytest.raises(ValueError, match="yksikköhinta puuttuu"):
        registry.add_item({"kuvaus": "Konsultointi"}, str(tmp_path))


def test_duplicate_item_is_rejected_case_insensitively(tmp_path):
    registry.add_item({"kuvaus": "Konsultointi", "hinta": "100"}, str(tmp_path))

    with pytest.raises(ValueError, match="jo rekisterissä"):
        registry.add_item({"kuvaus": "konsultointi", "hinta": "100"}, str(tmp_path))


def test_save_is_atomic_and_leaves_no_temp_file(tmp_path):
    registry.add_client({"nimi": "Esimerkki Oy"}, str(tmp_path))

    assert os.path.exists(registry.registry_path(str(tmp_path)))
    assert not os.path.exists(registry.registry_path(str(tmp_path)) + ".tmp")


def test_saved_json_is_sorted_and_readable(tmp_path):
    registry.add_item({"kuvaus": "Konsultointi", "hinta": "100"}, str(tmp_path))

    with open(registry.registry_path(str(tmp_path)), encoding="utf-8") as handle:
        data = json.load(handle)

    assert data["items"][0]["kuvaus"] == "Konsultointi"


def _sidecar(root, year, name, **data):
    directory = os.path.join(str(root), year, "tositteet", "myyntilaskut")
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def test_sent_invoice_buyers_are_imported_once(tmp_path):
    _sidecar(tmp_path, "2025", "1.json", buyer="Vanha Oy", sent="Kitsas")
    _sidecar(tmp_path, "2026", "2.json", buyer="Uusi Oy", buyer_y_tunnus="1234567-8",
             buyer_email="lasku@uusi.fi", sent="2026-11-16")
    _sidecar(tmp_path, "2026", "3.json", buyer="Luonnos Oy", sent=None)

    assert registry.import_sent_invoice_clients(str(tmp_path)) == ["Vanha Oy", "Uusi Oy"]
    assert registry.import_sent_invoice_clients(str(tmp_path)) == []
    clients = registry.load_registry(str(tmp_path))["clients"]
    assert {c["nimi"] for c in clients} == {"Vanha Oy", "Uusi Oy"}
    assert next(c for c in clients if c["nimi"] == "Uusi Oy")["email"] == "lasku@uusi.fi"


def test_import_fills_gaps_but_does_not_overwrite(tmp_path):
    registry.add_client({"nimi": "Uusi Oy", "katuosoite": "Korjattu katu 1"}, str(tmp_path))
    _sidecar(tmp_path, "2026", "2.json", buyer="UUSI OY", buyer_y_tunnus="1234567-8",
             sent="2026-11-16")

    assert registry.import_sent_invoice_clients(str(tmp_path)) == []
    (client,) = registry.load_registry(str(tmp_path))["clients"]
    assert client["y_tunnus"] == "1234567-8"
    assert client["katuosoite"] == "Korjattu katu 1"
    assert client["nimi"] == "Uusi Oy"


def test_different_business_ids_stay_separate(tmp_path):
    registry.add_client({"nimi": "Sama Nimi Oy", "y_tunnus": "1111111-1"}, str(tmp_path))
    saved = registry.ensure_client({"nimi": "Sama Nimi Oy", "y_tunnus": "2222222-2"}, str(tmp_path))

    assert saved["y_tunnus"] == "2222222-2"
    assert len(registry.load_registry(str(tmp_path))["clients"]) == 2


FINVOICE = (
    '<Finvoice xmlns="urn:test"><BuyerPartyDetails>'
    "<BuyerPartyIdentifier>1234567-8</BuyerPartyIdentifier>"
    "<BuyerOrganisationName>Finvoice Oy</BuyerOrganisationName>"
    "<BuyerPostalAddressDetails><BuyerTownName>Turku</BuyerTownName>"
    "</BuyerPostalAddressDetails></BuyerPartyDetails>"
    "<InvoiceRow><ArticleName>Palvelu</ArticleName></InvoiceRow></Finvoice>"
)


@pytest.mark.parametrize("with_xml", [True, False])
def test_import_gets_the_same_buyer_as_the_copy_template(tmp_path, with_xml):
    import sales_invoice

    _sidecar(tmp_path, "2026", "1.json", buyer="Sidecar Oy", buyer_y_tunnus="1234567-8",
             buyer_email="lasku@example.test", sent=True)
    sidecar = tmp_path / "2026" / sales_invoice.SUBDIR / "1.json"
    if with_xml:
        sidecar.with_suffix(".xml").write_text(FINVOICE, encoding="utf-8")
    expected = sales_invoice.invoice_template(str(sidecar))["asiakas"]

    registry.import_sent_invoice_clients(str(tmp_path))

    (saved,) = registry.load_registry(str(tmp_path))["clients"]
    assert {key: value for key, value in saved.items() if key != "id"} == expected


def test_invoice_buyer_uses_the_metadata_it_is_given(tmp_path):
    """Kutsuja on jo lukenut JSONin; tiedostoa ei tarvita eikä lueta uudelleen."""
    import sales_invoice

    sidecar = tmp_path / "1.json"
    sidecar.with_suffix(".xml").write_text(FINVOICE, encoding="utf-8")

    buyer = sales_invoice.invoice_buyer(str(sidecar), {"buyer_email": "lasku@example.test"})

    assert buyer == {
        "nimi": "Finvoice Oy",
        "y_tunnus": "1234567-8",
        "postitoimipaikka": "Turku",
        "email": "lasku@example.test",
    }


def test_update_client_changes_fields_and_clears_emptied_ones(tmp_path):
    saved = registry.add_client({"nimi": "Vanha Oy", "email": "a@vanha.fi"}, str(tmp_path))

    updated = registry.update_client(saved["id"], {"nimi": "Uusi Oy", "email": ""}, str(tmp_path))

    assert updated == {"id": saved["id"], "nimi": "Uusi Oy"}
    assert registry.load_registry(str(tmp_path))["clients"] == [updated]


def test_update_refuses_a_duplicate_but_allows_keeping_own_name(tmp_path):
    registry.add_client({"nimi": "Toinen Oy"}, str(tmp_path))
    saved = registry.add_client({"nimi": "Oma Oy"}, str(tmp_path))

    registry.update_client(saved["id"], {"nimi": "Oma Oy", "email": "x@oma.fi"}, str(tmp_path))
    with pytest.raises(ValueError):
        registry.update_client(saved["id"], {"nimi": "toinen oy"}, str(tmp_path))


def test_update_item_changes_the_price(tmp_path):
    saved = registry.add_item({"kuvaus": "Juonto", "hinta": "500"}, str(tmp_path))

    registry.update_item(saved["id"], {"hinta": "600"}, str(tmp_path))

    (item,) = registry.load_registry(str(tmp_path))["items"]
    assert item["hinta"] == "600" and item["kuvaus"] == "Juonto"
    with pytest.raises(ValueError):
        registry.update_item(saved["id"], {"hinta": ""}, str(tmp_path))
    with pytest.raises(ValueError):
        registry.update_item("ei-ole", {"hinta": "1"}, str(tmp_path))


def test_clients_sort_by_last_invoice_then_name(tmp_path):
    _sidecar(tmp_path, "2025", "1.json", buyer="Vanha Oy", invoice_date="2025-12-01")
    _sidecar(tmp_path, "2026", "2.json", buyer="Tuore Oy", buyer_y_tunnus="1234567-1",
             invoice_date="2026-11-01")
    clients = [{"nimi": "Öljy Oy"}, {"nimi": "Vanha Oy"}, {"nimi": "aakkonen"},
               {"nimi": "Tuore (uusi nimi) Oy", "y_tunnus": "1234567-1"}]

    names = [c["nimi"] for c in registry.sort_clients(clients, str(tmp_path))]

    assert names == ["Tuore (uusi nimi) Oy", "Vanha Oy", "aakkonen", "Öljy Oy"]
