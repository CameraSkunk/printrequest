"""Turn a model URL into request metadata + downloaded files."""

from __future__ import annotations

import json
import logging
import uuid
from urllib.parse import urlparse

from ..config import settings
from ..db import SessionLocal
from ..models import PrintRequest, RequestFile
from ..storage import IMAGE_EXTENSIONS, clean_filename, extension, new_stored_name, request_dir, thumb_path
from . import base, makerworld, printables
from .base import DownloadTooLarge, ScrapeResult

log = logging.getLogger(__name__)

SITE_LABELS = {
    "printables": "Printables",
    "makerworld": "MakerWorld",
    "thingiverse": "Thingiverse",
    "link": "Link",
    "upload": "Upload",
}


class InvalidURL(ValueError):
    pass


def detect_site(url: str) -> str:
    """Validate a submitted URL and classify it. Raises InvalidURL."""
    url = url.strip()
    if len(url) > 2000:
        raise InvalidURL("That link is too long.")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise InvalidURL("Please enter a full link starting with https://")
    host = parsed.hostname.lower()

    def on(domain: str) -> bool:
        return host == domain or host.endswith("." + domain)

    if on("printables.com"):
        return "printables"
    if on("makerworld.com"):
        return "makerworld"
    if on("thingiverse.com"):
        return "thingiverse"
    return "link"


def scrape_url(url: str, site: str, client) -> ScrapeResult:
    if site == "printables":
        return printables.scrape(url, client)
    if site == "makerworld":
        return makerworld.scrape(url, client)
    return ScrapeResult(
        site,
        status="partial",
        message="Automatic import isn't supported for this site, so only the link was saved. Please upload the model file.",
    )


def _save_thumbnail(client, pr: PrintRequest, image_urls: list[str]) -> None:
    for img_url in image_urls[:3]:
        parsed = urlparse(img_url)
        ext = ".webp" if "format,webp" in parsed.query else extension(parsed.path)
        if ext not in IMAGE_EXTENSIONS:
            ext = ".jpg"
        name = f"{pr.id}-{uuid.uuid4().hex[:12]}{ext}"
        try:
            base.download(client, img_url, thumb_path(name), max_bytes=15 * 1024 * 1024)
        except Exception as exc:  # noqa: BLE001 - BlockedURL, DownloadTooLarge, network errors
            log.info("thumbnail download failed for request %s: %s", pr.id, exc)
            continue
        if pr.thumbnail:
            thumb_path(pr.thumbnail).unlink(missing_ok=True)
        pr.thumbnail = name
        return


def run_scrape(request_id: int) -> None:
    """Background job: fetch metadata + files for a request's source URL."""
    db = SessionLocal()
    try:
        pr = db.get(PrintRequest, request_id)
        if pr is None or not pr.source_url:
            return
        pr.scrape_status = "queued"
        db.commit()

        with base.client_factory() as client:
            try:
                result = scrape_url(pr.source_url, pr.source_site, client)
            except Exception as exc:  # noqa: BLE001
                log.warning("scrape failed for request %s: %s", pr.id, exc)
                pr.scrape_status = "failed"
                pr.scrape_message = "Couldn't reach the site to import details. The link is saved; you can upload the file manually."
                db.commit()
                return

            if result.title and pr.title == pr.source_url:
                pr.title = result.title[:300]
            author = result.author or pr.author
            pr.author = author[:200] if author else None
            pr.summary = result.summary or pr.summary
            if result.meta:
                pr.source_meta = json.dumps({**pr.meta, **result.meta})
            if result.image_urls:
                _save_thumbnail(client, pr, result.image_urls)

            existing = {f.original_name for f in pr.files if f.origin == "scraped"}
            problems: list[str] = []
            max_bytes = settings.max_download_mb * 1024 * 1024
            remote = [f for f in result.files if clean_filename(f.name) not in existing]
            if len(remote) > settings.max_scrape_files:
                problems.append(
                    f"{len(remote) - settings.max_scrape_files} more file(s) are on the source page but weren't downloaded."
                )
                remote = remote[: settings.max_scrape_files]

            for rf in remote:
                name = clean_filename(rf.name)
                if rf.size and rf.size > max_bytes:
                    problems.append(f"{name} is larger than {settings.max_download_mb} MB and was skipped.")
                    continue
                try:
                    link = rf.resolve()
                    if not link:
                        problems.append(f"No download link was available for {name}.")
                        continue
                    stored = new_stored_name(name)
                    size = base.download(client, link, request_dir(pr.id) / stored, max_bytes)
                except DownloadTooLarge:
                    problems.append(f"{name} is larger than {settings.max_download_mb} MB and was skipped.")
                    continue
                except Exception as exc:  # noqa: BLE001
                    log.info("file download failed for request %s (%s): %s", pr.id, name, exc)
                    problems.append(f"Couldn't download {name}.")
                    continue
                pr.files.append(
                    RequestFile(original_name=name, stored_name=stored, size_bytes=size, origin="scraped", origin_url=pr.source_url)
                )
                db.commit()

        status = result.status
        if problems and status == "ok":
            status = "partial"
        pr.scrape_status = status
        pr.scrape_message = " ".join(filter(None, [result.message, *problems]))[:500] or None
        db.commit()
    finally:
        db.close()
