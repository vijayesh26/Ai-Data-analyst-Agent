"""Trusted-proxy-aware client IP resolution."""

from __future__ import annotations

import ipaddress

from fastapi import Request

from app.config import get_settings


def _is_trusted_proxy(ip_str: str, networks) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def resolve_client_ip(request: Request) -> str:
    """Return real client IP, trusting X-Forwarded-For ONLY from configured proxies.

    Walks X-Forwarded-For from right to left, skipping trusted proxy hops so a client
    cannot spoof an arbitrary IP on the left side of the header.
    """
    peer_ip = request.client.host if request.client and request.client.host else "unknown"
    settings = get_settings()
    trusted_nets = settings.trusted_proxy_networks

    if not trusted_nets or not _is_trusted_proxy(peer_ip, trusted_nets):
        return peer_ip

    xff = request.headers.get("x-forwarded-for", "")
    if not xff:
        return peer_ip

    hops = [h.strip() for h in xff.split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop, trusted_nets):
            try:
                # Validate IP syntax before accepting header value
                return str(ipaddress.ip_address(hop))
            except ValueError:
                return peer_ip
    return hops[0] if hops else peer_ip
