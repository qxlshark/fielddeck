"""Run with python checks/hosts_smoke.py. Verifies Multi-Host Registry, strict validation,
credential stripping, no-fallback remote routing, generation guard, and transport cleanup."""
import asyncio
import json
import pathlib
import secrets
import sys
import tempfile
from types import SimpleNamespace

from aiohttp import ClientSession, DummyCookieJar
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'server'))
import identity
from bridge import Gateway
from hosts import HostEndpoint, HostRegistry, validate_endpoint_url
from kernel import Kernel, RequestError


def assert_raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type:
        return
    raise AssertionError(f'Expected {exc_type.__name__} from {fn}')


def test_registry_validation(tmp: pathlib.Path):
    reg = HostRegistry(hostname='deck-local')
    assert reg.get('local') is not None
    assert reg.get('local').name == 'deck-local'
    assert reg.get('local').online is True
    assert reg.get('local').generation == 1

    # Missing optional file keeps only local
    assert reg.load_file(tmp / 'does-not-exist.json', optional=True) == []
    assert [h.id for h in reg.all()] == ['local']
    assert_raises(FileNotFoundError, reg.load_file, tmp / 'does-not-exist.json', optional=False)

    # Valid hosts.json (dict format) with endpoints sorted by priority
    valid_payload = {
        'hosts': [
            {
                'id': 'robot-b',
                'name': 'Lab Robot B',
                'site': 'lab-west',
                'transport': 'ssh',
                'roles': ['operator'],
                'ssh': {
                    'host': '192.0.2.20',
                    'port': 2222,
                    'user': 'fieldops',
                    'knownHosts': '/etc/fielddeck/known_hosts',
                    'identityFile': '/etc/fielddeck/keys/robot_b_ed25519',
                    'proxyJump': 'bastion.example.invalid',
                    'root': '/srv/robot-b',
                },
                'remote': {
                    'enabled': True,
                    'python': '/usr/bin/python3',
                    'dir': '/opt/fielddeck-remote',
                    'plugins': ['system', 'files'],
                    'port': 8766,
                },
                'endpoints': [
                    {'kind': 'frp', 'url': 'https://relay.example.invalid:8443', 'priority': 50},
                    {'kind': 'lan', 'url': 'https://192.0.2.20:8765', 'priority': 10},
                    {'kind': 'direct', 'url': 'http://127.0.0.1:18765', 'priority': 20},
                ],
                'capabilities': ['example.read'],
                'online': True,
            },
            {
                'id': 'edge-c',
                'name': 'Edge Node C',
                'site': 'field-east',
                'transport': 'remote',
                'roles': ['viewer', 'operator'],
                'endpoints': [
                    {'kind': 'tailscale', 'url': 'wss://edge-c.example.invalid/ws', 'priority': 15},
                ],
                'online': False,
            },
        ]
    }
    hosts_file = tmp / 'hosts.json'
    hosts_file.write_text(json.dumps(valid_payload), encoding='utf8')
    loaded = reg.load_file(hosts_file, optional=False)
    assert [h.id for h in loaded] == ['robot-b', 'edge-c']
    robot_b = reg.get('robot-b')
    assert [ep.kind for ep in robot_b.endpoints] == ['lan', 'direct', 'frp']
    assert robot_b.roles == frozenset({'operator', 'admin'})

    # List format also accepted
    reg_list = HostRegistry()
    reg_list.load_data([valid_payload['hosts'][1]])
    assert [h.id for h in reg_list.all()] == ['local', 'edge-c']

    # Public view strips ALL private SSH/remote filesystem credentials & paths
    admin_user = SimpleNamespace(username='admin', role='admin')
    viewer_user = SimpleNamespace(username='viewer', role='viewer')
    public_json = json.dumps(reg.list_for(admin_user))
    for secret_str in (
        '192.0.2.20:2222', 'fieldops', 'known_hosts', 'robot_b_ed25519',
        'bastion.example.invalid', '/srv/robot-b', '/usr/bin/python3',
        '/opt/fielddeck-remote', 'identityFile', 'proxyJump',
    ):
        assert secret_str not in public_json, f'Leaked private config: {secret_str}'
    assert [h['id'] for h in reg.list_for(viewer_user)] == ['local', 'edge-c']
    assert [h['id'] for h in reg.list_for(admin_user)] == ['local', 'robot-b', 'edge-c']

    # Invalid IDs, duplicate local, duplicate IDs, transport=local
    for bad_id in ('', 'Local', '1node', '../bad', 'bad space', 'a' * 40, 'local'):
        assert_raises(ValueError, reg.load_data, [{'id': bad_id, 'transport': 'peer'}])
    assert_raises(ValueError, reg.load_data, [
        {'id': 'dup-a', 'transport': 'peer'},
        {'id': 'dup-a', 'transport': 'peer'},
    ])
    assert_raises(ValueError, reg.load_data, [{'id': 'bad-local', 'transport': 'local'}])

    # SSH option injection & unsafe values rejected
    for bad_ssh in (
        {'host': '-oProxyCommand=id'},
        {'host': '192.0.2.20', 'user': '-oPermitLocalCommand=yes'},
        {'host': '192.0.2.20', 'identityFile': '-i/tmp/key'},
        {'host': '192.0.2.20', 'knownHosts': '-oStrictHostKeyChecking=no'},
        {'host': '192.0.2.20', 'proxyJump': 'jump1,-oProxyCommand=sh'},
        {'host': '192.0.2.20', 'root': '-rf'},
        {'host': '192.0.2.20\nProxyCommand=id'},
        {'host': '192.0.2.20', 'port': 99999},
        {'host': '192.0.2.20', 'unknownKey': 'x'},
    ):
        assert_raises(ValueError, reg.load_data, [{'id': 'bad-ssh', 'transport': 'ssh', 'ssh': bad_ssh}])

    # Bad endpoint URLs rejected; loopback http/ws & https/wss accepted
    for bad_url in (
        'http://192.0.2.10:8765',
        'ws://192.0.2.10:8765/ws',
        'ftp://device.example.invalid/file',
        'javascript:alert(1)',
        'https://user:pass@device.example.invalid',
        'https://',
        'https://device.example.invalid/path with space',
    ):
        assert_raises(ValueError, validate_endpoint_url, bad_url)
    for good_url in (
        'https://device.example.invalid:8765',
        'wss://device.example.invalid/ws',
        'http://127.0.0.1:8765',
        'http://localhost:8765',
        'ws://[::1]:8765/ws',
    ):
        assert validate_endpoint_url(good_url) == good_url
    assert_raises(ValueError, HostEndpoint, kind='invalid', url='https://device.example.invalid')

    # Link telemetry & online/generation transitions
    gen0 = reg.get('robot-b').generation
    reg.update_link('robot-b', {'path': 'lan', 'rttMs': 2.4, 'loss': 0.0, 'bandwidthMbps': 820.5, 'state': 'direct'})
    assert reg.get('robot-b').generation == gen0
    assert reg.get('robot-b').link['rttMs'] == 2.4
    assert reg.get('robot-b').link['updatedAt'] is not None
    reg.set_online('robot-b', False)
    assert reg.get('robot-b').generation == gen0 + 1
    reg.set_online('robot-b', False)  # no-op transition does not bump
    assert reg.get('robot-b').generation == gen0 + 1
    reg.update_link('robot-b', {'path': 'tailscale', 'rttMs': 18.2}, online=True)
    assert reg.get('robot-b').online is True
    assert reg.get('robot-b').generation == gen0 + 2
    reg.update_link('robot-b', {'path': 'frp'}, bump_generation=True)
    assert reg.get('robot-b').generation == gen0 + 3
    print('PASS: hosts.json validation, SSH injection guard, URL check, credential stripping, link & generation')
    return hosts_file


