"""Printables.com: uses the public GraphQL API (no login needed for public models)."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx

from ..storage import is_model_file
from .base import RemoteFile, ScrapeResult

API = "https://api.printables.com/graphql/"
MEDIA = "https://media.printables.com/"
MODEL_RE = re.compile(r"/model/(\d+)")

PRINT_QUERY = """
query PrintProfile($id: ID!) {
  print(id: $id) {
    id
    name
    summary
    user { publicUsername }
    images { filePath }
    stls { id name fileSize }
  }
}
"""

DOWNLOAD_MUTATION = """
mutation GetDownloadLink($id: ID!, $printId: ID!, $fileType: DownloadFileTypeEnum!, $source: DownloadSourceEnum!) {
  getDownloadLink(id: $id, printId: $printId, fileType: $fileType, source: $source) {
    ok
    output { link }
  }
}
"""


def model_id(url: str) -> str | None:
    m = MODEL_RE.search(urlparse(url).path)
    return m.group(1) if m else None


def _thumb_url(path: str) -> str:
    folder, _, filename = path.rpartition("/")
    stem = filename.rsplit(".", 1)[0]
    return f"{MEDIA}{folder}/thumbs/inside/640x480/jpg/{stem}.webp"


def _graphql(client: httpx.Client, query: str, variables: dict) -> dict:
    resp = client.post(API, json={"query": query, "variables": variables})
    resp.raise_for_status()
    body = resp.json()
    return body.get("data") or {}


def _download_link(client: httpx.Client, file_id: str, print_id: str) -> str | None:
    data = _graphql(
        client,
        DOWNLOAD_MUTATION,
        {"id": file_id, "printId": print_id, "fileType": "stl", "source": "model_detail"},
    )
    result = data.get("getDownloadLink") or {}
    if not result.get("ok"):
        return None
    return (result.get("output") or {}).get("link")


def scrape(url: str, client: httpx.Client) -> ScrapeResult:
    pid = model_id(url)
    if not pid:
        return ScrapeResult("printables", status="failed", message="Couldn't find a model ID in that Printables link.")

    data = _graphql(client, PRINT_QUERY, {"id": pid}).get("print")
    if not data:
        return ScrapeResult("printables", status="failed", message="Model not found on Printables (it may be private or removed).")

    paths = [img["filePath"].lstrip("/") for img in data.get("images") or [] if img.get("filePath")]
    image_urls = [MEDIA + p for p in paths]
    if paths:
        # Prefer Printables' resized 640px thumbnail over the full-resolution original.
        image_urls.insert(0, _thumb_url(paths[0]))
    result = ScrapeResult(
        "printables",
        title=(data.get("name") or "").strip() or None,
        author=((data.get("user") or {}).get("publicUsername") or None),
        summary=(data.get("summary") or "").strip() or None,
        image_urls=image_urls,
    )
    for f in data.get("stls") or []:
        name = f.get("name") or ""
        if not is_model_file(name):
            continue
        result.files.append(
            RemoteFile(
                name=name,
                size=f.get("fileSize"),
                resolve=lambda fid=str(f["id"]): _download_link(client, fid, pid),
            )
        )
    if not result.files:
        result.status = "partial"
        result.message = "Details imported, but no downloadable STL/3MF files were listed."
    return result
