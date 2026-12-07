"""HTTP fetching with the ads.txt / sellers.json redirect rules (ads.txt 1.1 §3.1), size caps and an SSRF guard."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx

from adstxt_manager import __version__
from adstxt_manager.domains import hostname, is_under, root_domain
from adstxt_manager.models import Fetch
from adstxt_manager.netguard import Resolver, blocked_reason, peer_blocked, system_resolver

DEFAULT_TIMEOUT = 10.0
ADS_TXT_MAX = 5_000_000
SELLERS_MAX = 300_000_000
MAX_REDIRECTS = 10
MAX_SECONDS = 120.0  # for one file, however slowly it arrives (sellers.json files can be large)
DEFAULT_UA = f"adstxt-manager/{__version__} (+https://github.com/mzayeem17/adstxt-manager)"


@dataclass
class Result:
    fetch: Fetch
    body: bytes = b""
    timed_out: bool = False
    unreachable: bool = False
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        s = self.fetch.status
        return self.fetch.error is None and s is not None and 200 <= s < 300


class Fetcher:
    """GETs public files. Inject `client` (e.g. httpx.MockTransport) to test or run the demo."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        clock: Callable[[], float] = time.perf_counter,
        allow_private: bool = False,
        user_agent: str = DEFAULT_UA,
        max_seconds: float = MAX_SECONDS,
        resolve: Resolver | None = None,
    ) -> None:
        self._own = client is None
        self.client = client or httpx.Client(follow_redirects=False)
        self.timeout = timeout
        self.clock = clock
        self.allow_private = allow_private
        self.headers = {"User-Agent": user_agent}
        self.max_seconds = max_seconds
        # Host names are looked up only on the real network: an injected client serves made-up names.
        self._resolve = resolve or (system_resolver if self._own else None)

    def close(self) -> None:
        if self._own:
            self.client.close()

    def get(self, url: str, *, max_bytes: int = ADS_TXT_MAX, accept: str = "text/plain, */*") -> Result:
        """Fetch `url`, following redirects the way the spec allows and recording each hop."""
        start = self.clock()
        began = time.monotonic()
        info = Fetch(url=url)
        origin_root = root_domain(hostname(url))
        outside_hops = 0
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not current.lower().startswith(("http://", "https://")):
                return self._fail(info, start, "Only http(s) URLs can be fetched.")
            if not self.allow_private:
                why = blocked_reason(current, resolve=self._resolve)
                if why:
                    return self._fail(info, start, f"Refused: {why}.")
            try:
                with self.client.stream(
                    "GET", current, headers={**self.headers, "Accept": accept}, timeout=self.timeout
                ) as resp:
                    if not self.allow_private:
                        why = peer_blocked(resp)
                        if why:
                            return self._fail(info, start, f"Refused: {why}.")
                    if resp.status_code in (301, 302, 303, 307, 308) and "location" in resp.headers:
                        nxt = urljoin(current, resp.headers["location"])
                        info.redirects.append(nxt)
                        if outside_hops:
                            return self._fail(
                                info,
                                start,
                                "Redirected again after leaving the root domain "
                                f"({hostname(current)} → {hostname(nxt)}); the spec treats this as an error.",
                                status=resp.status_code,
                            )
                        if not is_under(hostname(nxt), origin_root):
                            outside_hops += 1
                        current = nxt
                        continue
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            return self._fail(
                                info,
                                start,
                                f"Response larger than {max_bytes:,} bytes; stopped reading.",
                                status=resp.status_code,
                            )
                        if time.monotonic() - began > self.max_seconds:
                            res = self._fail(
                                info,
                                start,
                                f"Still sending after {self.max_seconds:g} s; stopped reading.",
                                status=resp.status_code,
                            )
                            res.timed_out = True
                            return res
                        chunks.append(chunk)
                    info.final_url = current
                    info.status = resp.status_code
                    info.content_type = resp.headers.get("content-type")
                    info.last_modified = resp.headers.get("last-modified")
                    info.etag = resp.headers.get("etag")
                    info.bytes = size
                    info.ms = self._ms(start)
                    return Result(info, b"".join(chunks), headers=dict(resp.headers))
            except httpx.TimeoutException:
                res = self._fail(info, start, "Timed out.")
                res.timed_out = True
                return res
            except (httpx.ConnectError, httpx.NetworkError) as exc:
                res = self._fail(info, start, f"Could not connect: {exc or type(exc).__name__}")
                res.unreachable = True
                return res
            except httpx.HTTPError as exc:
                return self._fail(info, start, f"{type(exc).__name__}: {exc}")
        return self._fail(info, start, f"More than {MAX_REDIRECTS} redirects.")

    def get_https_first(self, host: str, path: str, **kw: int | str) -> Result:
        """https://host/path, falling back to http:// only when HTTPS cannot connect (spec §3.1)."""
        res = self.get(f"https://{host}{path}", **kw)  # type: ignore[arg-type]
        if res.unreachable or (res.fetch.error and "SSL" in res.fetch.error):
            plain = self.get(f"http://{host}{path}", **kw)  # type: ignore[arg-type]
            if plain.ok:
                return plain
        return res

    def _fail(self, info: Fetch, start: float, error: str, status: int | None = None) -> Result:
        info.error = error
        info.status = status
        info.ms = self._ms(start)
        return Result(info)

    def _ms(self, start: float) -> float:
        return round((self.clock() - start) * 1000, 1)
