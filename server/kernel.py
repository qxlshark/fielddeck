"""Fielddeck kernel. The gateway owns identity and sockets, plugins own operations."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import socket
import struct
import sys
import types

from aiohttp import WSMsgType

from hosts import HOST_ID_RE, HostRegistry, validate_reported_link
from manifest import (
    PLUGIN_ID,
    PluginManifest,
    check_external_requirements,
    discover_plugins,
    load_manifest,
    resolve_load_order,
)
from presets import PresetRegistry
from themes import ThemeRegistry, parse_theme_dirs

PROJECT = Path(__file__).resolve().parents[1]
BUILTIN_SERVER_PLUGINS = PROJECT / 'server' / 'plugins'
BUILTIN_WEB_PLUGINS = PROJECT / 'web' / 'plugins'
VERSION = (PROJECT / 'VERSION').read_text(encoding='utf8').strip()
LOG = logging.getLogger('fielddeck')
IDENTIFIER = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,63}')
TOPIC_NAME = re.compile(r'[a-z][a-z0-9_.:/-]{1,95}')
ROLES = ('viewer', 'operator', 'admin')


class RequestError(Exception):
    """Errors intentionally safe to display in a pane."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Operation:
    owner: str
    permission: str
    handler: object
    background: bool


@dataclass(frozen=True)
class Topic:
    name: str
    owner: str
    permission: str
    schema: dict | None = None


class PluginAPI:
    """Registration is synchronous. Acquire resources only in startup callbacks."""
    def __init__(self, kernel, name):
        self.id = name
        self.root = kernel.root
        self.args = kernel.args
        self.kernel = kernel

    def capability(self, permission, roles=()):
        if (not IDENTIFIER.fullmatch(permission) or permission in self.kernel.roles
                or not permission.startswith(self.id + '.') or not set(roles) <= set(ROLES)):
            raise ValueError(f'Invalid or duplicate capability {permission}')
        self.kernel.roles[permission] = frozenset((*roles, 'admin'))
        self.kernel.plugins[self.id].append(permission)

    def _guard(self, permission):
        if permission not in self.kernel.plugins[self.id]:
            raise ValueError(f'{self.id}: undeclared capability {permission}')

    def operation(self, name, permission, handler, *, background=False):
        self._guard(permission)
        if not IDENTIFIER.fullmatch(name) or name in self.kernel.ops or name in {'auth', 'hello', 'error', 'hosts.list', 'hosts.link', 'hosts.probe', 'hosts.reportLink'}:
            raise ValueError(f'Invalid or duplicate operation {name}')
        self.kernel.ops[name] = Operation(self.id, permission, handler, background)

    def stream(self, path, permission, handler):
        """Register a dedicated authenticated WebSocket. Use request['track'](ws)."""
        self._guard(permission)
        if not re.fullmatch(r'/[a-z][a-z0-9/-]*', path) or path in self.kernel.streams or path in {'/ws', '/login'}:
            raise ValueError(f'Invalid or duplicate stream {path}')
        self.kernel.streams[path] = Operation(self.id, permission, handler, False)

    def topic(self, name, permission, *, schema=None):
        """Register a named cross-plugin data topic protected by permission."""
        self._guard(permission)
        if not isinstance(name, str) or not TOPIC_NAME.fullmatch(name) or name in self.kernel.topics:
            raise ValueError(f'Invalid or duplicate topic {name}')
        if schema is not None and not isinstance(schema, dict):
            raise TypeError('Topic schema must be a dictionary or None')
        self.kernel.topics[name] = Topic(name, self.id, permission, schema)

    def packet(self, metadata, payload, *, topic=None):
        """Frame a typed-array sample for authenticated peers that opted in.

        Packet ownership is determined by the registering plugin. Align the
        start of the payload for zero-copy JS typed views, up to float64.
        """
        if not isinstance(metadata, dict) or not isinstance(payload, (bytes, bytearray, memoryview)):
            raise TypeError('Expected a metadata dictionary and a binary buffer')
        body = {'plugin': self.id, 'meta': metadata}
        if topic is not None:
            if not isinstance(topic, str) or not TOPIC_NAME.fullmatch(topic):
                raise ValueError(f'Invalid topic {topic!r}')
            registered = self.kernel.topics.get(topic)
            if registered is not None and registered.owner != self.id:
                raise ValueError(f'{self.id}: topic {topic} belongs to {registered.owner}')
            body['topic'] = topic
        header = json.dumps(body, ensure_ascii=False,
                            separators=(',', ':'), allow_nan=False).encode('utf-8')
        if len(header) > 65536 or memoryview(payload).nbytes > 8 * 1024 * 1024:
            raise ValueError('Plugin packet too large')
        return b''.join((struct.pack('<4sI', b'FDP1', len(header)), header,
                         bytes(-len(header) % 8), payload))

    def on(self, event, fn):
        self.kernel.hooks[event].append((self.id, fn))

    def metadata(self, *, hello=None, health=None):
        if hello:
            self.kernel.hello_data[self.id] = hello
        if health:
            self.kernel.health_data[self.id] = health


