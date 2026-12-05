"""Use forwarded client info only when the request really came through our proxy.

Caddy forwards the visitor's address in X-Forwarded-For and the original scheme in
X-Forwarded-Proto. Anyone who can reach the published port directly could send those
same headers, so they are honoured only when the TCP peer is in FORWARDED_ALLOW_IPS
(e.g. the Caddy host). Otherwise the request is attributed to its real peer address
and the headers are ignored.

FORWARDED_ALLOW_IPS should list every proxy in the chain (Caddy and cloudflared): the
X-Forwarded-For chain is walked from the right, skipping those, to find the visitor.
"""

from __future__ import annotations

import ipaddress
import logging

log = logging.getLogger("printrequest.proxy")

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_trusted(raw: str) -> list[Network] | None:
    """'*' -> None (trust everyone); otherwise a list of networks. Bad entries are skipped with a warning."""
    entries = [e.strip() for e in raw.split(",") if e.strip()]
    if not entries or "*" in entries:
        return None
    nets: list[Network] = []
    for e in entries:
        try:
            nets.append(ipaddress.ip_network(e, strict=False))
        except ValueError:
            log.warning("Ignoring invalid FORWARDED_ALLOW_IPS entry %r", e)
    return nets


def _valid_ip(value: str) -> str | None:
    value = value.strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


class TrustedProxyMiddleware:
    def __init__(self, app, trusted: str) -> None:
        self.app = app
        self.trusted = parse_trusted(trusted)

    def is_trusted(self, peer: str) -> bool:
        if self.trusted is None:
            return True
        try:
            addr = ipaddress.ip_address(peer)
        except ValueError:
            return False
        return any(addr in net for net in self.trusted)

    def client_from_chain(self, forwarded_for: str) -> str | None:
        """Walk X-Forwarded-For right to left, skipping our own proxies; the first other
        address is the visitor. E.g. Caddy (trusting cloudflared) sends "<visitor>, <cloudflared IP>"."""
        hops = [h.strip() for h in forwarded_for.split(",") if h.strip()]
        for hop in reversed(hops):
            ip = _valid_ip(hop)
            if ip is None:
                return None  # malformed chain: don't guess
            if not self.is_trusted(ip):
                return ip
        return _valid_ip(hops[0]) if hops else None  # every hop is a proxy: take the leftmost

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and scope.get("client"):
            peer = scope["client"][0]
            if self.is_trusted(peer):
                headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
                # X-Forwarded-For is rebuilt by the proxy itself (Caddy discards it from untrusted
                # clients), so it is authoritative. CF-Connecting-IP is passed through unchecked by
                # Caddy, so it is only a fallback for proxies that don't set X-Forwarded-For.
                forwarded = headers.get("x-forwarded-for", "")
                client = (self.client_from_chain(forwarded) if forwarded.strip()
                          else _valid_ip(headers.get("cf-connecting-ip", "")))
                if client:
                    scope = {**scope, "client": (client, 0)}
                proto = headers.get("x-forwarded-proto", "").strip().lower()
                if proto in ("http", "https"):
                    scope = {**scope, "scheme": proto if scope["type"] == "http" else ("wss" if proto == "https" else "ws")}
        await self.app(scope, receive, send)
