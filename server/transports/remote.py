"""VS Code Remote-style on-demand headless worker transport adapter (Multi-Host Layer 2)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import shlex
import socket
import time
from urllib.parse import urlsplit, urlunsplit

from aiohttp import ClientSession, ClientTimeout, WSMsgType

from kernel import RequestError
from plugins import DEFAULT_PLUGINS
from remote_server import MIN_TOKEN_LEN, format_missing_requirements
from transports.ssh import BASE_SSH_OPTS, _check_ssh_arg, _default_exec, normalize_remote_root

LOG = logging.getLogger('fielddeck.remote')


def _pick_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _pick_ephemeral_remote_port() -> int:
    return 38000 + secrets.randbelow(20000)


def _normalize_base_and_ws_urls(raw_url: str) -> tuple[str, str]:
    parts = urlsplit(raw_url.strip())
    scheme = parts.scheme.lower()
    if scheme in ('http', 'ws'):
        http_scheme, ws_scheme = 'http', 'ws'
    elif scheme in ('https', 'wss'):
        http_scheme, ws_scheme = 'https', 'wss'
    else:
        raise RequestError('invalid', f'不支持的远端地址协议: {raw_url}')
    path = parts.path.rstrip('/')
    if path.endswith('/ws'):
        path = path[:-3]
    base_url = urlunsplit((http_scheme, parts.netloc, path, '', ''))
    ws_url = urlunsplit((ws_scheme, parts.netloc, path + '/ws', '', ''))
    return base_url, ws_url


def _shell_path_expr(path: str) -> str:
    """Safely quote a POSIX target path, expanding a leading ``~/`` via ``$HOME``."""
    clean = _check_ssh_arg(path, 'dir', allow_spaces=True)
    if clean == '~':
        return '"$HOME"'
    if clean.startswith('~/'):
        rest = clean[2:]
        if not rest:
            return '"$HOME"'
        return '"$HOME"/' + shlex.quote(rest)
    return shlex.quote(clean)


async def _terminate_process(proc, *, stdin_grace: float = 2.0) -> None:
    if proc is None:
        return
    if getattr(proc, 'stdin', None) is not None:
        with contextlib.suppress(Exception):
            proc.stdin.close()
        wait_closed = getattr(proc.stdin, 'wait_closed', None)
        if callable(wait_closed):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(wait_closed(), timeout=0.5)
    if proc.returncode is not None:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=stdin_grace)
        return
    except asyncio.TimeoutError:
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=1.5)
        return
    except asyncio.TimeoutError:
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=1.5)


class _PeerChannel:
    """Per-peer authenticated WebSocket channel to a host's remote server."""

    def __init__(self, peer, host_id: str, host_name: str, ws):
        self.peer = peer
        self.host_id = host_id
        self.host_name = host_name
        self.ws = ws
        self.pending: dict[str, asyncio.Future] = {}
        self.seq = 0
        self.closed = False
        self.reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            async for msg in self.ws:
                if msg.type == WSMsgType.BINARY:
                    data = msg.data
                    if isinstance(data, (bytes, bytearray)) and data.startswith(b'FDP1'):
                        with contextlib.suppress(Exception):
                            await self.peer.send_packet(bytes(data))
                    continue
                if msg.type != WSMsgType.TEXT:
                    if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                        break
                    continue
                try:
                    frame = json.loads(msg.data)
                    if not isinstance(frame, dict):
                        continue
                except ValueError:
                    continue
                rid = frame.get('id')
                if isinstance(rid, str) and rid in self.pending:
                    fut = self.pending.pop(rid)
                    if not fut.done():
                        fut.set_result(frame)
                    continue
                if frame.get('op') == 'hello':
                    continue
                outbound = dict(frame)
                outbound.setdefault('hostId', self.host_id)
                with contextlib.suppress(Exception):
                    await self.peer.send(outbound)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOG.debug('Remote WS reader loop ended for host %s', self.host_id, exc_info=True)
        finally:
            self.closed = True
            err = RequestError('offline', f'远端主机 {self.host_name} 连接已断开')
            for fut in list(self.pending.values()):
                if not fut.done():
                    fut.set_exception(err)
            self.pending.clear()

    async def call(self, req: dict, *, timeout: float = 30.0) -> dict | None:
        if self.closed or self.ws.closed:
            raise RequestError('offline', f'远端主机 {self.host_name} 连接已断开')
        payload = {k: v for k, v in req.items() if k not in ('hostId', 'hostGeneration')}
        if req.get('id') is None:
            await self.ws.send_json(payload)
            return None

        self.seq += 1
        rid = f'rmt-{self.seq}'
        payload['id'] = rid
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending[rid] = fut
        try:
            await self.ws.send_json(payload)
            resp = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self.pending.pop(rid, None)
            raise RequestError('timeout', f'远端主机 {self.host_name} 操作超时') from None
        except Exception:
            self.pending.pop(rid, None)
            raise
        if resp.get('op') == 'error':
            raise RequestError(
                resp.get('code') or 'remote_error',
                resp.get('message') or f'远端主机 {self.host_name} 操作失败',
            )
        return {k: v for k, v in resp.items() if k not in ('op', 'id')}

    async def close(self) -> None:
        self.closed = True
        with contextlib.suppress(Exception):
            await self.ws.close()
        if not self.reader_task.done():
            self.reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.reader_task
        err = RequestError('offline', f'远端主机 {self.host_name} 连接已关闭')
        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_exception(err)
        self.pending.clear()


