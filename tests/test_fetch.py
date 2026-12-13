"""Fetching open-access papers safely: SSRF rules, redirects, size limits, metadata parsing."""

from __future__ import annotations

import json

import httpx
import pytest

from paperbrief.pipeline import fetch
from paperbrief.pipeline.fetch import FetchError, SafeHttp, is_public

PUBLIC = "93.184.216.34"


def resolver_for(mapping: dict[str, list[str]]):
    def resolve(host: str) -> list[str]:
        if host not in mapping:
            raise FetchError("We could not reach that site.")
        return mapping[host]

    return resolve


def http_with(handler, mapping=None, **kw) -> SafeHttp:
    return SafeHttp(
        resolver=resolver_for(mapping or {"example.org": [PUBLIC], "cdn.example.org": [PUBLIC]}),
        transport=httpx.MockTransport(handler),
        **kw,
    )


@pytest.mark.parametrize(
    "address,public",
    [
        ("93.184.216.34", True),
        ("2606:2800:220:1:248:1893:25c8:1946", True),
        ("127.0.0.1", False),
        ("10.0.0.5", False),
        ("172.16.3.4", False),
        ("192.168.1.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("0.0.0.0", False),  # noqa: S104
        ("::1", False),
        ("fe80::1", False),
        ("fd00::1", False),
        ("::ffff:127.0.0.1", False),
        ("224.0.0.1", False),
        ("not-an-ip", False),
    ],
)
def test_is_public(address, public):
    assert is_public(address) is public


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/a.pdf",  # not https
        "https://example.org:8443/a.pdf",  # not port 443
        "https://user:pw@example.org/a.pdf",  # credentials
        "https://127.0.0.1/a.pdf",
        "https://[::1]/a.pdf",
        "https://169.254.169.254/latest/meta-data/",
        "ftp://example.org/a.pdf",
        "file:///etc/passwd",
    ],
)
def test_unsafe_urls_are_refused_before_any_request(url):
    calls = []
    http = http_with(lambda req: calls.append(req) or httpx.Response(200, content=b"x"))
    with pytest.raises(FetchError):
        http.get(url, max_bytes=1000)
    assert calls == []


def test_a_name_that_resolves_to_a_private_address_is_refused():
    calls = []
    http = http_with(
        lambda req: calls.append(req) or httpx.Response(200, content=b"x"),
        {"evil.example.org": ["10.0.0.7"]},
    )
    with pytest.raises(FetchError):
        http.get("https://evil.example.org/x", max_bytes=1000)
    assert calls == []


def test_one_private_address_among_public_ones_refuses_the_name():
    http = http_with(lambda req: httpx.Response(200), {"mixed.example.org": [PUBLIC, "127.0.0.1"]})
    with pytest.raises(FetchError):
        http.get("https://mixed.example.org/x", max_bytes=1000)


def test_request_goes_to_the_checked_address_with_the_original_host_header():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["host"] = str(req.url), req.headers["host"]
        seen["sni"] = req.extensions.get("sni_hostname")
        return httpx.Response(200, content=b"hello")

    assert http_with(handler).get("https://example.org/p?q=1", max_bytes=100) == b"hello"
    assert seen["url"].startswith(f"https://{PUBLIC}/p?q=1")
    assert seen["host"] == "example.org" and seen["sni"] == "example.org"


def test_redirect_to_a_private_address_is_refused():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://127.0.0.1/secret"})

    with pytest.raises(FetchError):
        http_with(handler).get("https://example.org/a", max_bytes=100)


def test_redirect_is_followed_and_rechecked_each_hop():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.headers["host"] == "example.org":
            return httpx.Response(302, headers={"location": "https://cdn.example.org/real.pdf"})
        return httpx.Response(200, content=b"%PDF-1.4 ok")

    assert http_with(handler).get("https://example.org/a", max_bytes=100).startswith(b"%PDF")


def test_redirect_loops_stop():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://example.org/again"})

    with pytest.raises(FetchError, match="redirected too many"):
        http_with(handler).get("https://example.org/a", max_bytes=100)