async def run_live(root: pathlib.Path, hosts_file: pathlib.Path, pwd: str):
    local_calls = []

    def example(api):
        api.capability('example.read', roles=['operator', 'viewer'])
        api.capability('example.write', roles=['operator'])

        async def read_op(peer, req):
            local_calls.append(('read', req.get('hostId', 'local')))
            return {'where': 'local', 'val': req.get('val', 0)}

        async def write_op(peer, req):
            local_calls.append(('write', req.get('hostId', 'local')))
            return {'where': 'local-write'}

        api.operation('example.read', 'example.read', read_op, background=True)
        api.operation('example.write', 'example.write', write_op)

    kernel = Kernel(SimpleNamespace(root=root, hosts=hosts_file))
    kernel.install('example', example)
    gateway = Gateway(kernel)

    async with TestServer(gateway.create_app(), host='127.0.0.1') as server, ClientSession(cookie_jar=DummyCookieJar()) as client:
        url = server.make_url
        base = {'Origin': str(url('/').origin()), 'X-Fielddeck': '1'}

        async def login(name):
            r = await client.post(url('/api/login'), json={'username': name, 'password': pwd}, headers=base)
            assert r.status == 200, await r.text()
            return dict(base, Cookie=identity.COOKIE + '=' + r.cookies[identity.COOKIE].value)

        op_hdr = await login('operator')
        vw_hdr = await login('viewer')

        # 1. /api/bootstrap includes sanitized hosts filtered by user role
        r = await client.get(url('/api/bootstrap'), headers=op_hdr)
        assert r.status == 200
        boot_op = await r.json()
        assert boot_op['hostId'] == 'local'
        assert [h['id'] for h in boot_op['hosts']] == ['local', 'robot-b', 'edge-c']
        assert 'ssh' not in json.dumps(boot_op['hosts']).replace('"transport": "ssh"', '')

        r = await client.get(url('/api/bootstrap'), headers=vw_hdr)
        boot_vw = await r.json()
        assert [h['id'] for h in boot_vw['hosts']] == ['local', 'edge-c']

        # 2. Live WS: hosts.list, hosts.link, strict no-fallback errors
        ws_vw = await client.ws_connect(url('/ws'), headers=vw_hdr)
        hello_vw = await ws_vw.receive_json()
        assert [h['id'] for h in hello_vw['hosts']] == ['local', 'edge-c']

        await ws_vw.send_json({'op': 'hosts.list', 'id': 'hl1'})
        resp = await ws_vw.receive_json()
        assert resp['op'] == 'hosts.list' and resp['id'] == 'hl1'
        assert [h['id'] for h in resp['hosts']] == ['local', 'edge-c']

        await ws_vw.send_json({'op': 'hosts.link', 'id': 'lk1', 'hostId': 'robot-b'})
        resp = await ws_vw.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'forbidden'

        await ws_vw.send_json({'op': 'example.read', 'id': 'r-forbid', 'hostId': 'robot-b'})
        resp = await ws_vw.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'forbidden'
        assert local_calls == []  # NEVER falls back to local!
        await ws_vw.close()

        # Operator WS tests
        ws_op = await client.ws_connect(url('/ws'), headers=op_hdr)
        hello_op = await ws_op.receive_json()
        assert [h['id'] for h in hello_op['hosts']] == ['local', 'robot-b', 'edge-c']

        # Unknown host -> host_unknown, never local
        await ws_op.send_json({'op': 'example.read', 'id': 'u1', 'hostId': 'ghost-host'})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'host_unknown'
        assert local_calls == []

        # Invalid hostId -> invalid
        await ws_op.send_json({'op': 'example.read', 'id': 'inv1', 'hostId': '../local'})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'invalid'
        assert local_calls == []

        # Capability whitelist enforcement on robot-b (only allows example.read, NOT example.write)
        await ws_op.send_json({'op': 'example.write', 'id': 'cap1', 'hostId': 'robot-b'})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'forbidden'
        assert local_calls == []

        # Unregistered transport adapter (remote on edge-c) -> transport_unavailable, never local
        await ws_op.send_json({'op': 'example.read', 'id': 'tr1', 'hostId': 'edge-c'})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'transport_unavailable'
        assert local_calls == []

        # Built-in SshTransport is registered automatically; unsupported custom op never falls back to local
        await ws_op.send_json({'op': 'example.read', 'id': 'tr2', 'hostId': 'robot-b'})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'unsupported'
        assert local_calls == []

        # Local op still works normally
        await ws_op.send_json({'op': 'example.read', 'id': 'loc1', 'val': 42})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'example.read' and resp['where'] == 'local' and resp['val'] == 42
        assert len(local_calls) == 1

        # 3. Register pluggable SSH transport adapter & test dispatch + generation guard + close_peer
        remote_calls = []
        closed_peers = []

        class MockSSHAdapter:
            async def invoke(self, peer, host, operation, req):
                remote_calls.append((peer.user.username, host.id, operation.owner, req.get('id')))
                if req.get('fail'):
                    raise RequestError('remote_denied', 'simulated remote error')
                return {'where': f'remote:{host.id}', 'val': req.get('val')}

            async def close_peer(self, peer):
                closed_peers.append(peer.user.username)

        kernel.hosts.register_transport('ssh', MockSSHAdapter())

        # hosts.link shows transportReady=True and updated link telemetry
        kernel.hosts.update_link('robot-b', {'path': 'lan', 'rttMs': 3.5, 'state': 'direct'})
        await ws_op.send_json({'op': 'hosts.link', 'id': 'lk2', 'hostId': 'robot-b'})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'hosts.link' and resp['hostId'] == 'robot-b'
        assert resp['transportReady'] is True and resp['link']['rttMs'] == 3.5
        gen = resp['generation']

        # Matching hostGeneration succeeds via adapter
        await ws_op.send_json({'op': 'example.read', 'id': 'rem1', 'hostId': 'robot-b', 'hostGeneration': gen, 'val': 99})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'example.read' and resp['id'] == 'rem1' and resp['hostId'] == 'robot-b'
        assert resp['where'] == 'remote:robot-b' and resp['val'] == 99
        assert len(remote_calls) == 1 and len(local_calls) == 1

        # Adapter RequestError surfaces cleanly
        await ws_op.send_json({'op': 'example.read', 'id': 'rem-err', 'hostId': 'robot-b', 'hostGeneration': gen, 'fail': True})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'remote_denied'

        # Bumping generation rejects stale hostGeneration BEFORE reaching adapter
        kernel.hosts.set_online('robot-b', False)
        kernel.hosts.set_online('robot-b', True)
        await ws_op.send_json({'op': 'example.read', 'id': 'stale1', 'hostId': 'robot-b', 'hostGeneration': gen})
        resp = await ws_op.receive_json()
        assert resp['op'] == 'error' and resp['code'] == 'stale_generation'
        assert len(remote_calls) == 2  # not incremented for stale1

        # Closing WS triggers transport adapter close_peer cleanup
        await ws_op.close()
        for _ in range(50):
            if closed_peers:
                break
            await asyncio.sleep(0.02)
        assert closed_peers == ['operator'], closed_peers
        print('PASS: live /api/bootstrap, hosts.list/link, no-fallback guards, generation guard, adapter invoke & close_peer')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        hosts_file = test_registry_validation(folder)
        identity.configure(folder / 'identity')
        secret = secrets.token_urlsafe(22)
        for role in identity.ROLES:
            identity.create_user(role, secret, role, initial=False)
        asyncio.run(run_live(folder, hosts_file, secret))
