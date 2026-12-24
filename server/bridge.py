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
from urllib.parse import unquote, urlsplit

from aiohttp import web

import identity
from kernel import Kernel, Peer, PROJECT
from manifest import PLUGIN_ID, parse_plugin_dirs
from plugins import DEFAULT_PLUGINS

STATIC = PROJECT / 'web'
PUBLIC = frozenset({'/login.css', '/login.js'})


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
            if request.content_type != 'application/json' or request.headers.get('X-Fielddeck') != '1':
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

    async def bootstrap(self, request):
        return web.json_response(self.kernel.bootstrap(request['identity']))

    async def health(self, request):
        user = request['identity']
        return web.json_response(dict(self.kernel.bootstrap(user), ok=True, clients=len(self.kernel.clients),
                                      extensions=self.kernel.metadata(user, health=True)))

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
        app.router.add_get('/ws',self.socket)
        for path in self.kernel.streams:
            app.router.add_get(path,self.stream)
        app.router.add_get('/',self.index)
        app.router.add_get('/plugins/{plugin_id}/{tail:.+}',self.plugin_asset)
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
    parser.add_argument('--hosts',type=Path,default=Path(os.environ['FIELDDECK_HOSTS']) if os.environ.get('FIELDDECK_HOSTS') else None)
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
    kernel = Kernel(args)
    extra_dirs = [*parse_plugin_dirs(os.environ.get('FIELDDECK_PLUGIN_DIRS')), *args.plugin_dir]
    plugin_names = list(filter(None, map(str.strip, args.plugins.split(','))))
    kernel.install_all(plugin_names, extra_dirs=extra_dirs)
    web.run_app(Gateway(kernel).create_app(),host=args.host,port=args.port,ssl_context=tls,access_log=None)


if __name__=='__main__':
    main()