class _RemoteSession:
    """Active per-host remote worker session + tunnel + per-peer WS channels."""

    def __init__(
        self,
        host_id: str,
        base_url: str,
        token: str,
        *,
        link_path: str = 'remote-ssh',
        process=None,
        http_session: ClientSession | None = None,
        ready_info: dict | None = None,
    ):
        self.host_id = host_id
        self.base_url, self.ws_url = _normalize_base_and_ws_urls(base_url)
        self.token = token
        self.link_path = link_path
        self.process = process
        self.http_session = http_session
        self.ready_info = dict(ready_info or {})
        self.remote_plugins: list[str] = list(self.ready_info.get('plugins') or ())
        self.missing_requirements: dict[str, list[dict]] = {
            pid: list(items)
            for pid, items in (self.ready_info.get('missingRequirements') or {}).items()
            if isinstance(items, list) and items
        }
        self.peer_channels: dict[int, _PeerChannel] = {}
        self.closed = False

    def is_alive(self) -> bool:
        if self.closed:
            return False
        if self.process is not None and self.process.returncode is not None:
            return False
        return True

    async def close(self) -> None:
        self.closed = True
        channels = list(self.peer_channels.values())
        self.peer_channels.clear()
        for ch in channels:
            await ch.close()
        if self.http_session is not None:
            with contextlib.suppress(Exception):
                await self.http_session.close()
            self.http_session = None
        if self.process is not None:
            proc = self.process
            self.process = None
            await _terminate_process(proc)