def _load_external_setup(manifest: PluginManifest):
    if not manifest.server_entry:
        raise ValueError(f'{manifest.id}: missing server entry for scope {manifest.scope!r}')
    entry_path = (manifest.source_dir / manifest.server_entry).resolve(strict=True)
    if not entry_path.is_relative_to(manifest.source_dir):
        raise ValueError(f'{manifest.id}: server entry escapes plugin directory')
    namespace = 'fielddeck_ext_plugins'
    if namespace not in sys.modules:
        pkg = types.ModuleType(namespace)
        pkg.__path__ = []
        sys.modules[namespace] = pkg
    mod_name = f'{namespace}.{manifest.id}'
    search_locations = [str(entry_path.parent)] if entry_path.name == '__init__.py' else None
    spec = importlib.util.spec_from_file_location(mod_name, entry_path,
                                                  submodule_search_locations=search_locations)
    if spec is None or spec.loader is None:
        raise ImportError(f'Unable to load plugin {manifest.id} from {entry_path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    setup = getattr(module, 'setup', None)
    if not callable(setup):
        sys.modules.pop(mod_name, None)
        raise ValueError(f'{manifest.id}: server entry must define callable setup(api)')
    return setup


class Kernel:
    def __init__(self, args, *, register_transports: bool = True):
        self.args, self.root = args, args.root.resolve(strict=True)
        self.roles, self.plugins, self.ops, self.streams = {}, {}, {}, {}
        self.topics, self.manifests, self.missing_requirements = {}, {}, {}
        self.hooks = {name: [] for name in ('startup', 'shutdown', 'connect', 'disconnect')}
        self.hello_data, self.health_data = {}, {}
        self.clients = set()
        self.hosts = HostRegistry()
        if register_transports:
            from transports.remote import RemoteTransport
            from transports.ssh import SshTransport
            self.hosts.register_transport('ssh', SshTransport(self))
            remote_transport = RemoteTransport(self)
            self.hosts.register_transport('remote', remote_transport)
            self.hosts.register_transport('peer', remote_transport)
        hosts_path = getattr(args, 'hosts', None)
        if hosts_path:
            self.hosts.load_file(Path(hosts_path), optional=False)
        else:
            state_dir = getattr(args, 'state', None)
            if state_dir:
                self.hosts.load_file(Path(state_dir).parent / 'hosts.json', optional=True)
        self.presets = PresetRegistry()
        presets_path = getattr(args, 'presets', None)
        if presets_path:
            self.presets.load_file(Path(presets_path), optional=False)
        else:
            state_dir = getattr(args, 'state', None)
            if state_dir:
                self.presets.load_file(Path(state_dir).parent / 'presets.json', optional=True)
        self.themes = ThemeRegistry()
        theme_dirs = list(getattr(args, 'theme_dirs', None) or ())
        if getattr(args, 'theme_dir', None):
            theme_dirs.extend(args.theme_dir)
        if not theme_dirs and getattr(args, 'theme_dirs', None) is None:
            theme_dirs.extend(parse_theme_dirs(os.environ.get('FIELDDECK_THEME_DIRS')))
        state_dir = getattr(args, 'state', None)
        if state_dir:
            state_themes = Path(state_dir).parent / 'themes'
            if state_themes.is_dir():
                theme_dirs.append(state_themes)
        if theme_dirs:
            self.themes.discover(theme_dirs)

    def _load_setup(self, name, manifest):
        if manifest is not None and not manifest.source_dir.is_relative_to(BUILTIN_SERVER_PLUGINS.resolve()):
            return _load_external_setup(manifest)
        return importlib.import_module('plugins.' + name).setup

    def install(self, name, setup=None, *, manifest=None, strict_requirements=False):
        if not PLUGIN_ID.fullmatch(name) or name in self.plugins:
            raise ValueError(f'Invalid or duplicate plugin {name}')
        if manifest is None and setup is None:
            builtin_manifest = BUILTIN_SERVER_PLUGINS / name / 'plugin.json'
            if builtin_manifest.is_file():
                web_dir = BUILTIN_WEB_PLUGINS / name
                manifest = load_manifest(builtin_manifest, default_client_dir=web_dir if web_dir.is_dir() else None)
        if manifest is not None and manifest.id != name:
            raise ValueError(f'Manifest id {manifest.id!r} does not match plugin name {name!r}')

        missing = []
        if manifest is not None:
            missing = check_external_requirements(manifest)
            if missing:
                for item in missing:
                    LOG.warning('Plugin %s missing external requirement %s (%s): %s',
                                name, item['name'], item['check'], item['hint'])
                if strict_requirements or any(item.get('required') for item in missing):
                    details = '; '.join(f"{item['name']}: {item['hint']}" for item in missing)
                    raise RuntimeError(f'Plugin {name} missing required external dependencies: {details}')

        if setup is None:
            if manifest is not None and manifest.scope == 'client':
                def setup(api):
                    api.capability(f'{name}.use', roles=('viewer', 'operator'))
            else:
                setup = self._load_setup(name, manifest)

        self.plugins[name] = []
        if manifest is not None:
            self.manifests[name] = manifest
            self.missing_requirements[name] = missing
        try:
            setup(PluginAPI(self, name))
            if not self.plugins[name]:
                raise ValueError(f'{name} must declare at least one capability')
        except Exception:
            for perm in self.plugins.pop(name, ()):
                self.roles.pop(perm, None)
            self.manifests.pop(name, None)
            self.missing_requirements.pop(name, None)
            raise

    def install_all(self, names, *, extra_dirs=(), strict_requirements=False):
        registry = discover_plugins(BUILTIN_SERVER_PLUGINS, BUILTIN_WEB_PLUGINS, extra_dirs)
        ordered = resolve_load_order(names, registry)
        for manifest in ordered:
            self.install(manifest.id, manifest=manifest, strict_requirements=strict_requirements)
        return ordered

    def allowed(self, user, permission):
        return user.role in self.roles.get(permission, ())

    def enabled(self, user):
        return {name: [p for p in perms if self.allowed(user, p)]
                for name, perms in self.plugins.items() if any(self.allowed(user, p) for p in perms)}

    def allowed_topics(self, user):
        return {
            name: {
                'owner': topic.owner,
                'permission': topic.permission,
                **({'schema': topic.schema} if topic.schema is not None else {}),
            }
            for name, topic in self.topics.items()
            if self.allowed(user, topic.permission)
        }

    def bootstrap(self, user):
        enabled = self.enabled(user)
        plugin_meta = {}
        for name in enabled:
            manifest = self.manifests.get(name)
            if manifest is not None:
                client_entry = (
                    f'./plugins/{name}/{manifest.client_entry}'
                    if manifest.scope != 'server' and manifest.client_entry
                    else None
                )
                plugin_meta[name] = {
                    'version': manifest.version,
                    'apiVersion': manifest.api_version,
                    'scope': manifest.scope,
                    'title': manifest.title,
                    'clientEntry': client_entry,
                    'missingRequirements': list(self.missing_requirements.get(name, ())),
                }
            else:
                plugin_meta[name] = {
                    'version': VERSION,
                    'apiVersion': 1,
                    'scope': 'both',
                    'title': name,
                    'clientEntry': f'./plugins/{name}/index.js',
                    'missingRequirements': [],
                }
        return dict(
            version=VERSION,
            apiVersion=2,
            hostname=socket.gethostname(),
            hostId='local',
            hosts=self.hosts.list_for(user, self),
            user={'name': user.username, 'role': user.role},
            plugins=enabled,
            pluginMeta=plugin_meta,
            topics=self.allowed_topics(user),
            presets=self.presets.list_public(),
            themes=self.themes.list_public(),
        )

    def metadata(self, user, *, health=False):
        ext = {}
        for name in self.enabled(user):
            if name in self.hello_data:
                ext[name] = self.hello_data[name]()
            if health and name in self.health_data:
                ext.setdefault(name, {}).update(self.health_data[name]())
        return ext

    async def emit(self, event, peer=None):
        callbacks = self.hooks[event]
        for name, fn in reversed(callbacks) if event in ('shutdown', 'disconnect') else callbacks:
            if peer and name not in peer.plugins:
                continue
            try:
                await (fn(peer) if peer else fn())
            except Exception:
                LOG.exception('Plugin %s: %s failed', name, event)
                if event == 'startup':
                    raise

    async def shutdown(self):
        await asyncio.gather(*(p.ws.close(code=1001, message=b'Shutdown') for p in tuple(self.clients)),
                             return_exceptions=True)
        await self.emit('shutdown')
        seen_adapters = set()
        for transport_name in ('ssh', 'peer', 'remote'):
            adapter = self.hosts.get_transport(transport_name)
            if adapter is None or id(adapter) in seen_adapters:
                continue
            seen_adapters.add(id(adapter))
            close_fn = getattr(adapter, 'shutdown', None)
            if callable(close_fn):
                try:
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    LOG.exception('Transport %s shutdown failed', transport_name)


class Peer:
    """Per-connection state is never shared between identities or browser tabs."""
    def __init__(self, kernel, ws, user):
        self.kernel, self.ws, self.user = kernel, ws, user
        self.root, self.plugins = kernel.root, kernel.enabled(user)
        self.send_lock = asyncio.Lock()
        self.state, self.jobs, self.background = {}, set(), set()

    def can(self, permission):
        return self.kernel.allowed(self.user, permission)

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.jobs.add(task)
        def done(t):
            self.jobs.discard(t)
            if not t.cancelled() and (error := t.exception()) is not None:
                LOG.error('Connection job failed: %s', type(error).__name__)
        task.add_done_callback(done)
        return task

    async def send_text(self, text):
        async with self.send_lock:
            await asyncio.wait_for(self.ws.send_str(text), 5)

    async def send_packet(self, packet):
        async with self.send_lock:
            await asyncio.wait_for(self.ws.send_bytes(packet), 5)

    async def send(self, msg):
        await self.send_text(json.dumps(msg, separators=(',', ':'), ensure_ascii=False, allow_nan=False))

    async def error(self, req, code, message):
        op, rid = req.get('op'), req.get('id')
        await self.send(dict(op='error', request=op if isinstance(op, str) else None,
                             id=rid if isinstance(rid, str) else None, code=code, message=message))

    async def invoke(self, operation, req):
        try:
            result = await operation.handler(self, req)
            if result is not None:
                await self.send(dict(result, op=req['op'], id=req.get('id')))
        except RequestError as exc:
            await self.error(req, exc.code, str(exc))
        except (ValueError, OSError, OverflowError, asyncio.TimeoutError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) else str(exc)
            await self.error(req, 'invalid', reason or '请求超时或操作失败')
        except Exception:
            LOG.exception('Operation %s failed', req['op'])
            await self.error(req, 'internal', '插件执行失败，请检查服务日志')

    async def invoke_remote(self, adapter, host, operation, req):
        try:
            result = await adapter.invoke(self, host, operation, req)
            if result is not None:
                await self.send(dict(result, op=req['op'], id=req.get('id'), hostId=host.id))
        except RequestError as exc:
            await self.error(req, exc.code, str(exc))
        except (ValueError, OSError, OverflowError, asyncio.TimeoutError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) else str(exc)
            await self.error(req, 'invalid', reason or '请求超时或操作失败')
        except Exception:
            LOG.exception('Remote operation %s on %s failed', req['op'], host.id)
            await self.error(req, 'internal', '远端操作执行失败，请检查服务日志')

    async def _run_operation(self, operation, coro, req):
        if operation.background:
            if len(self.background) >= 16:
                coro.close()
                return await self.error(req, 'busy', '并发操作过多，请稍后重试')
            job = self.spawn(coro)
            self.background.add(job)
            job.add_done_callback(self.background.discard)
        else:
            await coro

    async def dispatch(self, req):
        if 'id' in req and (not isinstance(req['id'], str) or len(req['id']) > 128):
            return await self.error(req, 'invalid', '请求标识无效')
        name = req.get('op')
        if name == 'hosts.list':
            return await self.send({
                'op': 'hosts.list',
                'id': req.get('id'),
                'hosts': self.kernel.hosts.list_for(self.user, self.kernel),
            })
        if name == 'hosts.link':
            host_id = req.get('hostId', 'local')
            if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
                return await self.error(req, 'invalid', '无效的主机标识')
            host = self.kernel.hosts.get(host_id)
            if host is None:
                return await self.error(req, 'host_unknown', f'未知主机: {host_id}')
            if not self.kernel.hosts.allowed(self.user, host_id):
                return await self.error(req, 'forbidden', '当前账号无权访问此主机')
            return await self.send({
                'op': 'hosts.link',
                'id': req.get('id'),
                'hostId': host.id,
                'online': host.online,
                'generation': host.generation,
                'transport': host.transport,
                'transportReady': host.transport == 'local' or self.kernel.hosts.get_transport(host.transport) is not None,
                'endpoints': [ep.to_dict() for ep in host.endpoints],
                'link': dict(host.link),
            })
        if name == 'hosts.probe':
            host_id = req.get('hostId', 'local')
            if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
                return await self.error(req, 'invalid', '无效的主机标识')
            host = self.kernel.hosts.get(host_id)
            if host is None:
                return await self.error(req, 'host_unknown', f'未知主机: {host_id}')
            if not self.kernel.hosts.allowed(self.user, host_id):
                return await self.error(req, 'forbidden', '当前账号无权访问此主机')

            async def run_probe():
                try:
                    link = await self.kernel.hosts.probe(host_id)
                    await self.send({
                        'op': 'hosts.probe',
                        'id': req.get('id'),
                        'hostId': host.id,
                        'online': host.online,
                        'generation': host.generation,
                        'transport': host.transport,
                        'transportReady': host.transport == 'local' or self.kernel.hosts.get_transport(host.transport) is not None,
                        'link': dict(link or host.link),
                    })
                except RequestError as exc:
                    await self.error(req, exc.code, str(exc))
                except Exception:
                    LOG.exception('Host probe failed for %s', host_id)
                    await self.error(req, 'internal', '主机连通性探测失败')

            return await self._run_operation(Operation('core', 'hosts.probe', None, True), run_probe(), req)

        if name == 'hosts.reportLink':
            host_id = req.get('hostId', 'local')
            if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
                return await self.error(req, 'invalid', '无效的主机标识')
            host = self.kernel.hosts.get(host_id)
            if host is None:
                return await self.error(req, 'host_unknown', f'未知主机: {host_id}')
            if not self.kernel.hosts.allowed(self.user, host_id):
                return await self.error(req, 'forbidden', '当前账号无权访问此主机')
            try:
                telemetry = validate_reported_link(req)
                self.kernel.hosts.update_link(host_id, telemetry)
            except (ValueError, TypeError) as exc:
                return await self.error(req, 'invalid', str(exc))
            return await self.send({
                'op': 'hosts.reportLink',
                'id': req.get('id'),
                'hostId': host.id,
                'link': dict(host.link),
            })

        operation = self.kernel.ops.get(name) if isinstance(name, str) else None
        if not operation:
            return await self.error(req, 'unknown', '操作不可用')
        if not self.can(operation.permission):
            return await self.error(req, 'forbidden', '当前账号没有此操作权限')

        host_id = req.get('hostId', 'local')
        if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
            return await self.error(req, 'invalid', '无效的主机标识')

        if host_id == 'local':
            if 'hostGeneration' in req and req['hostGeneration'] is not None:
                gen = req['hostGeneration']
                if isinstance(gen, bool) or not isinstance(gen, int):
                    return await self.error(req, 'invalid', '无效的连接代次')
                local_host = self.kernel.hosts.get('local')
                if local_host is not None and gen != local_host.generation:
                    return await self.error(req, 'stale_generation', '目标主机连接已切换，请重试')
            return await self._run_operation(operation, self.invoke(operation, req), req)

        # Remote host routing: NEVER silently fall back to local.
        host = self.kernel.hosts.get(host_id)
        if host is None:
            return await self.error(req, 'host_unknown', f'未知主机: {host_id}')
        if not self.kernel.hosts.allowed(self.user, host_id):
            return await self.error(req, 'forbidden', '当前账号无权访问此主机')
        if host.capabilities and operation.permission not in host.capabilities:
            return await self.error(req, 'forbidden', f'主机 {host.name} 未开放此能力')
        if 'hostGeneration' in req and req['hostGeneration'] is not None:
            gen = req['hostGeneration']
            if isinstance(gen, bool) or not isinstance(gen, int):
                return await self.error(req, 'invalid', '无效的连接代次')
            if gen != host.generation:
                return await self.error(req, 'stale_generation', '目标主机连接已切换，请重试')
        adapter = self.kernel.hosts.get_transport(host.transport)
        if adapter is None:
            return await self.error(req, 'transport_unavailable', f'主机 {host.name} 的传输适配器 ({host.transport}) 尚未启用')
        return await self._run_operation(operation, self.invoke_remote(adapter, host, operation, req), req)

    async def run(self):
        self.kernel.clients.add(self)
        try:
            await self.send({'op': 'hello', **self.kernel.bootstrap(self.user),
                             'extensions': self.kernel.metadata(self.user)})
            await self.kernel.emit('connect', self)
            async for frame in self.ws:
                if frame.type != WSMsgType.TEXT:
                    continue
                try:
                    obj = json.loads(frame.data)
                    if not isinstance(obj, dict):
                        raise ValueError()
                except (ValueError, RecursionError):
                    await self.error({}, 'invalid', '需要 JSON 对象')
                    continue
                await self.dispatch(obj)
        finally:
            self.kernel.clients.discard(self)

            async def _cleanup():
                try:
                    await self.kernel.emit('disconnect', self)
                finally:
                    try:
                        await self.kernel.hosts.close_peer(self)
                    finally:
                        jobs = list(self.jobs)
                        for job in jobs:
                            job.cancel()
                        await asyncio.gather(*jobs, return_exceptions=True)

            cleanup_task = asyncio.create_task(_cleanup())
            cleanup_task.add_done_callback(
                lambda t: LOG.exception('Peer cleanup failed', exc_info=t.exception())
                if not t.cancelled() and t.exception() is not None
                else None
            )
            await asyncio.shield(cleanup_task)
