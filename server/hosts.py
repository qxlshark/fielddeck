"""Multi-host registry, validation, link telemetry, and pluggable transport routing."""
from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import json
import logging
import math
from pathlib import Path
import re
import socket
import time
from urllib.parse import urlsplit

LOG = logging.getLogger('fielddeck.hosts')

HOST_ID_RE = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
CAPABILITY_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,63}$')
PLUGIN_ID_RE = re.compile(r'^[a-z][a-z0-9_]{0,30}$')
ROLES = ('viewer', 'operator', 'admin')
ENDPOINT_KINDS = frozenset({'lan', 'tailscale', 'frp', 'wan', 'direct', 'relay'})
TRANSPORTS = frozenset({'local', 'ssh', 'peer', 'remote'})
SSH_KEYS = frozenset({'host', 'port', 'user', 'knownHosts', 'identityFile', 'proxyJump', 'root'})
REMOTE_KEYS = frozenset({'enabled', 'python', 'dir', 'plugins', 'port'})
LINK_KEYS = frozenset({'path', 'rttMs', 'loss', 'bandwidthMbps', 'state', 'updatedAt'})
REPORT_LINK_STATES = frozenset({'direct', 'online', 'relay', 'degraded', 'offline', 'unknown'})
LINK_PATH_RE = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
ENTRY_KEYS = frozenset({
    'id', 'name', 'site', 'transport', 'roles', 'ssh', 'remote',
    'endpoints', 'capabilities', 'online',
})


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_loopback_host(host: str) -> bool:
    if host.lower() == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint_url(url: str) -> str:
    if not isinstance(url, str) or not url or url != url.strip() or len(url) > 512:
        raise ValueError(f'Invalid endpoint URL: {url!r}')
    if _has_control_chars(url) or any(ch.isspace() for ch in url):
        raise ValueError(f'Endpoint URL contains whitespace or control characters: {url!r}')
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ('https', 'wss', 'http', 'ws'):
        raise ValueError(f'Unsupported endpoint URL scheme: {url!r}')
    if parts.username is not None or parts.password is not None:
        raise ValueError(f'Endpoint URL must not embed credentials: {url!r}')
    host = parts.hostname
    if not host:
        raise ValueError(f'Endpoint URL missing hostname: {url!r}')
    # Validate port range if present
    _ = parts.port
    if scheme in ('http', 'ws') and not _is_loopback_host(host):
        raise ValueError(f'Plaintext {scheme} endpoint URL is only allowed for loopback hosts: {url!r}')
    return url


def _clean_ssh_str(value, field_name: str, *, allow_spaces: bool = False) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError(f'Invalid {field_name}')
    if _has_control_chars(value):
        raise ValueError(f'{field_name} contains control characters')
    if not allow_spaces and any(ch.isspace() for ch in value):
        raise ValueError(f'{field_name} must not contain whitespace')
    if value.lstrip().startswith('-'):
        raise ValueError(f'{field_name} must not start with "-"')
    return value


