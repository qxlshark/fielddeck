"""Run with python checks/presets_smoke.py. Tests presets.json validation, bootstrap exposure, and safe inline image download."""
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
from kernel import Kernel
from presets import PresetRegistry, validate_preset


def assert_raises_value_error(fn, label):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError(f'Expected ValueError for: {label}')


def test_preset_validation():
    reg = PresetRegistry()
    # Missing optional file yields empty list cleanly
    assert reg.load_file(pathlib.Path('/nonexistent/fielddeck-missing-presets.json'), optional=True) == []
    try:
        reg.load_file(pathlib.Path('/nonexistent/fielddeck-missing-presets.json'), optional=False)
        raise AssertionError('Expected FileNotFoundError for optional=False')
    except FileNotFoundError:
        pass

    # Valid object format with tree + params + hostId + floats + ordering
    valid_payload = {
        'presets': [
            {
                'key': 'ops_board',
                'title': '运维总览',
                'icon': 'pulse',
                'order': 20,
                'tree': {
                    'axis': 'x',
                    'ratio': 0.45,
                    'a': {
                        'axis': 'y',
                        'ratio': 0.5,
                        'a': {'type': 'htop', 'hostId': 'edge-01'},
                        'b': {'type': 'files', 'params': {'path': '/srv', 'type': 'dir'}, 'folded': False},
                    },
                    'b': {'type': 'terminal', 'hostId': 'local'},
                },
                'floats': [
                    {
                        'type': 'network',
                        'x': 40,
                        'y': 50,
                        'w': 420,
                        'h': 260,
                        'pinned': True,
                        'folded': False,
                        'hostId': 'edge-01',
                        'params': {'iface': 'eth0'},
                    }
                ],
            },
            {
                'key': 'float_only',
                'title': '浮动监控',
                'order': 10,
                'tree': None,
                'floats': [{'type': 'htop', 'x': 20, 'y': 20, 'w': 460, 'h': 300}],
            },
        ]
    }
    loaded = reg.load_data(valid_payload)
    assert [p['key'] for p in loaded] == ['float_only', 'ops_board']
    assert loaded[0]['icon'] == 'overview'
    assert loaded[0]['tree'] is None and len(loaded[0]['floats']) == 1
    assert loaded[1]['tree']['a']['a']['hostId'] == 'edge-01'
    assert loaded[1]['tree']['a']['b']['params'] == {'path': '/srv', 'type': 'dir'}

    # List format also accepted
    loaded_list = reg.load_data([
        {'key': 'single', 'title': '单窗', 'tree': {'type': 'files'}},
    ])
    assert len(loaded_list) == 1 and loaded_list[0]['order'] == 50

    # Deep copy isolation on list_public()
    pub = reg.list_public()
    pub[0]['title'] = 'mutated'
    assert reg.list_public()[0]['title'] == '单窗'

    # Invalid keys, titles, icons, orders
    assert_raises_value_error(lambda: validate_preset({'key': 'BadKey', 'title': 'A', 'tree': {'type': 'files'}}), 'uppercase key')
    assert_raises_value_error(lambda: validate_preset({'key': '1abc', 'title': 'A', 'tree': {'type': 'files'}}), 'digit-leading key')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': '   ', 'tree': {'type': 'files'}}), 'blank title')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'x' * 65, 'tree': {'type': 'files'}}), 'long title')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'icon': '../bad', 'tree': {'type': 'files'}}), 'bad icon')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'order': float('nan'), 'tree': {'type': 'files'}}), 'NaN order')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'order': True, 'tree': {'type': 'files'}}), 'bool order')

    # tree=None without floats rejected
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': None, 'floats': []}), 'empty tree and floats')

    # Invalid hostId
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': {'type': 'files', 'hostId': 'BAD HOST'}}), 'bad leaf hostId')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': None, 'floats': [{'type': 'files', 'x': 0, 'y': 0, 'w': 200, 'h': 100, 'hostId': '../x'}]}), 'bad float hostId')

    # Unknown keys rejected
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'extra': 1, 'tree': {'type': 'files'}}), 'unknown preset key')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': {'type': 'files', 'evil': True}}), 'unknown leaf key')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': {'axis': 'x', 'ratio': 0.5, 'a': {'type': 'files'}, 'b': {'type': 'htop'}, 'oops': 1}}), 'unknown split key')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': None, 'floats': [{'type': 'files', 'x': 0, 'y': 0, 'w': 200, 'h': 100, 'bogus': 1}]}), 'unknown float key')

    # Invalid ratio and dimensions
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': {'axis': 'x', 'ratio': 0.05, 'a': {'type': 'files'}, 'b': {'type': 'htop'}}}), 'ratio too small')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': {'axis': 'x', 'ratio': 0.95, 'a': {'type': 'files'}, 'b': {'type': 'htop'}}}), 'ratio too large')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': None, 'floats': [{'type': 'files', 'x': 0, 'y': 0, 'w': 119, 'h': 100}]}), 'float w < 120')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': None, 'floats': [{'type': 'files', 'x': 0, 'y': 0, 'w': 200, 'h': 79}]}), 'float h < 80')

    # Non-JSON-serializable params rejected
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': {'type': 'files', 'params': {'bad': float('inf')}}}), 'non-finite param')
    assert_raises_value_error(lambda: validate_preset({'key': 'ok', 'title': 'A', 'tree': {'type': 'files', 'params': {'bad': {1, 2}}}}), 'set param')

    # Max depth > 20 rejected
    deep = {'type': 'files'}
    for _ in range(21):
        deep = {'axis': 'x', 'ratio': 0.5, 'a': deep, 'b': {'type': 'htop'}}
    assert_raises_value_error(lambda: validate_preset({'key': 'deep', 'title': 'Deep', 'tree': deep}), 'depth > 20')

    # Max leaves > 24 rejected (balanced tree of 25 leaves)
    def build_leaves(n):
        if n == 1:
            return {'type': 'files'}
        mid = n // 2
        return {'axis': 'x', 'ratio': 0.5, 'a': build_leaves(mid), 'b': build_leaves(n - mid)}

    assert validate_preset({'key': 'ok24', 'title': '24', 'tree': build_leaves(24)})['key'] == 'ok24'
    assert_raises_value_error(lambda: validate_preset({'key': 'too25', 'title': '25', 'tree': build_leaves(25)}), 'leaves > 24')

    # Duplicate key rejected
    assert_raises_value_error(lambda: reg.load_data([
        {'key': 'dup', 'title': 'One', 'tree': {'type': 'files'}},
        {'key': 'dup', 'title': 'Two', 'tree': {'type': 'htop'}},
    ]), 'duplicate preset key')

    # Container nodes in tree and floats (including empty & nested "套娃")
    container_preset = validate_preset({
        'key': 'container_ops',
        'title': '容器布局',
        'icon': 'container',
        'order': 15,
        'tree': {
            'axis': 'x',
            'ratio': 0.6,
            'a': {
                'type': 'container',
                'title': '  外层容器  ',
                'child': {
                    'type': 'container',
                    'title': '子容器',
                    'child': {
                        'axis': 'y',
                        'ratio': 0.5,
                        'a': {'type': 'htop', 'hostId': 'edge-01'},
                        'b': {'type': 'files', 'params': {'path': '/'}},
                    },
                },
            },
            'b': {'type': 'container', 'child': None, 'folded': False},
        },
        'floats': [
            {
                'type': 'container',
                'title': '浮动容器组',
                'x': 24,
                'y': 32,
                'w': 480,
                'h': 320,
                'pinned': True,
                'child': {'type': 'terminal', 'hostId': 'edge-02'},
            },
            {
                'type': 'container',
                'x': 60,
                'y': 60,
                'w': 300,
                'h': 200,
            },
        ],
    })
    assert container_preset['tree']['a']['type'] == 'container'
    assert container_preset['tree']['a']['title'] == '外层容器'
    assert container_preset['tree']['a']['child']['title'] == '子容器'
    assert container_preset['tree']['b']['child'] is None
    assert container_preset['floats'][0]['title'] == '浮动容器组'
    assert container_preset['floats'][0]['child']['hostId'] == 'edge-02'
    assert container_preset['floats'][1]['child'] is None

    # Invalid container cases rejected
    assert_raises_value_error(
        lambda: validate_preset({'key': 'c1', 'title': 'A', 'tree': {'type': 'container', 'hostId': 'edge-01'}}),
        'container with hostId',
    )
    assert_raises_value_error(
        lambda: validate_preset({'key': 'c2', 'title': 'A', 'tree': {'type': 'container', 'params': {'a': 1}}}),
        'container with params',
    )
    assert_raises_value_error(
        lambda: validate_preset({'key': 'c3', 'title': 'A', 'tree': {'type': 'container', 'title': 'bad\x00title'}}),
        'container title control char',
    )
    assert_raises_value_error(
        lambda: validate_preset({'key': 'c4', 'title': 'A', 'tree': {'type': 'container', 'title': 'x' * 65}}),
        'container title > 64 chars',
    )
    assert_raises_value_error(
        lambda: validate_preset({'key': 'c5', 'title': 'A', 'tree': {'type': 'container', 'child': 'bad'}}),
        'container non-object child',
    )
    assert_raises_value_error(
        lambda: validate_preset({'key': 'c6', 'title': 'A', 'tree': None, 'floats': [{'type': 'container', 'x': 0, 'y': 0, 'w': 300, 'h': 200, 'hostId': 'edge-01'}]}),
        'float container with hostId',
    )

    # Nested containers exceeding MAX_DEPTH (>20) rejected in both tree and floats
    deep_c = {'type': 'files'}
    for _ in range(21):
        deep_c = {'type': 'container', 'child': deep_c}
    assert_raises_value_error(
        lambda: validate_preset({'key': 'deep_c', 'title': 'DeepC', 'tree': deep_c}),
        'container depth > 20 in tree',
    )
    deep_fc = {'type': 'files'}
    for _ in range(20):
        deep_fc = {'type': 'container', 'child': deep_fc}
    assert_raises_value_error(
        lambda: validate_preset({'key': 'deep_fc', 'title': 'DeepFC', 'tree': None, 'floats': [{'type': 'container', 'x': 0, 'y': 0, 'w': 300, 'h': 200, 'child': deep_fc}]}),
        'container depth > 20 in float',
    )

    # Containers count toward MAX_LEAVES (24)
    assert_raises_value_error(
        lambda: validate_preset({'key': 'c25', 'title': 'C25', 'tree': {'type': 'container', 'child': build_leaves(24)}}),
        '1 container + 24 leaves = 25 > 24',
    )

    print('PASS: presets.json strict validation (schema, bounds, depth, leaves, hostId, params, duplicates, containers)')


