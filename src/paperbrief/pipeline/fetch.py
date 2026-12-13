"""Fetching open-access papers by arXiv id or DOI.

Safety rules for every request made here:
* Only https. Only ports 443. Redirects are followed by hand, at most 4, and each hop is checked.
* The host name is resolved first and every address must be public (no loopback, private,
  link-local, reserved or multicast range). The connection then goes to that checked address,
  so a name that changes its answer later (DNS rebinding) cannot reach an internal address.
* A size limit applies while downloading, and a time limit to the whole transfer.
* The user's e-mail address and name are never sent anywhere. No Unpaywall (it requires an
  e-mail address).
"""

from __future__ import annotations

import ipaddress
import socket
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx

USER_AGENT = "paperbrief/0.1 (open-source study tool)"
MAX_REDIRECTS = 4
ATOM = "{http://www.w3.org/2005/Atom}"


class FetchError(Exception):
    """A fetch that did not work. `str(exc)` is plain words and safe to show to the user."""

    def __init__(self, message: str, *, user_caused: bool = False) -> None:
        super().__init__(message)
        self.user_caused = user_caused


@dataclass
class Metadata:
    title: str | None = None
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    abstract: str | None = None
    license: str | None = None
    license_url: str | None = None
    pdf_url: str | None = None
    landing_url: str | None = None
    open_access: bool = False


Resolver = Callable[[str], list[str]]


