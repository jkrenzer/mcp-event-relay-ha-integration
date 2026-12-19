"""Strict pinned-address HTTP transport for the Relay ingress."""
from __future__ import annotations

import base64
from contextlib import ExitStack
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import hmac
from ipaddress import ip_address, ip_network
from queue import Empty, Queue
import re
import socket
import ssl
from threading import Lock, Thread, Timer
from time import monotonic, time
from urllib.parse import urlsplit

from .const import MAX_BODY

_LOCAL_HOST = re.compile(r"(?:local|core|[0-9a-f]{8})-event-relay\Z", re.ASCII)
_DNS_NAME = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*\Z",
    re.ASCII,
)
_HA_NETWORK = ip_network("172.30.32.0/23")
_LOCAL_V4 = tuple(ip_network(value) for value in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_LOCAL_V6 = ip_network("fc00::/7")
PUBLIC_HTTPS = "public_https"
PRIVATE_HTTPS = "private_https"
PRIVATE_DOCKER_HTTP = "private_docker_http"
TARGET_PROFILES = (PUBLIC_HTTPS, PRIVATE_HTTPS, PRIVATE_DOCKER_HTTP)
_METADATA_IPS = frozenset(map(ip_address, ("fd00:ec2::254", "fd20:ce::254")))

_DNS_DIAGNOSTICS = {
    "public_private": "Public HTTPS resolved to a private address. For an intended LAN Relay, reconfigure Private HTTPS with its exact private IP.",
    "private_mismatch": "DNS did not resolve exclusively to the configured private IP. Check DNS or reconfigure the pin; for Docker, reserve a static IP.",
    "supervisor_scope": "The Supervisor Relay hostname did not resolve inside its app network. Check discovery and Supervisor DNS.",
    "special_address": "DNS returned a prohibited address. Correct the DNS record; no destination profile permits it.",
    "malformed_dns": "DNS returned invalid or excessive answers. Check the Relay name and your resolver.",
    "dns_unavailable": "Could not resolve the Relay name. Check Home Assistant's DNS and network access.",
}


class TargetDNSRejected(OSError):
    """Fixed diagnostic only; never includes addresses or request data."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(_DNS_DIAGNOSTICS[reason])


def _is_private_target(peer):
    if peer in _METADATA_IPS or peer.is_reserved:
        return False
    if peer.version == 4:
        return any(peer in network and peer not in (network.network_address,
                                                     network.broadcast_address)
                   for network in _LOCAL_V4)
    return peer.scope_id is None and peer.ipv4_mapped is None and peer in _LOCAL_V6


def configured_private_ip(profile, value):
    """Parse an exact RFC1918/ULA address, never a subnet or a hostname."""
    if profile not in TARGET_PROFILES or type(value) is not str:
        raise ValueError("Invalid Relay destination profile")
    if profile == PUBLIC_HTTPS:
        if value:
            raise ValueError("Public or Supervisor access cannot have a private IP pin")
        return None
    address = ip_address(value)
    if not _is_private_target(address):
        raise ValueError("The exact private IP must be an eligible RFC1918 or ULA address")
    return address
_IPV4_SPECIAL = tuple(ip_network(value) for value in (
    "0.0.0.0/8", "100.64.0.0/10", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "240.0.0.0/4"))
_IPV6_GLOBAL = ip_network("2000::/3")
_IPV6_SPECIAL = tuple(ip_network(value) for value in (
    "2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20"))


def _is_public_unicast(peer):
    if (not peer.is_global or peer.is_multicast or peer.is_loopback or peer.is_link_local
            or peer.is_unspecified or peer.is_reserved
            or peer.version == 6 and (peer.ipv4_mapped is not None or peer.scope_id is not None)):
        return False
    if peer.version == 4:
        return not any(peer in network for network in _IPV4_SPECIAL)
    return peer in _IPV6_GLOBAL and not any(peer in network for network in _IPV6_SPECIAL)


class BoundedResolver:
    """Keep at most one OS resolver call outstanding and bound caller wait time."""

    def __init__(self):
        self._active = Lock()

    def __call__(self, host, port, *, deadline):
        _remaining(deadline)
        if not self._active.acquire(blocking=False):
            raise OSError("Relay DNS resolver is busy")
        result = Queue(maxsize=1)

        def lookup():
            try:
                rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM,
                                           proto=socket.IPPROTO_TCP)
                result.put(rows if 1 <= len(rows) <= 16 else TargetDNSRejected("malformed_dns"))
            except OSError as exc:
                result.put(exc)
            finally:
                self._active.release()

        try:
            Thread(target=lookup, daemon=True).start()
        except RuntimeError:
            self._active.release()
            raise
        try:
            rows = result.get(timeout=_remaining(deadline))
        except Empty:
            raise TimeoutError("Relay DNS deadline exceeded") from None
        if isinstance(rows, TargetDNSRejected):
            raise rows
        if isinstance(rows, OSError):
            raise OSError("Relay DNS lookup failed") from None
        return rows


_DEFAULT_RESOLVER = BoundedResolver()


def _interrupt(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def validate_target_url(value: str, source: str, *, profile=PUBLIC_HTTPS,
                        private_ip="") -> tuple[str, str, int, str, bool]:
    configured_private_ip(profile, private_ip)
    if (type(value) is not str or len(value) > 1024 or not value.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in value)):
        raise ValueError("Relay URL is invalid")
    parsed = urlsplit(value)
    if (parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment
            or parsed.path != f"/webhooks/{source}" or not parsed.hostname):
        raise ValueError("Relay URL must point to this source's exact webhook path")
    host = parsed.hostname.lower()
    if (profile == PUBLIC_HTTPS and parsed.scheme == "http"
            and _LOCAL_HOST.fullmatch(host)):
        if parsed.port not in (None, 8766):
            raise ValueError("Supervisor Relay app must use port 8766")
        return value, host, 8766, parsed.path, True
    if len(host) > 253 or not _DNS_NAME.fullmatch(host):
        raise ValueError("Use the Relay's DNS name")
    try:
        # Resolver implementations also recognize non-canonical IPv4 literals.
        socket.inet_aton(host)
    except OSError:
        pass
    else:
        raise ValueError("Use a DNS name, not an IP literal")
    if profile == PRIVATE_DOCKER_HTTP:
        if (parsed.scheme != "http" or parsed.port != 8766 or "." in host
                or _LOCAL_HOST.fullmatch(host)):
            raise ValueError("Private Docker requires an HTTP service name and explicit port 8766")
        return value, host, 8766, parsed.path, True
    if parsed.scheme != "https" or parsed.port not in (None, 443):
        raise ValueError("HTTPS profiles require port 443")
    return value, host, 443, parsed.path, False


def _checked_answers(host, port, local, resolver, expected_private=None):
    rows = resolver(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    addresses = []
    if type(rows) not in (list, tuple) or not 1 <= len(rows) <= 16:
        raise TargetDNSRejected("malformed_dns")
    for row in rows:
        if type(row) not in (tuple, list) or len(row) < 5 or type(row[4]) not in (tuple, list) or not row[4]:
            raise TargetDNSRejected("malformed_dns")
        family, address = row[0], row[4][0]
        if family not in (socket.AF_INET, socket.AF_INET6) or type(address) is not str:
            raise TargetDNSRejected("malformed_dns")
        try:
            peer = ip_address(address)
        except ValueError:
            raise TargetDNSRejected("malformed_dns") from None
        if (family == socket.AF_INET) != (peer.version == 4):
            raise TargetDNSRejected("malformed_dns")
        if peer.is_multicast or peer.is_loopback or peer.is_link_local or peer.is_unspecified:
            raise TargetDNSRejected("special_address")
        if peer.version == 6 and (peer.ipv4_mapped is not None or peer.scope_id is not None
                                  or len(row[4]) > 3 and row[4][3] != 0):
            raise TargetDNSRejected("special_address")
        if expected_private is not None:
            if not _is_private_target(peer) and not _is_public_unicast(peer):
                raise TargetDNSRejected("special_address")
            if peer != expected_private:
                raise TargetDNSRejected("private_mismatch")
        elif local:
            if peer not in _HA_NETWORK:
                raise TargetDNSRejected("supervisor_scope")
        elif not _is_public_unicast(peer):
            raise TargetDNSRejected("public_private" if _is_private_target(peer) else "special_address")
        addresses.append((family, str(peer)))
    if len(set(addresses)) != len(addresses):
        addresses = list(dict.fromkeys(addresses))
    addresses.sort(key=lambda item: item[0] != socket.AF_INET)
    return addresses


def sign_request(body: bytes, secret: bytes, message_id: str, timestamp: str) -> dict[str, str]:
    if (type(body) is not bytes or len(body) > MAX_BODY or type(secret) is not bytes
            or not 32 <= len(secret) <= 64 or not re.fullmatch(r"[a-f0-9]{64}", message_id)
            or not re.fullmatch(r"[0-9]{1,12}", timestamp)):
        raise ValueError("invalid bounded webhook message")
    signed = f"{message_id}.{timestamp}.".encode("ascii") + body
    signature = base64.b64encode(hmac.digest(secret, signed, "sha256")).decode("ascii")
    return {"Content-Type": "application/json", "webhook-id": message_id,
            "webhook-timestamp": timestamp, "webhook-signature": "v1," + signature}


def send_signed_event(target_url: str, body: bytes, secret: bytes, message_id: str, *,
                      resolver=None, clock=time, timeout=4.0, max_response=1024,
                      profile=PUBLIC_HTTPS, private_ip=""):
    """POST one signed event to a fixed, validated Relay route without following redirects."""
    _, host, port, target, plaintext = validate_target_url(
        target_url, _source_from_path(target_url), profile=profile, private_ip=private_ip)
    expected_private = configured_private_ip(profile, private_ip)
    if (type(body) is not bytes or len(body) > MAX_BODY or type(max_response) is not int
            or not 0 <= max_response <= 2048 or type(timeout) not in (int, float)
            or not 0 < timeout <= 10):
        raise ValueError("invalid bounded webhook request")
    timestamp = str(int(clock()))
    headers = sign_request(body, secret, message_id, timestamp)
    deadline = monotonic() + timeout
    try:
        rows = (resolver(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
                if resolver is not None else _DEFAULT_RESOLVER(host, port, deadline=deadline))
    except TargetDNSRejected:
        raise
    except OSError:
        raise TargetDNSRejected("dns_unavailable") from None
    answers = _checked_answers(host, port, plaintext, lambda *_args, **_kwargs: rows, expected_private)
    if not answers:
        raise OSError("Relay DNS returned no approved address")
    _remaining(deadline)
    family, address = answers[0]
    try:
        with ExitStack() as cleanup:
            raw = cleanup.enter_context(socket.socket(family, socket.SOCK_STREAM))
            raw.settimeout(_remaining(deadline))
            endpoint = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
            raw.connect(endpoint)
            interrupt_socket = cleanup.enter_context(raw.dup())
            timer = Timer(_remaining(deadline), _interrupt, (interrupt_socket,))
            timer.daemon = True
            timer.start()
            cleanup.callback(lambda: (timer.cancel(), timer.join()))
            if plaintext:
                connection = HTTPConnection(host, port, timeout=_remaining(deadline))
                connection.sock = raw
            else:
                context = ssl.create_default_context()
                raw.settimeout(_remaining(deadline))
                secured = context.wrap_socket(raw, server_hostname=host)
                connection = HTTPSConnection(host, port, timeout=_remaining(deadline), context=context)
                connection.sock = secured
            cleanup.callback(connection.close)
            connection.sock.settimeout(_remaining(deadline))
            connection.request("POST", target, body=body, headers=headers)
            with connection.getresponse() as response:
                if 300 <= response.status < 400:
                    raise OSError("Relay redirect refused")
                if response.length is not None and response.length > max_response:
                    raise OSError("Relay response exceeds size limit")
                response_body = response.read(max_response + 1)
                if len(response_body) > max_response:
                    raise OSError("Relay response exceeds size limit")
                _remaining(deadline)
                if not 200 <= response.status < 300:
                    raise OSError(f"Relay returned HTTP {response.status}")
                return response.status
    except HTTPException:
        raise OSError("Relay returned an invalid HTTP response") from None


def _source_from_path(url):
    path = urlsplit(url).path
    prefix = "/webhooks/"
    source = path[len(prefix):] if path.startswith(prefix) else ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", source):
        raise ValueError("Relay URL must identify one source")
    return source


def _remaining(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Relay delivery deadline exceeded")
    return remaining
