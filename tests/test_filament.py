"""Filament inventory (Admin → Filament) and choosing filament on a new request."""

import re

from test_email import SETTINGS, outbox  # noqa: F401  (fixture)

from app.db import SessionLocal
from app.models import Filament, PrintRequest

STL = ("files", ("part.stl", b"solid p\nendsolid\n", "application/octet-stream"))


def _add(admin, **fields):
    data = {"brand": "Bambu Lab", "material": "PLA", "color": "", "spools": "", "cost_per_kg": "", **fields}
    return admin.post_form("/admin/filament", data, page="/admin/filament")


def _rows():
    with SessionLocal() as db:
        return [(f.brand, f.material, f.color, f.spools, f.cost_per_kg_cents) for f in db.query(Filament).order_by(Filament.id)]


def _new(client, **fields):
    data = {"title": "Clip", "quantity": "1", **fields}
    return client.post_form("/requests/new", data, files=[STL], page="/requests/new")


def _request(rid):
    with SessionLocal() as db:
        pr = db.get(PrintRequest, rid)
        return pr.material, pr.color, pr.filament_url


# --- Inventory ----------------------------------------------------------------------

def test_add_filament_only_brand_and_type_required(admin):
    assert _add(admin).status_code == 303
    assert _add(admin, brand="Polymaker", material="petg", color="Galaxy Black", spools="3", cost_per_kg="$24,99").status_code == 303
    assert _rows() == [("Bambu Lab", "PLA", None, None, None), ("Polymaker", "PETG", "Galaxy Black", 3, 2499)]
    page = admin.get("/admin/filament").text
    assert "Galaxy Black" in page and "24.99" in page


def test_add_filament_validation(admin):
    for fields, message in [({"brand": " "}, "Brand is required"), ({"material": "Unobtainium"}, "Choose a filament type"),
                            ({"spools": "-1"}, "Spools must be"), ({"spools": "two"}, "Spools must be"),
                            ({"cost_per_kg": "cheap"}, "Cost per kg must be"), ({"cost_per_kg": "inf"}, "Cost per kg must be")]:
        r = _add(admin, **fields)
        assert r.status_code == 400 and message in r.text, fields
    assert _rows() == []


def test_type_is_a_pulldown_of_known_materials(admin):
    page = admin.get("/admin/filament").text
    select = re.search(r'<select name="material".*?</select>', page, re.S).group(0)
    assert "<option>PLA</option>" in select and "<option>PETG</option>" in select and "<option>TPU</option>" in select


def test_edit_spools_and_delete(admin):
    _add(admin, color="Red", spools="1")
    with SessionLocal() as db:
        fid = db.query(Filament).one().id
    assert f'action="/admin/filament/{fid}"' in admin.get(f"/admin/filament?edit={fid}").text
    admin.post_form(f"/admin/filament/{fid}", {"brand": "Elegoo", "material": "PLA", "color": "Red", "spools": "2",
                                               "cost_per_kg": "19.5"}, page="/admin/filament")
    assert _rows() == [("Elegoo", "PLA", "Red", 2, 1950)]
    for change in ("1", "-1", "-1", "-1", "-1"):
        admin.post_form(f"/admin/filament/{fid}/spools", {"change": change}, page="/admin/filament")
    assert _rows()[0][3] == 0  # never below zero
    assert "out-of-stock" in admin.get("/admin/filament").text
    admin.post_form(f"/admin/filament/{fid}/delete", page="/admin/filament")
    assert _rows() == []


def test_filament_admin_only(admin, invite_user):
    sam = invite_user()
    assert sam.get("/admin/filament").status_code == 403
    assert sam.post_form("/admin/filament", {"brand": "X", "material": "PLA"}, page="/requests").status_code == 403


# --- Request form -------------------------------------------------------------------

def test_form_offers_in_stock_colours_per_type(admin, invite_user):
    _add(admin, color="Black", spools="2")
    _add(admin, brand="Sunlu", color="black")  # same colour, other brand: listed once
    _add(admin, material="PETG", color="White", spools="0")  # out of stock: not offered
    _add(admin, material="TPU", color="Clear")  # blank count: offered
    page = invite_user().get("/requests/new").text
    pla = re.search(r'<optgroup label="PLA in stock" data-material="PLA">(.*?)</optgroup>', page, re.S).group(1)
    assert re.findall(r">([^<]+)</option>", pla) == ["Black (available)"]
    assert 'data-material="TPU"' in page and "White" not in page
    assert re.search(r'<option value="PLA" data-in-stock\s*>PLA \(in stock\)', page)
    assert re.search(r'<option value="PETG"\s*>PETG</option>', page)
    assert 'value="__other__"' in page and 'data-show-when="color=__other__"' in page


def test_request_with_in_stock_colour_is_available(admin, invite_user):
    _add(admin, color="Black", spools="1")
    sam = invite_user()
    rid = int(_new(sam, material="PLA", color="Black").headers["location"].rsplit("/", 1)[1])
    assert _request(rid) == ("PLA", "Black", None)
    assert "In stock" in sam.get(f"/requests/{rid}").text
    assert "Order filament" not in admin.get("/admin").text


def test_request_for_another_colour_needs_ordering_until_stocked(admin, invite_user):
    sam = invite_user()
    r = _new(sam, material="PETG", color="__other__", color_other="Galaxy Purple",
             filament_url="https://example.com/galaxy-purple")
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    assert _request(rid) == ("PETG", "Galaxy Purple", "https://example.com/galaxy-purple")
    page = sam.get(f"/requests/{rid}").text
    assert "Needs ordering" in page and 'href="https://example.com/galaxy-purple"' in page
    assert "Order filament" in admin.get("/admin").text

    _add(admin, material="PETG", color="galaxy purple")  # bought it
    assert "In stock" in sam.get(f"/requests/{rid}").text
    assert "Order filament" not in admin.get("/admin").text


def test_any_type_means_no_availability_badge(admin, invite_user):
    sam = invite_user()
    rid = int(_new(sam).headers["location"].rsplit("/", 1)[1])
    assert _request(rid) == (None, None, None)
    page = sam.get(f"/requests/{rid}").text
    assert "In stock" not in page and "Needs ordering" not in page


def test_link_is_ignored_unless_another_colour_and_must_be_http(admin, invite_user):
    sam = invite_user()
    rid = int(_new(sam, material="PLA", color="", filament_url="https://example.com/x").headers["location"].rsplit("/", 1)[1])
    assert _request(rid)[2] is None
    r = _new(sam, material="PLA", color="__other__", color_other="Red", filament_url="javascript:alert(1)")
    assert r.status_code == 400 and "must start with https://" in r.text
    assert 'value="Red"' in r.text  # the form keeps what they typed
    r = _new(sam, material="Kryptonite")
    assert r.status_code == 400 and "Choose a filament type" in r.text


def test_new_request_email_mentions_ordering_and_link(admin, invite_user, outbox):  # noqa: F811
    admin.post_form("/admin/email", SETTINGS, page="/admin/email")
    sam = invite_user()
    _new(sam, material="ASA", color="__other__", color_other="Orange", filament_url="https://example.com/asa")
    body = outbox[-1].get_body(("plain",)).get_content()
    assert "Colour: Orange (needs ordering)" in body and "Filament link: https://example.com/asa" in body
