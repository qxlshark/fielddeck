#!/usr/bin/env python3
"""Authenticated single-host Fielddeck gateway. No plugin-specific imports."""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict, deque
import contextlib
import ipaddress
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import ssl
import time
from urllib.parse import quote, unquote, urlsplit

from aiohttp import web

from hosts import HOST_ID_RE
import identity
from kernel import Kernel, Peer, PROJECT, RequestError
from manifest import PLUGIN_ID, parse_plugin_dirs
from plugins import DEFAULT_PLUGINS
from themes import THEME_ID_RE, parse_theme_dirs

STATIC = PROJECT / 'web'
PUBLIC = frozenset({'/login.css', '/login.js'})
DEFAULT_MAX_UPLOAD_BYTES = 512 * 1024 * 1024

_ERROR_HTTP_STATUS = {
    'forbidden': 403,
    'restricted': 403,
    'not_found': 404,
    'host_unknown': 404,
    'exists': 409,
    'conflict': 409,
    'not_empty': 409,
    'size': 413,
    'invalid': 400,
    'unsupported': 501,
    'transport_unavailable': 503,
    'offline': 503,
    'timeout': 504,
}


_INLINE_IMAGE_TYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.webp': 'image/webp',
}


def _content_disposition(filename: str, *, inline: bool = False) -> str:
    ascii_name = re.sub(r'[^A-Za-z0-9._-]', '_', filename)[:128] or 'download'
    encoded = quote(filename, safe='')
    kind = 'inline' if inline else 'attachment'
    return f'{kind}; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


def _max_upload_bytes() -> int:
    raw = os.environ.get('FIELDDECK_MAX_UPLOAD_BYTES')
    if not raw:
        return DEFAULT_MAX_UPLOAD_BYTES
    try:
        value = int(raw)
        if value > 0:
            return value
    except ValueError:
        pass
    return DEFAULT_MAX_UPLOAD_BYTES


def same_origin(request):
    try:
        origin = urlsplit(request.headers.get('Origin', ''))
        return (origin.scheme == request.scheme and origin.netloc.lower() == request.host.lower()
                and not (origin.path or origin.query or origin.fragment))
    except ValueError:
        return False


def error(message, status):
    return web.json_response({'error': message}, status=status)


