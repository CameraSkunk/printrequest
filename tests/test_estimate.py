"""Cost estimates: measuring model files and pricing them from the filament inventory."""

import html
import io
import re
import struct
import zipfile

import pytest

from app import geometry
from app.db import SessionLocal
from app.models import PrintRequest

# A 50 mm cube: 125 cm³, 150 cm². With 1.0 mm walls and 15 % infill: 15 + 0.15 × 110 = 31.5 cm³.
CUBE_V = [(x, y, z) for x in (0, 50) for y in (0, 50) for z in (0, 50)]
# Outward-facing triangles (indices into CUBE_V: bit 2 = x, bit 1 = y, bit 0 = z).
CUBE_T = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
          (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]


def stl_binary(scale=1.0) -> bytes:
    out = bytearray(b"\0" * 80 + struct.pack("<I", len(CUBE_T)))
    for t in CUBE_T:
        out += struct.pack("<12fH", 0, 0, 0, *[c * scale for i in t for c in CUBE_V[i]], 0)
    return bytes(out)


def stl_ascii() -> bytes:
    body = "".join("facet normal 0 0 0\nouter loop\n" + "".join(f"vertex {' '.join(map(str, CUBE_V[i]))}\n" for i in t)
                   + "endloop\nendfacet\n" for t in CUBE_T)
    return f"solid cube\n{body}endsolid cube\n".encode()


def obj_quads() -> bytes:
    verts = "".join(f"v {x} {y} {z}\n" for x, y, z in CUBE_V)
    quads = [(1, 2, 4, 3), (5, 7, 8, 6), (1, 5, 6, 2), (3, 4, 8, 7), (1, 3, 7, 5), (2, 6, 8, 4)]
    return (verts + "".join(f"f {a}/1 {b}/1 {c}/1 {d}/1\n" for a, b, c, d in quads)).encode()


def _mesh_xml() -> str:
    v = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in CUBE_V)
    t = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in CUBE_T)
    return f"<mesh><vertices>{v}</vertices><triangles>{t}</triangles></mesh>"


def threemf(*, unit="millimeter", split=False, transform="2 0 0 0 1 0 0 0 1 0 0 0", slice_info=None) -> bytes:
    core = 'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"'
    prod = 'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("_rels/.rels", '<Relationships><Relationship Target="/3D/3dmodel.model" '
                    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        if split:  # Bambu style: the mesh lives in another part, referenced by a component
            zf.writestr("3D/Objects/object_1.model", f'<model unit="{unit}" {core}><resources><object id="1">'
                        f"{_mesh_xml()}</object></resources><build/></model>")
            objects = (f'<object id="2"><components><component p:path="/3D/Objects/object_1.model" objectid="1" '
                       f'transform="{transform}"/></components></object>')
            item = '<item objectid="2"/>'
        else:
            objects = f'<object id="1">{_mesh_xml()}</object>'
            item = f'<item objectid="1" transform="{transform}"/>' if transform else '<item objectid="1"/>'
        zf.writestr("3D/3dmodel.model", f'<model unit="{unit}" {core} {prod}><resources>{objects}</resources>'
                    f"<build>{item}</build></model>")
        if slice_info:
            zf.writestr("Metadata/slice_info.config", slice_info)
    return buf.getvalue()


def zipped(**members) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name.replace("_", "."), data)
    return buf.getvalue()


# --- Measuring ----------------------------------------------------------------------

@pytest.mark.parametrize("name,data", [("c.stl", stl_binary()), ("c.stl", stl_ascii()), ("c.obj", obj_quads())])
def test_cube_volume_and_area(name, data):
    m = geometry.measure_bytes(name, data)
    assert m.volume_cm3 == pytest.approx(125) and m.area_cm2 == pytest.approx(150) and m.sliced_grams is None


def test_3mf_build_transform_and_units():
    assert geometry.measure_bytes("c.3mf", threemf()).volume_cm3 == pytest.approx(250)  # stretched ×2 in x
    assert geometry.measure_bytes("c.3mf", threemf(unit="centimeter", transform=None)).volume_cm3 == pytest.approx(125_000)
    small = threemf(unit="inch", transform="0.1 0 0 0 0.1 0 0 0 0.1 0 0 0")  # a 5 inch cube
    m = geometry.measure_bytes("c.3mf", small)
    assert m.volume_cm3 == pytest.approx(125 * 25.4 ** 3 / 1000) and m.area_cm2 == pytest.approx(150 * 25.4 ** 2 / 100)