def _validate_ssh(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError('ssh configuration must be an object')
    unknown = set(raw) - SSH_KEYS
    if unknown:
        raise ValueError(f'Unknown ssh fields: {sorted(unknown)}')
    if 'host' not in raw:
        raise ValueError('ssh.host is required')
    cleaned = {'host': _clean_ssh_str(raw['host'], 'ssh.host', allow_spaces=False)}
    port = raw.get('port', 22)
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError('ssh.port must be an integer between 1 and 65535')
    cleaned['port'] = port
    if 'user' in raw and raw['user'] is not None:
        cleaned['user'] = _clean_ssh_str(raw['user'], 'ssh.user', allow_spaces=False)
    for key in ('knownHosts', 'identityFile', 'root'):
        if key in raw and raw[key] is not None:
            cleaned[key] = _clean_ssh_str(raw[key], f'ssh.{key}', allow_spaces=True)
    if 'proxyJump' in raw and raw['proxyJump'] is not None:
        jump = _clean_ssh_str(raw['proxyJump'], 'ssh.proxyJump', allow_spaces=False)
        hops = jump.split(',')
        if any(not hop or hop.startswith('-') for hop in hops):
            raise ValueError('ssh.proxyJump contains invalid hop')
        cleaned['proxyJump'] = jump
    return cleaned


def _validate_remote(raw, *, transport: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError('remote configuration must be an object')
    unknown = set(raw) - REMOTE_KEYS
    if unknown:
        raise ValueError(f'Unknown remote fields: {sorted(unknown)}')
    cleaned: dict = {}
    enabled = raw.get('enabled', transport == 'remote')
    if not isinstance(enabled, bool):
        raise ValueError('remote.enabled must be a boolean')
    cleaned['enabled'] = enabled
    for key in ('python', 'dir'):
        if key in raw and raw[key] is not None:
            cleaned[key] = _clean_ssh_str(raw[key], f'remote.{key}', allow_spaces=True)
    if 'plugins' in raw and raw['plugins'] is not None:
        plugins = raw['plugins']
        if not isinstance(plugins, list) or not all(
            isinstance(p, str) and PLUGIN_ID_RE.fullmatch(p) for p in plugins
        ):
            raise ValueError('remote.plugins must be a list of valid plugin IDs')
        cleaned['plugins'] = list(dict.fromkeys(plugins))
    if 'port' in raw and raw['port'] is not None:
        port = raw['port']
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise ValueError('remote.port must be an integer between 1 and 65535')
        cleaned['port'] = port
    return cleaned


def default_link(transport: str, online: bool) -> dict:
    if transport == 'local':
        return {
            'path': 'local',
            'rttMs': 0.0,
            'loss': 0.0,
            'bandwidthMbps': None,
            'state': 'direct',
            'updatedAt': None,
        }
    return {
        'path': 'unknown',
        'rttMs': None,
        'loss': None,
        'bandwidthMbps': None,
        'state': 'online' if online else 'offline',
        'updatedAt': None,
    }


@dataclass(frozen=True)
class HostEndpoint:
    kind: str
    url: str
    priority: int = 100

    def __post_init__(self):
        if not isinstance(self.kind, str) or self.kind not in ENDPOINT_KINDS:
            raise ValueError(f'Invalid endpoint kind: {self.kind!r}')
        validate_endpoint_url(self.url)
        if isinstance(self.priority, bool) or not isinstance(self.priority, int):
            raise ValueError(f'Invalid endpoint priority: {self.priority!r}')

    def to_dict(self) -> dict:
        return {'kind': self.kind, 'url': self.url, 'priority': self.priority}


@dataclass
class HostEntry:
    id: str
    name: str
    site: str = ''
    transport: str = 'local'
    roles: frozenset[str] = field(default_factory=lambda: frozenset(ROLES))
    ssh: dict | None = None
    remote: dict | None = None
    endpoints: tuple[HostEndpoint, ...] = ()
    capabilities: tuple[str, ...] = ()
    online: bool = False
    generation: int = 1
    link: dict = field(default_factory=dict)
    missing_requirements: dict[str, list[dict]] = field(default_factory=dict)
    remote_plugins: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.id, str) or not HOST_ID_RE.fullmatch(self.id):
            raise ValueError(f'Invalid host id: {self.id!r}')
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 128 or _has_control_chars(self.name):
            raise ValueError(f'Invalid host name for {self.id!r}')
        if not isinstance(self.site, str) or len(self.site) > 64 or _has_control_chars(self.site):
            raise ValueError(f'Invalid site for {self.id!r}')
        if not isinstance(self.transport, str) or self.transport not in TRANSPORTS:
            raise ValueError(f'Invalid transport for {self.id!r}: {self.transport!r}')
        if not set(self.roles) <= set(ROLES):
            raise ValueError(f'Invalid roles for {self.id!r}: {self.roles!r}')
        self.roles = frozenset((*self.roles, 'admin'))
        if isinstance(self.generation, bool) or not isinstance(self.generation, int) or self.generation < 1:
            raise ValueError(f'Invalid generation for {self.id!r}')
        if not self.link:
            self.link = default_link(self.transport, self.online)


def _parse_entry(raw) -> HostEntry:
    if not isinstance(raw, dict):
        raise ValueError('Host entry must be an object')
    unknown = set(raw) - ENTRY_KEYS
    if unknown:
        raise ValueError(f'Unknown host entry fields: {sorted(unknown)}')
    host_id = raw.get('id')
    if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
        raise ValueError(f'Invalid host id: {host_id!r}')
    if host_id == 'local':
        raise ValueError('Cannot redefine built-in host "local"')

    name = raw.get('name', host_id)
    if not isinstance(name, str) or not name.strip() or len(name) > 128 or _has_control_chars(name):
        raise ValueError(f'Invalid host name for {host_id!r}')
    site = raw.get('site', '')
    if not isinstance(site, str) or len(site) > 64 or _has_control_chars(site):
        raise ValueError(f'Invalid site for {host_id!r}')

    transport = raw.get('transport', 'ssh' if 'ssh' in raw else 'peer')
    if not isinstance(transport, str) or transport not in TRANSPORTS or transport == 'local':
        raise ValueError(f'Invalid transport for {host_id!r}: {transport!r}')

    raw_roles = raw.get('roles')
    if raw_roles is None:
        roles = frozenset(ROLES)
    else:
        if not isinstance(raw_roles, list) or not all(isinstance(r, str) and r in ROLES for r in raw_roles):
            raise ValueError(f'Invalid roles for {host_id!r}: {raw_roles!r}')
        roles = frozenset((*raw_roles, 'admin'))

    ssh = _validate_ssh(raw['ssh']) if raw.get('ssh') is not None else None
    if transport == 'ssh' and ssh is None:
        raise ValueError(f'Host {host_id!r} with transport="ssh" requires ssh configuration')

    remote = _validate_remote(raw['remote'], transport=transport) if raw.get('remote') is not None else None

    raw_endpoints = raw.get('endpoints', [])
    if not isinstance(raw_endpoints, list):
        raise ValueError(f'Host {host_id!r} endpoints must be a list')
    parsed_endpoints: list[tuple[int, int, HostEndpoint]] = []
    for idx, item in enumerate(raw_endpoints):
        if not isinstance(item, dict):
            raise ValueError(f'Host {host_id!r} endpoint must be an object')
        if not set(item) <= {'kind', 'url', 'priority'}:
            raise ValueError(f'Unknown endpoint fields on {host_id!r}')
        ep = HostEndpoint(
            kind=item.get('kind'),
            url=item.get('url'),
            priority=item.get('priority', 100),
        )
        parsed_endpoints.append((ep.priority, idx, ep))
    parsed_endpoints.sort(key=lambda pair: (pair[0], pair[1]))
    endpoints = tuple(ep for _, _, ep in parsed_endpoints)

    raw_caps = raw.get('capabilities', [])
    if not isinstance(raw_caps, list) or not all(
        isinstance(c, str) and CAPABILITY_RE.fullmatch(c) for c in raw_caps
    ):
        raise ValueError(f'Host {host_id!r} capabilities must be a list of capability identifiers')
    capabilities = tuple(dict.fromkeys(raw_caps))

    online = raw.get('online', False)
    if not isinstance(online, bool):
        raise ValueError(f'Host {host_id!r} online must be a boolean')

    return HostEntry(
        id=host_id,
        name=name.strip(),
        site=site.strip(),
        transport=transport,
        roles=roles,
        ssh=ssh,
        remote=remote,
        endpoints=endpoints,
        capabilities=capabilities,
        online=online,
        generation=1,
        link=default_link(transport, online),
    )


class HostRegistry:
    """In-memory directory of authorized hosts and pluggable transport adapters."""

    def __init__(self, *, hostname: str | None = None):
        local_name = (hostname or socket.gethostname() or 'local').strip()
        self._hosts: dict[str, HostEntry] = {
            'local': HostEntry(
                id='local',
                name=local_name,
                site='',
                transport='local',
                roles=frozenset(ROLES),
                online=True,
                generation=1,
                link=default_link('local', True),
            )
        }
        self._transports: dict[str, object] = {}

    def load_data(self, raw) -> list[HostEntry]:
        if isinstance(raw, dict):
            if 'hosts' not in raw or not isinstance(raw['hosts'], list):
                raise ValueError('hosts.json object must contain a "hosts" list')
            items = raw['hosts']
        elif isinstance(raw, list):
            items = raw
        else:
            raise ValueError('hosts.json must be a JSON list or an object with a "hosts" list')

        parsed: dict[str, HostEntry] = {}
        for item in items:
            entry = _parse_entry(item)
            if entry.id in parsed:
                raise ValueError(f'Duplicate host id: {entry.id!r}')
            parsed[entry.id] = entry

        local_entry = self._hosts['local']
        self._hosts = {'local': local_entry, **parsed}
        return list(parsed.values())

    def load_file(self, path: Path | str, *, optional: bool = True) -> list[HostEntry]:
        file_path = Path(path)
        if not file_path.exists():
            if optional:
                return []
            raise FileNotFoundError(f'Host registry file not found: {file_path}')
        raw = json.loads(file_path.read_text(encoding='utf8'))
        return self.load_data(raw)

    def register_transport(self, name: str, adapter) -> None:
        if not isinstance(name, str) or name not in TRANSPORTS or name == 'local':
            raise ValueError(f'Invalid transport adapter name: {name!r}')
        if not callable(getattr(adapter, 'invoke', None)):
            raise TypeError(f'Transport adapter {name!r} must define async invoke(peer, host, operation, req)')
        self._transports[name] = adapter

    def get_transport(self, name: str):
        return self._transports.get(name)

    def get(self, host_id: str) -> HostEntry | None:
        return self._hosts.get(host_id)

    def all(self) -> list[HostEntry]:
        return list(self._hosts.values())

    def allowed(self, user, host_id: str) -> bool:
        host = self._hosts.get(host_id)
        if host is None or user is None:
            return False
        return user.role in host.roles

    def public_view(self, host: HostEntry, kernel=None, user=None) -> dict:
        """Return a sanitized public host representation safe for browsers.

        Never exposes SSH config (host/user/port/identityFile/knownHosts/proxyJump/root)
        or remote server filesystem paths (python/dir).
        """
        caps = list(host.capabilities)
        if kernel is not None and user is not None and caps:
            caps = [c for c in caps if c not in kernel.roles or kernel.allowed(user, c)]
        view = {
            'id': host.id,
            'name': host.name,
            'site': host.site,
            'transport': host.transport,
            'online': host.online,
            'generation': host.generation,
            'endpoints': [ep.to_dict() for ep in host.endpoints],
            'capabilities': caps,
            'link': dict(host.link),
            'transportReady': host.transport == 'local' or host.transport in self._transports,
            'remoteEnabled': bool(host.remote and host.remote.get('enabled')),
        }
        if host.missing_requirements:
            view['missingRequirements'] = {
                pid: [dict(item) for item in items]
                for pid, items in host.missing_requirements.items()
            }
        if host.remote_plugins:
            view['remotePlugins'] = list(host.remote_plugins)
        return view

    def update_remote_info(
        self,
        host_id: str,
        *,
        remote_plugins=None,
        missing_requirements=None,
    ) -> HostEntry:
        host = self._hosts.get(host_id)
        if host is None:
            raise KeyError(host_id)
        if remote_plugins is not None:
            host.remote_plugins = tuple(
                p for p in dict.fromkeys(remote_plugins)
                if isinstance(p, str) and PLUGIN_ID_RE.fullmatch(p)
            )
        if missing_requirements is not None:
            cleaned: dict[str, list[dict]] = {}
            for pid, items in missing_requirements.items():
                if not isinstance(pid, str) or not PLUGIN_ID_RE.fullmatch(pid):
                    continue
                if not isinstance(items, list) or not items:
                    continue
                sanitized_items = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    entry = {
                        'name': str(item.get('name', '')).strip()[:128],
                        'check': str(item.get('check', '')).strip()[:128],
                        'hint': str(item.get('hint', '')).strip()[:512],
                    }
                    if item.get('required'):
                        entry['required'] = True
                    sanitized_items.append(entry)
                if sanitized_items:
                    cleaned[pid] = sanitized_items
            host.missing_requirements = cleaned
        return host

    def list_for(self, user, kernel=None) -> list[dict]:
        return [
            self.public_view(host, kernel, user)
            for host in self._hosts.values()
            if self.allowed(user, host.id)
        ]

    def update_link(
        self,
        host_id: str,
        telemetry: dict,
        *,
        online: bool | None = None,
        bump_generation: bool = False,
    ) -> HostEntry:
        host = self._hosts.get(host_id)
        if host is None:
            raise KeyError(host_id)
        if not isinstance(telemetry, dict):
            raise TypeError('telemetry must be a dict')
        for key, value in telemetry.items():
            if key not in LINK_KEYS:
                raise ValueError(f'Unknown link telemetry key: {key!r}')
            if key in ('path', 'state'):
                if value is not None and (not isinstance(value, str) or len(value) > 64 or _has_control_chars(value)):
                    raise ValueError(f'Invalid link.{key}')
            elif key in ('rttMs', 'loss', 'bandwidthMbps', 'updatedAt'):
                if value is not None and (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    raise ValueError(f'Invalid link.{key}')
            host.link[key] = value
        if 'updatedAt' not in telemetry:
            host.link['updatedAt'] = round(time.time(), 3)

        bumped = False
        if online is not None:
            next_online = bool(online)
            if host.online != next_online:
                host.online = next_online
                host.generation += 1
                bumped = True
        if bump_generation and not bumped:
            host.generation += 1
        return host

    def set_online(self, host_id: str, online: bool) -> HostEntry:
        host = self._hosts.get(host_id)
        if host is None:
            raise KeyError(host_id)
        next_online = bool(online)
        if host.online != next_online:
            host.online = next_online
            host.generation += 1
            if host.transport != 'local':
                host.link['state'] = 'online' if next_online else 'offline'
            host.link['updatedAt'] = round(time.time(), 3)
        return host

    async def probe(self, host_id: str) -> dict | None:
        host = self._hosts.get(host_id)
        if host is None:
            raise KeyError(host_id)
        adapter = self._transports.get(host.transport)
        probe_fn = getattr(adapter, 'probe', None) if adapter is not None else None
        if callable(probe_fn):
            return await probe_fn(host)
        return dict(host.link)

    async def close_peer(self, peer) -> None:
        seen: set[int] = set()
        for name, adapter in list(self._transports.items()):
            if id(adapter) in seen:
                continue
            seen.add(id(adapter))
            close_fn = getattr(adapter, 'close_peer', None)
            if not callable(close_fn):
                continue
            try:
                await close_fn(peer)
            except Exception:
                LOG.exception('Transport %s close_peer failed', name)


def validate_reported_link(req: dict) -> dict:
    """Validate and bound client-reported link telemetry for hosts.reportLink."""
    if not isinstance(req, dict):
        raise ValueError('无效的链路遥测请求')
    allowed_req_keys = {'op', 'id', 'hostId', 'hostGeneration', 'path', 'rttMs', 'loss', 'bandwidthMbps', 'state'}
    unknown = set(req) - allowed_req_keys
    if unknown:
        raise ValueError(f'不支持的链路遥测字段: {", ".join(sorted(unknown))}')

    telemetry: dict = {}
    if 'path' in req:
        val = req['path']
        if val is None:
            telemetry['path'] = 'unknown'
        elif isinstance(val, str) and LINK_PATH_RE.fullmatch(val):
            telemetry['path'] = val
        else:
            raise ValueError('无效的链路路径标识')
    if 'state' in req:
        val = req['state']
        if val is None:
            telemetry['state'] = 'unknown'
        elif isinstance(val, str) and val in REPORT_LINK_STATES:
            telemetry['state'] = val
        else:
            raise ValueError('无效的链路状态')
    bounds = (
        ('rttMs', 0.0, 60000.0, 2),
        ('loss', 0.0, 100.0, 4),
        ('bandwidthMbps', 0.0, 100000.0, 2),
    )
    for field_name, lo, hi, digits in bounds:
        if field_name in req:
            val = req[field_name]
            if val is None:
                telemetry[field_name] = None
            elif (
                not isinstance(val, bool)
                and isinstance(val, (int, float))
                and math.isfinite(val)
                and lo <= float(val) <= hi
            ):
                telemetry[field_name] = round(float(val), digits)
            else:
                raise ValueError(f'链路指标 {field_name} 超出合法范围')
    if not telemetry:
        raise ValueError('至少需要提供一个链路遥测字段')
    return telemetry