class Gateway:
    def __init__(self, kernel):
        self.kernel = kernel
        self.streams = {}
        self.attempts = defaultdict(deque)
        self.password_slots = asyncio.Semaphore(3)

    @web.middleware
    async def authenticate(self, request, handler):
        if not request.secure:
            try:
                local = ipaddress.ip_address(request.remote or '').is_loopback
            except ValueError:
                local = False
            if not local:
                return error('请通过 HTTPS 访问', 403)
        if (request.method not in ('GET','HEAD') or request.path in self.kernel.streams
                or request.path == '/ws' or request.headers.get('Upgrade')):
            if not same_origin(request):
                return error('请求来源不匹配', 403)
        if request.method == 'POST':
            if request.path == '/api/files/upload':
                if request.content_type != 'application/octet-stream' or request.headers.get('X-Fielddeck') != '1':
                    return error('需要同源二进制上传请求', 403)
            elif request.content_type != 'application/json' or request.headers.get('X-Fielddeck') != '1':
                return error('需要同源 JSON 请求', 403)
        if request.path in PUBLIC or request.path == '/api/login':
            return await handler(request)
        key = request.cookies.get(identity.COOKIE)
        user = await asyncio.to_thread(identity.lookup, key) if key else None
        if not user or user.first and request.path not in ('/api/password','/api/logout'):
            if request.path == '/':
                return web.FileResponse(STATIC / 'login.html')
            return error('请先登录', 401)
        request['identity'] = user
        request['track'] = lambda ws: self.streams.__setitem__(ws, (key, user))
        if request.path.startswith('/plugins/'):
            parts = request.path.split('/')
            name = parts[2] if len(parts) > 2 else ''
            if name not in self.kernel.enabled(user):
                return error('插件未启用或权限不足', 403)
        return await handler(request)

    @staticmethod
    async def body(request):
        if request.content_length and request.content_length > 8192:
            raise web.HTTPBadRequest()
        try:
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError()
        except (UnicodeError, ValueError, RecursionError):
            raise web.HTTPBadRequest() from None
        return data

    @staticmethod
    def session_response(result):
        key, ttl, first = result
        response = web.json_response({'changeRequired':first})
        response.set_cookie(identity.COOKIE, key, path='/', secure=True, httponly=True,
                            samesite='Strict', max_age=ttl)
        return response

    def limited(self, request):
        now = time.monotonic()
        bucket = self.attempts[request.remote]
        while bucket and bucket[0] < now - 60:
            bucket.popleft()
        if len(bucket) >= 10:
            return True
        bucket.append(now)
        return False

    async def login(self, request):
        data = await self.body(request)
        name, password = data.get('username'), data.get('password')
        if not isinstance(name, str) or not isinstance(password, str) or len(name)>64 or len(password)>512:
            return error('账号或密码不正确', 401)
        if self.limited(request):
            return error('尝试次数过多，请一分钟后重试', 429)
        async with self.password_slots:
            result = await asyncio.to_thread(identity.sign_in, name.strip(), password, data.get('remember') is True)
        if not result:
            return error('账号或密码不正确', 401)
        previous = request.cookies.get(identity.COOKIE)
        if previous:
            await asyncio.to_thread(identity.sign_out, previous)
            await self.disconnect(lambda key, _: key == previous)
        self.attempts.pop(request.remote, None)
        return self.session_response(result)

    async def password(self, request):
        data = await self.body(request)
        old = data.get('current', '')
        if not isinstance(old,str) or len(old)>512:
            return error('当前密码不正确',400)
        if self.limited(request):
            return error('尝试次数过多，请一分钟后重试', 429)
        async with self.password_slots:
            try:
                result = await asyncio.to_thread(identity.change_password, request.cookies[identity.COOKIE], old, data.get('password'))
            except ValueError as e:
                return error(str(e),400)
        self.attempts.pop(request.remote, None)
        await self.disconnect(lambda _, user: user.user_id == request['identity'].user_id)
        return self.session_response(result)

    async def logout(self, request):
        cookie = request.cookies[identity.COOKIE]
        await asyncio.to_thread(identity.sign_out, cookie)
        await self.disconnect(lambda key, _: key == cookie)
        response = web.json_response({'ok':True})
        response.set_cookie(identity.COOKIE, '', max_age=0, path='/', secure=True, httponly=True, samesite='Strict')
        return response

    async def disconnect(self, match, code=4001):
        sockets = [ws for ws,(key,user) in tuple(self.streams.items()) if match(key,user)]
        await asyncio.gather(*(ws.close(code=code, message=b'Session ended') for ws in sockets), return_exceptions=True)
        for ws in sockets:
            self.streams.pop(ws,None)

    async def revalidate(self):
        while True:
            await asyncio.sleep(2)
            for key, old in set(self.streams.values()):
                try:
                    user = await asyncio.to_thread(identity.lookup, key)
                except Exception:
                    logging.exception('Unable to revalidate session')
                    user = None
                if user != old:
                    await self.disconnect(lambda k, _: k == key)

    async def index(self, _):
        return web.FileResponse(STATIC / 'index.html')

    async def plugin_asset(self, request):
        plugin_id = request.match_info['plugin_id']
        tail = request.match_info['tail']
        if not PLUGIN_ID.fullmatch(plugin_id) or plugin_id not in self.kernel.enabled(request['identity']):
            return error('插件未启用或权限不足', 403)
        raw_decoded = unquote(request.raw_path.split('?', 1)[0])
        if '\x00' in tail or '\\' in tail or '\x00' in raw_decoded or '\\' in raw_decoded:
            return error('路径无效', 403)
        if any(seg == '..' for seg in raw_decoded.split('/')):
            return error('路径无效', 403)
        parts = PurePosixPath(tail).parts
        if not parts or any(p in ('', '.', '..') or p.startswith('/') for p in parts):
            return error('路径无效', 403)
        manifest = self.kernel.manifests.get(plugin_id)
        if manifest is not None:
            if manifest.scope == 'server' or manifest.client_dir is None:
                return error('插件未提供前端资源', 404)
            base_dir = manifest.client_dir
        else:
            base_dir = STATIC / 'plugins' / plugin_id
        try:
            base = base_dir.resolve(strict=True)
        except OSError:
            return error('文件不存在', 404)
        current = base
        for part in parts:
            current = current / part
            if current.is_symlink():
                return error('禁止访问符号链接', 403)
        try:
            target = current.resolve(strict=True)
        except OSError:
            return error('文件不存在', 404)
        if not target.is_relative_to(base) or not target.is_file():
            return error('文件不存在', 404)
        return web.FileResponse(target)

    async def theme_asset(self, request):
        theme_id = request.match_info['theme_id']
        tail = request.match_info['tail']
        if not THEME_ID_RE.fullmatch(theme_id):
            return error('主题标识无效', 403)
        raw_decoded = unquote(request.raw_path.split('?', 1)[0])
        if '\x00' in tail or '\\' in tail or '\x00' in raw_decoded or '\\' in raw_decoded:
            return error('路径无效', 403)
        if any(seg == '..' for seg in raw_decoded.split('/')):
            return error('路径无效', 403)
        parts = PurePosixPath(tail).parts
        if not parts or any(p in ('', '.', '..') or p.startswith('/') for p in parts):
            return error('路径无效', 403)
        try:
            target = self.kernel.themes.resolve_asset(theme_id, tail)
        except PermissionError:
            return error('禁止访问此主题资源', 403)
        except FileNotFoundError:
            return error('主题资源不存在', 404)
        except ValueError:
            return error('主题资源无效或超过大小限制', 403)
        return web.FileResponse(target)

    async def bootstrap(self, request):
        return web.json_response(self.kernel.bootstrap(request['identity']))

    async def health(self, request):
        user = request['identity']
        return web.json_response(dict(self.kernel.bootstrap(user), ok=True, clients=len(self.kernel.clients),
                                      extensions=self.kernel.metadata(user, health=True)))

    async def file_download(self, request):
        user = request['identity']
        if not self.kernel.allowed(user, 'files.read'):
            return error('当前账号没有文件读取权限', 403)
        host_id = request.query.get('hostId', 'local')
        if not HOST_ID_RE.fullmatch(host_id):
            return error('无效的主机标识', 400)
        rel_path = request.query.get('path', '')
        if not rel_path:
            return error('缺少文件路径', 400)

        stream = None
        try:
            if host_id == 'local':
                from plugins.files.manage import download_file as local_download
                filename, size, stream = await asyncio.to_thread(local_download, self.kernel.root, rel_path)
            else:
                host = self.kernel.hosts.get(host_id)
                if host is None:
                    return error(f'未知主机: {host_id}', 404)
                if not self.kernel.hosts.allowed(user, host_id):
                    return error('当前账号无权访问此主机', 403)
                if host.capabilities and 'files.read' not in host.capabilities:
                    return error(f'主机 {host.name} 未开放文件读取能力', 403)
                adapter = self.kernel.hosts.get_transport(host.transport)
                dl_fn = getattr(adapter, 'download_file', None) if adapter is not None else None
                if not callable(dl_fn):
                    return error(f'主机 {host.name} 的传输适配器不支持文件下载', 503)
                filename, size, stream = await dl_fn(host, rel_path)

            want_inline = request.query.get('inline') == '1'
            inline_mime = _INLINE_IMAGE_TYPES.get(Path(filename).suffix.lower()) if want_inline else None
            response = web.StreamResponse(
                status=200,
                headers={
                    'Content-Type': inline_mime or 'application/octet-stream',
                    'Content-Disposition': _content_disposition(filename, inline=bool(inline_mime)),
                    'Content-Length': str(size),
                    'X-Content-Type-Options': 'nosniff',
                },
            )
            await response.prepare(request)
            while True:
                chunk = await asyncio.to_thread(stream.read, 65536)
                if not chunk:
                    break
                await response.write(chunk)
            await response.write_eof()
            return response
        except RequestError as exc:
            return error(str(exc), _ERROR_HTTP_STATUS.get(exc.code, 400))
        except FileNotFoundError:
            return error('文件不存在', 404)
        except ValueError as exc:
            return error(str(exc), 400)
        except OSError as exc:
            return error(exc.strerror or '文件读取失败', 500)
        finally:
            if stream is not None:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(stream.close)

    async def file_upload(self, request):
        user = request['identity']
        if not self.kernel.allowed(user, 'files.write'):
            return error('当前账号没有文件写入权限', 403)
        host_id = request.query.get('hostId', 'local')
        if not HOST_ID_RE.fullmatch(host_id):
            return error('无效的主机标识', 400)
        rel_dir = request.query.get('path', '/')
        filename = request.query.get('name', '')
        overwrite = request.query.get('overwrite', '1') != '0'
        if not filename:
            return error('缺少上传文件名', 400)
        max_bytes = _max_upload_bytes()
        if request.content_length is not None and request.content_length > max_bytes:
            return error(f'上传文件超过上限 ({max_bytes} 字节)', 413)

        try:
            if host_id == 'local':
                from plugins.files.manage import upload_file as local_upload
                result = await local_upload(
                    self.kernel.root, rel_dir, filename, request.content, max_bytes, overwrite=overwrite
                )
            else:
                host = self.kernel.hosts.get(host_id)
                if host is None:
                    return error(f'未知主机: {host_id}', 404)
                if not self.kernel.hosts.allowed(user, host_id):
                    return error('当前账号无权访问此主机', 403)
                if host.capabilities and 'files.write' not in host.capabilities:
                    return error(f'主机 {host.name} 未开放文件写入能力', 403)
                adapter = self.kernel.hosts.get_transport(host.transport)
                ul_fn = getattr(adapter, 'upload_file', None) if adapter is not None else None
                if not callable(ul_fn):
                    return error(f'主机 {host.name} 的传输适配器不支持文件上传', 503)
                result = await ul_fn(
                    host, rel_dir, filename, request.content, max_bytes, overwrite=overwrite
                )
            return web.json_response({'ok': True, 'path': result['path'], 'size': result['size']})
        except RequestError as exc:
            return error(str(exc), _ERROR_HTTP_STATUS.get(exc.code, 400))
        except FileNotFoundError:
            return error('目标目录不存在', 404)
        except ValueError as exc:
            return error(str(exc), 400)
        except OSError as exc:
            return error(exc.strerror or '文件写入失败', 500)

    async def socket(self, request):
        ws = web.WebSocketResponse(heartbeat=15,max_msg_size=2*1024*1024,compress=True)
        await ws.prepare(request)
        request['track'](ws)
        try:
            await Peer(self.kernel, ws, request['identity']).run()
        finally:
            self.streams.pop(ws,None)
        return ws

    async def stream(self, request):
        spec = self.kernel.streams[request.path]
        if not self.kernel.allowed(request['identity'], spec.permission):
            return error('没有流访问权限',403)
        try:
            return await spec.handler(request)
        finally:
            for ws in list(self.streams):
                if ws.closed:
                    self.streams.pop(ws,None)

    @staticmethod
    async def headers(request, response):
        # Also track dedicated plugin channels that omitted the explicit hook.
        if isinstance(response, web.WebSocketResponse) and 'track' in request:
            request['track'](response)
        socket_origin = ''
        if re.fullmatch(r'(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:.]+\])(?::[0-9]{1,5})?', request.host):
            socket_origin = ('wss://' if request.secure else 'ws://') + request.host
        response.headers.update({
            'X-Content-Type-Options':'nosniff', 'Referrer-Policy':'no-referrer',
            'Cache-Control':'private, no-store', 'X-Frame-Options':'DENY',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                      "img-src 'self' data: blob: https://*.tile.openstreetmap.org https://tile.openstreetmap.org; "
                                      f"connect-src 'self' {socket_origin} https://*.tile.openstreetmap.org https://tile.openstreetmap.org; "
                                      "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        })

    async def startup(self, _):
        await self.kernel.emit('startup')
        self.watch = asyncio.create_task(self.revalidate())

    async def shutdown(self, _):
        self.watch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.watch
        await self.disconnect(lambda *_: True, code=1001)
        await self.kernel.shutdown()

    def create_app(self):
        app = web.Application(middlewares=[self.authenticate],client_max_size=8192)
        app.router.add_post('/api/login',self.login)
        app.router.add_post('/api/logout',self.logout)
        app.router.add_post('/api/password',self.password)
        app.router.add_get('/api/bootstrap',self.bootstrap)
        app.router.add_get('/api/health',self.health)
        app.router.add_get('/api/files/download',self.file_download)
        app.router.add_post('/api/files/upload',self.file_upload)
        app.router.add_get('/ws',self.socket)
        for path in self.kernel.streams:
            app.router.add_get(path,self.stream)
        app.router.add_get('/',self.index)
        app.router.add_get('/plugins/{plugin_id}/{tail:.+}',self.plugin_asset)
        app.router.add_get('/themes/{theme_id}/{tail:.+}',self.theme_asset)
        app.router.add_static('/',STATIC,follow_symlinks=False)
        app.on_response_prepare.append(self.headers)
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)
        return app


def default_state_dir():
    canonical = Path.home() / '.config/fielddeck/identity'
    legacy = Path.home() / '.config/robot-console/identity'
    if canonical.exists() or not legacy.exists():
        return canonical
    return legacy


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--root',type=Path,default=PROJECT)
    parser.add_argument('--state',type=Path,default=default_state_dir())
    parser.add_argument('--plugins',default=os.environ.get('FIELDDECK_PLUGINS',DEFAULT_PLUGINS))
    parser.add_argument('--plugin-dir',action='append',default=[],type=Path)
    parser.add_argument('--theme-dir',action='append',default=[],type=Path)
    parser.add_argument('--hosts',type=Path,default=Path(os.environ['FIELDDECK_HOSTS']) if os.environ.get('FIELDDECK_HOSTS') else None)
    parser.add_argument('--presets',type=Path,default=Path(os.environ['FIELDDECK_PRESETS']) if os.environ.get('FIELDDECK_PRESETS') else None)
    parser.add_argument('--mode',default=os.environ.get('FIELDDECK_MODE',os.environ.get('ROBOT_CONSOLE_MODE','simulation')))
    parser.add_argument('--cert',type=Path)
    parser.add_argument('--key',type=Path)
    args, args.extra = parser.parse_known_args()
    if bool(args.cert)!=bool(args.key) or not args.cert and args.host not in ('127.0.0.1','::1','localhost'):
        parser.error('局域网访问需要同时指定 --cert 与 --key')
    if args.state.resolve().is_relative_to(args.root.resolve()):
        parser.error('认证目录必须在文件工作目录之外')
    tls = None
    if args.cert:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(args.cert,args.key)
    logging.basicConfig(level=logging.INFO)
    identity.configure(args.state)
    default_themes = Path.home() / '.config/fielddeck/themes'
    args.theme_dirs = [*parse_theme_dirs(os.environ.get('FIELDDECK_THEME_DIRS')), *args.theme_dir]
    if default_themes.is_dir():
        args.theme_dirs.append(default_themes)
    kernel = Kernel(args)
    extra_dirs = [*parse_plugin_dirs(os.environ.get('FIELDDECK_PLUGIN_DIRS')), *args.plugin_dir]
    plugin_names = list(filter(None, map(str.strip, args.plugins.split(','))))
    kernel.install_all(plugin_names, extra_dirs=extra_dirs)
    web.run_app(Gateway(kernel).create_app(),host=args.host,port=args.port,ssl_context=tls,access_log=None)


if __name__=='__main__':
    main()