def test_3mf_with_mesh_in_a_separate_part():
    m = geometry.measure_bytes("c.3mf", threemf(split=True, transform="1 0 0 0 1 0 0 0 1 5 5 5"))
    assert m.volume_cm3 == pytest.approx(125) and m.area_cm2 == pytest.approx(150)


def test_sliced_3mf_uses_the_slicer_weight():
    info = ('<config><plate><filament id="1" used_m="3.1" used_g="9.5"/></plate>'
            '<plate><filament id="1" used_g="2.5"/><filament id="2" used_g="1"/></plate></config>')
    assert geometry.measure_bytes("c.3mf", threemf(slice_info=info)).sliced_grams == pytest.approx(13)


def test_zip_of_models_adds_them_up():
    m = geometry.measure_bytes("parts.zip", zipped(a_stl=stl_binary(), b_obj=obj_quads(), readme_txt=b"hi"))
    assert m.volume_cm3 == pytest.approx(250)


@pytest.mark.parametrize("name,data", [
    ("x.stl", b"definitely not a model"), ("x.stl", stl_binary()[:500]), ("x.3mf", b"PK\x03\x04broken"),
    ("x.step", b"ISO-10303-21;"), ("x.zip", zipped(readme_txt=b"no models")), ("x.obj", b"f 1 2 3\n"),
    ("flat.stl", b"solid f\nfacet\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid\n"),
])
def test_unreadable_files(name, data):
    with pytest.raises(geometry.Unreadable):
        geometry.measure_bytes(name, data)


def test_oversized_archive_member_is_refused(monkeypatch):
    monkeypatch.setattr(geometry, "MAX_UNCOMPRESSED", 100)
    with pytest.raises(geometry.Unreadable):
        geometry.measure_bytes("parts.zip", zipped(a_stl=stl_binary()))


# --- On the request page --------------------------------------------------------------

def _add_filament(admin, **fields):
    data = {"brand": "Bambu Lab", "material": "PLA", "color": "", "spools": "", "cost_per_kg": "20", **fields}
    assert admin.post_form("/admin/filament", data, page="/admin/filament").status_code == 303


def _new(client, files, **fields):
    data = {"title": "Cube", "quantity": "2", "material": "PLA", "color": "", **fields}
    r = client.post_form("/requests/new", data, files=[("files", f) for f in files], page="/requests/new")
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def _card(page: str) -> str:
    return html.unescape(re.search(r'<section class="card" id="estimate">.*?</section>', page, re.S).group(0))


def test_estimate_for_chosen_type_and_quantity(admin, invite_user):
    _add_filament(admin)
    sam = invite_user()
    rid = _new(sam, [("cube.stl", stl_binary(), "model/stl")])
    card = _card(sam.get(f"/requests/{rid}").text)
    # 39.06 g per copy × 2 = 78.12 g × $20/kg = $1.56
    assert "≈ $1.56" in card and "about 78 g" in card and "2 copies" in card


def test_exact_colour_price_beats_type_average(admin, invite_user):
    _add_filament(admin, color="Black", cost_per_kg="40")
    _add_filament(admin, color="White", cost_per_kg="10")
    sam = invite_user()
    assert "≈ $3.12" in _card(sam.get(f"/requests/{_new(sam, [('c.stl', stl_binary(), 'model/stl')], color='Black')}").text)
    # No listed price for this colour: the PLA average, $25/kg
    rid = _new(sam, [("c.stl", stl_binary(), "model/stl")], color="__other__", color_other="Pink")
    assert "≈ $1.95" in _card(sam.get(f"/requests/{rid}").text)


def test_other_types_are_listed_for_comparison(admin, invite_user):
    _add_filament(admin)
    _add_filament(admin, material="PETG", cost_per_kg="30")
    _add_filament(admin, material="TPU", cost_per_kg="")  # no price -> not listed
    sam = invite_user()
    card = _card(sam.get(f"/requests/{_new(sam, [('c.stl', stl_binary(), 'model/stl')])}").text)
    # PETG: 31.5 × 1.27 = 40.005 g × 2 × $30/kg = $2.40
    assert "In other filament types:" in card and re.search(r"PETG <strong>\$2\.40</strong>", card) and "TPU" not in card


