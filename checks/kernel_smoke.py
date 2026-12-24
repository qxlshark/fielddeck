"""Run with python checks/kernel_smoke.py. Ephemeral Django users, no hardware."""
import asyncio
import pathlib
import secrets
import sys
import tempfile
from types import SimpleNamespace

from aiohttp import ClientSession, DummyCookieJar, WSMsgType, web
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]/'server'))
import identity
from bridge import Gateway
from kernel import Kernel


def example(api):
    api.capability('example.read', roles=['operator','viewer'])
    api.capability('example.write', roles=['operator'])

    async def echo(peer, req):
        return {'echo':peer.user.role}
    api.operation('echo', 'example.read', echo, background=True)
    api.operation('write', 'example.write', echo)

    async def stream(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        # The kernel itself must track every upgraded plugin socket.
        async for _ in ws:
            pass
        return ws
    api.stream('/media','example.read',stream)


async def run(root, pwd):
    kernel = Kernel(SimpleNamespace(root=root))
    kernel.install('example', example)
    assert list(kernel.plugins) == ['example']
    gateway = Gateway(kernel)
    async with TestServer(gateway.create_app(),host='127.0.0.1') as server, ClientSession(cookie_jar=DummyCookieJar()) as client:
        url=server.make_url
        base={'Origin':str(url('/').origin()),'X-Fielddeck':'1'}
        async def login(name, password, remember=True):
            r=await client.post(url('/api/login'),json={'username':name,'password':password,'remember':remember},headers=base)
            assert r.status==200, r.status
            cookie=r.cookies[identity.COOKIE]
            assert cookie['secure'] and cookie['httponly'] and cookie['samesite']=='Strict'
            assert int(cookie['max-age'])==(600 if (await r.json())['changeRequired'] else (604800 if remember else 43200))
            return dict(base, Cookie=identity.COOKIE+'='+cookie.value)
        for path in ('/ws','/media','/app.js','/api/health','/api/bootstrap','/index.html'):
            assert (await client.get(url(path),headers=base)).status==401,path
        assert (await client.post(url('/api/login'),json={})).status==403
        assert (await client.post(url('/api/login'),json={'username':'admin','password':'wrong'},headers=base)).status==401
        first = await login('admin',pwd)
        assert (await client.get(url('/api/bootstrap'),headers=first)).status==401
        r=await client.post(url('/api/password'),json={'current':pwd,'password':secrets.token_urlsafe(25)},headers=first)
        assert r.status==200, await r.text()
        changed=dict(base,Cookie=identity.COOKIE+'='+r.cookies[identity.COOKIE].value)
        assert (await client.get(url('/api/bootstrap'),headers=changed)).status==200
        assert (await client.get(url('/api/bootstrap'),headers=first)).status==401
        for name in ('operator','viewer'):
            hdr=await login(name,pwd)
            bad=dict(hdr,Origin='https://wrong.invalid')
            assert (await client.get(url('/media'),headers=bad)).status==403
            assert (await client.get(url('/ws'),headers=bad)).status==403
            assert (await client.post(url('/api/logout'),headers=bad,json={})).status==403
            for path in ['/api/health','/api/bootstrap','/app.js']:
                assert (await client.get(url(path),headers=hdr)).status==200
            ws=await client.ws_connect(url('/ws'),headers=hdr)
            video=await client.ws_connect(url('/media'),headers=hdr)
            assert (await ws.receive_json())['user']['role']==name
            await ws.send_json({'op':'echo','id':'echo-test'})
            assert (await ws.receive_json())['echo']==name
            await ws.send_json({'op':'write'})
            reply=await ws.receive_json()
            assert reply.get('code')=='forbidden' if name=='viewer' else reply['echo']==name
            await ws.send_json({'op':'auth'})
            assert (await ws.receive_json())['code']=='unknown'
            async def end():
                if name=='operator':
                    from django.contrib.auth.models import User
                    await asyncio.to_thread(lambda:identity.revoke(User.objects.get(username=name)))
                else:
                    assert (await client.post(url('/api/logout'),headers=hdr,json={})).status==200
            async def closed(client_ws):
                m=await client_ws.receive(timeout=5)
                assert m.type==WSMsgType.CLOSE and m.data==4001,(m.type,m.data)
            await asyncio.gather(end(),closed(ws),closed(video))
            assert (await client.get(url('/api/health'),headers=hdr)).status==401
        # Expire an isolated session without changing the machine clock.
        hdr=await login('viewer', pwd, remember=False)
        ws=await client.ws_connect(url('/ws'),headers=hdr)
        assert (await ws.receive_json())['user']['role']=='viewer'
        @identity.database
        def expire():
            req=identity.session_request(hdr['Cookie'].split('=',1)[1])
            req.session['deadline']=1
            req.session.save()
        await asyncio.to_thread(expire)
        await closed(ws)
        assert (await client.get(url('/api/bootstrap'),headers=hdr)).status==401
        print('PASS: initial, 12 h and 7 d cookie lifetimes, forced session expiration closes active connections')
    print('PASS: login, forced change, roles, WebSocket origin, active stream revocation, logout')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        folder=pathlib.Path(tmp)
        identity.configure(folder/'identity')
        secret=secrets.token_urlsafe(22)
        for role in identity.ROLES:
            identity.create_user(role,secret,role,initial=role=='admin')
        asyncio.run(run(folder,secret))
        from django.db import connections
        connections.close_all()
