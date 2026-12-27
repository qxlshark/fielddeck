"""Linux regression tests using temporary files and a local PTY, without ROS."""
import asyncio
import codecs
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
from host_tools import TEXT_LIMIT, read_text
from kernel import Kernel, Peer, RequestError
from plugins.files.browse import list_files, search_workspace
from plugins.files.manage import copy_local
from plugins.files.save import save_text
from plugins.terminal.tasks import read_tasks


class Socket:
    def __init__(self):
        self.messages = []

    async def send_str(self, payload):
        self.messages.append(json.loads(payload))


class DevPlugins(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'project'
        self.root.mkdir()
        self.kernel = Kernel(SimpleNamespace(root=self.root))
        for plugin in ('terminal', 'files'):
            self.kernel.install(plugin)
        self.peer = Peer(self.kernel, Socket(), SimpleNamespace(username='test', role='admin'))
        self.addAsyncCleanup(self.kernel.emit, 'disconnect', self.peer)

    async def dispatch(self, op, **data):
        await self.peer.dispatch(dict(op=op, **data))
        await asyncio.gather(*self.peer.background)
        return self.peer.ws.messages[-1]

    async def test_independent_plugins_and_default_authorization(self):
        for name, expected in [('files', {'files', 'read', 'write', 'search', 'files.mkdir', 'files.rename', 'files.copy', 'files.delete'}),
                               ('terminal', {'tasks', 'pty-open', 'pty-close', 'pty-resize', 'pty-input'})]:
            kernel = Kernel(SimpleNamespace(root=self.root))
            kernel.install(name)
            self.assertEqual(set(kernel.ops), expected)
            for role in ('viewer', 'operator'):
                peer = Peer(kernel, Socket(), SimpleNamespace(username='test', role=role))
                self.assertFalse(peer.plugins)
                for op in expected:
                    await peer.dispatch({'op': op, 'id': 'test'})
                    self.assertEqual(peer.ws.messages[-1]['code'], 'forbidden')
                self.assertFalse(peer.jobs)
                self.assertFalse(peer.state)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux descriptor-relative I/O')
    async def test_utf8_atomic_save_preserves_bom_newlines_mode_and_version(self):
        target = self.root / '中文.py'
        target.write_bytes(codecs.BOM_UTF8 + b'print(1)\r\n')
        target.chmod(0o751)
        inode = target.stat().st_ino
        initial = await self.dispatch('read', path=target.name)
        self.assertEqual(initial['text'], 'print(1)\r\n')
        self.assertEqual(initial['eol'], 'CRLF')
        self.assertTrue(initial['bom'])
        changed = await self.dispatch('write', path=initial['path'], version=initial['version'], text='鱼\n')
        self.assertNotEqual(target.stat().st_ino, inode)
        self.assertEqual(target.read_bytes(), codecs.BOM_UTF8 + '鱼\r\n'.encode())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o751)
        self.assertEqual(read_text(self.root, target.name)['version'], changed['version'])
        replay = await self.dispatch('write', path=initial['path'], version=initial['version'], text='')
        self.assertEqual(replay['code'], 'conflict')
        self.assertEqual((await self.dispatch('write', path=target.name, text=''))['code'], 'version')
        self.assertEqual(target.read_bytes(), codecs.BOM_UTF8 + '鱼\r\n'.encode())
        target.write_text('external')
        result = await self.dispatch('write', path=target.name, version=changed['version'], text='old')
        self.assertEqual(result['code'], 'conflict')
        self.assertEqual(target.read_text(), 'external')
        self.kernel.roles['files.write'] = frozenset()
        self.assertIsNone((await self.dispatch('read', path=target.name))['version'])
        self.assertEqual((await self.dispatch('write', path=target.name))['code'], 'forbidden')

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux descriptor-relative I/O')
    def test_no_unsafe_overwrite_or_partial_temp(self):
        target = self.root / 'test'
        for content in [b'a\x00b', b'a\x80', b'\xef', b'\xef\xbb', b'-----BEGIN PRIVATE KEY-----\n']:
            target.write_bytes(content)
            with self.assertRaises(RequestError):
                read_text(self.root, target.name)
            with self.assertRaises(RequestError):
                save_text(self.root, target.name, 'fake', '')
            self.assertEqual(target.read_bytes(), content)
        for data in [b'a' * (TEXT_LIMIT-1) + '汉'.encode(), b'a\nb\r\n']:
            target.write_bytes(data)
            result = read_text(self.root, target.name)
            self.assertTrue(result['readOnly'])
            self.assertIsNone(result['version'])
            with self.assertRaises(RequestError):
                save_text(self.root, target.name, 'fake', '')
            self.assertEqual(target.read_bytes(), data)
        target.write_bytes(b'original')
        target.chmod(0o444)
        self.assertFalse(read_text(self.root, target.name)['version'])
        target.chmod(0o644)
        current = read_text(self.root, target.name)['version']
        for text in ['\x00', '\ud800', '汉' * (TEXT_LIMIT//3 + 1), 'a\rb', None]:
            with self.assertRaises((RequestError, ValueError)):
                save_text(self.root, target.name, current, text)
        with patch('plugins.files.save.os.replace', side_effect=OSError('write error')):
            with self.assertRaises(OSError):
                save_text(self.root, target.name, current, 'new')
        self.assertEqual(list(self.root.iterdir()), [target])
        self.assertEqual(target.read_bytes(), b'original')

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux descriptor-relative I/O')
    def test_racing_edits_and_directory_swap(self):
        folder = self.root / 'folder'
        folder.mkdir()
        target = folder / 'plain'
        target.write_text('initial')
        current = read_text(self.root, 'folder/plain')['version']
        with patch('plugins.files.save.os.fsync', side_effect=lambda _: target.write_text('other editor')):
            with self.assertRaisesRegex(RequestError, '已变更'):
                save_text(self.root, 'folder/plain', current, 'stale')
        self.assertEqual(target.read_text(), 'other editor')
        moved = self.root.parent / 'moved'

        def move(_):
            folder.rename(moved)
            folder.mkdir()
            target.write_text('new file')

        current = read_text(self.root, 'folder/plain')['version']
        with patch('plugins.files.save.os.fsync', side_effect=move):
            with self.assertRaisesRegex(RequestError, '已变更'):
                save_text(self.root, 'folder/plain', current, 'stale')
        self.assertEqual(target.read_text(), 'new file')
        self.assertEqual((moved / 'plain').read_text(), 'other editor')
        self.assertEqual(len(list(moved.iterdir())), 1)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux descriptor-relative I/O')
    def test_restricted_paths_are_not_listed_read_written_or_searched(self):
        outside = self.root.parent / 'outside'
        outside.write_text('outside')
        (self.root / 'link').symlink_to(outside)
        (self.root / 'linked').symlink_to(self.root.parent, target_is_directory=True)
        (self.root / 'hard').hardlink_to(outside)
        os.mkfifo(self.root / 'pipe')
        (self.root / '.git').mkdir()
        sensitive = ['.git/config', '.env', '.env.production', 'server.key', 'foo.PEM', 'id_ed25519',
                     'access-token', 'initial-password', 'secret', 'identity.sqlite3', 'credentials.json']
        for path in sensitive:
            (self.root / path).write_text('private')
        for path in sensitive + ['../outside', 'linked/outside', 'link', 'hard', 'pipe', '/x/../../outside',
                                 'C:\\file', 'folder\\file', '\0', '/']:
            with self.assertRaises((RequestError, ValueError, OSError), msg=path):
                read_text(self.root, path)
            with self.assertRaises((RequestError, ValueError, OSError), msg=path):
                save_text(self.root, path, 'fake', 'not allowed')
        self.assertEqual(outside.read_text(), 'outside')
        self.assertFalse(list_files(self.root, '/')['entries'])
        self.assertFalse(search_workspace(self.root, '/', threading.Event())['entries'])
        (self.root / 'Sensor').mkdir()
        (self.root / 'Sensor/scan.txt').touch()
        result = search_workspace(self.root, 'SENSOR/', threading.Event())
        self.assertEqual(result['entries'], [{'path': '/Sensor/scan.txt', 'type': 'file'}])
        for i in range(130):
            (self.root / f'match{i}').touch()
        found = search_workspace(self.root, 'match', threading.Event())
        self.assertTrue(found['truncated'])
        self.assertEqual(len(found['entries']), 120)

    async def test_copy_local_and_ws_op(self):
        # Regular & binary file copy
        src = self.root / 'note.txt'
        src.write_bytes(b'hello\x00world\n')
        res = copy_local(self.root, '/note.txt', '/copied.txt')
        self.assertEqual(res, {'ok': True, 'path': '/copied.txt', 'type': 'file', 'copied': 1})
        self.assertEqual((self.root / 'copied.txt').read_bytes(), b'hello\x00world\n')

        # Conflict guard when overwrite=False and auto_rename=False
        with self.assertRaises(RequestError) as ctx:
            copy_local(self.root, '/note.txt', '/copied.txt')
        self.assertEqual(ctx.exception.code, 'conflict')

        # Same-file conflict without auto_rename
        with self.assertRaises(RequestError) as ctx:
            copy_local(self.root, '/note.txt', '/note.txt')
        self.assertEqual(ctx.exception.code, 'conflict')

        # autoRename picks sibling suffixes cleanly (including same-path paste)
        r1 = copy_local(self.root, '/note.txt', '/note.txt', auto_rename=True)
        self.assertEqual(r1, {'ok': True, 'path': '/note (1).txt', 'type': 'file', 'copied': 1})
        r2 = copy_local(self.root, '/note.txt', '/note.txt', auto_rename=True)
        self.assertEqual(r2, {'ok': True, 'path': '/note (2).txt', 'type': 'file', 'copied': 1})

        # Recursive directory copy skips disallowed sensitive entries
        tree = self.root / 'pkg'
        (tree / 'sub').mkdir(parents=True)
        (tree / 'a.txt').write_text('alpha', encoding='utf-8')
        (tree / 'sub' / 'b.txt').write_text('beta', encoding='utf-8')
        (tree / '.env').write_text('SECRET=1', encoding='utf-8')
        (tree / '.git').mkdir()
        (tree / '.git' / 'config').write_text('[core]', encoding='utf-8')

        dres = copy_local(self.root, '/pkg', '/pkg_copy')
        self.assertEqual(dres, {'ok': True, 'path': '/pkg_copy', 'type': 'dir', 'copied': 4})
        self.assertEqual((self.root / 'pkg_copy' / 'a.txt').read_text(encoding='utf-8'), 'alpha')
        self.assertEqual((self.root / 'pkg_copy' / 'sub' / 'b.txt').read_text(encoding='utf-8'), 'beta')
        self.assertFalse((self.root / 'pkg_copy' / '.env').exists())
        self.assertFalse((self.root / 'pkg_copy' / '.git').exists())

        # Same-dir directory copy with autoRename creates sibling dir (1)
        dres2 = copy_local(self.root, '/pkg', '/pkg', auto_rename=True)
        self.assertEqual(dres2, {'ok': True, 'path': '/pkg (1)', 'type': 'dir', 'copied': 4})
        self.assertEqual((self.root / 'pkg (1)' / 'sub' / 'b.txt').read_text(encoding='utf-8'), 'beta')

        # Self & descendant rejection (even with autoRename=True for descendants!)
        for dst, auto in (('/pkg', False), ('/pkg/sub', False), ('/pkg/sub', True), ('/pkg/pkg', True)):
            with self.assertRaises(RequestError, msg=(dst, auto)) as ctx:
                copy_local(self.root, '/pkg', dst, auto_rename=auto)
            self.assertEqual(ctx.exception.code, 'invalid')

        # Root, traversal, and sensitive path rejection
        for bad_src, bad_dst in (('/', '/x'), ('/note.txt', '/'), ('../outside', '/x'), ('/note.txt', '/../x'), ('/pkg/.env', '/x')):
            with self.assertRaises((RequestError, ValueError), msg=(bad_src, bad_dst)):
                copy_local(self.root, bad_src, bad_dst)

        # Max entries & max bytes guards
        with self.assertRaises(RequestError) as ctx:
            copy_local(self.root, '/pkg', '/pkg_limited_entries', max_entries=2)
        self.assertEqual(ctx.exception.code, 'size')
        with self.assertRaises(RequestError) as ctx:
            copy_local(self.root, '/note.txt', '/too_big.txt', max_bytes=4)
        self.assertEqual(ctx.exception.code, 'size')
        self.assertFalse((self.root / 'too_big.txt').exists())

        # Symlink rejection (top-level rejected, nested symlink skipped)
        outside = self.root.parent / 'outside_copy_target.txt'
        outside.write_text('outside', encoding='utf-8')
        sym_created = False
        try:
            (self.root / 'sym.txt').symlink_to(outside)
            (tree / 'inner_sym.txt').symlink_to(outside)
            sym_created = True
        except OSError:
            pass
        if sym_created:
            with self.assertRaises(RequestError) as ctx:
                copy_local(self.root, '/sym.txt', '/sym_copy.txt')
            self.assertEqual(ctx.exception.code, 'restricted')
            dres3 = copy_local(self.root, '/pkg', '/pkg_nosym')
            self.assertEqual(dres3['type'], 'dir')
            self.assertFalse((self.root / 'pkg_nosym' / 'inner_sym.txt').exists())

        # End-to-end WS dispatch for files.copy
        ws_res = await self.dispatch('files.copy', path='/note.txt', newPath='/note.txt', autoRename=True)
        self.assertEqual(ws_res['op'], 'files.copy')
        self.assertEqual(ws_res['path'], '/note (3).txt')
        self.assertEqual(ws_res['type'], 'file')
        self.assertEqual(ws_res['copied'], 1)
        ws_err = await self.dispatch('files.copy', path='/pkg', newPath='/pkg/inside', autoRename=True)
        self.assertEqual(ws_err['code'], 'invalid')

    async def test_new_search_cancels_previous_without_blocking_dispatch(self):
        started = threading.Event()
        stopped = threading.Event()

        def lookup(root, query, cancel):
            if query == 'old':
                started.set()
                if cancel.wait(3):
                    stopped.set()
            return {'entries': [], 'truncated': False}

        with patch('plugins.files.search_workspace', side_effect=lookup):
            await self.peer.dispatch(dict(op='search', id='s1', query='old'))
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            await self.peer.dispatch(dict(op='search', id='s2', query='new'))
            await asyncio.wait_for(asyncio.gather(*self.peer.background), 2)
            self.assertTrue(stopped.is_set())
            replies = {m['id']: m for m in self.peer.ws.messages}
            self.assertTrue(replies['s1']['cancelled'])
            self.assertNotIn('cancelled', replies['s2'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux descriptor-relative I/O')
    async def test_tasks_read_fresh_without_running(self):
        config = self.root / '.fdeck/tasks.json'
        self.assertEqual(read_tasks(self.root), [])
        config.parent.mkdir()
        task = dict(title='Check', description='', type='bash', command='printf ok')
        config.write_text(json.dumps(dict(tasks=[task])))
        self.assertEqual((await self.dispatch('tasks'))['tasks'], [task])
        self.assertNotIn('terminal', self.peer.state)
        config.write_text('[]')
        self.assertEqual(read_tasks(self.root), [])
        for content in ('{', '{"tasks":{}}', '[{"type":"wrong"}]'):
            config.write_text(content)
            with self.assertRaisesRegex(ValueError, 'tasks.json'):
                read_tasks(self.root)
        config.unlink()
        config.symlink_to(self.root.parent / 'outside.json')
        with self.assertRaisesRegex(ValueError, 'tasks.json'):
            read_tasks(self.root)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux PTY')
    async def test_command_runs_once_and_remains_interactive(self):
        request = dict(op='pty-open', id='task-shell',
                       command="printf 'x' >> launches; mkdir child; cd child; printf 'TASK_OK\\n'")

        async def wait_output(text):
            while text not in ''.join(m['data'] for m in self.peer.ws.messages if m['op'] == 'pty-data'):
                await asyncio.sleep(0.02)

        with patch.dict(os.environ, HOME=str(self.root), HISTFILE='/dev/null'):
            await self.peer.dispatch(request)
            await asyncio.wait_for(wait_output('TASK_OK'), 5)
            await self.peer.dispatch(request)
            await self.peer.dispatch(dict(op='pty-resize', id='task-shell', cols=115, rows=32))
            await self.peer.dispatch(dict(op='pty-input', id='task-shell', data="printf 'CHECK_%s\\n' \"$PWD\"\n"))
            await asyncio.wait_for(wait_output('CHECK_' + str(self.root / 'child')), 5)
            await asyncio.wait_for(self.peer.dispatch(dict(op='pty-close', id='task-shell')), 3)
            await self.peer.dispatch(request)
            self.assertEqual(self.peer.ws.messages[-1]['code'], 'already_run')
            self.assertEqual((self.root / 'launches').read_text(), 'x')
            await self.peer.dispatch(dict(op='pty-open', id='fresh'))
            term = self.peer.state['terminal']['sessions']['fresh'][0]
            await asyncio.wait_for(self.kernel.emit('disconnect', self.peer), 3)
            self.assertIsNotNone(term.process.returncode)
            self.assertIsNone(term.master)


if __name__ == '__main__':
    unittest.main(verbosity=2)
