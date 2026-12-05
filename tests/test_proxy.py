"""Proxy trust, modelled on a typical chain: Cloudflare -> cloudflared connector
-> Caddy (`trusted_proxies static <cloudflared>`) -> the app's published port."""

import asyncio

import pytest

from app.proxy import TrustedProxyMiddleware, parse_trusted

CADDY = "192.168.10.2"
CLOUDFLARED = "192.168.10.3"
TRUSTED = f"{CADDY},{CLOUDFLARED}"
VISITOR = "203.0.113.7"


def resolve(trusted: str, peer: str, headers: dict[str, str]) -> tuple[str, str]:
    """Run the middleware on a fake request; return the (client ip, scheme) the app would see."""
    seen = {}

    async def app(scope, receive, send):
        seen["client"], seen["scheme"] = scope["client"][0], scope["scheme"]

    scope = {"type": "http", "scheme": "http", "client": (peer, 51234),
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
    asyncio.run(TrustedProxyMiddleware(app, trusted)(scope, None, None))
    return seen["client"], seen["scheme"]


def test_parse_trusted():
    assert parse_trusted("*") is None
    assert parse_trusted("") is None
    nets = parse_trusted("192.168.10.2, 10.0.0.0/8, not-an-ip")
    assert [str(n) for n in nets] == ["192.168.10.2/32", "10.0.0.0/8"]


def test_visitor_through_the_tunnel():
    """What Caddy actually sends for a tunnel request: the visitor, then cloudflared appended."""
    headers = {"X-Forwarded-For": f"{VISITOR}, {CLOUDFLARED}", "CF-Connecting-IP": VISITOR,
               "X-Forwarded-Proto": "https"}
    assert resolve(TRUSTED, CADDY, headers) == (VISITOR, "https")


def test_visitor_spoofing_xff_at_cloudflare_is_ignored():
    """A visitor's own fake X-Forwarded-For sits left of the real address and is skipped."""
    headers = {"X-Forwarded-For": f"6.6.6.6, {VISITOR}, {CLOUDFLARED}"}
    assert resolve(TRUSTED, CADDY, headers)[0] == VISITOR


def test_lan_device_via_caddy_cannot_spoof_cf_header():
    """A LAN device talking to Caddy directly: Caddy resets X-Forwarded-For to the device's
    address but passes CF-Connecting-IP through. The app must use the former."""
    headers = {"X-Forwarded-For": "192.168.10.50", "CF-Connecting-IP": "198.51.100.99"}
    assert resolve(TRUSTED, CADDY, headers)[0] == "192.168.10.50"


def test_cf_header_fallback_without_xff():
    assert resolve(TRUSTED, CADDY, {"CF-Connecting-IP": VISITOR})[0] == VISITOR


@pytest.mark.parametrize("peer", ["192.168.10.50", "192.168.10.20", "10.0.0.38"])
def test_headers_ignored_from_anyone_else(peer):
    """A LAN device hitting the published port directly can't pretend to be someone else."""
    headers = {"CF-Connecting-IP": VISITOR, "X-Forwarded-For": "1.2.3.4", "X-Forwarded-Proto": "https"}
    assert resolve(TRUSTED, peer, headers) == (peer, "http")


def test_only_caddy_trusted_still_works_with_cf_fallback_order():
    # If cloudflared isn't listed, the chain stops at it (a proxy address, not the visitor);
    # documented setting lists both, but this must not crash or pick the left-spoofable hop.
    headers = {"X-Forwarded-For": f"6.6.6.6, {VISITOR}, {CLOUDFLARED}"}
    assert resolve(CADDY, CADDY, headers)[0] == CLOUDFLARED


def test_cidr_trust():
    headers = {"X-Forwarded-For": f"{VISITOR}, {CLOUDFLARED}"}
    assert resolve("192.168.10.0/24", CADDY, headers)[0] == VISITOR


def test_garbage_header_values_ignored():
    assert resolve(TRUSTED, CADDY, {"X-Forwarded-For": "<script>", "X-Forwarded-Proto": "gopher"}) == (CADDY, "http")
    assert resolve(TRUSTED, CADDY, {"CF-Connecting-IP": "not-an-ip"}) == (CADDY, "http")


def test_wildcard_trusts_everyone():
    assert resolve("*", "192.168.10.50", {"CF-Connecting-IP": VISITOR})[0] == VISITOR


def test_rate_limit_cannot_be_dodged_by_rotating_headers():
    """Rotating fake headers maps to one IP, whether the attacker hits the port or goes via Caddy."""
    from app.security import RateLimiter

    limiter = RateLimiter(max_attempts=6, window_seconds=60)
    for i in range(3):
        fake = {"CF-Connecting-IP": f"198.51.100.{i}"}
        limiter.hit(resolve(TRUSTED, "192.168.10.50", fake)[0])                                  # direct to the port
        limiter.hit(resolve(TRUSTED, CADDY, {**fake, "X-Forwarded-For": "192.168.10.50"})[0])    # via Caddy
    assert limiter.is_blocked("192.168.10.50")


def test_distinct_tunnel_visitors_are_not_lumped_together():
    """Regression guard: taking the rightmost XFF hop would make everyone look like cloudflared."""
    a = resolve(TRUSTED, CADDY, {"X-Forwarded-For": f"203.0.113.1, {CLOUDFLARED}"})[0]
    b = resolve(TRUSTED, CADDY, {"X-Forwarded-For": f"203.0.113.2, {CLOUDFLARED}"})[0]
    assert (a, b) == ("203.0.113.1", "203.0.113.2")
