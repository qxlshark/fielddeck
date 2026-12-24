"""Plugin API 2 verification: manifests, dependencies, external dirs, assets, topics and FDP1."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import tempfile
from types import SimpleNamespace

from aiohttp import ClientSession, DummyCookieJar
from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
from bridge import Gateway
import identity
from kernel import BUILTIN_SERVER_PLUGINS, BUILTIN_WEB_PLUGINS, Kernel
from manifest import (
    check_external_requirements,
    discover_plugins,
    parse_manifest,
    parse_plugin_dirs,
    resolve_load_order,
)


def assert_raises(exc_type, fn, *args, match=None, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        if match and match not in str(exc):
            raise AssertionError(f'Expected {match!r} in {str(exc)!r}') from exc
        return exc
    raise AssertionError(f'Expected {exc_type.__name__} to be raised')


def test_builtin_manifests():
    registry = discover_plugins(BUILTIN_SERVER_PLUGINS, BUILTIN_WEB_PLUGINS)
    for name in ('system', 'services', 'terminal', 'files', 'ros2'):
        assert name in registry, f'Missing built-in manifest {name}'
        m = registry[name]
        assert m.api_version == 2 and m.scope == 'both'
        assert m.client_dir == (BUILTIN_WEB_PLUGINS / name).resolve()
        assert m.client_entry == 'index.js'
    ros2 = registry['ros2']
    assert ros2.external_requirements and ros2.external_requirements[0]['check'] == 'module:rclpy'
    assert 'rclpy' not in sys.modules
    missing = check_external_requirements(ros2)
    assert 'rclpy' not in sys.modules
    if missing:
        assert missing[0]['name'] == 'ROS 2 (rclpy)' and missing[0]['hint']
    print('PASS: built-in API 2 manifests discovered and ros2 externalRequirements checked without importing rclpy')


def test_manifest_validation_and_deps(tmp: Path):
    base = tmp / 'valid_box'
    (base / 'web').mkdir(parents=True)
    (base / '__init__.py').write_text('def setup(api): pass\n', encoding='utf-8')
    (base / 'web' / 'index.js').write_text('export function activate(){}\n', encoding='utf-8')

    valid = parse_manifest({
        'id': 'demo_one',
        'version': '1.0.0',
        'scope': 'both',
        'title': 'Demo',
        'requires': ['system'],
        'externalRequirements': [
            {'name': 'JSON stdlib', 'check': 'module:json', 'hint': 'built-in'},
            {'name': 'Missing Tool', 'check': 'bin:fielddeck_missing_bin_999', 'hint': 'install tool'},
            {'name': 'Missing Mod', 'check': 'module:fielddeck_missing_mod_999', 'hint': 'pip install mod'},
            {'name': 'Missing File', 'check': 'file:/nonexistent/fielddeck/file.conf', 'hint': 'create file'},
        ],
    }, base)
    assert valid.api_version == 2
    missing = check_external_requirements(valid)
    assert [m['check'] for m in missing] == [
        'bin:fielddeck_missing_bin_999',
        'module:fielddeck_missing_mod_999',
        'file:/nonexistent/fielddeck/file.conf',
    ]

    for bad in (
        {'id': 'Bad-Id', 'version': '1.0.0'},
        {'id': 'demo', 'version': '1.0.0', 'scope': 'invalid'},
        {'id': 'demo', 'version': '1.0.0', 'apiVersion': True},
        {'id': 'demo', 'version': '1.0.0', 'serverEntry': '../escape.py'},
        {'id': 'demo', 'version': '1.0.0', 'clientEntry': '/etc/passwd'},
        {'id': 'demo', 'version': '1.0.0', 'clientDir': 'sub\\win'},
        {'id': 'demo', 'version': '1.0.0', 'requires': ['demo']},
        {'id': 'demo', 'version': '1.0.0', 'externalRequirements': [{'name': 'x', 'check': 'apt:foo', 'hint': 'h'}]},
    ):
        assert_raises(ValueError, parse_manifest, bad, base)

    reg = {
        'base': parse_manifest({'id': 'base', 'version': '1.0.0', 'scope': 'server'}, base),
        'left': parse_manifest({'id': 'left', 'version': '1.0.0', 'scope': 'server', 'requires': ['base']}, base),
        'right': parse_manifest({'id': 'right', 'version': '1.0.0', 'scope': 'server', 'requires': ['base']}, base),
        'top': parse_manifest({'id': 'top', 'version': '1.0.0', 'scope': 'server', 'requires': ['left', 'right']}, base),
        'cyc_a': parse_manifest({'id': 'cyc_a', 'version': '1.0.0', 'scope': 'server', 'requires': ['cyc_b']}, base),
        'cyc_b': parse_manifest({'id': 'cyc_b', 'version': '1.0.0', 'scope': 'server', 'requires': ['cyc_a']}, base),
        'orphan': parse_manifest({'id': 'orphan', 'version': '1.0.0', 'scope': 'server', 'requires': ['ghost']}, base),
    }
    ordered = [m.id for m in resolve_load_order(['top', 'right', 'left', 'base'], reg)]
    assert ordered[0] == 'base' and ordered[-1] == 'top' and set(ordered) == {'base', 'left', 'right', 'top'}
    assert_raises(ValueError, resolve_load_order, ['top'], reg, match='not enabled')
    assert_raises(ValueError, resolve_load_order, ['orphan'], reg, match='missing plugin')
    assert_raises(ValueError, resolve_load_order, ['cyc_a', 'cyc_b'], reg, match='cycle')
    print('PASS: manifest validation, external requirements check, topological sort, missing & cycle errors')


def write_external_plugins(tmp: Path):
    ext_dir_a = tmp / 'ext_dir_a'
    ext_dir_b = tmp / 'ext_dir_b'
    secret_outside = tmp / 'secret.txt'
    secret_outside.write_text('TOP_SECRET_DO_NOT_SERVE\n', encoding='utf-8')

    # ext_core: server + web + topic + FDP1 binary packet
    core = ext_dir_a / 'ext_core'
    (core / 'server').mkdir(parents=True)
    (core / 'web' / 'sub').mkdir(parents=True)
    (core / 'plugin.json').write_text(json.dumps({
        'id': 'ext_core',
        'version': '2.1.0',
        'apiVersion': 2,
        'scope': 'both',
        'title': 'External Core',
        'description': 'Provides shared topic and packet framing',
        'requires': [],
        'externalRequirements': [],
    }), encoding='utf-8')
    (core / 'server' / '__init__.py').write_text(
        'def setup(api):\n'
        '    api.capability("ext_core.read", roles=("viewer", "operator"))\n'
        '    api.topic("ext_core.telemetry", "ext_core.read", schema={"encoding": "u8"})\n'
        '    async def emit_packet(peer, req):\n'
        '        pkt = api.packet({"seq": req.get("seq", 1)}, b"\\x01\\x02\\x03\\x04", topic="ext_core.telemetry")\n'
        '        await peer.send_packet(pkt)\n'
        '        return {"sent": True}\n'
        '    api.operation("ext_core.emit", "ext_core.read", emit_packet)\n',
        encoding='utf-8',
    )
    (core / 'web' / 'index.js').write_text('export function activate(){ return "ext_core"; }\n', encoding='utf-8')
    (core / 'web' / 'sub' / 'helper.js').write_text('export const HELPER = 42;\n', encoding='utf-8')

    symlink_created = False
    try:
        (core / 'web' / 'leak.js').symlink_to(secret_outside)
        symlink_created = True
    except OSError:
        symlink_created = False

    # ext_app: depends on ext_core, admin-only, custom client/main.js, missing advisory requirement
    app = ext_dir_a / 'ext_app'
    (app / 'server').mkdir(parents=True)
    (app / 'client').mkdir(parents=True)
    (app / 'plugin.json').write_text(json.dumps({
        'id': 'ext_app',
        'version': '2.0.0',
        'apiVersion': 2,
        'scope': 'both',
        'title': 'External App',
        'requires': ['ext_core'],
        'clientEntry': 'main.js',
        'externalRequirements': [
            {'name': 'Optional Tool', 'check': 'bin:fielddeck_no_such_bin_xyz', 'hint': 'Please install Optional Tool'}
        ],
    }), encoding='utf-8')
    (app / 'server' / '__init__.py').write_text(
        'def setup(api):\n'
        '    api.capability("ext_app.admin")\n'
        '    async def check_topic_guard(peer, req):\n'
        '        try:\n'
        '            api.packet({}, b"x", topic="ext_core.telemetry")\n'
        '            return {"blocked": False}\n'
        '        except ValueError:\n'
        '            return {"blocked": True}\n'
        '    api.operation("ext_app.guard", "ext_app.admin", check_topic_guard)\n',
        encoding='utf-8',
    )
    (app / 'client' / 'main.js').write_text('export function activate(){ return "ext_app"; }\n', encoding='utf-8')

    # ext_srv: server-only in second dir
    srv = ext_dir_b / 'ext_srv'
    srv.mkdir(parents=True)
    (srv / 'plugin.json').write_text(json.dumps({
        'id': 'ext_srv',
        'version': '1.0.0',
        'apiVersion': 2,
        'scope': 'server',
        'title': 'Server Only',
    }), encoding='utf-8')
    (srv / 'server.py').write_text(
        'def setup(api):\n'
        '    api.capability("ext_srv.ping", roles=("viewer",))\n'
        '    async def ping(peer, req):\n'
        '        return {"pong": True}\n'
        '    api.operation("ext_srv.ping", "ext_srv.ping", ping)\n',
        encoding='utf-8',
    )

    # ext_ui: client-only
    ui = ext_dir_b / 'ext_ui'
    (ui / 'web').mkdir(parents=True)
    (ui / 'plugin.json').write_text(json.dumps({
        'id': 'ext_ui',
        'version': '1.0.0',
        'apiVersion': 2,
        'scope': 'client',
        'title': 'Client Only',
    }), encoding='utf-8')
    (ui / 'web' / 'index.js').write_text('export function activate(){ return "ext_ui"; }\n', encoding='utf-8')

    # ext_strict: required missing binary
    strict = ext_dir_b / 'ext_strict'
    strict.mkdir(parents=True)
    (strict / 'plugin.json').write_text(json.dumps({
        'id': 'ext_strict',
        'version': '1.0.0',
        'apiVersion': 2,
        'scope': 'server',
        'title': 'Strict Req',
        'externalRequirements': [
            {'name': 'Mandatory CLI', 'check': 'bin:fielddeck_mandatory_missing_999',
             'hint': 'Install Mandatory CLI manually', 'required': True}
        ],
    }), encoding='utf-8')
    (strict / 'server.py').write_text('def setup(api): api.capability("ext_strict.run")\n', encoding='utf-8')

    return ext_dir_a, ext_dir_b, symlink_created


async def test_live_gateway(tmp: Path, password: str):
    ext_dir_a, ext_dir_b, symlink_created = write_external_plugins(tmp)
    env_dirs = os.pathsep.join((str(ext_dir_a), str(ext_dir_b)))
    extra_dirs = parse_plugin_dirs(env_dirs)
    assert len(extra_dirs) == 2

    # Strict missing requirement must fail fast without installing anything.
    strict_kernel = Kernel(SimpleNamespace(root=tmp))
    assert_raises(RuntimeError, strict_kernel.install_all, ['ext_strict'], extra_dirs=extra_dirs, match='Mandatory CLI')

    # Install in reversed dependency order; kernel must topologically sort ext_core before ext_app.
    kernel = Kernel(SimpleNamespace(root=tmp))
    ordered = kernel.install_all(['ext_app', 'ext_core', 'ext_srv', 'ext_ui'], extra_dirs=extra_dirs)
    names = [m.id for m in ordered]
    assert names.index('ext_core') < names.index('ext_app'), names

    gateway = Gateway(kernel)
    async with TestServer(gateway.create_app(), host='127.0.0.1') as server, ClientSession(cookie_jar=DummyCookieJar()) as client:
        url = server.make_url
        base = {'Origin': str(url('/').origin()), 'X-Fielddeck': '1'}

        async def auth(role):
            key, _, _ = await asyncio.to_thread(identity.sign_in, role, password, False)
            return dict(base, Cookie=identity.COOKIE + '=' + key)

        admin_hdr = await auth('admin')
        viewer_hdr = await auth('viewer')

        # Unauthenticated asset blocked
        assert (await client.get(url('/plugins/ext_core/index.js'), headers=base)).status == 401

        # Bootstrap checks
        admin_boot = await (await client.get(url('/api/bootstrap'), headers=admin_hdr)).json()
        assert admin_boot['apiVersion'] == 2
        assert admin_boot['pluginMeta']['ext_core']['clientEntry'] == './plugins/ext_core/index.js'
        assert admin_boot['pluginMeta']['ext_app']['clientEntry'] == './plugins/ext_app/main.js'
        assert admin_boot['pluginMeta']['ext_app']['missingRequirements'][0]['name'] == 'Optional Tool'
        assert admin_boot['pluginMeta']['ext_srv']['clientEntry'] is None
        assert admin_boot['pluginMeta']['ext_srv']['scope'] == 'server'
        assert admin_boot['pluginMeta']['ext_ui']['scope'] == 'client'
        assert 'ext_core.telemetry' in admin_boot['topics']

        viewer_boot = await (await client.get(url('/api/bootstrap'), headers=viewer_hdr)).json()
        assert 'ext_core' in viewer_boot['plugins'] and 'ext_ui' in viewer_boot['plugins']
        assert 'ext_app' not in viewer_boot['plugins'] and 'ext_app' not in viewer_boot['pluginMeta']
        assert 'ext_core.telemetry' in viewer_boot['topics']

        # External client asset serving + auth + traversal + symlink defense
        r = await client.get(url('/plugins/ext_core/index.js'), headers=viewer_hdr)
        assert r.status == 200 and 'ext_core' in await r.text()
        r = await client.get(url('/plugins/ext_core/sub/helper.js'), headers=viewer_hdr)
        assert r.status == 200 and 'HELPER = 42' in await r.text()
        r = await client.get(url('/plugins/ext_app/main.js'), headers=admin_hdr)
        assert r.status == 200 and 'ext_app' in await r.text()
        r = await client.get(url('/plugins/ext_ui/index.js'), headers=viewer_hdr)
        assert r.status == 200 and 'ext_ui' in await r.text()

        # Role gating & server-only 404
        assert (await client.get(url('/plugins/ext_app/main.js'), headers=viewer_hdr)).status == 403
        assert (await client.get(url('/plugins/ext_srv/index.js'), headers=admin_hdr)).status == 404

        # Path traversal rejection
        for bad_path in (
            '/plugins/ext_core/%2e%2e/secret.txt',
            '/plugins/ext_core/sub/%2e%2e/%2e%2e/secret.txt',
            '/plugins/ext_core/%2e%2e%5csecret.txt',
        ):
            status = (await client.get(url(bad_path), headers=admin_hdr)).status
            assert status in (400, 403, 404), (bad_path, status)

        if symlink_created:
            assert (await client.get(url('/plugins/ext_core/leak.js'), headers=admin_hdr)).status == 403

        # WebSocket hello + FDP1 topic packet + cross-plugin topic ownership guard
        ws = await client.ws_connect(url('/ws'), headers=admin_hdr)
        hello = await ws.receive_json(timeout=3)
        assert hello['apiVersion'] == 2 and 'ext_core.telemetry' in hello['topics']

        await ws.send_json({'op': 'ext_core.emit', 'id': 'pkt1', 'seq': 7})
        raw = await ws.receive_bytes(timeout=3)
        magic, size = struct.unpack_from('<4sI', raw)
        assert magic == b'FDP1'
        header = json.loads(raw[8:8 + size])
        offset = 8 + size + (-size % 8)
        assert offset % 8 == 0
        assert header == {'plugin': 'ext_core', 'topic': 'ext_core.telemetry', 'meta': {'seq': 7}}
        assert raw[offset:] == b'\x01\x02\x03\x04'
        reply = await ws.receive_json(timeout=3)
        assert reply['id'] == 'pkt1' and reply['sent'] is True

        await ws.send_json({'op': 'ext_app.guard', 'id': 'guard1'})
        guard_reply = await ws.receive_json(timeout=3)
        assert guard_reply['id'] == 'guard1' and guard_reply['blocked'] is True

        await ws.send_json({'op': 'ext_srv.ping', 'id': 'ping1'})
        ping_reply = await ws.receive_json(timeout=3)
        assert ping_reply['id'] == 'ping1' and ping_reply['pong'] is True
        await ws.close()

    print('PASS: FIELDDECK_PLUGIN_DIRS loading, auth/traversal/symlink guards, API 2 bootstrap and FDP1 topic framing')


if __name__ == '__main__':
    test_builtin_manifests()
    with tempfile.TemporaryDirectory() as tmpdir:
        folder = Path(tmpdir)
        test_manifest_validation_and_deps(folder)
        identity.configure(folder / 'identity')
        secret = secrets.token_urlsafe(24)
        for role in identity.ROLES:
            identity.create_user(role, secret, role)
        asyncio.run(test_live_gateway(folder, secret))
