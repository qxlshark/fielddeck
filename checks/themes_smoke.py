"""Run with python checks/themes_smoke.py. Tests host theme discovery, validation, bootstrap exposure, and /themes/ asset guards."""
import asyncio
import json
import os
import pathlib
import secrets
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

from aiohttp import ClientSession, DummyCookieJar
from aiohttp.test_utils import TestServer
from yarl import URL

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'server'))
import identity
from bridge import Gateway
from kernel import Kernel
from themes import (
    MAX_CSS_BYTES,
    ThemeRegistry,
    load_theme,
    parse_theme_dirs,
    resolve_theme_asset,
)


def assert_raises(exc_type, fn, label):
    try:
        fn()
    except exc_type:
        return
    raise AssertionError(f'Expected {exc_type.__name__} for: {label}')


def write_theme_dir(root: pathlib.Path, folder: str, manifest: dict, css_name='theme.css', css_body=':root{--accent:#0f0;}'):
    tdir = root / folder
    tdir.mkdir(parents=True, exist_ok=True)
    if css_name is not None:
        css_path = tdir / css_name
        css_path.parent.mkdir(parents=True, exist_ok=True)
        css_path.write_text(css_body, encoding='utf-8')
    (tdir / 'theme.json').write_text(json.dumps(manifest), encoding='utf-8')
    return tdir


