"""Polite HTTP fetching: real User-Agent, per-host rate limit, ETag /
If-Modified-Since revalidation, and robots.txt awareness.

Everything that touches the network goes through :class:`Fetcher` so politeness
lives in one place and tests can swap in a fetcher with the rate limit disabled.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib import robotparser
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from requests.structures import CaseInsensitiveDict

from . import __version__

__all__ = ["Fetcher", "FetchResult", "FetchError"]

USER_AGENT = (
    f"reader-engine/{__version__} "
    "(+https://github.com/kaan-sirin/reader-engine)"
)


class FetchError(Exception):
    """Network/HTTP failure that callers should record rather than crash on."""


@dataclass
class FetchResult:
    url: str
    status_code: int
    content: bytes
    headers: dict
    from_cache: bool = False  # True when the server answered 304 Not Modified

    @property
    def not_modified(self) -> bool:
        return self.status_code == 304

    @property
    def text(self) -> str:
        # Let requests' encoding detection run via a throwaway Response.
        resp = requests.Response()
        resp._content = self.content
        resp.headers.update(self.headers)
        resp.encoding = resp.apparent_encoding or "utf-8"
        return resp.text

    @property
    def etag(self) -> str | None:
        return self.headers.get("ETag")

    @property
    def last_modified(self) -> str | None:
        return self.headers.get("Last-Modified")


def _host_key(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


class Fetcher:
    def __init__(
        self,
        *,
        min_interval: float = 1.0,
        timeout: float = 20.0,
        user_agent: str = USER_AGENT,
        respect_robots: bool = True,
        max_bytes: int = 25 * 1024 * 1024,
    ):
        self.min_interval = min_interval
        self.timeout = timeout
        self.user_agent = user_agent
        self.respect_robots = respect_robots
        self.max_bytes = max_bytes
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, robotparser.RobotFileParser | None] = {}
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent

    # -- rate limiting -----------------------------------------------------

    def _throttle(self, url: str) -> None:
        if self.min_interval <= 0:
            return
        host = _host_key(url)
        last = self._last_request.get(host)
        if last is not None:
            wait = self.min_interval - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        self._last_request[host] = time.monotonic()

    # -- robots ------------------------------------------------------------

    def _robots_for(self, url: str) -> robotparser.RobotFileParser | None:
        host = _host_key(url)
        if host in self._robots:
            return self._robots[host]
        parts = urlsplit(url)
        robots_url = urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))
        rp = robotparser.RobotFileParser()
        try:
            self._throttle(robots_url)
            resp = self.session.get(robots_url, timeout=self.timeout)
            if resp.status_code >= 400:
                # Missing/forbidden robots.txt is conventionally "allow all".
                rp = None
            else:
                rp.parse(resp.text.splitlines())
        except requests.RequestException:
            rp = None
        self._robots[host] = rp
        return rp

    def allowed(self, url: str) -> bool:
        """Whether robots.txt permits us to fetch ``url`` (True if unenforced)."""
        if not self.respect_robots:
            return True
        rp = self._robots_for(url)
        if rp is None:
            return True
        return rp.can_fetch(self.user_agent, url)

    # -- fetching ----------------------------------------------------------

    def get(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        check_robots: bool = False,
    ) -> FetchResult:
        if check_robots and not self.allowed(url):
            raise FetchError(f"blocked by robots.txt: {url}")
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        self._throttle(url)
        try:
            resp = self.session.get(
                url, headers=headers, timeout=self.timeout, stream=True
            )
        except requests.RequestException as exc:
            raise FetchError(f"request failed for {url}: {exc}") from exc

        # Keep requests' CaseInsensitiveDict so ETag/Last-Modified/Content-Type
        # lookups work regardless of the casing the origin sends (HTTP/2
        # lowercases header names).
        resp_headers = CaseInsensitiveDict(resp.headers)
        try:
            if resp.status_code == 304:
                return FetchResult(url, 304, b"", resp_headers, from_cache=True)
            if resp.status_code >= 400:
                raise FetchError(f"HTTP {resp.status_code} for {url}")
            content = b""
            for chunk in resp.iter_content(64 * 1024):
                content += chunk
                if len(content) > self.max_bytes:
                    raise FetchError(f"response exceeds {self.max_bytes} bytes: {url}")
        finally:
            resp.close()
        return FetchResult(
            url=resp.url or url,
            status_code=resp.status_code,
            content=content,
            headers=resp_headers,
        )

    @staticmethod
    def resolve(base: str, ref: str) -> str:
        return urljoin(base, ref)
