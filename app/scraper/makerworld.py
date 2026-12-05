"""MakerWorld, through the Bambu cloud API that makerworld.com's own pages and Bambu Studio use.

- Model details (title, author, description, pictures, licence, print profiles) are public:
  GET https://api.bambulab.com/v1/design-service/design/{id} answers without a sign-in.
- Files need a MakerWorld sign-in, so they're fetched separately, on the admin's request,
  with the admin's own token (app/makerworld_account.py).

Nothing here tries to get past MakerWorld's protections: a CAPTCHA or block is reported, not
worked around. The website itself (behind Cloudflare) is not scraped.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from .base import ScrapeResult

API = "https://api.bambulab.com/v1/design-service"
REFERER = "https://makerworld.com/"
MODEL_RE = re.compile(r"/models/(\d+)(?:-([\w-]+))?")
MAX_PICTURES = 5
RESIZED = "?x-oss-process=image/resize,w_640/format,webp"

DETAILS_MSG = (
    "Details imported from MakerWorld. The 3MF file isn't downloaded automatically: "
    "upload it here, or the admin will fetch it from MakerWorld."
)
UNREACHABLE_MSG = (
    "Couldn't get the details from MakerWorld right now, so only the link was saved. "
    "Upload the 3MF/STL file, or the admin can re-import later."
)
CAPTCHA_MSG = (
    "MakerWorld is temporarily limiting lookups from this server, so only the link was saved. "
    "The admin can re-import it in a few hours."
)


def design_id(url: str) -> str | None:
    m = MODEL_RE.search(urlparse(url).path)
    return m.group(1) if m else None


def _title_from_slug(url: str) -> str | None:
    m = MODEL_RE.search(urlparse(url).path)
    if not m or not m.group(2):
        return None
    return m.group(2).replace("-", " ").strip().title() or None


def _text(html: str | None) -> str | None:
    if not html:
        return None
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    return text[:2000] or None


def is_captcha(data: object) -> bool:
    """MakerWorld's anti-abuse reply names a captcha (HTTP 418, or 200 with such a body)."""
    if not isinstance(data, dict):
        return False
    if any("captcha" in str(k).lower() and v for k, v in data.items()):
        return True
    return any(isinstance(data.get(k), str) and re.search(r"captcha|robot", data[k], re.I)
               for k in ("error", "message", "msg"))


def api_headers(token: str | None = None) -> dict[str, str]:
    headers = {"Accept": "application/json", "Referer": REFERER}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _positive(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 1_000_000 else None


def _profiles(design: dict) -> list[dict]:
    out = []
    for inst in design.get("instances") or []:
        if isinstance(inst, dict) and inst.get("id") is not None:
            out.append({"id": int(inst["id"]), "title": (inst.get("title") or "").strip()[:200] or f"Profile {inst['id']}",
                        "cover": inst.get("cover") if isinstance(inst.get("cover"), str) else None,
                        # The creator's slicer figures: filament in grams and print time in seconds.
                        "weight_g": _positive(inst.get("weight")),
                        "print_seconds": _positive(inst.get("prediction"))})
    return out


def _pictures(design: dict) -> list[str]:
    urls = []
    cover = design.get("coverUrl")
    if isinstance(cover, str):
        urls.append(cover)
    ext = design.get("designExtension") if isinstance(design.get("designExtension"), dict) else {}
    for pic in ext.get("design_pictures") or []:
        if isinstance(pic, dict) and isinstance(pic.get("url"), str) and pic["url"] not in urls:
            urls.append(pic["url"])
    urls = urls[: MAX_PICTURES + 1]
    if urls:
        # The CDN resizes on request: a 640px WebP is ~25 KB instead of a multi-MB original.
        urls.insert(0, urls[0] + RESIZED)
    return urls


def scrape(url: str, client: httpx.Client) -> ScrapeResult:
    did = design_id(url)
    fallback = ScrapeResult("makerworld", status="partial", message=UNREACHABLE_MSG, title=_title_from_slug(url))
    if not did:
        return ScrapeResult("makerworld", status="failed", message="Couldn't find a model number in that MakerWorld link.")
    try:
        resp = client.get(f"{API}/design/{did}", headers=api_headers())
    except httpx.HTTPError:
        return fallback
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code == 418 or is_captcha(data):
        fallback.message = CAPTCHA_MSG
        return fallback
    if resp.status_code == 404:
        return ScrapeResult("makerworld", status="failed",
                            message="That model wasn't found on MakerWorld (it may be private or removed).",
                            title=_title_from_slug(url))
    if resp.status_code != 200 or not isinstance(data, dict) or data.get("id") is None:
        return fallback

    profiles = _profiles(data)
    default_id = data.get("defaultInstanceId")
    return ScrapeResult(
        "makerworld",
        status="partial",
        message=DETAILS_MSG,
        title=(data.get("title") or "").strip() or _title_from_slug(url),
        author=((data.get("designCreator") or {}).get("name") or None),
        summary=_text(data.get("summary")),
        image_urls=_pictures(data),
        meta={"makerworld": {
            "design_id": int(did),
            "license": data.get("license") if isinstance(data.get("license"), str) else None,
            "default_profile_id": int(default_id) if str(default_id or "").isdigit() else (profiles[0]["id"] if profiles else None),
            "profiles": profiles,
        }},
    )