async def test_live_gateway(folder: pathlib.Path, pwd: str):
    work = folder / 'workspace'
    work.mkdir()
    # Create sample files for download/inline checks
    png_bytes = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
    jpg_bytes = b'\xff\xd8\xff\xe0sample-jpeg'
    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    html_bytes = b'<!doctype html><html><body>hi</body></html>'
    (work / 'sample.png').write_bytes(png_bytes)
    (work / 'photo.JPG').write_bytes(jpg_bytes)
    (work / 'vector.svg').write_bytes(svg_bytes)
    (work / 'page.html').write_bytes(html_bytes)

    presets_file = folder / 'presets.json'
    presets_file.write_text(json.dumps({
        'presets': [
            {
                'key': 'custom_desk',
                'title': '自定义工作台',
                'icon': 'pulse',
                'order': 5,
                'tree': {
                    'axis': 'x',
                    'ratio': 0.5,
                    'a': {'type': 'htop'},
                    'b': {'type': 'files', 'params': {'path': '/', 'type': 'dir'}},
                },
            }
        ]
    }), encoding='utf8')

    kernel = Kernel(SimpleNamespace(root=work, state=folder / 'identity', presets=presets_file))
    kernel.install('files')
    gateway = Gateway(kernel)
    async with TestServer(gateway.create_app(), host='127.0.0.1') as server, ClientSession(cookie_jar=DummyCookieJar()) as client:
        url = server.make_url
        base = {'Origin': str(url('/').origin()), 'X-Fielddeck': '1'}

        async def login(name):
            r = await client.post(url('/api/login'), json={'username': name, 'password': pwd}, headers=base)
            assert r.status == 200, r.status
            return dict(base, Cookie=identity.COOKIE + '=' + r.cookies[identity.COOKIE].value)

        admin_hdr = await login('admin')
        viewer_hdr = await login('viewer')

        # 1. /api/bootstrap exposes configured presets
        r = await client.get(url('/api/bootstrap'), headers=admin_hdr)
        assert r.status == 200
        boot = await r.json()
        assert isinstance(boot.get('presets'), list) and len(boot['presets']) == 1
        assert boot['presets'][0]['key'] == 'custom_desk'
        assert boot['presets'][0]['title'] == '自定义工作台'
        assert boot['presets'][0]['tree']['a']['type'] == 'htop'

        # 2. Safe raster image with inline=1 serves inline + exact image MIME + nosniff
        r = await client.get(url('/api/files/download?hostId=local&path=/sample.png&inline=1'), headers=admin_hdr)
        assert r.status == 200
        assert r.headers['Content-Type'] == 'image/png'
        assert r.headers['Content-Disposition'].startswith('inline;')
        assert r.headers['X-Content-Type-Options'] == 'nosniff'
        assert await r.read() == png_bytes

        # Uppercase .JPG also works inline
        r = await client.get(url('/api/files/download?hostId=local&path=/photo.JPG&inline=1'), headers=admin_hdr)
        assert r.status == 200
        assert r.headers['Content-Type'] == 'image/jpeg'
        assert r.headers['Content-Disposition'].startswith('inline;')
        assert await r.read() == jpg_bytes

        # Without inline=1, PNG remains attachment + octet-stream
        r = await client.get(url('/api/files/download?hostId=local&path=/sample.png'), headers=admin_hdr)
        assert r.status == 200
        assert r.headers['Content-Type'] == 'application/octet-stream'
        assert r.headers['Content-Disposition'].startswith('attachment;')
        assert await r.read() == png_bytes

        # 3. SVG and HTML NEVER served inline even when inline=1 (XSS protection)
        for name, raw in (('vector.svg', svg_bytes), ('page.html', html_bytes)):
            r = await client.get(url(f'/api/files/download?hostId=local&path=/{name}&inline=1'), headers=admin_hdr)
            assert r.status == 200
            assert r.headers['Content-Type'] == 'application/octet-stream', (name, r.headers['Content-Type'])
            assert r.headers['Content-Disposition'].startswith('attachment;'), (name, r.headers['Content-Disposition'])
            assert r.headers['X-Content-Type-Options'] == 'nosniff'
            assert await r.read() == raw

        # 4. RBAC still enforced on inline download
        r = await client.get(url('/api/files/download?hostId=local&path=/sample.png&inline=1'), headers=viewer_hdr)
        assert r.status == 403
        r = await client.get(url('/api/files/download?hostId=local&path=/sample.png&inline=1'), headers=base)
        assert r.status == 401

    print('PASS: /api/bootstrap presets exposure and safe inline raster image vs SVG/HTML attachment download')


if __name__ == '__main__':
    test_preset_validation()
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        identity.configure(folder / 'identity')
        secret = secrets.token_urlsafe(22)
        for role in identity.ROLES:
            identity.create_user(role, secret, role, initial=False)
        asyncio.run(test_live_gateway(folder, secret))
