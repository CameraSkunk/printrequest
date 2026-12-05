"""Measure model files for cost estimates: solid volume and surface area (STL, OBJ, 3MF, and ZIPs of
those), or the filament weight a slicer already worked out (sliced Bambu Studio / MakerWorld 3MFs).

Everything here reads untrusted uploads, so sizes are capped and any problem raises Unreadable.
"""

from __future__ import annotations

import io
import math
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import ParseError

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

MAX_UNCOMPRESSED = 300 * 1024 * 1024  # per archive member; refuses zip bombs
MAX_TRIANGLES = 20_000_000

NS_CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
NS_PROD = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"
UNIT_MM = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}


class Unreadable(Exception):
    pass


@dataclass
class Measure:
    volume_cm3: float = 0.0
    area_cm2: float = 0.0
    sliced_grams: float | None = None  # the slicer's own figure, when the file has one

    def __add__(self, other: Measure) -> Measure:
        sliced = None
        if self.sliced_grams is not None or other.sliced_grams is not None:
            sliced = (self.sliced_grams or 0) + (other.sliced_grams or 0)
        return Measure(self.volume_cm3 + other.volume_cm3, self.area_cm2 + other.area_cm2, sliced)


class _Mesh:
    """Accumulates signed volume and area from triangles, in model units (mm³ / mm²)."""

    def __init__(self) -> None:
        self.volume = 0.0
        self.area = 0.0
        self.triangles = 0

    def add(self, a, b, c) -> None:
        self.triangles += 1
        if self.triangles > MAX_TRIANGLES:
            raise Unreadable("too many triangles")
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        cx, cy, cz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        self.area += math.sqrt(cx * cx + cy * cy + cz * cz) / 2
        self.volume += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
                        + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6

    def measure(self, scale_mm: float = 1.0) -> Measure:
        return Measure(abs(self.volume) * scale_mm ** 3 / 1000, self.area * scale_mm ** 2 / 100)


# --- STL ---------------------------------------------------------------------------

def _stl(data: bytes) -> Measure:
    mesh = _Mesh()
    if len(data) >= 84:
        (count,) = struct.unpack("<I", data[80:84])
        if 84 + count * 50 == len(data):
            for t in struct.iter_unpack("<12fH", data[84:]):
                mesh.add(t[3:6], t[6:9], t[9:12])
            return _checked(mesh.measure())
    if data.lstrip()[:5].lower() != b"solid":
        raise Unreadable("not an STL file")
    verts = []
    for line in data.decode("ascii", "replace").splitlines():
        parts = line.split()
        if parts[:1] == ["vertex"] and len(parts) >= 4:
            verts.append(tuple(float(p) for p in parts[1:4]))
            if len(verts) == 3:
                mesh.add(*verts)
                verts = []
    return _checked(mesh.measure())


# --- OBJ ---------------------------------------------------------------------------

def _obj(data: bytes) -> Measure:
    mesh, verts = _Mesh(), []
    for line in data.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "v" and len(parts) >= 4:
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif parts[0] == "f" and len(parts) >= 4:
            idx = []
            for p in parts[1:]:
                i = int(p.split("/")[0])
                idx.append(verts[i - 1] if i > 0 else verts[i])
            for k in range(1, len(idx) - 1):  # fan-triangulate polygons
                mesh.add(idx[0], idx[k], idx[k + 1])
    return _checked(mesh.measure())


# --- 3MF ---------------------------------------------------------------------------

def _det(m: list[float]) -> float:
    """Determinant of the 3x3 part of a 3MF transform (12 numbers, row-major 4x3)."""
    a, b, c, d, e, f, g, h, i = m[:9]
    return a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)


def _transform(attr: str | None) -> float:
    if not attr:
        return 1.0
    values = [float(v) for v in attr.split()]
    if len(values) != 12:
        raise Unreadable("bad transform")
    return abs(_det(values))


def _sliced_grams(zf: zipfile.ZipFile) -> float | None:
    try:
        info = zf.getinfo("Metadata/slice_info.config")
    except KeyError:
        return None
    if info.file_size > 10 * 1024 * 1024:
        return None
    total, found = 0.0, False
    for el in ET.fromstring(zf.read(info)).iter("filament"):
        try:
            total += float(el.get("used_g") or 0)
            found = True
        except ValueError:
            continue
    return total if found and total > 0 else None


