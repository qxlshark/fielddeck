"""Local system and services tests. Systemd and journal commands are always fakes."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
from kernel import Kernel, Peer, RequestError
from plugins.services import journal, units
from plugins.system import metrics, process_detail

UNIT = 'fielddeck-test.service'


class Metrics(TestCase):
    def test_delta_and_reset(self):
        a = SimpleNamespace(user=2, system=1, idle=5, guest=2, iowait=2)
        self.assertEqual(metrics.cpu_counters(a), (10, 3))
        self.assertEqual(metrics.cpu_delta([(10, 3), (3, 2)], [(20, 7), (13, 7)]), (45, [40, 50]))
        self.assertEqual(metrics.cpu_delta(None, [(20, 7)]), (None, [None]))
        self.assertEqual(metrics.cpu_delta([(20, 7)], [(20, 7)]), (None, [None]))
        self.assertIsNone(metrics.rate(9, 8, 1))
        self.assertIsNone(metrics.rate(None, 9, 1))
        self.assertEqual(metrics.rate(5, 25, 2), 10)

    def test_fresh_sample_does_not_inherit_admin_fields(self):
        sampler = metrics.Sampler()
        sample = sampler.sample(True)
        self.assertTrue(sample['memory']['total'] > 0)
        self.assertTrue(sample['cpu']['cores'])
        self.assertTrue(sample['processCount'])
        self.assertNotIn('cmdline', sample['processes'][0])
        self.assertNotIn('processes', sampler.sample())
        with patch.object(metrics, 'connection_rows', return_value={'connections': ['sensitive']}):
            self.assertTrue(sampler.sample(False, True)['connections'])
            self.assertNotIn('connections', sampler.sample(True))
        json.dumps(sample, allow_nan=False).encode()

    def test_created_time_and_redaction(self):
        with patch('psutil.Process') as process:
            proc = process.return_value
            proc.create_time.return_value = 4.5
            proc.is_running.return_value = True
            with self.assertRaises(RequestError):
                process_detail(37, 3.0)
            proc.cmdline.assert_not_called()
            proc.cmdline.return_value = ['runner', '--token', 'sample']
            self.assertEqual(process_detail(37, 4.5), {'command': None, 'redacted': True})
            proc.cmdline.return_value = ['runner', 'demo']
            self.assertEqual(process_detail(37, 4.5)['command'], 'runner demo')

    def test_probe_hooks(self):
        with patch.object(metrics, '_gpu_probes', []), patch.object(metrics, '_host_probes', []):
            metrics.register_host_probe(lambda: {'board': 'demo-board'})
            metrics.register_gpu_probe(lambda: {'name': 'Demo GPU', 'percent': 42, 'mhz': 900})
            self.assertEqual(metrics.host_info()['board'], 'demo-board')
            self.assertNotIn('l4t', metrics.host_info())
            self.assertEqual(metrics.gpu_info(), {'name': 'Demo GPU', 'percent': 42, 'mhz': 900})


class Units(TestCase):
    def test_units_allowlist_and_gateway(self):
        text = ('user:fielddeck-test.service, user:fielddeck@sim.service, user:robot-console@sim.service,'
                'user:fielddeck@gateway.service, user:robot-console@gateway.service,system:fielddeck.service,user:other.service,'
                'system:*.service,user:../app.service,user:bad.service;id,service:bad.service,'
                'user:--help.service,user:template@.service,user:foo\\x2dbar.service')
        groups = ['/user.slice/user@1000.service/other.service']
        self.assertEqual(units.allowlist(text, groups), {('user', UNIT), ('user', 'fielddeck@sim.service'), ('user', 'robot-console@sim.service')})
        with patch.object(units, 'run', return_value='Id=other.service\nNames=other.service\n') as run:
            with self.assertRaises(RequestError):
                units.change('user', UNIT, 'start')
            self.assertEqual(run.call_count, 1)
        with patch.object(units, 'run', return_value='Id='+UNIT+'\nNames='+UNIT+' fielddeck.service') as run:
            with self.assertRaises(RequestError):
                units.change('user', UNIT, 'stop')
            self.assertEqual(run.call_count, 1)

    def test_combined_list_and_unloaded_service(self):
        outputs = ['● crash.service loaded failed failed Test Failure\n'
                   'work.service loaded active running Work Runner\n',
                   'work.service enabled enabled\n'+UNIT+' disabled enabled\n',
                   'Id='+UNIT+'\nDescription=Demo\nLoadState=loaded\nActiveState=inactive\nSubState=dead\n']
        with patch.object(units, 'run', side_effect=outputs) as run:
            rows = {r['unit']: r for r in units.inventory('user', {('user', UNIT)})}
        self.assertEqual(rows['crash.service']['active'], 'failed')
        self.assertEqual(rows['work.service']['enabled'], 'enabled')
        self.assertEqual(rows[UNIT]['description'], 'Demo')
        self.assertEqual(rows[UNIT]['active'], 'inactive')
        self.assertEqual(run.call_args.args[-1], UNIT)

    def test_exact_argv(self):
        result = SimpleNamespace(returncode=0, stdout='Id='+UNIT+'\nMainPID=0\nNames='+UNIT+'\n')
        with patch.object(units.subprocess, 'run', return_value=result) as run:
            units.change('user', UNIT, 'restart')
            self.assertEqual(run.call_args.args[0], ['/usr/bin/systemctl', '--user', '--no-pager',
                                                      '--no-ask-password', 'restart', '--', UNIT])
            self.assertFalse(run.call_args.kwargs.get('shell'))


class Journal(IsolatedAsyncioTestCase):
    def test_sanitization_and_limits(self):
        decoder = journal.Decoder()
        for text in ('--password test', 'Authorization: Bearer sample', 'X-Api-Key: sample',
                     'access_token=sample', 'proto://user:sample@localhost', '{"secret":"sample"}',
                     '-----BEGIN PRIVATE KEY-----', 'sample', '-----END PRIVATE KEY-----'):
            raw = (json.dumps({'MESSAGE': text, '_CMDLINE': 'ignored'})+'\n').encode()
            self.assertFalse(list(decoder.feed(raw[:7])))
            line, = decoder.feed(raw[7:])
            self.assertEqual(line['message'], journal.HIDDEN)
            self.assertNotIn('_CMDLINE', line)
        row = decoder.row(json.dumps({'MESSAGE': '\x1b[32mhealthy\x1b[0m'}))
        self.assertEqual(row['message'], 'healthy')
        self.assertEqual(len(decoder.row(json.dumps({'MESSAGE': 'x'*2048}))['message']), 1025)
        self.assertFalse(list(decoder.feed(b'a'*(journal.MAX_BYTES+1))))
        self.assertIn('超长', next(decoder.feed(b'\n'))['message'])

    async def test_burst_and_uid_match(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b'{"MESSAGE":"ok"}\n'*1000)
        reader.feed_eof()
        batches = [b async for b in journal.batches(reader)]
        self.assertEqual(len(batches), 1)
        self.assertEqual(len(batches[0][0]), journal.BATCH)
        self.assertEqual(batches[0][1], 1000-journal.BATCH)
        fake = SimpleNamespace(stdout=reader, returncode=0)
        with patch.object(os, 'getuid', create=True, return_value=123), \
             patch.object(asyncio, 'create_subprocess_exec', new=AsyncMock(return_value=fake)) as spawn:
            await journal.follow(SimpleNamespace(send=AsyncMock()), 's', 'user', UNIT)
            self.assertEqual(spawn.call_args.args[-2:], ('_SYSTEMD_USER_UNIT='+UNIT, '_UID=123'))
            self.assertNotIn('--user', spawn.call_args.args)
            await journal.follow(SimpleNamespace(send=AsyncMock()), 's', 'system', UNIT)
            self.assertEqual(spawn.call_args.args[-2:], ('--system', '--unit='+UNIT))


class Permissions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.kernel = Kernel(SimpleNamespace(root=Path.cwd()))
        with patch.dict(os.environ, FIELDDECK_MANAGED_UNITS='user:'+UNIT):
            self.kernel.install('system')
            self.kernel.install('services')
        self.messages = []

    async def send_str(self, data):
        self.messages.append(json.loads(data))

    def peer(self, role):
        return Peer(self.kernel, self, SimpleNamespace(username=role, role=role))

    async def call(self, peer, op, **fields):
        await peer.dispatch(dict(op=op, **fields))
        await asyncio.gather(*list(peer.background))
        return self.messages.pop()

    async def test_roles_and_explicit_confirmation(self):
        req = dict(scope='user', unit=UNIT, action='start', confirm=True)
        with patch.object(units, 'inventory', return_value=[dict(unit=UNIT)]), \
             patch.object(units, 'change') as change:
            for role in ('viewer', 'operator'):
                peer = self.peer(role)
                for op in ('system.process', 'services.action', 'services.follow', 'services.unfollow'):
                    self.assertEqual((await self.call(peer, op, **req))['code'], 'forbidden')
                self.assertEqual((await self.call(peer, 'system.snapshot', connections=True))['code'], 'forbidden')
                self.assertFalse((await self.call(peer, 'services.list', scope='user'))['units'][0]['managed'])
            admin = self.peer('admin')
            self.assertTrue((await self.call(admin, 'services.list', scope='user'))['units'][0]['managed'])
            for override in (dict(scope='system'), dict(unit='other.service'), dict(action='reset-failed'),
                             dict(unit='*'), dict(confirm=1), dict(confirm=False)):
                self.assertEqual((await self.call(admin, 'services.action', **(req | override)))['op'], 'error')
            change.assert_not_called()
            for action in units.ACTIONS:
                result = await self.call(admin, 'services.action', **(req | dict(action=action)))
                self.assertTrue(result['ok'])
                change.assert_called_with('user', UNIT, action)

    async def test_unfollow_and_disconnect(self):
        admin = self.peer('admin')
        streams = set()
        async def watch(peer, stream, scope, unit):
            streams.add(stream)
            try:
                await asyncio.Event().wait()
            finally:
                streams.remove(stream)
        with patch.object(units, 'inventory', return_value=[dict(unit=UNIT)]), \
             patch.object(journal, 'follow', new=watch):
            await self.call(admin, 'services.list', scope='user')
            result = await self.call(admin, 'services.follow', scope='user', unit='*.service', stream='bad')
            self.assertEqual(result['code'], 'invalid')
            for stream in ('one', 'two'):
                ack = await self.call(admin, 'services.follow', scope='user', unit=UNIT, stream=stream)
                self.assertTrue(ack['ok'])
            await asyncio.sleep(0)  # The fake socket's immediate send need not yield.
            self.assertEqual(streams, {'one', 'two'})
            await self.call(admin, 'services.unfollow', stream='two')
            self.assertEqual(streams, {'one'})
            await self.kernel.emit('disconnect', admin)
            self.assertFalse(streams)


if __name__ == '__main__':
    main(verbosity=2)