def test_too_big_by_header_and_by_stream_is_refused():
    big_header = http_with(
        lambda r: httpx.Response(200, headers={"content-length": "5000"}, content=b"x" * 10)
    )
    with pytest.raises(FetchError, match="larger"):
        big_header.get("https://example.org/a", max_bytes=1000)
    streamed = http_with(lambda r: httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(FetchError, match="larger"):
        streamed.get("https://example.org/a", max_bytes=1000)


def test_not_found_is_a_user_caused_error_and_server_errors_are_not():
    with pytest.raises(FetchError) as nf:
        http_with(lambda r: httpx.Response(404)).get("https://example.org/a", max_bytes=10)
    assert nf.value.user_caused
    with pytest.raises(FetchError) as se:
        http_with(lambda r: httpx.Response(503)).get("https://example.org/a", max_bytes=10)
    assert not se.value.user_caused


def test_requests_do_not_carry_the_users_email_or_cookies():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(req.headers)
        return httpx.Response(200, content=b"ok")

    http_with(handler).get("https://example.org/a", max_bytes=10)
    assert "cookie" not in seen and "authorization" not in seen
    assert "@" not in seen["user-agent"]


# --------------------------------------------------------------------------- metadata

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>
<title>Chain-of-Thought Prompting</title><summary> Reasoning
 steps help. </summary><published>2022-01-28T00:00:00Z</published>
<author><name>Jason Wei</name></author><author><name>Xuezhi Wang</name></author></entry></feed>"""

ATOM_EMPTY = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>"""


def test_arxiv_metadata_is_parsed():
    http = http_with(
        lambda r: httpx.Response(200, content=ATOM.encode()),
        {"export.arxiv.org": [PUBLIC]},
    )
    meta = fetch.arxiv_metadata(http, "2201.11903")
    assert meta.title == "Chain-of-Thought Prompting" and meta.year == 2022
    assert meta.authors == ["Jason Wei", "Xuezhi Wang"] and meta.abstract == "Reasoning steps help."
    assert meta.pdf_url == "https://arxiv.org/pdf/2201.11903" and meta.open_access


def test_arxiv_unknown_id_is_a_user_error():
    http = http_with(
        lambda r: httpx.Response(200, content=ATOM_EMPTY.encode()), {"export.arxiv.org": [PUBLIC]}
    )
    with pytest.raises(FetchError) as exc:
        fetch.arxiv_metadata(http, "9999.99999")
    assert exc.value.user_caused


def doi_http(openalex: dict | None, crossref: dict | None) -> SafeHttp:
    def handler(req: httpx.Request) -> httpx.Response:
        host = req.headers["host"]
        body = openalex if host == "api.openalex.org" else crossref
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, content=json.dumps(body).encode())

    return http_with(handler, {"api.openalex.org": [PUBLIC], "api.crossref.org": [PUBLIC]})


OPEN_WORK = {
    "title": "A study",
    "publication_year": 2011,
    "open_access": {"is_oa": True},
    "best_oa_location": {
        "pdf_url": "https://journals.example.org/a.pdf",
        "license": "cc-by",
        "landing_page_url": "https://journals.example.org/a",
    },
    "authorships": [{"author": {"display_name": "A. Writer"}}],
    "abstract_inverted_index": {"Hello": [0], "world": [1]},
}


def test_doi_open_access_via_openalex():
    meta = fetch.doi_metadata(doi_http(OPEN_WORK, None), "10.1/x")
    assert meta.open_access and meta.license == "CC-BY" and meta.abstract == "Hello world"
    assert meta.pdf_url == "https://journals.example.org/a.pdf" and meta.authors == ["A. Writer"]


def test_doi_falls_back_to_crossref_when_openalex_is_unavailable():
    crossref = {
        "message": {
            "title": ["Other"],
            "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
            "link": [{"URL": "https://j.example.org/o.pdf", "content-type": "application/pdf"}],
            "issued": {"date-parts": [[2020]]},
        }
    }
    meta = fetch.doi_metadata(doi_http(None, crossref), "10.1/y")
    assert meta.open_access and meta.year == 2020 and meta.pdf_url.endswith("o.pdf")


def test_paywalled_doi_is_refused_with_the_upload_hint():
    closed = {**OPEN_WORK, "open_access": {"is_oa": False}, "best_oa_location": None}
    with pytest.raises(FetchError) as exc:
        fetch.doi_metadata(doi_http(closed, None), "10.1/z")
    assert exc.value.user_caused and "not open access" in str(exc.value)


def test_unknown_doi_is_a_user_error():
    with pytest.raises(FetchError) as exc:
        fetch.doi_metadata(doi_http(None, None), "10.1/none")
    assert exc.value.user_caused


def test_download_refuses_a_page_that_is_not_a_pdf_and_stores_a_real_one_privately(tmp_path):
    html = http_with(lambda r: httpx.Response(200, content=b"<html>login</html>"))
    with pytest.raises(FetchError, match="did not give us a PDF"):
        fetch.download_pdf(html, "https://example.org/a", tmp_path / "a.pdf", max_bytes=1000)
    assert not (tmp_path / "a.pdf").exists()
    ok = http_with(lambda r: httpx.Response(200, content=b"%PDF-1.4\nbody"))
    size = fetch.download_pdf(ok, "https://example.org/a", tmp_path / "b.pdf", max_bytes=1000)
    assert size == 13 and ((tmp_path / "b.pdf").stat().st_mode & 0o077) == 0