def test_cant_be_provided_when_unreadable_unpriced_or_no_type(admin, invite_user):
    sam = invite_user()
    rid = _new(sam, [("part.step", b"ISO-10303-21;", "application/step")])
    card = _card(sam.get(f"/requests/{rid}").text)
    assert "Cost estimate can't be provided" in card and "the file can't be read" in card

    rid = _new(sam, [("cube.stl", stl_binary(), "model/stl")])  # PLA, but no price listed
    card = _card(sam.get(f"/requests/{rid}").text)
    assert "Cost estimate can't be provided" in card and "no price per kg for PLA" in card

    _add_filament(admin)
    rid = _new(sam, [("cube.stl", stl_binary(), "model/stl")], material="")
    card = _card(sam.get(f"/requests/{rid}").text)
    assert "Depends on the filament" in card and "Cost estimate can't be provided" not in card
    assert "No filament type has been chosen" in card and "Choose a filament" in card
    assert "By filament type:" in card and "PLA <strong>$1.56</strong>" in card


def test_partly_readable_requests_list_each_file(admin, invite_user):
    _add_filament(admin)
    sam = invite_user()
    rid = _new(sam, [("cube.stl", stl_binary(), "model/stl"), ("part.step", b"ISO", "application/step")])
    card = _card(sam.get(f"/requests/{rid}").text)
    assert "≈ $1.56" in card and "only the files that could be read" in card
    row = re.search(r"<tr>\s*<td class=\"break\">part.step</td>.*?</tr>", card, re.S).group(0)
    assert "Cost estimate can't be provided" in row


def test_measurements_are_stored_once(admin, invite_user, monkeypatch):
    _add_filament(admin)
    sam = invite_user()
    rid = _new(sam, [("cube.stl", stl_binary(), "model/stl")])
    sam.get(f"/requests/{rid}")
    with SessionLocal() as db:
        f = db.get(PrintRequest, rid).files[0]
        assert f.measure_status == "ok" and f.volume_cm3 == pytest.approx(125)
    monkeypatch.setattr(geometry, "measure_file", lambda *a: pytest.fail("measured twice"))
    assert "≈ $1.56" in sam.get(f"/requests/{rid}").text


def test_estimate_settings(admin, invite_user):
    _add_filament(admin)
    r = admin.post_form("/admin/filament/estimates", {"currency": "€", "infill_percent": "100", "wall_mm": "1"},
                        page="/admin/filament")
    assert r.status_code == 303
    sam = invite_user()
    card = _card(sam.get(f"/requests/{_new(sam, [('c.stl', stl_binary(), 'model/stl')])}").text)
    # Solid: 125 × 1.24 = 155 g × 2 × €20/kg = €6.20
    assert "≈ €6.20" in card and "100% infill" in card
    bad = admin.post_form("/admin/filament/estimates", {"currency": "$", "infill_percent": "150", "wall_mm": "1"},
                          page="/admin/filament")
    assert bad.status_code == 400 and "Infill must be" in bad.text
    assert invite_user("Kim", "kim@example.com").post_form(
        "/admin/filament/estimates", {"infill_percent": "1", "wall_mm": "1"}, page="/requests").status_code == 403


def test_same_type_and_colour_from_two_brands_uses_the_higher_price(admin, invite_user):
    _add_filament(admin, color="Black", cost_per_kg="20")
    _add_filament(admin, brand="Polymaker", color="black ", cost_per_kg="30")
    _add_filament(admin, brand="Fancy", color="Black", cost_per_kg="90", spools="0")  # out of stock: ignored
    sam = invite_user()
    form = sam.get("/requests/new").text
    assert form.count("Black (available)") == 1
    rid = _new(sam, [("c.stl", stl_binary(), "model/stl")], color="Black")
    # 39.06 g × 2 × $30/kg = $2.34
    assert "≈ $2.34" in _card(sam.get(f"/requests/{rid}").text)


def test_out_of_stock_duplicates_still_give_a_price(admin, invite_user):
    _add_filament(admin, color="Red", cost_per_kg="20", spools="0")
    _add_filament(admin, brand="Polymaker", color="Red", cost_per_kg="30", spools="0")
    sam = invite_user()
    rid = _new(sam, [("c.stl", stl_binary(), "model/stl")], color="__other__", color_other="Red")
    assert "≈ $2.34" in _card(sam.get(f"/requests/{rid}").text)
