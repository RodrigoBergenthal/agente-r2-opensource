"""SSRF protection and pure-stdlib HTML-to-Markdown conversion for web_research."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

DnsResolver = Callable[[str, int], list[str]]

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")
_SKIP_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "svg",
        "iframe",
        "nav",
        "footer",
        "header",
        "aside",
        "form",
    }
)
_BLOCK_TAGS = frozenset({"h1", "h2", "h3", "h4", "p", "li", "pre", "blockquote"})


class SSRFBlockedError(ValueError):
    """Raised when a URL targets a non-public, local, or disallowed resource."""


def default_dns_resolver(host: str, port: int) -> list[str]:
    """Resolve *host* via ``socket.getaddrinfo`` and return unique IP strings."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    seen: set[str] = set()
    for _family, _type, _proto, _canon, sockaddr in infos:
        ip = str(sockaddr[0])
        if "%" in ip:
            ip = ip.split("%", 1)[0]
        if ip not in seen:
            seen.add(ip)
            ips.append(ip)
    return ips


def _is_blocked_addr(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def is_blocked_ip(ip_str: str) -> bool:
    """Return True if *ip_str* is private, loopback, link-local, multicast, reserved, unspecified, or invalid."""
    cleaned = (ip_str or "").strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return True

    if _is_blocked_addr(addr):
        return True
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return _is_blocked_addr(addr.ipv4_mapped)
    return False


def validate_public_url(
    url: str,
    *,
    dns_resolver: DnsResolver | None = None,
) -> str:
    """Validate that *url* is an http(s) URL resolving exclusively to public IPs.

    Raises ``SSRFBlockedError`` on disallowed schemes, local hostnames,
    private/loopback/link-local IP literals, or DNS answers containing any
    non-public IP.
    """
    target = (url or "").strip()
    if not target:
        raise SSRFBlockedError("URL must not be empty")

    parsed = urlparse(target)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SSRFBlockedError(f"Disallowed URL scheme: {parsed.scheme!r}")

    if not parsed.netloc or not parsed.hostname:
        raise SSRFBlockedError("URL must include a valid host")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError(f"Invalid URL port: {exc}") from exc
    if port is None:
        port = 443 if scheme == "https" else 80

    host = parsed.hostname.rstrip(".").lower()
    if not host:
        raise SSRFBlockedError("URL hostname is empty")

    if host == "localhost" or any(host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES):
        raise SSRFBlockedError(f"Blocked local/internal hostname: {host!r}")

    # Check IP literal directly (strip IPv6 zone ID if present).
    ip_candidate = host.split("%", 1)[0]
    is_ip_literal = False
    try:
        ipaddress.ip_address(ip_candidate)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        if is_blocked_ip(ip_candidate):
            raise SSRFBlockedError(f"Blocked non-public IP address: {host}")
        return target

    resolver = dns_resolver or default_dns_resolver
    try:
        ips = resolver(host, port)
    except SSRFBlockedError:
        raise
    except Exception as exc:
        raise SSRFBlockedError(f"DNS resolution failed for {host!r}: {exc}") from exc

    if not ips:
        raise SSRFBlockedError(f"DNS resolution returned no addresses for {host!r}")

    for ip in ips:
        if is_blocked_ip(ip):
            raise SSRFBlockedError(
                f"Host {host!r} resolved to blocked IP address: {ip}"
            )

    return target


class _MarkdownHTMLParser(HTMLParser):
    """Lightweight stdlib HTML-to-Markdown extractor."""

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._block_stack: list[tuple[str, list[str]]] = []
        self._link_stack: list[tuple[str, list[str]]] = []
        self._loose_parts: list[str] = []
        self.lines: list[str] = []

    def _flush_loose(self) -> None:
        if not self._loose_parts:
            return
        text = " ".join("".join(self._loose_parts).split())
        self._loose_parts.clear()
        if len(text) >= 2:
            self.lines.append(text)
            self.lines.append("")

    def _resolve_href(self, href: str) -> str:
        raw = (href or "").strip()
        if not raw:
            return ""
        if self._base_url:
            return urljoin(self._base_url, raw)
        return raw

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if name == "title":
            self._in_title = True
            return

        if name == "a":
            href = ""
            for k, v in attrs:
                if k.lower() == "href" and v:
                    href = v
                    break
            self._link_stack.append((href, []))
            return

        if name in _BLOCK_TAGS:
            self._flush_loose()
            self._block_stack.append((name, []))
            return

        if name in ("br", "div", "section", "article", "main", "tr"):
            if self._block_stack and name == "br":
                self._block_stack[-1][1].append("\n")
            else:
                self._flush_loose()

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in _SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return

        if name == "title":
            self._in_title = False
            return

        if name == "a" and self._link_stack:
            href, parts = self._link_stack.pop()
            label = " ".join("".join(parts).split())
            resolved = self._resolve_href(href)
            if label and resolved.startswith(("http://", "https://")):
                rendered = f"[{label}]({resolved})"
            else:
                rendered = label
            if rendered:
                if self._link_stack:
                    self._link_stack[-1][1].append(rendered)
                elif self._block_stack:
                    self._block_stack[-1][1].append(f" {rendered} ")
                else:
                    self._flush_loose()
                    self.lines.append(rendered)
                    self.lines.append("")
            return

        if name in _BLOCK_TAGS and self._block_stack:
            # Pop matching block (tolerating slightly malformed HTML).
            idx = -1
            for i in range(len(self._block_stack) - 1, -1, -1):
                if self._block_stack[i][0] == name:
                    idx = i
                    break
            if idx != -1:
                block_name, parts = self._block_stack.pop(idx)
                self._emit_block(block_name, parts)
            return

        if name in ("div", "section", "article", "main", "tr"):
            self._flush_loose()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._link_stack:
            self._link_stack[-1][1].append(data)
            return
        if self._block_stack:
            self._block_stack[-1][1].append(data)
            return
        self._loose_parts.append(data)

    def _emit_block(self, name: str, parts: list[str]) -> None:
        raw = "".join(parts)
        if name == "pre":
            text = raw.strip()
            if not text:
                return
            self.lines.append(f"```\n{text}\n```")
            self.lines.append("")
            return

        text = " ".join(raw.split())
        if len(text) < 2:
            return

        if name == "h1":
            self.lines.append(f"# {text}")
        elif name == "h2":
            self.lines.append(f"## {text}")
        elif name == "h3":
            self.lines.append(f"### {text}")
        elif name == "h4":
            self.lines.append(f"#### {text}")
        elif name == "li":
            self.lines.append(f"- {text}")
        elif name == "blockquote":
            self.lines.append(f"> {text}")
        else:
            self.lines.append(text)
        self.lines.append("")

    def finalize(self) -> list[str]:
        self._flush_loose()
        while self._block_stack:
            block_name, parts = self._block_stack.pop(0)
            self._emit_block(block_name, parts)

        result: list[str] = []
        title = " ".join("".join(self._title_parts).split())
        if title:
            result.append(f"# {title}")
            result.append("")
        result.extend(self.lines)
        return result


def html_to_markdown(
    html: str,
    base_url: str = "",
    max_chars: int = 12_000,
) -> str:
    """Convert HTML to clean Markdown using only the Python standard library."""
    parser = _MarkdownHTMLParser(base_url=base_url)
    parser.feed(html or "")
    parser.close()
    raw_lines = parser.finalize()

    out: list[str] = []
    prev: str | None = None
    for line in raw_lines:
        if line == prev:
            continue
        out.append(line)
        prev = line

    md = "\n".join(out).strip()
    if not md:
        return "(page had no readable text)"

    if max_chars > 0 and len(md) > max_chars:
        suffix = "\n\n…(truncated)"
        if max_chars > len(suffix):
            md = md[: max_chars - len(suffix)].rstrip() + suffix
        else:
            md = md[:max_chars]
    return md
