"""Webhook signing, encrypted-at-rest secret envelope, replay checks & pinned-IP SSRF transport."""

import base64
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx

from app.core.errors import ValidationAppError

MAX_WEBHOOK_TIMESTAMP_SKEW_SECONDS = 300
MIN_WEBHOOK_SECRET_LENGTH = 32
MAX_WEBHOOK_HEADER_LENGTH = 256
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,79}$")


@dataclass(frozen=True)
class ResolvedWebhookTarget:
    """Validated outbound webhook target bound to its exact resolved IP addresses."""

    url: str
    scheme: str
    hostname: str
    port: int
    validated_ips: tuple[str, ...]


def generate_webhook_secret() -> str:
    """Generate a cryptographically strong webhook signing secret (256 bits entropy)."""
    return secrets.token_urlsafe(32)


def validate_event_type(event_type: str) -> str:
    cleaned = event_type.strip()
    if not _EVENT_TYPE_RE.match(cleaned):
        raise ValidationAppError(
            "Invalid webhook event_type format.",
            code="invalid_webhook_event_type",
        )
    return cleaned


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
    if (
        len(timestamp) > MAX_WEBHOOK_HEADER_LENGTH
        or len(provided_signature) > MAX_WEBHOOK_HEADER_LENGTH
    ):
        return False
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


def _derive_subkeys(master_key: str) -> tuple[bytes, bytes]:
    raw = master_key.encode("utf-8")
    enc_key = hmac.new(raw, b"webhook-secret-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(raw, b"webhook-secret-mac-v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_secret(plaintext: str, *, master_key: str) -> str:
    """Encrypt-then-MAC authenticated envelope (stdlib only; no plaintext stored)."""
    enc_key, mac_key = _derive_subkeys(master_key)
    nonce = secrets.token_bytes(16)
    pt = plaintext.encode("utf-8")
    ks = _keystream(enc_key, nonce, len(pt))
    ct = bytes(a ^ b for a, b in zip(pt, ks, strict=True))
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return (
        f"v1:{base64.urlsafe_b64encode(nonce).decode()}"
        f":{base64.urlsafe_b64encode(ct).decode()}"
        f":{base64.urlsafe_b64encode(tag).decode()}"
    )


def decrypt_secret(envelope: str, *, master_key: str) -> str:
    """Decrypt and verify an Encrypt-then-MAC secret envelope in constant time."""
    parts = envelope.split(":")
    if len(parts) != 4 or parts[0] != "v1":
        raise ValidationAppError("Invalid encrypted secret envelope.", code="invalid_secret_state")
    nonce = base64.urlsafe_b64decode(parts[1])
    ct = base64.urlsafe_b64decode(parts[2])
    tag = base64.urlsafe_b64decode(parts[3])
    enc_key, mac_key = _derive_subkeys(master_key)
    expected = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, tag):
        raise ValidationAppError("Secret envelope integrity check failed.", code="secret_tampered")
    ks = _keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks, strict=True)).decode("utf-8")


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


def resolve_and_validate_outbound_webhook_url(
    url: str, *, resolve_dns: bool = True
) -> ResolvedWebhookTarget:
    """Validate URL, resolve all A/AAAA records once, and reject any prohibited IP."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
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
    raw_host = (parsed.hostname or "").strip().lower()
    host = raw_host.rstrip(".")
    if not host or host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        raise ValidationAppError(
            "Webhook endpoint host is not permitted.",
            code="ssrf_blocked_webhook_url",
        )
    try:
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValidationAppError(
            "Webhook endpoint port is invalid.", code="invalid_webhook_url"
        ) from exc

    if not (1 <= port <= 65535):
        raise ValidationAppError("Webhook endpoint port is invalid.", code="invalid_webhook_url")

    validated_ips: list[str] = []
    try:
        ip_obj = ipaddress.ip_address(host)
        if _is_prohibited_ip(str(ip_obj)):
            raise ValidationAppError(
                "Webhook endpoint IP address is not permitted.",
                code="ssrf_blocked_webhook_url",
            )
        validated_ips.append(str(ip_obj))
    except ValueError:
        if resolve_dns:
            try:
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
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
                if addr not in validated_ips:
                    validated_ips.append(addr)

    return ResolvedWebhookTarget(
        url=cleaned,
        scheme=parsed.scheme,
        hostname=host,
        port=port,
        validated_ips=tuple(validated_ips),
    )


def validate_outbound_webhook_url(url: str, *, resolve_dns: bool = True) -> str:
    """Backward-compatible helper returning the validated URL string."""
    return resolve_and_validate_outbound_webhook_url(url, resolve_dns=resolve_dns).url


class PinnedIPNetworkBackend(httpcore.NetworkBackend):
    """Connects directly to a pre-validated IP while preserving original host for TLS SNI."""

    def __init__(
        self,
        target: ResolvedWebhookTarget,
        inner: httpcore.NetworkBackend | None = None,
    ) -> None:
        self._target = target
        self._inner = inner or httpcore.SyncBackend()
        self.connected_ips: list[str] = []

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        if not self._target.validated_ips:
            raise ValidationAppError(
                "No validated IP addresses available for pinned connection.",
                code="ssrf_blocked_webhook_url",
            )
        pinned_ip = self._target.validated_ips[0]
        if _is_prohibited_ip(pinned_ip):
            raise ValidationAppError(
                "Pinned IP address is not permitted.",
                code="ssrf_blocked_webhook_url",
            )
        self.connected_ips.append(pinned_ip)
        return self._inner.connect_tcp(
            pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        raise ValidationAppError("Unix sockets are prohibited.", code="ssrf_blocked_webhook_url")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def create_pinned_http_client(
    target: ResolvedWebhookTarget,
    *,
    timeout: float = 5.0,
) -> tuple[httpx.Client, PinnedIPNetworkBackend]:
    """Build an HTTPX client pinned to validated IP(s) with redirects and proxies disabled."""
    backend = PinnedIPNetworkBackend(target)
    pool = httpcore.ConnectionPool(network_backend=backend, retries=0)
    transport = httpx.HTTPTransport()
    transport._pool = pool  # noqa: SLF001 - httpcore pinned backend injection
    client = httpx.Client(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )
    return client, backend
