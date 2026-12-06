import httpx
import pytest

from adstxt_manager.fetch import Fetcher, _internal_host
from tests.conftest import TEXT, make_client

BODY = (200, TEXT, "ssp.example, 1, DIRECT\n")


def fetcher(routes: dict, **kw: object) -> Fetcher:  # type: ignore[type-arg]
    return Fetcher(make_client(routes), clock=lambda: 0.0, **kw)  # type: ignore[arg-type]


def test_plain_ok() -> None:
    res = fetcher({"https://a.example/ads.txt": BODY}).get("https://a.example/ads.txt")
    assert res.ok
    assert res.body.startswith(b"ssp.example")
    assert res.fetch.final_url == "https://a.example/ads.txt"
    assert res.fetch.content_type == TEXT


# Redirect rules, ads.txt 1.1 §3.1: any number inside the root domain, one hop outside it.
def test_redirect_within_root_any_number() -> None:
    routes = {
        "https://a.example/ads.txt": (301, "https://www.a.example/ads.txt"),
        "https://www.a.example/ads.txt": (302, "https://cdn.a.example/ads.txt"),
        "https://cdn.a.example/ads.txt": BODY,
    }
    res = fetcher(routes).get("https://a.example/ads.txt")
    assert res.ok
    assert res.fetch.redirects == ["https://www.a.example/ads.txt", "https://cdn.a.example/ads.txt"]


def test_one_hop_outside_allowed() -> None:
    routes = {"https://a.example/ads.txt": (301, "https://host.other/a.txt"), "https://host.other/a.txt": BODY}
    assert fetcher(routes).get("https://a.example/ads.txt").ok


def test_second_hop_outside_refused() -> None:
    routes = {
        "https://a.example/ads.txt": (301, "https://host.other/a.txt"),
        "https://host.other/a.txt": (301, "https://host.other/b.txt"),
        "https://host.other/b.txt": BODY,
    }
    res = fetcher(routes).get("https://a.example/ads.txt")
    assert not res.ok
    assert "leaving the root domain" in (res.fetch.error or "")


def test_relative_redirect() -> None:
    routes = {"https://a.example/ads.txt": (301, "/files/ads.txt"), "https://a.example/files/ads.txt": BODY}
    assert fetcher(routes).get("https://a.example/ads.txt").ok


def test_redirect_loop() -> None:
    routes = {"https://a.example/x": (301, "https://a.example/y"), "https://a.example/y": (301, "https://a.example/x")}
    res = fetcher(routes).get("https://a.example/x")
    assert "redirects" in (res.fetch.error or "")


def test_size_cap() -> None:
    res = fetcher({"https://a.example/ads.txt": (200, TEXT, "x" * 2000)}).get(
        "https://a.example/ads.txt", max_bytes=100
    )
    assert not res.ok
    assert "larger than" in (res.fetch.error or "")


def test_timeout_and_unreachable() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    res = fetcher({"https://a.example/ads.txt": slow}).get("https://a.example/ads.txt")
    assert res.timed_out
    res = fetcher({"https://a.example/ads.txt": None}).get("https://a.example/ads.txt")
    assert res.unreachable


def test_other_http_error() -> None:
    def bad(request: httpx.Request) -> httpx.Response:
        raise httpx.DecodingError("broken")

    res = fetcher({"https://a.example/ads.txt": bad}).get("https://a.example/ads.txt")
    assert "DecodingError" in (res.fetch.error or "")


def test_non_http_scheme_refused() -> None:
    assert "http(s)" in (fetcher({}).get("ftp://a.example/ads.txt").fetch.error or "")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/x",
        "http://127.0.0.1/x",
        "http://10.0.0.1/x",
        "http://169.254.169.254/x",
        "http://[::1]/x",
        "http://api.localhost/x",
        "http://0.0.0.0/x",
    ],
)
def test_ssrf_guard(url: str) -> None:
    assert _internal_host(url)
    assert "Refused" in (fetcher({}).get(url).fetch.error or "")


def test_ssrf_guard_allows_public_and_override() -> None:
    assert not _internal_host("https://example.com/x")
    assert not _internal_host("https://93.184.216.34/x")
    f = fetcher({"http://127.0.0.1/ads.txt": BODY}, allow_private=True)
    assert f.get("http://127.0.0.1/ads.txt").ok


def test_redirect_to_internal_refused() -> None:
    routes = {"https://a.example/ads.txt": (302, "http://169.254.169.254/latest")}
    assert "Refused" in (fetcher(routes).get("https://a.example/ads.txt").fetch.error or "")


def test_https_first_fallback() -> None:
    f = fetcher({"https://a.example/ads.txt": None, "http://a.example/ads.txt": BODY})
    res = f.get_https_first("a.example", "/ads.txt")
    assert res.ok
    assert res.fetch.url.startswith("http://")


def test_https_first_no_fallback_on_404() -> None:
    f = fetcher({"https://a.example/ads.txt": (404, TEXT, "nope"), "http://a.example/ads.txt": BODY})
    res = f.get_https_first("a.example", "/ads.txt")
    assert res.fetch.status == 404


def test_close_only_owned_client() -> None:
    client = make_client({})
    Fetcher(client).close()
    assert not client.is_closed
    own = Fetcher()
    own.close()
    assert own.client.is_closed
