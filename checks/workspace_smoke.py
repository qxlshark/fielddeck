"""Linux Python regression checks. Uses temporary files and a local PTY."""

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
from kernel import Kernel, Peer
from plugins.terminal.tasks import read_tasks
from plugins.files.browse import search_workspace


class LocalSocket:
    def __init__(self):
        self.messages = []

    async def send_str(self, payload):
        self.messages.append(json.loads(payload))


class WorkspaceChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        self.config = self.root / '.fdeck' / 'tasks.json'
        self.config.parent.mkdir()
        self.task = {'title': 'Check', 'description': '', 'type': 'bash', 'command': "printf 'task ok\\n'"}
        self.robot = Mock()
        self.ws = LocalSocket()
        self.kernel = Kernel(SimpleNamespace(root=self.root))
        self.kernel.install('terminal')
        self.kernel.install('files')
        def mock_controller(api):
            api.capability('fixture.drive')
            async def stop(peer, req):
                self.robot.stop()
                await peer.send({'op':'stop'})
            api.operation('stop', 'fixture.drive', stop)
        self.kernel.install('fixture', mock_controller)
        self.peer = Peer(self.kernel, self.ws, SimpleNamespace(role='admin'))
        self.addAsyncCleanup(self.kernel.emit,'disconnect',self.peer)

    async def denied(self, req):
        other=Peer(self.kernel, LocalSocket(), SimpleNamespace(role='viewer'))
        await other.dispatch(req)
        self.assertEqual(other.ws.messages[-1]['code'],'forbidden')

    async def settle(self):
        await asyncio.wait_for(asyncio.gather(*self.peer.background),3)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux descriptor-relative I/O')
    async def test_config_reloads_without_execution(self):
        self.assertEqual(read_tasks(self.root), [])
        self.config.write_text(json.dumps({'tasks': [self.task]}))
        await self.denied({'op': 'tasks', 'id': 'menu'})
        await self.peer.dispatch({'op': 'tasks', 'id': 'menu'})
        await self.settle()
        self.assertEqual(self.ws.messages[-1], {'op': 'tasks', 'id': 'menu', 'tasks': [self.task]})
        self.assertFalse(self.peer.state.get('terminal'))
        self.config.write_text(json.dumps([dict(self.task, requires='example.read')]))
        self.assertEqual(read_tasks(self.root, self.peer.can), [])
        self.assertEqual(read_tasks(self.root, lambda key:key=='example.read'), [self.task])
        self.config.write_text('[]')
        self.assertEqual(read_tasks(self.root), [])
        for content in ('{', '{"tasks":{}}', '[{"type":"wrong"}]'):
            self.config.write_text(content)
            with self.assertRaisesRegex(ValueError, 'tasks.json'):
                read_tasks(self.root)
        self.config.unlink()
        self.config.symlink_to(Path(self.temp.name) / 'outside.json')
        with self.assertRaisesRegex(ValueError, 'tasks.json'):
            read_tasks(self.root)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux symlinks')
    def test_path_search_bounds_and_symlinks(self):
        (self.root / 'Sensor').mkdir()
        (self.root / 'Sensor' / 'scan.txt').write_text('content-only')
        (self.root / 'outside').symlink_to(Path(self.temp.name), target_is_directory=True)
        found = search_workspace(self.root, 'SENSOR/', threading.Event())
        self.assertEqual(found, {'entries': [{'path': '/Sensor/scan.txt', 'type': 'file'}], 'truncated': False})
        self.assertEqual(search_workspace(self.root, 'Sensor', threading.Event())['entries'][0]['type'], 'dir')
        for query in ('outside', 'content-only', ''):
            self.assertEqual(search_workspace(self.root, query, threading.Event())['entries'], [])
        for i in range(130):
            (self.root / f'match{i}').touch()
        result = search_workspace(self.root, 'match', threading.Event())
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['entries']), 120)

    async def test_new_search_and_stop_interrupt_old_search(self):
        started = threading.Event()
        stopped = threading.Event()

        def lookup(root, query, cancel):
            if query == 'old':
                started.set()
                if cancel.wait(3):
                    stopped.set()
            return {'entries': [], 'truncated': False}

        await self.denied({'op': 'search', 'id': 's1', 'query': 'old'})
        with patch('plugins.files.search_workspace', side_effect=lookup):
            await self.peer.dispatch({'op': 'search', 'id': 's1', 'query': 'old'})
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            await asyncio.wait_for(self.peer.dispatch({'op': 'stop'}), 0.5)
            self.robot.stop.assert_called_once_with()
            self.assertEqual(self.ws.messages, [{'op': 'stop'}])
            await self.peer.dispatch({'op': 'search', 'id': 's2', 'query': 'new'})
            await self.settle()
            self.assertTrue(await asyncio.to_thread(stopped.wait, 1))
            self.assertTrue(next(m for m in self.ws.messages if m.get('id')=='s1')['cancelled'])
            self.assertEqual(next(m for m in self.ws.messages if m.get('id')=='s2')['entries'],[])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux PTY')
    async def test_command_pty_runs_once_and_stays_interactive(self):
        command = "printf 'x' >> launches; mkdir child; cd child; printf 'TASK_OK\\n'"
        request = {'op': 'pty-open', 'id': 'task-shell', 'command': command}
        await self.denied(request)
        await self.peer.dispatch(request)
        await self.peer.dispatch(request)

        def output():
            return ''.join(m['data'] for m in self.ws.messages if m['op'] == 'pty-data')

        async def wait_output(text):
            while text not in output():
                await asyncio.sleep(0.02)

        await asyncio.wait_for(wait_output('TASK_OK'), 5)
        await self.peer.dispatch({'op': 'pty-input', 'id': 'task-shell', 'data': "printf 'CHECK_%s\\n' \"$PWD\"\n"})
        await asyncio.wait_for(wait_output('CHECK_' + str(self.root / 'child')), 5)
        self.assertEqual((self.root / 'launches').read_text(), 'x')
        await self.peer.dispatch({'op': 'pty-close', 'id': 'task-shell'})
        await self.peer.dispatch(request)
        self.assertEqual(self.ws.messages[-1]['code'],'already_run')
        self.assertEqual((self.root / 'launches').read_text(), 'x')


if __name__ == '__main__':
    unittest.main()
