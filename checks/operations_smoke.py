"""Opt-in test for an isolated local Jetson deployment and owned disposable user unit."""
from __future__ import annotations
import argparse
import asyncio
import itertools
from pathlib import Path
import ssl
import sys
import tempfile

from aiohttp import ClientSession, DummyCookieJar, TCPConnector, WSMsgType

UNIT='fielddeck-test.service'
MARKER='FIELDDECK_QA_FIXTURE_STARTED'
ROOT=Path(__file__).resolve().parents[1]


class Client:
    def __init__(self, ws):
        self.ws=ws
        self.index=itertools.count()
        self.inbox=[]

    async def receive(self, matches, timeout=12):
        async def read():
            while True:
                msg=await self.ws.receive_json()
                if matches(msg):
                    return msg
                if msg['op'] in ('services.log','pty-data'):
                    self.inbox.append(msg)
        return await asyncio.wait_for(read(),timeout)

    async def call(self, op, *, denied=None, **fields):
        rid=fields.pop('id',str(next(self.index)))
        await self.ws.send_json(dict(op=op,id=rid,**fields))
        response=await self.receive(lambda m:m.get('id')==rid and m['op'] in ('error',op))
        if denied:
            assert response.get('code')==denied,(op,response.get('code'))
        else:
            assert response['op']==op,(op,response.get('code'),response.get('message'))
        return response


async def service_smoke(peer):
    async def info():
        response=await peer.call('services.list',scope='user')
        return next(r for r in response['units'] if r['unit']==UNIT)
    unit=await info()
    assert unit['description']=='Fielddeck temporary QA fixture 0.1.0' and unit['managed']
    assert unit['active']!='active' and unit['enabled']!='enabled'
    async def action(verb):
        await peer.call('services.action',scope='user',unit=UNIT,action=verb,confirm=True)
        return await info()
    await peer.call('services.action',scope='user',unit=UNIT,action='start',confirm=False,denied='invalid')
    await peer.call('services.action',scope='user',unit='fielddeck-qa-unmanaged.service',
                    action='start',confirm=True,denied='forbidden')
    try:
        assert (await action('enable'))['enabled']=='enabled'
        assert (await action('start'))['active']=='active'
        await peer.call('services.follow',scope='user',unit=UNIT,stream='test-stream')
        def marker(m):
            return m['op']=='services.log' and any(MARKER in l['message'] for l in m['lines'])
        if not any(marker(m) for m in peer.inbox):
            await peer.receive(marker)
        peer.inbox.clear()
        assert (await action('restart'))['active']=='active'
        if not any(marker(m) for m in peer.inbox):
            await peer.receive(marker)
        await peer.call('services.unfollow',stream='test-stream')
    finally:
        try:
            assert (await action('stop'))['active']!='active'
        finally:
            assert (await action('disable'))['enabled']=='disabled'
    print('PASS: unit allowlist, confirmation, enable, start, live journal, restart, stop, disable')


async def admin_smoke(peer,fixture):
    await peer.call('system.snapshot')
    await asyncio.sleep(.65)
    status=await peer.call('system.snapshot',processes=True,connections=True)
    assert status['processes'] and status['memory']['available']>0
    assert status['network'] and status['cpu']
    services=await peer.call('services.list',scope='system')
    assert len(services['units'])>0
    print('PASS: system telemetry, processes, network, system units',len(status['processes']),len(services['units']))
    with tempfile.TemporaryDirectory(dir=ROOT,prefix='qa-files-') as tmp:
        f=Path(tmp)/'probe.txt'
        f.write_bytes('一\r\n'.encode())
        path='/'+str(f.relative_to(ROOT))
        original=await peer.call('read',path=path)
        await peer.call('write',path=path,text='二\n',version=original['version'])
        assert f.read_bytes()=='二\r\n'.encode()
        await peer.call('write',path=path,text='三',version=original['version'],denied='conflict')
        assert f.read_bytes()=='二\r\n'.encode()
    print('PASS: UTF-8 file read, write, CRLF preservation, stale revision rejection')
    await peer.call('pty-open',id='qa-pty',command='printf "FIELDDECK_%d\\n" "$((6*7))"')
    def marker(m):
        return m['op']=='pty-data' and 'FIELDDECK_42' in m.get('data','')
    if not any(marker(m) for m in peer.inbox):
        await peer.receive(marker)
    await peer.ws.send_json({'op':'pty-close','id':'qa-pty'})
    print('PASS: real Linux PTY with command and output')
    if fixture:
        await service_smoke(peer)


async def run(args,password):
    origin=f'https://127.0.0.1:{args.port}'
    tls=ssl.create_default_context(cafile=str(args.cert))
    async with ClientSession(connector=TCPConnector(ssl=tls),cookie_jar=DummyCookieJar()) as session:
        for role in ('viewer','operator','admin'):
            name='bench' if role=='admin' else role
            hdr={'Origin':origin,'X-Fielddeck':'1'}
            r=await session.post(origin+'/api/login',headers=hdr,json=dict(username=name,password=password))
            assert r.status==200,(role,r.status)
            hdr['Cookie']='__Host-fielddeck='+r.cookies['__Host-fielddeck'].value
            socket=await session.ws_connect(origin+'/ws',headers=hdr,max_msg_size=8*1024*1024)
            hello=await socket.receive_json()
            assert hello['user']['role']==role
            if args.no_ros:
                assert 'ros2' not in hello['plugins']
                assert (await session.get(origin+'/video',headers=hdr)).status==404
            peer=Client(socket)
            try:
                if role=='admin':
                    await admin_smoke(peer,args.fixture)
                else:
                    assert 'terminal' not in hello['plugins'] and 'files' not in hello['plugins']
                    await peer.call('system.snapshot',processes=True)
                    await peer.call('services.list',scope='user')
                    for op in ('files','read','write','tasks','pty-open','services.action','services.follow'):
                        await peer.call(op,denied='forbidden')
                    await peer.call('system.snapshot',connections=True,denied='forbidden')
                    if 'ros2' in hello['plugins'] and role=='viewer':
                        for op in ('cmd','stop','goal'):
                            await peer.call(op,denied='forbidden')
                    print('PASS:',role,'can monitor, forbidden operations rejected')
            finally:
                await socket.close()
                await session.post(origin+'/api/logout',headers=hdr,json={})


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,required=True)
    parser.add_argument('--fixture',action='store_true',help='Control only the disposable Fielddeck test service')
    parser.add_argument('--no-ros',action='store_true')
    default_cert=Path.home()/'.config/fielddeck/server.crt'
    legacy_cert=Path.home()/'.config/robot-console/server.crt'
    parser.add_argument('--cert',type=Path,default=default_cert if default_cert.exists() or not legacy_cert.exists() else legacy_cert)
    args=parser.parse_args()
    if args.port==8765:
        parser.error('Use a dedicated test deployment')
    asyncio.run(run(args,sys.stdin.readline().strip()))
