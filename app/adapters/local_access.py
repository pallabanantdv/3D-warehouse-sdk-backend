"""Replaceable request access policy; never trust forwarded client headers."""
from ipaddress import ip_address
from typing import Protocol
from urllib.parse import urlsplit


class AccessPolicy(Protocol):
    def allow(self, scope: dict) -> bool: ...


class LocalAccessPolicy:
    def __init__(self, allowed_origins: list[str]):
        self.allowed_origins = frozenset(allowed_origins)

    def allow(self, scope: dict) -> bool:
        try:
            if not ip_address(scope['client'][0]).is_loopback:
                return False
        except (ValueError, TypeError, KeyError, IndexError):
            return False
        headers = [(k.lower(), v) for k, v in scope.get('headers', [])]
        if any(k in (b'forwarded', b'x-forwarded-for', b'x-forwarded-host', b'x-forwarded-proto', b'x-real-ip') for k, _ in headers):
            return False
        hosts = [v.decode('latin1') for k, v in headers if k == b'host']
        origins = [v.decode('latin1') for k, v in headers if k == b'origin']
        if len(hosts) != 1 or len(origins) > 1:
            return False
        try:
            host = urlsplit('http://' + hosts[0]).hostname
            local_host = host == 'localhost' or bool(host and ip_address(host).is_loopback)
        except ValueError:
            return False
        return local_host and (not origins or origins[0] in self.allowed_origins)
