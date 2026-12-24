"""Run with python checks/remote_transport_smoke.py. Verifies Multi-Host Layer 2:
real remote_server.py loopback subprocess, stdin-only token auth (401 on missing/wrong),
server/client scope filtering, missingRequirements reporting without auto-install,
RemoteTransport SSH tunnel/deploy argv, end-to-end RPC + FDP1 binary packet forwarding,
hosts.reportLink validation, close_peer cleanup, and stdin-EOF watchdog clean exit."""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import secrets
import struct
import sys
import tempfile
from types import SimpleNamespace

from aiohttp import ClientSession, DummyCookieJar, WSMsgType
from aiohttp.test_utils import TestServer

PROJECT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'server'))

import identity
from bridge import Gateway
from hosts import HostEntry
from kernel import Kernel, VERSION
from transports.remote import RemoteTransport

NONEXISTENT_BIN = 'fielddeck_nonexistent_sunshine_xyz'
SUNSHINE_HINT = 'Please install Sunshine manually from the official release.'


def _write_synthetic_plugins(plugin_root: pathlib.Path) -> None:
    # 1. Client-only plugin: must be skipped cleanly by headless remote_server.py
    client_dir = plugin_root / 'client_only'
    (client_dir / 'web').mkdir(parents=True)
    (client_dir / 'plugin.json').write_text(
        json.dumps({
            'id': 'client_only',
            'version': '0.3.0',
            'apiVersion': 2,
            'scope': 'client',
            'title': 'Client Only Widget',
            'clientDir': 'web',
            'clientEntry': 'index.js',
        }),
        encoding='utf-8',
    )
    (client_dir / 'web' / 'index.js').write_text('export function activate(){}\n', encoding='utf-8')

    # 2. Server plugin with missing REQUIRED external dependency
    sunshine_dir = plugin_root / 'sunshine_demo'
    sunshine_dir.mkdir(parents=True)
    (sunshine_dir / 'plugin.json').write_text(
        json.dumps({
            'id': 'sunshine_demo',
            'version': '0.3.0',
            'apiVersion': 2,
            'scope': 'server',
            'title': 'Sunshine Demo',
            'serverEntry': 'server.py',
            'externalRequirements': [
                {
                    'name': 'Sunshine Streamer',
                    'check': f'bin:{NONEXISTENT_BIN}',
                    'hint': SUNSHINE_HINT,
                    'required': True,
                }
            ],
        }),
        encoding='utf-8',
    )
    (sunshine_dir / 'server.py').write_text(
        'def setup(api):\n'
        '    api.capability("sunshine_demo.run", roles=("operator",))\n'
        '    async def start(peer, req):\n'
        '        return {"started": True}\n'
        '    api.operation("sunshine_demo.start", "sunshine_demo.run", start)\n',
        encoding='utf-8',
    )

    # 3. Server plugin supporting RPC + FDP1 binary packet streaming
    echo_dir = plugin_root / 'echo_bin'
    echo_dir.mkdir(parents=True)
    (echo_dir / 'plugin.json').write_text(
        json.dumps({
            'id': 'echo_bin',
            'version': '0.3.0',
            'apiVersion': 2,
            'scope': 'server',
            'title': 'Echo & Binary Probe',
            'serverEntry': 'server.py',
        }),
        encoding='utf-8',
    )
    (echo_dir / 'server.py').write_text(
        'import os\n'
        'def setup(api):\n'
        '    api.capability("echo_bin.read", roles=("viewer", "operator"))\n'
        '    api.topic("echo_bin.sample", "echo_bin.read")\n'
        '    async def ping(peer, req):\n'
        '        return {\n'
        '            "where": "remote-worker",\n'
        '            "pid": os.getpid(),\n'
        '            "user": peer.user.username,\n'
        '            "role": peer.user.role,\n'
        '            "echo": req.get("msg"),\n'
        '        }\n'
        '    async def stream(peer, req):\n'
        '        payload = bytes(range(1, 9))\n'
        '        pkt = api.packet({"seq": req.get("seq", 1)}, payload, topic="echo_bin.sample")\n'
        '        await peer.send_packet(pkt)\n'
        '        return {"streamed": True, "size": len(payload)}\n'
        '    api.operation("echo_bin.ping", "echo_bin.read", ping, background=True)\n'
        '    api.operation("echo_bin.stream", "echo_bin.read", stream, background=True)\n',
        encoding='utf-8',
    )