class RemoteTransport:
    """On-demand headless remote server transport adapter for 'remote' and 'peer' hosts."""

    def __init__(
        self,
        kernel,
        *,
        session_factory=None,
        runner=None,
        ssh_bin: str = 'ssh',
        peer_tokens: dict[str, str] | None = None,
        rpc_timeout: float = 30.0,
        boot_timeout: float = 20.0,
    ):
        self.kernel = kernel
        self._session_factory = session_factory
        self._runner = runner or _default_exec
        self.ssh_bin = ssh_bin
        self._peer_tokens: dict[str, str] = dict(peer_tokens or {})
        self.rpc_timeout = float(rpc_timeout)
        self.boot_timeout = float(boot_timeout)
        self._sessions: dict[str, _RemoteSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, host_id: str) -> asyncio.Lock:
        lock = self._locks.get(host_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[host_id] = lock
        return lock

    @staticmethod
    def _ssh_cfg(host) -> dict:
        cfg = getattr(host, 'ssh', None)
        if not isinstance(cfg, dict) or 'host' not in cfg:
            raise RequestError('transport_unavailable', f'主机 {getattr(host, "name", "?")} 未配置 SSH 远端启动参数')
        return cfg

    @staticmethod
    def _ssh_target(cfg: dict) -> str:
        hostname = _check_ssh_arg(cfg['host'], 'host', allow_spaces=False)
        user = cfg.get('user')
        if user is not None:
            clean_user = _check_ssh_arg(user, 'user', allow_spaces=False)
            return f'{clean_user}@{hostname}'
        return hostname

    @staticmethod
    def _ssh_common_opts(cfg: dict) -> list[str]:
        opts = list(BASE_SSH_OPTS)
        port = cfg.get('port', 22)
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise RequestError('invalid', 'SSH 端口无效')
        opts.extend(['-p', str(port)])
        if cfg.get('identityFile'):
            opts.extend(['-i', _check_ssh_arg(cfg['identityFile'], 'identityFile', allow_spaces=True)])
        if cfg.get('knownHosts'):
            kh = _check_ssh_arg(cfg['knownHosts'], 'knownHosts', allow_spaces=True)
            opts.extend(['-o', f'UserKnownHostsFile={kh}'])
        if cfg.get('proxyJump'):
            jump = _check_ssh_arg(cfg['proxyJump'], 'proxyJump', allow_spaces=False)
            for hop in jump.split(','):
                if not hop or hop.startswith('-'):
                    raise RequestError('invalid', 'SSH proxyJump 配置无效')
            opts.extend(['-J', jump])
        return opts

    def build_tunnel_argv(self, host, *, local_port: int, remote_port: int) -> list[str]:
        """Build strict OpenSSH tunnel argv launching ``remote-server`` on the target."""
        if not (1 <= local_port <= 65535) or not (1 <= remote_port <= 65535):
            raise RequestError('invalid', '无效的隧道端口')
        ssh_cfg = self._ssh_cfg(host)
        remote_cfg = getattr(host, 'remote', None) or {}
        python_bin = _check_ssh_arg(remote_cfg.get('python') or 'python3', 'remote.python', allow_spaces=True)
        remote_dir = remote_cfg.get('dir')
        plugins_list = remote_cfg.get('plugins')
        if plugins_list:
            plugins_arg = ','.join(plugins_list)
        else:
            plugins_arg = DEFAULT_PLUGINS
        remote_root = normalize_remote_root(ssh_cfg.get('root'))

        launch = (
            f'exec {shlex.quote(python_bin)} -m server.cli remote-server '
            f'--port {remote_port} '
            f'--plugins {shlex.quote(plugins_arg)} '
            f'--root {shlex.quote(remote_root)}'
        )
        if remote_dir:
            launch = f'cd {_shell_path_expr(remote_dir)} && {launch}'

        argv = [self.ssh_bin, '-T']
        argv.extend(self._ssh_common_opts(ssh_cfg))
        argv.extend([
            '-o', 'ExitOnForwardFailure=yes',
            '-L', f'127.0.0.1:{local_port}:127.0.0.1:{remote_port}',
            '--',
            self._ssh_target(ssh_cfg),
            launch,
        ])
        return argv

    def build_deploy_argv(self, host, *, target_dir: str | None = None) -> list[str]:
        """Build strict OpenSSH argv to unpack a Fielddeck release tarball into ``target_dir``."""
        ssh_cfg = self._ssh_cfg(host)
        remote_cfg = getattr(host, 'remote', None) or {}
        dest = target_dir or remote_cfg.get('dir') or '~/.local/share/fielddeck-remote'
        dir_expr = _shell_path_expr(dest)
        cmd = f'mkdir -p {dir_expr} && tar -xzf - -C {dir_expr}'
        argv = [self.ssh_bin, '-T']
        argv.extend(self._ssh_common_opts(ssh_cfg))
        argv.extend(['--', self._ssh_target(ssh_cfg), cmd])
        return argv

    async def deploy_remote(
        self,
        host,
        archive_bytes: bytes,
        *,
        target_dir: str | None = None,
        timeout: float = 60.0,
    ) -> dict:
        """Stream a release tarball over SSH stdin with zero external package installs."""
        if not isinstance(archive_bytes, (bytes, bytearray)) or not archive_bytes:
            raise RequestError('invalid', '发布归档为空')
        argv = self.build_deploy_argv(host, target_dir=target_dir)
        rc, _stdout, stderr = await self._runner(argv, stdin_data=bytes(archive_bytes), timeout=timeout)
        if rc != 0:
            detail = stderr.decode('utf-8', 'replace').strip()[:200]
            raise RequestError('remote_deploy_failed', detail or f'远端部署失败 (exit {rc})')
        return {'ok': True, 'bytes': len(archive_bytes)}

    async def _fetch_health(self, session: _RemoteSession, *, retries: int = 1) -> tuple[dict, float]:
        if session.http_session is None:
            session.http_session = ClientSession(timeout=ClientTimeout(total=10))
        headers = {'X-Fielddeck-Remote-Token': session.token}
        last_exc = None
        for attempt in range(max(1, retries)):
            t0 = time.monotonic()
            try:
                async with session.http_session.get(f'{session.base_url}/health', headers=headers) as resp:
                    rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    if resp.status == 401:
                        raise RequestError('unauthorized', '远端服务令牌校验失败')
                    if resp.status != 200:
                        raise RequestError('offline', f'远端健康检查失败 (HTTP {resp.status})')
                    data = await resp.json()
                    return data, rtt_ms
            except RequestError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < retries:
                    await asyncio.sleep(0.1)
        raise RequestError('offline', f'无法连接远端服务: {last_exc}')

    def _sync_host_registry(self, host, session: _RemoteSession, *, rtt_ms: float | None) -> None:
        self.kernel.hosts.update_link(
            host.id,
            {'path': session.link_path, 'rttMs': rtt_ms, 'state': 'online'},
            online=True,
        )
        self.kernel.hosts.update_remote_info(
            host.id,
            remote_plugins=session.remote_plugins,
            missing_requirements=session.missing_requirements,
        )

    async def _boot_ssh_session(self, host) -> _RemoteSession:
        local_port = _pick_free_local_port()
        remote_cfg = getattr(host, 'remote', None) or {}
        remote_port = remote_cfg.get('port') or _pick_ephemeral_remote_port()
        token = secrets.token_urlsafe(32)
        argv = self.build_tunnel_argv(host, local_port=local_port, remote_port=remote_port)

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise RequestError('transport_unavailable', f'未找到 OpenSSH 命令: {self.ssh_bin}') from exc

        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write((token + '\n').encode('utf-8'))
            await proc.stdin.drain()

            raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=self.boot_timeout)
            if not raw_line:
                err_text = ''
                if proc.stderr is not None:
                    with contextlib.suppress(Exception):
                        err_text = (await asyncio.wait_for(proc.stderr.read(2048), timeout=1.0)).decode('utf-8', 'replace').strip()
                raise RequestError('offline', err_text or f'主机 {host.name} 远端服务启动失败')

            try:
                ready = json.loads(raw_line.decode('utf-8'))
            except (UnicodeDecodeError, ValueError) as exc:
                raise RequestError('offline', f'主机 {host.name} 远端就绪握手格式无效') from exc
            if not isinstance(ready, dict) or ready.get('ready') is not True:
                raise RequestError('offline', f'主机 {host.name} 远端服务未就绪')

            session = _RemoteSession(
                host.id,
                f'http://127.0.0.1:{local_port}',
                token,
                link_path='remote-ssh',
                process=proc,
                ready_info=ready,
            )
            health, rtt_ms = await self._fetch_health(session, retries=15)
            session.remote_plugins = list(health.get('plugins') or session.remote_plugins)
            session.missing_requirements = {
                pid: list(items)
                for pid, items in (health.get('missingRequirements') or session.missing_requirements).items()
                if isinstance(items, list) and items
            }
            self._sync_host_registry(host, session, rtt_ms=rtt_ms)
            return session
        except Exception:
            await _terminate_process(proc)
            self.kernel.hosts.update_link(host.id, {'path': 'remote-ssh', 'state': 'offline'}, online=False)
            raise

    async def _connect_peer_session(self, host) -> _RemoteSession:
        token = self._peer_tokens.get(host.id)
        if not token or len(token) < MIN_TOKEN_LEN or not host.endpoints:
            raise RequestError('transport_unavailable', f'主机 {host.name} 尚未配置对端访问令牌或端点')
        endpoint = host.endpoints[0]
        session = _RemoteSession(
            host.id,
            endpoint.url,
            token,
            link_path=endpoint.kind,
        )
        try:
            health, rtt_ms = await self._fetch_health(session, retries=1)
            session.remote_plugins = list(health.get('plugins') or ())
            session.missing_requirements = {
                pid: list(items)
                for pid, items in (health.get('missingRequirements') or {}).items()
                if isinstance(items, list) and items
            }
            self._sync_host_registry(host, session, rtt_ms=rtt_ms)
            return session
        except Exception:
            await session.close()
            self.kernel.hosts.update_link(host.id, {'path': endpoint.kind, 'state': 'offline'}, online=False)
            raise

    async def _ensure_session(self, host) -> _RemoteSession:
        async with self._lock_for(host.id):
            existing = self._sessions.get(host.id)
            if existing is not None and existing.is_alive():
                return existing
            if existing is not None:
                await existing.close()
                self._sessions.pop(host.id, None)

            if self._session_factory is not None:
                token = secrets.token_urlsafe(32)
                created = await self._session_factory(host, token)
                if isinstance(created, _RemoteSession):
                    session = created
                elif isinstance(created, dict):
                    session = _RemoteSession(
                        host.id,
                        created['base_url'],
                        created.get('token', token),
                        link_path=created.get('link_path', 'remote-ssh'),
                        process=created.get('process'),
                        ready_info=created.get('ready_info'),
                    )
                else:
                    raise TypeError('session_factory must return _RemoteSession or dict')
                health, rtt_ms = await self._fetch_health(session, retries=5)
                session.remote_plugins = list(health.get('plugins') or session.remote_plugins)
                session.missing_requirements = {
                    pid: list(items)
                    for pid, items in (health.get('missingRequirements') or session.missing_requirements).items()
                    if isinstance(items, list) and items
                }
                self._sync_host_registry(host, session, rtt_ms=rtt_ms)
            elif host.transport == 'peer':
                session = await self._connect_peer_session(host)
            elif host.transport == 'remote':
                if getattr(host, 'ssh', None) is None:
                    raise RequestError('transport_unavailable', f'主机 {host.name} 未配置 SSH 远端启动参数')
                session = await self._boot_ssh_session(host)
            else:
                raise RequestError('transport_unavailable', f'不支持的远端传输类型: {host.transport}')

            self._sessions[host.id] = session
            return session

    async def _ensure_peer_channel(self, peer, host, session: _RemoteSession) -> _PeerChannel:
        peer_key = id(peer)
        existing = session.peer_channels.get(peer_key)
        if existing is not None and not existing.closed and not existing.ws.closed:
            return existing
        if existing is not None:
            await existing.close()
            session.peer_channels.pop(peer_key, None)

        if session.http_session is None:
            session.http_session = ClientSession(timeout=ClientTimeout(total=15))
        headers = {
            'X-Fielddeck-Remote-Token': session.token,
            'X-Fielddeck-User': peer.user.username,
            'X-Fielddeck-Role': peer.user.role,
        }
        try:
            ws = await session.http_session.ws_connect(session.ws_url, headers=headers, heartbeat=15)
        except Exception as exc:
            raise RequestError('offline', f'无法建立远端 WebSocket 通道: {exc}') from exc

        try:
            # Consume initial hello frame emitted by RemotePeer.run()
            hello_msg = await asyncio.wait_for(ws.receive(), timeout=5.0)
            if hello_msg.type != WSMsgType.TEXT:
                raise RequestError('offline', f'远端主机 {host.name} 握手异常')
        except Exception:
            with contextlib.suppress(Exception):
                await ws.close()
            raise

        channel = _PeerChannel(peer, host.id, host.name, ws)
        session.peer_channels[peer_key] = channel
        return channel

    async def invoke(self, peer, host, operation, req):
        session = await self._ensure_session(host)
        owner = getattr(operation, 'owner', None)
        if owner and owner in session.missing_requirements:
            missing_items = session.missing_requirements[owner]
            if any(item.get('required') for item in missing_items) or owner not in session.remote_plugins:
                raise RequestError('missing_requirement', format_missing_requirements(owner, missing_items))
        channel = await self._ensure_peer_channel(peer, host, session)
        return await channel.call(req, timeout=self.rpc_timeout)

    async def probe(self, host) -> dict:
        session = self._sessions.get(host.id)
        if session is not None and session.is_alive():
            try:
                health, rtt_ms = await self._fetch_health(session, retries=1)
                session.remote_plugins = list(health.get('plugins') or session.remote_plugins)
                session.missing_requirements = {
                    pid: list(items)
                    for pid, items in (health.get('missingRequirements') or {}).items()
                    if isinstance(items, list) and items
                }
                self._sync_host_registry(host, session, rtt_ms=rtt_ms)
                return dict(host.link)
            except Exception:
                self.kernel.hosts.update_link(host.id, {'path': session.link_path, 'state': 'offline'}, online=False)
                return dict(host.link)

        if host.transport == 'remote' and getattr(host, 'ssh', None) is not None:
            ssh_cfg = self._ssh_cfg(host)
            argv = [self.ssh_bin, '-T', *self._ssh_common_opts(ssh_cfg), '--', self._ssh_target(ssh_cfg), 'true']
            t0 = time.monotonic()
            try:
                rc, _out, _err = await self._runner(argv, timeout=10.0)
                rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
                if rc == 0:
                    self.kernel.hosts.update_link(
                        host.id,
                        {'path': 'remote-ssh', 'rttMs': rtt_ms, 'state': 'online'},
                        online=True,
                    )
                else:
                    self.kernel.hosts.update_link(host.id, {'path': 'remote-ssh', 'state': 'offline'}, online=False)
            except Exception:
                self.kernel.hosts.update_link(host.id, {'path': 'remote-ssh', 'state': 'offline'}, online=False)
        return dict(host.link)

    async def close_peer(self, peer) -> None:
        peer_key = id(peer)
        for session in list(self._sessions.values()):
            channel = session.peer_channels.pop(peer_key, None)
            if channel is not None:
                await channel.close()

    async def close_host(self, host_id: str) -> None:
        session = self._sessions.pop(host_id, None)
        if session is not None:
            await session.close()

    async def shutdown(self) -> None:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            await session.close()