def _3mf(zf: zipfile.ZipFile, root: str = "3D/3dmodel.model") -> Measure:
    sliced = _sliced_grams(zf)
    if sliced is not None:
        return Measure(sliced_grams=sliced)

    models: dict[str, dict] = {}  # path -> {"objects": {id: (Measure, [(path, id, scale)])}, "build": [...], "unit": mm}

    def load(path: str) -> dict:
        path = path.lstrip("/")
        if path in models:
            return models[path]
        try:
            info = zf.getinfo(path)
        except KeyError:
            raise Unreadable(f"missing part {path}") from None
        if info.file_size > MAX_UNCOMPRESSED:
            raise Unreadable("model too large")
        model = {"objects": {}, "build": [], "unit": 1.0}
        models[path] = model
        mesh, verts, obj_id, components, container = None, [], None, [], None
        with zf.open(info) as fh:
            for event, el in ET.iterparse(fh, events=("start", "end")):
                tag = el.tag
                if event == "start":
                    if tag in (NS_CORE + "vertices", NS_CORE + "triangles"):
                        container = el
                    elif tag == NS_CORE + "model":
                        model["unit"] = UNIT_MM.get(el.get("unit", "millimeter"), 1.0)
                    elif tag == NS_CORE + "object":
                        obj_id, mesh, verts, components = el.get("id"), _Mesh(), [], []
                    continue
                if tag == NS_CORE + "vertex":
                    verts.append((float(el.get("x")), float(el.get("y")), float(el.get("z"))))
                    container.remove(el)  # keep memory flat on huge meshes
                    continue
                if tag == NS_CORE + "triangle":
                    mesh.add(verts[int(el.get("v1"))], verts[int(el.get("v2"))], verts[int(el.get("v3"))])
                    container.remove(el)
                    continue
                if tag == NS_CORE + "component":
                    components.append((el.get(NS_PROD + "path") or path, el.get("objectid"),
                                       _transform(el.get("transform"))))
                elif tag == NS_CORE + "object":
                    model["objects"][obj_id] = (mesh.measure(model["unit"]), components)
                    verts, container = [], None
                elif tag == NS_CORE + "item":
                    model["build"].append((el.get("objectid"), _transform(el.get("transform"))))
                if tag != NS_CORE + "model":
                    el.clear()
        return model

    def total(path: str, obj_id: str, depth: int = 0) -> Measure:
        if depth > 10:
            raise Unreadable("components nested too deeply")
        model = load(path)
        if obj_id not in model["objects"]:
            raise Unreadable("missing object")
        own, components = model["objects"][obj_id]
        result = Measure(own.volume_cm3, own.area_cm2)
        for c_path, c_id, scale in components:
            sub = total(c_path, c_id, depth + 1)
            result = result + Measure(sub.volume_cm3 * scale, sub.area_cm2 * scale ** (2 / 3))
        return result

    root_model = load(root)
    result = Measure()
    for obj_id, scale in root_model["build"]:
        m = total(root, obj_id)
        result = result + Measure(m.volume_cm3 * scale, m.area_cm2 * scale ** (2 / 3))
    return _checked(result)


def _root_model(zf: zipfile.ZipFile) -> str:
    try:
        rels = ET.fromstring(zf.read("_rels/.rels"))
        for rel in rels:
            if rel.get("Type", "").endswith("/3dmodel"):
                return rel.get("Target", "").lstrip("/")
    except (KeyError, ParseError):
        pass
    return "3D/3dmodel.model"


# --- Entry points -------------------------------------------------------------------

def _checked(m: Measure) -> Measure:
    if m.sliced_grams is None and not (0.001 < m.volume_cm3 < 1_000_000):
        raise Unreadable("no printable volume")
    return m


def _member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    if info.file_size > MAX_UNCOMPRESSED:
        raise Unreadable("archive member too large")
    return zf.read(info)


def measure_bytes(name: str, data: bytes, depth: int = 0) -> Measure:
    ext = Path(name).suffix.lower()
    try:
        if ext == ".stl":
            return _stl(data)
        if ext == ".obj":
            return _obj(data)
        if ext == ".3mf":
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                return _3mf(zf, _root_model(zf))
        if ext == ".zip" and depth == 0:
            result, found = Measure(), False
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for info in zf.infolist():
                    if Path(info.filename).suffix.lower() in (".stl", ".obj", ".3mf") and not info.is_dir():
                        result = result + measure_bytes(info.filename, _member(zf, info), depth + 1)
                        found = True
            if found:
                return result
    except Unreadable:
        raise
    except (ValueError, IndexError, KeyError, struct.error, zipfile.BadZipFile, ParseError,
            UnicodeError, OverflowError, TypeError, EOFError, OSError, DefusedXmlException) as exc:
        raise Unreadable(str(exc) or type(exc).__name__) from None
    raise Unreadable("this file type can't be measured")


def measure_file(path: Path, name: str) -> Measure:
    if Path(name).suffix.lower() not in (".stl", ".obj", ".3mf", ".zip"):
        raise Unreadable("this file type can't be measured")
    try:
        data = path.read_bytes()
    except OSError:
        raise Unreadable("file missing") from None
    return measure_bytes(name, data)