async def _spawn_remote_worker(root: pathlib.Path, plugin_root: pathlib.Path, token: str):
    env = os.environ.copy()
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = f'{PROJECT}{os.pathsep}{existing}' if existing else str(PROJECT)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        '-m',
        'server.cli',
        'remote-server',
        '--plugins',
        'system,client_only,sunshine_demo,echo_bin',
        '--root',
        str(root),
        '--port',
        '0',
        '--plugin-dir',
        str(plugin_root),
        cwd=str(PROJECT),
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write((token + '\n').encode('utf-8'))
    await proc.stdin.drain()
    raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=15.0)
    assert raw_line, f'remote-server exited early: {(await proc.stderr.read()).decode("utf-8", "replace")}'
    ready = json.loads(raw_line.decode('utf-8'))
    return proc, ready


async def test_short_token_rejected(root: pathlib.Path):
    env = os.environ.copy()
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = f'{PROJECT}{os.pathsep}{existing}' if existing else str(PROJECT)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        '-m',
        'server.cli',
        'remote-server',
        '--plugins',
        'system',
        '--root',
        str(root),
        '--port',
        '0',
        cwd=str(PROJECT),
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(b'too-short-token\n'), timeout=10.0)
    assert proc.returncode == 2, (proc.returncode, out, err)
    assert out == b''
    assert b'32' in err
    print('PASS: remote_server rejects short stdin token before binding')


async def test_ssh_tunnel_and_deploy_argv(root: pathlib.Path):
    kernel = Kernel(SimpleNamespace(root=root), register_transports=False)
    deployed_calls = []

    async def fake_runner(argv, *, stdin_data=None, timeout=15.0):
        deployed_calls.append((argv, stdin_data, timeout))
        return 0, b'', b''

    transport = RemoteTransport(kernel, runner=fake_runner)
    host = HostEntry(
        id='robot-r2',
        name='Robot R2',
        site='lab',
        transport='remote',
        roles=frozenset({'operator', 'admin'}),
        ssh={
            'host': '192.0.2.42',
            'port': 2222,
            'user': 'fieldops',
            'knownHosts': '/etc/fielddeck/known_hosts',
            'identityFile': '/etc/fielddeck/keys/r2_ed25519',
            'proxyJump': 'bastion.example.invalid',
            'root': '/srv/r2',
        },
        remote={
            'enabled': True,
            'python': '/usr/bin/python3',
            'dir': '/opt/fielddeck-remote',
            'plugins': ['system', 'files'],
            'port': 39001,
        },
    )
    tunnel_argv = transport.build_tunnel_argv(host, local_port=45001, remote_port=39001)
    assert 'BatchMode=yes' in tunnel_argv
    assert 'StrictHostKeyChecking=yes' in tunnel_argv
    assert 'ForwardAgent=no' in tunnel_argv
    assert 'ExitOnForwardFailure=yes' in tunnel_argv
    assert '127.0.0.1:45001:127.0.0.1:39001' in tunnel_argv
    assert '--' in tunnel_argv
    dash_idx = tunnel_argv.index('--')
    assert tunnel_argv[dash_idx + 1] == 'fieldops@192.0.2.42'
    remote_cmd = tunnel_argv[dash_idx + 2]
    assert 'remote-server' in remote_cmd
    assert '--port 39001' in remote_cmd
    assert '--plugins system,files' in remote_cmd
    assert '--root /srv/r2' in remote_cmd

    archive_bytes = b'fake-tar-gz-bytes-for-test'
    res = await transport.deploy_remote(host, archive_bytes)
    assert res == {'ok': True, 'bytes': len(archive_bytes)}
    assert len(deployed_calls) == 1
    dep_argv, dep_stdin, _ = deployed_calls[0]
    assert dep_stdin == archive_bytes
    assert 'StrictHostKeyChecking=yes' in dep_argv
    assert 'tar -xzf - -C' in dep_argv[-1]
    assert 'pip' not in dep_argv[-1] and 'apt' not in dep_argv[-1]
    print('PASS: RemoteTransport strict SSH tunnel argv and zero-install deploy_remote')


