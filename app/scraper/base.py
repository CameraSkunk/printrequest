"""Shared scraper types and a locked-down HTTP client.

The client only talks HTTPS to an allowlist of hosts (checked on every request,
including redirects) so a submitted URL can never be used to probe the homelab
network (SSRF).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from ..config import settings
from ..version import __version__

ALLOWED_HOST_SUFFIXES = (
    "printables.com",  # www, api, media, files
    "makerworld.com",
    "bblmw.com",  # MakerWorld image + file CDN
    "api.bambulab.com",  # Bambu cloud API behind MakerWorld (model details, signed download links)
)

USER_AGENT = f"PrintRequest/{__version__} (self-hosted print request manager)"


class BlockedURL(Exception):
    pass


class DownloadTooLarge(Exception):
    pass


def host_allowed(host: str | None) -> bool:
    if not host:
        return False
    host = host.lower().rstrip(".")
    return any(host == s or host.endswith("." + s) for s in ALLOWED_HOST_SUFFIXES)


def _check_request(request: httpx.Request) -> None:
    if request.url.scheme != "https" or not host_allowed(request.url.host):
        raise BlockedURL(f"Blocked request to {request.url.host!r}")


def make_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=settings.scrape_timeout,
        follow_redirects=True,
        max_redirects=5,
        headers={"User-Agent": USER_AGENT},
        event_hooks={"request": [_check_request]},
        transport=transport,
    )


# Tests replace this to inject a mock transport.
client_factory: Callable[[], httpx.Client] = make_client


@dataclass
class RemoteFile:
    name: str
    size: int | None
    # Resolves to a download URL lazily (some sites mint signed links on demand).
    resolve: Callable[[], str | None]


@dataclass
class ScrapeResult:
    site: str
    status: str = "ok"  # ok | partial | failed
    message: str | None = None
    title: str | None = None
    author: str | None = None
    summary: str | None = None
    image_urls: list[str] = field(default_factory=list)
    files: list[RemoteFile] = field(default_factory=list)
    meta: dict | None = None  # stored on the request as source_meta


def download(client: httpx.Client, url: str, dest: Path, max_bytes: int) -> int:
    tmp = dest.with_suffix(dest.suffix + ".part")
    written = 0
    try:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            length = resp.headers.get("content-length")
            if length and length.isdigit() and int(length) > max_bytes:
                raise DownloadTooLarge()
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes(1024 * 256):
                    written += len(chunk)
                    if written > max_bytes:
                        raise DownloadTooLarge()
                    fh.write(chunk)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return written