def system_resolver(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchError("We could not reach that site.") from exc
    return sorted({str(i[4][0]) for i in infos})


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


class SafeHttp:
    """GET with the rules above. `transport` and `resolver` can be replaced in tests."""

    def __init__(
        self,
        *,
        resolver: Resolver = system_resolver,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
        total_timeout: float = 90.0,
    ) -> None:
        self.resolver = resolver
        self.transport = transport
        self.timeout = timeout
        self.total_timeout = total_timeout

    def _target(self, url: str) -> tuple[str, str, str]:
        """Check `url`. Returns (url to connect to, host header, sni host name)."""
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not host:
            raise FetchError("We only fetch papers over secure (https) links.")
        if parsed.port not in (None, 443):
            raise FetchError("That link points to an address we do not fetch from.")
        if parsed.username or parsed.password:
            raise FetchError("That link points to an address we do not fetch from.")
        try:
            ipaddress.ip_address(host)
            addresses = [host]  # a literal address is checked like any other
        except ValueError:
            addresses = self.resolver(host)
        if not addresses or not all(is_public(a) for a in addresses):
            raise FetchError("That link points to an address we do not fetch from.")
        ip = next((a for a in addresses if ":" not in a), addresses[0])
        netloc = f"[{ip}]" if ":" in ip else ip
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        return f"https://{netloc}{path}", host, host

    def get(self, url: str, *, max_bytes: int, accept: str = "*/*") -> bytes:
        deadline = time.monotonic() + self.total_timeout
        current = url
        with httpx.Client(transport=self.transport, timeout=self.timeout) as client:
            for _ in range(MAX_REDIRECTS + 1):
                connect_url, host, sni = self._target(current)
                headers = {"Host": host, "User-Agent": USER_AGENT, "Accept": accept}
                try:
                    with client.stream(
                        "GET",
                        connect_url,
                        headers=headers,
                        extensions={"sni_hostname": sni},
                    ) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            location = resp.headers.get("location")
                            if not location:
                                raise FetchError("The site sent us somewhere we could not follow.")
                            current = urljoin(current, location)
                            continue
                        if resp.status_code == 404:
                            raise FetchError("We could not find that paper.", user_caused=True)
                        if resp.status_code != 200:
                            raise FetchError("The site did not give us the paper right now.")
                        declared = resp.headers.get("content-length")
                        if declared and declared.isdigit() and int(declared) > max_bytes:
                            raise FetchError(
                                "That file is larger than we accept.", user_caused=True
                            )
                        body = bytearray()
                        for part in resp.iter_bytes():
                            body += part
                            if len(body) > max_bytes:
                                raise FetchError(
                                    "That file is larger than we accept.", user_caused=True
                                )
                            if time.monotonic() > deadline:
                                raise FetchError("The download took too long.")
                        return bytes(body)
                except httpx.HTTPError as exc:
                    raise FetchError("We could not reach that site.") from exc
        raise FetchError("The site redirected too many times.")


# ------------------------------------------------------------------------------- arXiv


def _text(node: ET.Element | None) -> str:
    return " ".join((node.text or "").split()) if node is not None else ""


def arxiv_metadata(http: SafeHttp, arxiv_id: str) -> Metadata:
    url = f"https://export.arxiv.org/api/query?id_list={quote(arxiv_id)}"
    raw = http.get(url, max_bytes=2_000_000, accept="application/atom+xml")
    try:
        root = ET.fromstring(raw)  # noqa: S314 - arXiv's own Atom feed, size-limited
    except ET.ParseError as exc:
        raise FetchError("arXiv sent an answer we could not read.") from exc
    entry = root.find(f"{ATOM}entry")
    title = _text(entry.find(f"{ATOM}title")) if entry is not None else ""
    if entry is None or not title or title.lower() == "error":
        raise FetchError("We could not find that paper on arXiv.", user_caused=True)
    published = _text(entry.find(f"{ATOM}published"))
    return Metadata(
        title=title,
        authors=[_text(a.find(f"{ATOM}name")) for a in entry.findall(f"{ATOM}author")],
        year=int(published[:4]) if published[:4].isdigit() else None,
        abstract=_text(entry.find(f"{ATOM}summary")) or None,
        license="arXiv (open access)",
        license_url=f"https://arxiv.org/abs/{arxiv_id}",
        pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
        landing_url=f"https://arxiv.org/abs/{arxiv_id}",
        open_access=True,
    )


# --------------------------------------------------------------------------------- DOI


def _abstract_from_index(index: dict[str, list[int]] | None) -> str | None:
    if not index:
        return None
    words: dict[int, str] = {}
    for word, positions in index.items():
        for pos in positions:
            words[pos] = word
    return " ".join(words[i] for i in sorted(words)) or None


def openalex_metadata(http: SafeHttp, doi: str) -> Metadata:
    url = f"https://api.openalex.org/works/doi:{quote(doi, safe='/')}"
    data = _json(http.get(url, max_bytes=3_000_000, accept="application/json"))
    oa = data.get("open_access") or {}
    best = data.get("best_oa_location") or {}
    pdf = best.get("pdf_url") or None
    return Metadata(
        title=data.get("title") or data.get("display_name"),
        authors=[
            (a.get("author") or {}).get("display_name", "")
            for a in data.get("authorships", [])
            if (a.get("author") or {}).get("display_name")
        ],
        year=data.get("publication_year"),
        abstract=_abstract_from_index(data.get("abstract_inverted_index")),
        license=(best.get("license") or "").upper() or None,
        license_url=best.get("landing_page_url"),
        pdf_url=pdf,
        landing_url=best.get("landing_page_url") or f"https://doi.org/{doi}",
        open_access=bool(oa.get("is_oa")) and bool(pdf),
    )


def crossref_metadata(http: SafeHttp, doi: str) -> Metadata:
    url = f"https://api.crossref.org/works/{quote(doi, safe='/')}"
    msg = _json(http.get(url, max_bytes=3_000_000, accept="application/json")).get("message", {})
    open_license = next(
        (
            lic.get("URL")
            for lic in msg.get("license", [])
            if "creativecommons.org" in (lic.get("URL") or "")
        ),
        None,
    )
    pdf = next(
        (
            link.get("URL")
            for link in msg.get("link", [])
            if link.get("content-type") == "application/pdf"
        ),
        None,
    )
    year = None
    parts = ((msg.get("issued") or {}).get("date-parts") or [[None]])[0]
    if parts and isinstance(parts[0], int):
        year = parts[0]
    return Metadata(
        title=(msg.get("title") or [None])[0],
        authors=[
            f"{a.get('given', '')} {a.get('family', '')}".strip() for a in msg.get("author", [])
        ],
        year=year,
        license="CC" if open_license else None,
        license_url=open_license,
        pdf_url=pdf if open_license else None,
        landing_url=f"https://doi.org/{doi}",
        open_access=bool(open_license and pdf),
    )


def _json(raw: bytes) -> dict[str, Any]:
    import json

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise FetchError("The site sent an answer we could not read.") from exc
    return data if isinstance(data, dict) else {}


NOT_OPEN = (
    "That paper is not open access, so we cannot fetch it. If you have a legal copy, "
    "upload the PDF and tick the box."
)


def doi_metadata(http: SafeHttp, doi: str) -> Metadata:
    meta: Metadata | None = None
    try:
        meta = openalex_metadata(http, doi)
    except FetchError:
        meta = None
    if meta is None or not meta.open_access:
        try:
            other = crossref_metadata(http, doi)
        except FetchError:
            other = None
        if other is not None and other.open_access:
            meta = other
        elif meta is None and other is None:
            raise FetchError("We could not find that DOI.", user_caused=True)
        elif meta is None:
            meta = other
    assert meta is not None
    if not meta.open_access or not meta.pdf_url:
        raise FetchError(NOT_OPEN, user_caused=True)
    return meta


# ------------------------------------------------------------------------------- download


def download_pdf(http: SafeHttp, url: str, dest: Path, *, max_bytes: int) -> int:
    """Download to `dest` (created with owner-only permissions). Returns the size."""
    data = http.get(url, max_bytes=max_bytes, accept="application/pdf")
    if not data.startswith(b"%PDF-"):
        raise FetchError("The link did not give us a PDF. It may need a login or a click-through.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd = _open_private(dest)
    with fd:
        fd.write(data)
    return len(data)


def _open_private(path: Path):
    import os

    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")


def fetch_source(
    http: SafeHttp, kind: str, identifier: str, dest: Path, *, max_bytes: int
) -> Metadata:
    """Look up an arXiv id or DOI, check it is open access, and download the PDF to `dest`."""
    meta = arxiv_metadata(http, identifier) if kind == "arxiv" else doi_metadata(http, identifier)
    assert meta.pdf_url
    download_pdf(http, meta.pdf_url, dest, max_bytes=max_bytes)
    return meta