async def test_live_remote_server_and_transport(folder: pathlib.Path, plugin_root: pathlib.Path, pwd: str):
    token = secrets.token_urlsafe(32)
    proc, ready = await _spawn_remote_worker(folder, plugin_root, token)
    port = ready['port']
    base_url = f'http://127.0.0.1:{port}'
    ws_url = f'ws://127.0.0.1:{port}/ws'

    try:
        # 1. Verify readiness handshake payload
        assert ready['ready'] is True
        assert isinstance(port, int) and port > 0
        assert ready['version'] == VERSION
        assert 'system' in ready['plugins']
        assert 'echo_bin' in ready['plugins']
        assert 'client_only' not in ready['plugins'], 'client-only plugin must be skipped'
        assert 'sunshine_demo' not in ready['plugins'], 'missing required dep plugin must not crash or load'
        assert 'sunshine_demo' in ready['missingRequirements']
        req_item = ready['missingRequirements']['sunshine_demo'][0]
        assert req_item['check'] == f'bin:{NONEXISTENT_BIN}'
        assert req_item['hint'] == SUNSHINE_HINT
        assert req_item.get('required') is True
        assert 'echo_bin.read' in ready['capabilities']['echo_bin']
        print('PASS: remote_server readiness handshake, scope separation & missingRequirements')

        # 2. Direct token auth tests (401 on missing/wrong token; 200 on valid token)
        async with ClientSession() as raw_client:
            async with raw_client.get(f'{base_url}/health') as r:
                assert r.status == 401
            async with raw_client.get(f'{base_url}/health', headers={'X-Fielddeck-Remote-Token': 'x' * 40}) as r:
                assert r.status == 401
            async with raw_client.get(f'{base_url}/health', headers={'X-Fielddeck-Remote-Token': token}) as r:
                assert r.status == 200
                health = await r.json()
                assert health['ok'] is True
                assert health['version'] == VERSION
                assert 'sunshine_demo' in health['missingRequirements']

            # WS auth failures
            for bad_headers in ({}, {'X-Fielddeck-Remote-Token': 'wrong-' + 'z' * 40}):
                try:
                    ws_bad = await raw_client.ws_connect(ws_url, headers=bad_headers)
                    await ws_bad.close()
                    raise AssertionError('Expected 401 WS handshake rejection')
                except Exception as exc:
                    assert getattr(exc, 'status', None) == 401, exc

            # Direct WS call to blocked plugin returns missing_requirement with hint
            ws_direct = await raw_client.ws_connect(
                ws_url,
                headers={
                    'X-Fielddeck-Remote-Token': token,
                    'X-Fielddeck-User': 'operator',
                    'X-Fielddeck-Role': 'operator',
                },
            )
            hello = await ws_direct.receive_json()
            assert hello['op'] == 'hello'
            await ws_direct.send_json({'op': 'sunshine_demo.start', 'id': 'miss1'})
            err_resp = await ws_direct.receive_json()
            assert err_resp['op'] == 'error' and err_resp['code'] == 'missing_requirement', err_resp
            assert SUNSHINE_HINT in err_resp['message']
            await ws_direct.close()
        print('PASS: remote_server 401 auth guards & direct missing_requirement hint')

        # 3. End-to-end Gateway + RemoteTransport (RPC, FDP1 binary forwarding, missingRequirements, hosts.reportLink, close_peer)
        local_echo_calls = []
        hosts_file = folder / 'hosts.json'
        hosts_file.write_text(
            json.dumps({
                'hosts': [
                    {
                        'id': 'worker-a',
                        'name': 'Remote Worker A',
                        'site': 'lab-north',
                        'transport': 'remote',
                        'roles': ['operator', 'viewer'],
                        'remote': {'enabled': True, 'plugins': ['system', 'echo_bin', 'sunshine_demo']},
                        'endpoints': [
                            {'kind': 'lan', 'url': 'https://192.0.2.50:8765', 'priority': 10},
                            {'kind': 'tailscale', 'url': 'https://worker-a.example.invalid:8765', 'priority': 20},
                        ],
                        'online': False,
                    }
                ]
            }),
            encoding='utf-8',
        )

        kernel = Kernel(SimpleNamespace(root=folder, hosts=hosts_file))

        def local_echo_plugin(api):
            api.capability('echo_bin.read', roles=('viewer', 'operator'))

            async def ping(peer, req):
                local_echo_calls.append(req)
                return {'where': 'local'}

            async def stream(peer, req):
                local_echo_calls.append(req)
                return {'where': 'local'}

            api.operation('echo_bin.ping', 'echo_bin.read', ping, background=True)
            api.operation('echo_bin.stream', 'echo_bin.read', stream, background=True)

        def local_sunshine_stub(api):
            api.capability('sunshine_demo.run', roles=('operator',))

            async def start(peer, req):
                local_echo_calls.append(req)
                return {'where': 'local'}

            api.operation('sunshine_demo.start', 'sunshine_demo.run', start)

        kernel.install('echo_bin', local_echo_plugin)
        kernel.install('sunshine_demo', local_sunshine_stub)

        async def test_session_factory(host, _ephemeral):
            return {
                'base_url': base_url,
                'token': token,
                'link_path': 'remote-ssh',
                'process': proc,
                'ready_info': ready,
            }

        remote_transport = RemoteTransport(kernel, session_factory=test_session_factory)
        kernel.hosts.register_transport('remote', remote_transport)

        gateway = Gateway(kernel)
        async with TestServer(gateway.create_app(), host='127.0.0.1') as server, ClientSession(cookie_jar=DummyCookieJar()) as client:
            url = server.make_url
            base = {'Origin': str(url('/').origin()), 'X-Fielddeck': '1'}
            r = await client.post(url('/api/login'), json={'username': 'operator', 'password': pwd}, headers=base)
            assert r.status == 200
            op_hdr = dict(base, Cookie=identity.COOKIE + '=' + r.cookies[identity.COOKIE].value)

            ws = await client.ws_connect(url('/ws'), headers=op_hdr)
            hello = await ws.receive_json()
            assert hello['op'] == 'hello'

            # 3a. RPC forwarding (lazy on-demand session boot, runs on remote worker PID != gateway PID)
            await ws.send_json({'op': 'echo_bin.ping', 'id': 'p1', 'hostId': 'worker-a', 'msg': 'hello-layer2'})
            resp = await ws.receive_json()
            assert resp['op'] == 'echo_bin.ping' and resp['id'] == 'p1' and resp['hostId'] == 'worker-a', resp
            assert resp['where'] == 'remote-worker'
            assert resp['pid'] != os.getpid()
            assert resp['user'] == 'operator' and resp['role'] == 'operator'
            assert resp['echo'] == 'hello-layer2'
            assert local_echo_calls == []

            # Verify HostRegistry public_view now exposes missingRequirements & remotePlugins
            await ws.send_json({'op': 'hosts.list', 'id': 'hl1'})
            hl = await ws.receive_json()
            worker_view = next(h for h in hl['hosts'] if h['id'] == 'worker-a')
            assert worker_view['online'] is True
            assert worker_view['link']['path'] == 'remote-ssh'
            assert isinstance(worker_view['link']['rttMs'], (int, float))
            assert 'echo_bin' in worker_view['remotePlugins']
            assert 'sunshine_demo' in worker_view['missingRequirements']
            assert worker_view['missingRequirements']['sunshine_demo'][0]['hint'] == SUNSHINE_HINT

            # 3b. Missing external requirement error surfaced through RemoteTransport with hint
            await ws.send_json({'op': 'sunshine_demo.start', 'id': 's1', 'hostId': 'worker-a'})
            miss_resp = await ws.receive_json()
            assert miss_resp['op'] == 'error' and miss_resp['code'] == 'missing_requirement', miss_resp
            assert SUNSHINE_HINT in miss_resp['message']
            assert local_echo_calls == []

            # 3c. FDP1 binary packet forwarding end-to-end
            await ws.send_json({'op': 'echo_bin.stream', 'id': 'b1', 'hostId': 'worker-a', 'seq': 9})
            bin_msg = None
            json_resp = None
            for _ in range(2):
                frame = await asyncio.wait_for(ws.receive(), timeout=5.0)
                if frame.type == WSMsgType.BINARY:
                    bin_msg = frame.data
                elif frame.type == WSMsgType.TEXT:
                    json_resp = json.loads(frame.data)
            assert bin_msg is not None, 'Expected FDP1 binary packet forwarded from remote server'
            assert bin_msg[:4] == b'FDP1'
            hdr_len = struct.unpack('<I', bin_msg[4:8])[0]
            hdr = json.loads(bin_msg[8:8 + hdr_len].decode('utf-8'))
            pad = (-hdr_len) % 8
            payload = bin_msg[8 + hdr_len + pad:]
            assert hdr['plugin'] == 'echo_bin'
            assert hdr['topic'] == 'echo_bin.sample'
            assert hdr['meta'] == {'seq': 9}
            assert payload == bytes(range(1, 9))
            assert json_resp is not None and json_resp['op'] == 'echo_bin.stream' and json_resp['streamed'] is True
            assert local_echo_calls == []

            # 3d. hosts.reportLink core op validation & update
            await ws.send_json({
                'op': 'hosts.reportLink',
                'id': 'rl1',
                'hostId': 'worker-a',
                'path': 'lan',
                'rttMs': 3.25,
                'loss': 0.0,
                'bandwidthMbps': 940.0,
                'state': 'direct',
            })
            rl_resp = await ws.receive_json()
            assert rl_resp['op'] == 'hosts.reportLink' and rl_resp['hostId'] == 'worker-a'
            assert rl_resp['link']['path'] == 'lan' and rl_resp['link']['rttMs'] == 3.25

            # Reject arbitrary URL / unknown field / out-of-range RTT
            await ws.send_json({
                'op': 'hosts.reportLink',
                'id': 'rl-bad1',
                'hostId': 'worker-a',
                'url': 'https://evil.example.invalid',
                'path': 'lan',
            })
            bad1 = await ws.receive_json()
            assert bad1['op'] == 'error' and bad1['code'] == 'invalid'

            await ws.send_json({
                'op': 'hosts.reportLink',
                'id': 'rl-bad2',
                'hostId': 'worker-a',
                'rttMs': -5,
            })
            bad2 = await ws.receive_json()
            assert bad2['op'] == 'error' and bad2['code'] == 'invalid'

            # 3e. Closing client WS triggers close_peer cleanup on RemoteTransport
            session = remote_transport._sessions['worker-a']
            assert len(session.peer_channels) == 1
            await ws.close()
            for _ in range(50):
                if not session.peer_channels:
                    break
                await asyncio.sleep(0.02)
            assert len(session.peer_channels) == 0, 'close_peer must clean up remote peer channels'

        # TestServer exit triggers kernel.shutdown() -> RemoteTransport.shutdown() -> closes proc.stdin!
        # Verify stdin-EOF watchdog caused remote_server subprocess to exit cleanly with code 0!
        rc = await asyncio.wait_for(proc.wait(), timeout=5.0)
        assert rc == 0, f'Expected remote_server clean exit 0 on stdin EOF, got {rc}'
        print('PASS: RemoteTransport RPC + FDP1 binary forwarding + hosts.reportLink + close_peer + stdin-EOF clean exit')
    finally:
        if proc.returncode is None:
            if proc.stdin is not None:
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        plugin_root = folder / 'ext-plugins'
        plugin_root.mkdir()
        _write_synthetic_plugins(plugin_root)
        identity.configure(folder / 'identity')
        secret = secrets.token_urlsafe(22)
        for role in identity.ROLES:
            identity.create_user(role, secret, role, initial=False)

        await test_short_token_rejected(folder)
        await test_ssh_tunnel_and_deploy_argv(folder)
        await test_live_remote_server_and_transport(folder, plugin_root, secret)


if __name__ == '__main__':
    asyncio.run(main())
