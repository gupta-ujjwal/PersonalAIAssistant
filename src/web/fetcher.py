import asyncio
import ipaddress
import logging
import re
import socket
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from duckduckgo_search import DDGS

logger = logging.getLogger(__name__)

MAX_CONTENT_CHARS = 4000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MB
REQUEST_TIMEOUT = 15


def _is_private_ip(ip_str: str) -> bool:
    """Return True if the IP address is private, loopback, or link-local."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return True  # reject unparseable addresses
    return addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved


def _validate_url(url: str) -> str | None:
    """Validate a URL for SSRF safety. Returns an error string or None if OK."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return f"Blocked scheme: {parsed.scheme}"

    hostname = parsed.hostname
    if not hostname:
        return "No hostname in URL"

    # Resolve DNS and check all IPs
    try:
        infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        return f"DNS resolution failed for {hostname}"

    for info in infos:
        ip_str = info[4][0]
        if _is_private_ip(ip_str):
            return f"Blocked: {hostname} resolves to private/internal IP"

    return None


class WebFetcher:
    """Web search and URL content extraction."""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT,
            follow_redirects=True,
            max_redirects=5,
            headers={"User-Agent": "Mozilla/5.0 (compatible; TelegramAssistantBot/1.0)"},
            event_hooks={"response": [self._check_redirect_target]},
        )

    @staticmethod
    async def _check_redirect_target(response: httpx.Response) -> None:
        """Event hook: validate each redirect destination against SSRF rules."""
        if response.is_redirect:
            location = response.headers.get("location", "")
            if location:
                err = _validate_url(location)
                if err:
                    raise httpx.RequestError(f"SSRF blocked redirect: {err}")

    async def close(self) -> None:
        await self._http.aclose()

    async def search(self, query: str, max_results: int = 5) -> list[dict]:
        """Search the web using DuckDuckGo. Returns list of {title, url, snippet}."""
        try:
            results = await asyncio.to_thread(
                lambda: DDGS().text(query, max_results=max_results)
            )
            return [
                {"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")}
                for r in results
            ]
        except Exception:
            logger.exception("Web search failed for query: %s", query)
            return []

    async def fetch_url(self, url: str) -> dict:
        """Fetch a URL and extract readable text content."""
        # SSRF: validate URL before fetching
        err = await asyncio.to_thread(_validate_url, url)
        if err:
            return {"error": err, "url": url}

        try:
            resp = await self._http.get(url)
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            return {"error": f"HTTP {e.response.status_code}", "url": url}
        except httpx.RequestError as e:
            return {"error": str(e), "url": url}

        # Limit response size to prevent memory abuse
        content_length = resp.headers.get("content-length")
        if content_length and int(content_length) > MAX_RESPONSE_BYTES:
            return {"error": "Response too large", "url": url}
        body = resp.text[:MAX_RESPONSE_BYTES]

        content_type = resp.headers.get("content-type", "")
        if "text/html" not in content_type and "application/xhtml" not in content_type:
            return {"error": f"Unsupported content type: {content_type}", "url": url}

        soup = BeautifulSoup(body, "html.parser")

        # Remove non-content elements
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "iframe", "noscript"]):
            tag.decompose()

        title = soup.title.string.strip() if soup.title and soup.title.string else ""
        text = soup.get_text(separator="\n", strip=True)
        # Collapse blank lines
        text = re.sub(r"\n{3,}", "\n\n", text)

        if len(text) > MAX_CONTENT_CHARS:
            text = text[:MAX_CONTENT_CHARS] + "\n\n[Content truncated]"

        return {"url": url, "title": title, "content": text}
