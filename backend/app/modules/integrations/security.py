"""Webhook signing, timestamp replay validation, and SSRF URL enforcement."""

import hashlib
import hmac
import ipaddress
import socket
import time
from urllib.parse import urlparse

from app.core.errors import ValidationAppError

MAX_WEBHOOK_TIMESTAMP_SKEW_SECONDS = 300


def compute_webhook_signature(*, secret: str, timestamp: str, body: bytes) -> str:
    """Compute HMAC-SHA256 signature over ``<timestamp>.<body>``."""
    mac = hmac.new(secret.encode("utf-8"), digestmod=hashlib.sha256)
    mac.update(timestamp.encode("utf-8"))
    mac.update(b".")
    mac.update(body)
    return f"sha256={mac.hexdigest()}"


def verify_webhook_signature(
    *,
    secret: str,
    timestamp: str,
    body: bytes,
    provided_signature: str,
    max_skew_seconds: int = MAX_WEBHOOK_TIMESTAMP_SKEW_SECONDS,
    now_epoch: float | None = None,
) -> bool:
    """Verify webhook HMAC-SHA256 signature and timestamp freshness in constant time."""
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    now = now_epoch if now_epoch is not None else time.time()
    if abs(now - ts) > max_skew_seconds:
        return False
    expected = compute_webhook_signature(secret=secret, timestamp=timestamp, body=body)
    return hmac.compare_digest(expected, provided_signature.strip())


def mask_secret_hint(secret: str) -> str:
    """Return a non-sensitive short suffix hint for UI display."""
    cleaned = secret.strip()
    if len(cleaned) <= 4:
        return "****"
    return f"****{cleaned[-4:]}"


def digest_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _is_prohibited_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_outbound_webhook_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate configurable outbound webhook destination against SSRF."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"https", "http"}:
        raise ValidationAppError(
            "Webhook endpoint must use https:// or http://.",
            code="invalid_webhook_url",
        )
    if parsed.username or parsed.password:
        raise ValidationAppError(
            "Webhook endpoint must not embed credentials.",
            code="invalid_webhook_url",
        )
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        raise ValidationAppError(
            "Webhook endpoint host is not permitted.",
            code="ssrf_blocked_webhook_url",
        )
    try:
        if _is_prohibited_ip(host):
            raise ValidationAppError(
                "Webhook endpoint IP address is not permitted.",
                code="ssrf_blocked_webhook_url",
            )
    except ValueError:
        if resolve_dns:
            try:
                infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            except socket.gaierror as exc:
                raise ValidationAppError(
                    "Webhook endpoint hostname could not be resolved.",
                    code="ssrf_dns_resolution_failed",
                ) from exc
            if not infos:
                raise ValidationAppError(
                    "Webhook endpoint hostname resolved to no addresses.",
                    code="ssrf_dns_resolution_failed",
                ) from None
            for info in infos:
                addr = str(info[4][0])
                if _is_prohibited_ip(addr):
                    raise ValidationAppError(
                        "Webhook endpoint resolves to a prohibited internal address.",
                        code="ssrf_blocked_webhook_url",
                    ) from None
    return url.strip()