def test_theme_validation():
    assert parse_theme_dirs(None) == ()
    assert parse_theme_dirs(f'/tmp/a{os.pathsep} /tmp/b {os.pathsep}') == (pathlib.Path('/tmp/a'), pathlib.Path('/tmp/b'))

    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        themes_root = base / 'themes'
        themes_root.mkdir()

        # Valid theme with nested css + image/font assets
        good = write_theme_dir(
            themes_root,
            'cyber_night',
            {
                'id': 'cyber-night',
                'title': '赛博夜色',
                'scheme': 'dark',
                'description': '主机自定义深色主题',
                'pair': 'cyber-day',
                'density': 'compact',
                'css': 'styles/main.css',
            },
            css_name='styles/main.css',
            css_body=':root{--accent:#00e5ff;--fd-radius-pane:2px;}',
        )
        assets = good / 'assets'
        assets.mkdir()
        (assets / 'grid.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        (assets / 'mono.woff2').write_bytes(b'wOF2test')
        (assets / 'mark.svg').write_text('<svg/>', encoding='utf-8')
        (assets / 'secret.py').write_text('print(1)\n', encoding='utf-8')

        reg = ThemeRegistry()
        loaded = reg.discover([themes_root], strict=True)
        assert len(loaded) == 1
        spec = loaded[0]
        assert spec.id == 'cyber-night'
        assert spec.to_public() == {
            'id': 'cyber-night',
            'title': '赛博夜色',
            'scheme': 'dark',
            'description': '主机自定义深色主题',
            'pair': 'cyber-day',
            'density': 'compact',
            'cssUrl': '/themes/cyber-night/styles/main.css',
        }

        # Allowed assets resolve cleanly
        assert reg.resolve_asset('cyber-night', 'styles/main.css').name == 'main.css'
        assert reg.resolve_asset('cyber-night', 'assets/grid.png').name == 'grid.png'
        assert reg.resolve_asset('cyber-night', 'assets/mono.woff2').name == 'mono.woff2'
        assert reg.resolve_asset('cyber-night', 'assets/mark.svg').name == 'mark.svg'

        # Disallowed asset types & traversal rejected
        assert_raises(PermissionError, lambda: reg.resolve_asset('cyber-night', 'theme.json'), 'json asset')
        assert_raises(PermissionError, lambda: reg.resolve_asset('cyber-night', 'assets/secret.py'), 'py asset')
        assert_raises(ValueError, lambda: reg.resolve_asset('cyber-night', '../outside.css'), 'traversal')
        assert_raises(PermissionError, lambda: reg.resolve_asset('BAD_ID', 'theme.css'), 'invalid id')
        assert_raises(FileNotFoundError, lambda: reg.resolve_asset('unknown-theme', 'theme.css'), 'unknown theme')

        # Invalid id / scheme / density / pair / title / css suffix / missing css
        bad_root = base / 'bad'
        cases = [
            ('bad_id', {'id': 'BadTheme', 'title': 'A', 'scheme': 'dark', 'css': 'theme.css'}),
            ('digit_id', {'id': '1theme', 'title': 'A', 'scheme': 'dark', 'css': 'theme.css'}),
            ('bad_scheme', {'id': 'ok-scheme', 'title': 'A', 'scheme': 'neon', 'css': 'theme.css'}),
            ('bad_density', {'id': 'ok-dens', 'title': 'A', 'scheme': 'dark', 'density': 'huge', 'css': 'theme.css'}),
            ('self_pair', {'id': 'self-p', 'title': 'A', 'scheme': 'dark', 'pair': 'self-p', 'css': 'theme.css'}),
            ('bad_pair', {'id': 'bad-p', 'title': 'A', 'scheme': 'dark', 'pair': 'BAD', 'css': 'theme.css'}),
            ('blank_title', {'id': 'blank-t', 'title': '   ', 'scheme': 'dark', 'css': 'theme.css'}),
            ('ctrl_title', {'id': 'ctrl-t', 'title': 'bad\x00title', 'scheme': 'dark', 'css': 'theme.css'}),
            ('non_css', {'id': 'non-css', 'title': 'A', 'scheme': 'dark', 'css': 'theme.js'}),
            ('dotdot_css', {'id': 'dotdot', 'title': 'A', 'scheme': 'dark', 'css': '../escape.css'}),
            ('abs_css', {'id': 'abs-css', 'title': 'A', 'scheme': 'dark', 'css': '/etc/theme.css'}),
            ('bslash_css', {'id': 'bslash', 'title': 'A', 'scheme': 'dark', 'css': 'sub\\theme.css'}),
        ]
        for folder, manifest in cases:
            tdir = write_theme_dir(bad_root, folder, manifest)
            assert_raises(ValueError, lambda p=tdir / 'theme.json': load_theme(p), folder)

        # Missing CSS file rejected
        missing_dir = write_theme_dir(
            bad_root, 'missing_css',
            {'id': 'missing-css', 'title': 'Missing', 'scheme': 'dark', 'css': 'absent.css'},
            css_name=None,
        )
        assert_raises(ValueError, lambda: load_theme(missing_dir / 'theme.json'), 'missing css file')

        # Oversized CSS (> 512 KiB) rejected
        big_dir = write_theme_dir(
            bad_root, 'oversize_css',
            {'id': 'oversize-css', 'title': 'Oversize', 'scheme': 'dark', 'css': 'theme.css'},
            css_body='a' * (MAX_CSS_BYTES + 1),
        )
        assert_raises(ValueError, lambda: load_theme(big_dir / 'theme.json'), 'css > 512 KiB')

        # Symlink rejection (real symlink if OS allows, plus mocked is_symlink guard check)
        outside = base / 'outside.css'
        outside.write_text(':root{--accent:red;}', encoding='utf-8')
        sym_dir = write_theme_dir(
            bad_root, 'sym_theme',
            {'id': 'sym-theme', 'title': 'Symlink', 'scheme': 'dark', 'css': 'link.css'},
            css_name=None,
        )
        try:
            os.symlink(outside, sym_dir / 'link.css')
        except OSError:
            (sym_dir / 'link.css').write_text(':root{}', encoding='utf-8')
            with mock.patch.object(pathlib.Path, 'is_symlink', autospec=True,
                                   side_effect=lambda self: self.name == 'link.css'):
                assert_raises(PermissionError, lambda: resolve_theme_asset(sym_dir, 'link.css', require_css=True), 'symlink mock')
        else:
            assert_raises(ValueError, lambda: load_theme(sym_dir / 'theme.json'), 'symlink css')
            assert_raises(PermissionError, lambda: resolve_theme_asset(sym_dir, 'link.css', require_css=True), 'symlink asset')

        # Duplicate theme ID rejected in strict mode, skipped in non-strict mode
        dup_root = base / 'dup'
        write_theme_dir(dup_root, 'first', {'id': 'dup-id', 'title': 'First', 'scheme': 'dark', 'css': 'theme.css'})
        write_theme_dir(dup_root, 'second', {'id': 'dup-id', 'title': 'Second', 'scheme': 'light', 'css': 'theme.css'})
        dup_reg = ThemeRegistry()
        assert_raises(ValueError, lambda: dup_reg.discover([dup_root], strict=True), 'duplicate id strict')
        non_strict = dup_reg.discover([dup_root], strict=False)
        assert len(non_strict) == 1 and non_strict[0].title == 'First'

    print('PASS: server/themes.py discovery, schema validation, size cap, symlink/traversal guards, and duplicate handling')


async def test_live_gateway(folder: pathlib.Path, pwd: str):
    work = folder / 'workspace'
    work.mkdir()
    themes_dir = folder / 'host-themes'
    tdir = write_theme_dir(
        themes_dir,
        'studio_slate',
        {
            'id': 'studio-slate',
            'title': '工作室石板',
            'scheme': 'dark',
            'description': '主机级自定义主题',
            'pair': 'default-light',
            'density': 'spacious',
            'css': 'theme.css',
        },
        css_body=':root{--accent:#38bdf8;--fd-radius-pane:8px;}',
    )
    (tdir / 'bg.png').write_bytes(b'\x89PNG\r\n\x1a\nfake')
    (tdir / 'secret.txt').write_text('secret', encoding='utf-8')
    (themes_dir / 'outside.css').write_text('/* outside */', encoding='utf-8')

    kernel = Kernel(SimpleNamespace(root=work, state=folder / 'identity', theme_dirs=[themes_dir]))
    kernel.install('files')
    gateway = Gateway(kernel)
    async with TestServer(gateway.create_app(), host='127.0.0.1') as server, ClientSession(cookie_jar=DummyCookieJar()) as client:
        url = server.make_url
        base = {'Origin': str(url('/').origin()), 'X-Fielddeck': '1'}

        r = await client.post(url('/api/login'), json={'username': 'viewer', 'password': pwd}, headers=base)
        assert r.status == 200
        viewer_hdr = dict(base, Cookie=identity.COOKIE + '=' + r.cookies[identity.COOKIE].value)

        # 1. /api/bootstrap exposes validated host themes
        r = await client.get(url('/api/bootstrap'), headers=viewer_hdr)
        assert r.status == 200
        boot = await r.json()
        assert isinstance(boot.get('themes'), list) and len(boot['themes']) == 1
        assert boot['themes'][0] == {
            'id': 'studio-slate',
            'title': '工作室石板',
            'scheme': 'dark',
            'description': '主机级自定义主题',
            'pair': 'default-light',
            'density': 'spacious',
            'cssUrl': '/themes/studio-slate/theme.css',
        }

        # 2. Unauthenticated access to /themes/* returns 401
        r = await client.get(url('/themes/studio-slate/theme.css'), headers=base)
        assert r.status == 401
        r = await client.get(url('/themes/engineering-sharp-dark.css'), headers=base)
        assert r.status == 401

        # 3. Authenticated host theme CSS and image asset serve 200
        r = await client.get(url('/themes/studio-slate/theme.css'), headers=viewer_hdr)
        assert r.status == 200
        assert '--accent:#38bdf8' in await r.text()
        r = await client.get(url('/themes/studio-slate/bg.png'), headers=viewer_hdr)
        assert r.status == 200
        assert (await r.read()).startswith(b'\x89PNG')

        # 4. Built-in static CSS under web/themes/ still serves cleanly without route conflict
        r = await client.get(url('/themes/engineering-sharp-dark.css'), headers=viewer_hdr)
        assert r.status == 200
        assert '--fd-radius-pane: 0px' in await r.text()
        r = await client.get(url('/themes/engineering-sharp-light.css'), headers=viewer_hdr)
        assert r.status == 200
        assert '--fd-radius-pane: 0px' in await r.text()

        # 5. Guards: disallowed extension, traversal, invalid id -> 403; unknown/missing -> 404
        r = await client.get(url('/themes/studio-slate/theme.json'), headers=viewer_hdr)
        assert r.status == 403
        r = await client.get(url('/themes/studio-slate/secret.txt'), headers=viewer_hdr)
        assert r.status == 403
        r = await client.get(URL(str(url('/')) + 'themes/studio-slate/%2e%2e/outside.css', encoded=True), headers=viewer_hdr)
        assert r.status == 403, r.status
        r = await client.get(URL(str(url('/')) + 'themes/studio-slate/%2e%2e%5coutside.css', encoded=True), headers=viewer_hdr)
        assert r.status == 403, r.status
        r = await client.get(url('/themes/BAD_ID/theme.css'), headers=viewer_hdr)
        assert r.status == 403
        r = await client.get(url('/themes/no-such-theme/theme.css'), headers=viewer_hdr)
        assert r.status == 404
        r = await client.get(url('/themes/studio-slate/missing.css'), headers=viewer_hdr)
        assert r.status == 404

    print('PASS: /api/bootstrap themes exposure, /themes/<id>/<file> auth & guards, and built-in web/themes/ static serving')


if __name__ == '__main__':
    test_theme_validation()
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        identity.configure(folder / 'identity')
        secret = secrets.token_urlsafe(22)
        for role in identity.ROLES:
            identity.create_user(role, secret, role, initial=False)
        asyncio.run(test_live_gateway(folder, secret))
