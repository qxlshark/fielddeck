#!/usr/bin/env python3
"""Headless loopback-only Fielddeck remote worker server (Multi-Host Layer 2).

Launched on-demand over an authenticated SSH tunnel or local loopback connector.
Reads a single-line ephemeral authentication token from stdin on startup (never
CLI args or environment variables), prints one JSON readiness line to stdout,
and exits cleanly on stdin EOF (parent/tunnel exit).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time

from aiohttp import web

from identity import Identity, ROLES
from kernel import BUILTIN_SERVER_PLUGINS, BUILTIN_WEB_PLUGINS, Kernel, Peer, PROJECT, VERSION
from manifest import check_external_requirements, discover_plugins, parse_plugin_dirs, resolve_load_order
from plugins import DEFAULT_PLUGINS

LOG = logging.getLogger('fielddeck.remote_server')
MIN_TOKEN_LEN = 32
_USERNAME_RE = re.compile(r'^[\w.@+-]{1,64}$')


def format_missing_requirements(plugin_id: str, missing: list[dict]) -> str:
    hints = [
        f"{item.get('name', 'dependency')} ({item.get('check', '')}): {item.get('hint', '')}".strip()
        for item in missing
    ]
    joined = '; '.join(h for h in hints if h)
    return f'远端插件 {plugin_id} 缺少外部依赖，请手动安装后再使用：{joined}'


def _read_stdin_token(stream=None) -> str:
    """Read a single-line ephemeral token (>= 32 chars) from stdin only."""
    src = stream if stream is not None else sys.stdin.buffer
    raw = src.readline(4096)
    if not raw:
        raise ValueError('Missing ephemeral remote token on stdin')
    try:
        line = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('Remote token must be valid UTF-8') from exc
    token = line.rstrip('\r\n')
    if len(token) < MIN_TOKEN_LEN:
        raise ValueError(f'Remote token must be at least {MIN_TOKEN_LEN} characters')
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in token):
        raise ValueError('Remote token must not contain whitespace or control characters')
    return token


class RemotePeer(Peer):
    """Peer specialization that surfaces missing external requirements cleanly."""

    def __init__(self, kernel, ws, user, *, blocked_plugins: dict[str, list[dict]]):
        super().__init__(kernel, ws, user)
        self._blocked_plugins = blocked_plugins

    async def dispatch(self, req):
        name = req.get('op')
        if isinstance(name, str) and name not in self.kernel.ops:
            prefix = name.split('.', 1)[0]
            if prefix in self._blocked_plugins:
                return await self.error(
                    req,
                    'missing_requirement',
                    format_missing_requirements(prefix, self._blocked_plugins[prefix]),
                )
        return await super().dispatch(req)


class RemoteServer:
    """Loopback-only token-authenticated RPC and binary forwarding worker."""

    def __init__(
        self,
        kernel: Kernel,
        token: str,
        *,
        missing_requirements: dict[str, list[dict]] | None = None,
        blocked_plugins: dict[str, list[dict]] | None = None,
        idle_timeout: float = 0.0,
    ):
        if not isinstance(token, str) or len(token) < MIN_TOKEN_LEN:
            raise ValueError(f'Remote token must be at least {MIN_TOKEN_LEN} characters')
        self.kernel = kernel
        self._token = token
        self.missing_requirements: dict[str, list[dict]] = dict(missing_requirements or {})
        self.blocked_plugins: dict[str, list[dict]] = dict(blocked_plugins or {})
        self.idle_timeout = max(0.0, float(idle_timeout))
        self.last_activity = time.monotonic()

    def _touch(self) -> None:
        self.last_activity = time.monotonic()

    def _authorized(self, request: web.Request) -> bool:
        presented = request.headers.get('X-Fielddeck-Remote-Token')
        if not isinstance(presented, str) or len(presented) < MIN_TOKEN_LEN:
            return False
        return hmac.compare_digest(presented, self._token)

    def capabilities_map(self) -> dict[str, list[str]]:
        return {name: list(perms) for name, perms in self.kernel.plugins.items()}

    def readiness_payload(self, port: int) -> dict:
        return {
            'ready': True,
            'port': int(port),
            'version': VERSION,
            'plugins': list(self.kernel.plugins.keys()),
            'capabilities': self.capabilities_map(),
            'missingRequirements': {
                pid: [dict(item) for item in items]
                for pid, items in self.missing_requirements.items()
            },
        }

    @web.middleware
    async def auth_middleware(self, request: web.Request, handler):
        if not self._authorized(request):
            return web.json_response({'error': 'unauthorized'}, status=401)
        self._touch()
        return await handler(request)

    async def health(self, _request: web.Request) -> web.Response:
        self._touch()
        return web.json_response({
            'ok': True,
            'version': VERSION,
            'plugins': list(self.kernel.plugins.keys()),
            'missingRequirements': {
                pid: [dict(item) for item in items]
                for pid, items in self.missing_requirements.items()
            },
            'capabilities': self.capabilities_map(),
        })

    async def socket(self, request: web.Request) -> web.WebSocketResponse:
        raw_user = request.headers.get('X-Fielddeck-User', 'remote-gateway').strip()
        raw_role = request.headers.get('X-Fielddeck-Role', 'viewer').strip()
        if not _USERNAME_RE.fullmatch(raw_user):
            return web.json_response({'error': 'invalid X-Fielddeck-User'}, status=400)
        if raw_role not in ROLES:
            return web.json_response({'error': 'invalid X-Fielddeck-Role'}, status=400)

        ident = Identity(
            username=raw_user,
            role=raw_role,
            user_id=0,
            expires=int(time.time()) + 86400,
            first=False,
        )
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=2 * 1024 * 1024, compress=False)
        await ws.prepare(request)
        self._touch()
        peer = RemotePeer(self.kernel, ws, ident, blocked_plugins=self.blocked_plugins)
        try:
            await peer.run()
        finally:
            self._touch()
        return ws

    def create_app(self) -> web.Application:
        app = web.Application(middlewares=[self.auth_middleware], client_max_size=65536)
        app.router.add_get('/health', self.health)
        app.router.add_get('/ws', self.socket)
        app.on_startup.append(self._on_startup)
        app.on_shutdown.append(self._on_shutdown)
        return app

    async def _on_startup(self, _app: web.Application) -> None:
        await self.kernel.emit('startup')

    async def _on_shutdown(self, _app: web.Application) -> None:
        await self.kernel.shutdown()


def load_remote_plugins(
    kernel: Kernel,
    plugin_names: list[str],
    *,
    extra_dirs=(),
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """Load only server/both plugins; report missing external requirements without crashing."""
    registry = discover_plugins(BUILTIN_SERVER_PLUGINS, BUILTIN_WEB_PLUGINS, extra_dirs)
    ordered = resolve_load_order(plugin_names, registry)
    missing_requirements: dict[str, list[dict]] = {}
    blocked_plugins: dict[str, list[dict]] = {}

    for manifest in ordered:
        if manifest.scope == 'client':
            LOG.info('Skipping client-only plugin %s in headless remote server', manifest.id)
            continue

        blocked_deps = [dep for dep in manifest.requires if dep in blocked_plugins]
        if blocked_deps:
            dep_missing = [item for dep in blocked_deps for item in blocked_plugins[dep]]
            missing_requirements[manifest.id] = dep_missing
            blocked_plugins[manifest.id] = dep_missing
            LOG.warning(
                'Skipping plugin %s because required plugin(s) %s have missing external requirements',
                manifest.id,
                ', '.join(blocked_deps),
            )
            continue

        missing = check_external_requirements(manifest)
        if missing:
            missing_requirements[manifest.id] = missing
            for item in missing:
                LOG.warning(
                    'Remote plugin %s missing external requirement %s (%s): %s',
                    manifest.id,
                    item['name'],
                    item['check'],
                    item['hint'],
                )
            if any(item.get('required') for item in missing):
                blocked_plugins[manifest.id] = missing
                continue

        kernel.install(manifest.id, manifest=manifest, strict_requirements=False)

    return missing_requirements, blocked_plugins


def _start_stdin_eof_watchdog(loop: asyncio.AbstractEventLoop, stop_event: asyncio.Event, stream=None) -> threading.Thread:
    src = stream if stream is not None else sys.stdin.buffer

    def watch():
        try:
            while True:
                chunk = src.read(1)
                if not chunk:
                    break
        except Exception:
            pass
        finally:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(stop_event.set)

    thread = threading.Thread(target=watch, name='fielddeck-stdin-watchdog', daemon=True)
    thread.start()
    return thread


async def _serve(args, token: str) -> int:
    kernel = Kernel(args, register_transports=False)
    extra_dirs = [*parse_plugin_dirs(os.environ.get('FIELDDECK_PLUGIN_DIRS')), *args.plugin_dir]
    plugin_names = list(filter(None, map(str.strip, args.plugins.split(','))))
    missing_requirements, blocked_plugins = load_remote_plugins(
        kernel,
        plugin_names,
        extra_dirs=extra_dirs,
    )

    server = RemoteServer(
        kernel,
        token,
        missing_requirements=missing_requirements,
        blocked_plugins=blocked_plugins,
        idle_timeout=args.idle_timeout,
    )
    app = server.create_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, ValueError, OSError):
            loop.add_signal_handler(sig, stop_event.set)

    try:
        site = web.TCPSite(runner, host='127.0.0.1', port=args.port)
        await site.start()
        sockets = getattr(site._server, 'sockets', None) or ()
        if not sockets:
            raise RuntimeError('Failed to bind loopback socket for remote server')
        bound_port = int(sockets[0].getsockname()[1])

        # Readiness handshake: ONE JSON line to stdout, flushed immediately.
        ready_line = json.dumps(
            server.readiness_payload(bound_port),
            ensure_ascii=False,
            separators=(',', ':'),
        )
        sys.stdout.write(ready_line + '\n')
        sys.stdout.flush()

        # Parent-exit watchdog: exit cleanly as soon as stdin reaches EOF.
        _start_stdin_eof_watchdog(loop, stop_event)

        if server.idle_timeout > 0:
            async def idle_monitor():
                while not stop_event.is_set():
                    await asyncio.sleep(min(5.0, max(0.2, server.idle_timeout / 4.0)))
                    if not kernel.clients and (time.monotonic() - server.last_activity) >= server.idle_timeout:
                        LOG.info('Remote server idle timeout reached; shutting down')
                        stop_event.set()
                        return

            idle_task = asyncio.create_task(idle_monitor())
        else:
            idle_task = None

        try:
            await stop_event.wait()
        finally:
            if idle_task is not None:
                idle_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await idle_task
    finally:
        await runner.cleanup()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='Headless loopback-only Fielddeck remote worker server')
    parser.add_argument('--plugins', default=os.environ.get('FIELDDECK_PLUGINS', DEFAULT_PLUGINS))
    parser.add_argument('--root', type=Path, default=PROJECT)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--plugin-dir', action='append', default=[], type=Path)
    parser.add_argument('--mode', default=os.environ.get('FIELDDECK_MODE', 'simulation'))
    parser.add_argument('--idle-timeout', type=float, default=0.0)
    return parser


def main(argv: list[str] | None = None) -> None:
    if os.name == 'posix':
        os.umask(0o077)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    parser = build_parser()
    args, args.extra = parser.parse_known_args(argv)
    if args.port < 0 or args.port > 65535:
        parser.error('--port must be between 0 and 65535')
    try:
        token = _read_stdin_token()
    except ValueError as exc:
        sys.stderr.write(f'remote-server: {exc}\n')
        sys.stderr.flush()
        raise SystemExit(2) from None
    try:
        code = asyncio.run(_serve(args, token))
    except KeyboardInterrupt:
        code = 0
    if code:
        raise SystemExit(code)


if __name__ == '__main__':
    main()
