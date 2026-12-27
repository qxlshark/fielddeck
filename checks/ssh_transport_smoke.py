"""Run with python checks/ssh_transport_smoke.py. Verifies Zero-Agent SSH/SFTP transport,
strict SSH flags, SFTP parsing & atomic put+rename, remote /proc telemetry & delta isolation,
SSH PTY close_peer cleanup, local+remote file management ops, and authenticated HTTP upload/download."""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import posixpath
import secrets
import shlex
import shutil
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientSession, DummyCookieJar
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'server'))
import identity
from bridge import DEFAULT_MAX_UPLOAD_BYTES, Gateway
from hosts import HostEntry
from kernel import Kernel, RequestError
from transports.ssh import (
    BASE_SSH_OPTS,
    RemoteSystemSampler,
    SshTransport,
    normalize_remote_path,
    parse_remote_system_output,
    parse_sftp_ls,
    sftp_quote,
)


def assert_raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f'Expected {exc_type.__name__} from {fn}')


def make_ssh_host(host_id='robot-b', root='/srv/robot'):
    return HostEntry(
        id=host_id,
        name=f'Host {host_id}',
        site='lab',
        transport='ssh',
        roles=frozenset({'operator', 'admin'}),
        ssh={
            'host': '192.0.2.20',
            'port': 2222,
            'user': 'fieldops',
            'identityFile': '/etc/fielddeck/keys/robot_ed25519',
            'knownHosts': '/etc/fielddeck/known_hosts',
            'proxyJump': 'bastion.example.invalid',
            'root': root,
        },
        online=True,
    )


def sample_proc_output(*, hostname='robot-b', cpu0=(100, 0, 50, 850, 0, 0, 0, 0),
                       cpu1=(200, 0, 100, 700, 0, 0, 0, 0), rx=1000, tx=500,
                       proc_utime=100, proc_stime=50, include_procs=True, include_conns=True):
    lines = [
        '===FD:HOST===',
        hostname,
        'Linux',
        '6.8.0-generic',
        'aarch64',
        '100',
        '4096',
        '===FD:OS===',
        'PRETTY_NAME="Ubuntu 24.04 LTS"',
        '===FD:MODEL===',
        'Generic Edge Board',
        '===FD:CPUINFO===',
        'processor\t: 0',
        'model name\t: Arm Cortex-A78',
        'physical id\t: 0',
        'core id\t\t: 0',
        'processor\t: 1',
        'model name\t: Arm Cortex-A78',
        'physical id\t: 0',
        'core id\t\t: 1',
        '===FD:CPUFREQ===',
        '1800000',
        '===FD:UPTIME===',
        '12345.67 9999.00',
        '===FD:LOADAVG===',
        '0.42 0.35 0.28 1/120 4321',
        '===FD:STAT===',
        'cpu  300 0 150 1550 0 0 0 0',
        'cpu0 ' + ' '.join(map(str, cpu0)),
        'cpu1 ' + ' '.join(map(str, cpu1)),
        'btime 1700000000',
        '===FD:MEMINFO===',
        'MemTotal:       8000000 kB',
        'MemAvailable:   4000000 kB',
        'SwapTotal:      2000000 kB',
        'SwapFree:       1500000 kB',
        '===FD:DF===',
        'Filesystem Type 1B-blocks Used Available Capacity Mounted on',
        '/dev/nvme0n1p1 ext4 100000000000 25000000000 75000000000 25% /',
        '===FD:NETDEV===',
        'Inter-|   Receive |  Transmit',
        ' face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed',
        f'  eth0: {rx} 10 1 2 0 0 0 0 {tx} 8 0 1 0 0 0 0',
        '    lo: 500 5 0 0 0 0 0 0 500 5 0 0 0 0 0 0',
        '===FD:NETMETA===',
        'eth0\tup\t1000\t0x1003',
        'lo\tunknown\t\t0x9',
        '===FD:THERMAL===',
        'cpu-thermal\t48500',
        'gpu-thermal\t42000',
        '===FD:GPU===',
        'drm\t/sys/class/drm/card0/device/gpu_busy_percent\t37',
        'devfreq_freq\t/sys/class/devfreq/17000000.gpu/cur_freq\t918000000',
    ]
    if include_procs:
        # Fields after (comm): state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt utime stime cutime cstime priority nice num_threads itrealvalue starttime vsize rss
        fields = [
            'R', '1', '42', '42', '0', '-1', '0', '0', '0', '0', '0',
            str(proc_utime), str(proc_stime), '0', '0', '20', '0', '4', '0', '1000', '104857600', '2500',
        ]
        lines.extend([
            '===FD:PROCS===',
            f'42 (robot (main) node) ' + ' '.join(fields),
        ])
    if include_conns:
        lines.extend([
            '===FD:CONNS===',
            'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=900,fd=3))',
            'tcp ESTAB 0 0 192.0.2.20:22 192.0.2.10:54321 users:(("sshd",pid=901,fd=4))',
            '===FD:ADDRS===',
            '2: eth0    inet 192.0.2.20/24 brd 192.0.2.255 scope global eth0',
        ])
    return '\n'.join(lines) + '\n'


def test_command_construction_and_security(tmp: pathlib.Path):
    kernel = Kernel(SimpleNamespace(root=tmp))
    mux_dir = tmp / 'ssh-mux'
    transport = SshTransport(kernel, control_dir=mux_dir, enable_multiplex=True)
    host = make_ssh_host()

    ssh_argv = transport.build_ssh_argv(host, ['true'])
    assert ssh_argv[0] == 'ssh'
    # Required security options
    for i in range(0, len(BASE_SSH_OPTS), 2):
        flag, val = BASE_SSH_OPTS[i], BASE_SSH_OPTS[i + 1]
        assert any(ssh_argv[j] == flag and ssh_argv[j + 1] == val for j in range(len(ssh_argv) - 1)), (flag, val)
    assert '-p' in ssh_argv and ssh_argv[ssh_argv.index('-p') + 1] == '2222'
    assert '-i' in ssh_argv and ssh_argv[ssh_argv.index('-i') + 1] == '/etc/fielddeck/keys/robot_ed25519'
    assert 'UserKnownHostsFile=/etc/fielddeck/known_hosts' in ssh_argv
    assert '-J' in ssh_argv and ssh_argv[ssh_argv.index('-J') + 1] == 'bastion.example.invalid'
    assert 'ControlMaster=auto' in ssh_argv
    assert 'ControlPersist=60' in ssh_argv
    assert any(arg.startswith('ControlPath=') and arg.endswith('fd-ssh-%C') for arg in ssh_argv)
    assert ssh_argv[-3:] == ['--', 'fieldops@192.0.2.20', 'true']

    sftp_argv = transport.build_sftp_argv(host)
    assert sftp_argv[0] == 'sftp'
    assert '-P' in sftp_argv and sftp_argv[sftp_argv.index('-P') + 1] == '2222'
    assert '-b' in sftp_argv and sftp_argv[sftp_argv.index('-b') + 1] == '-'
    assert sftp_argv[-2:] == ['--', 'fieldops@192.0.2.20']

    # Strict POSIX path containment & traversal blocking
    assert normalize_remote_path('/srv/robot', '/') == ('/', '/srv/robot')
    assert normalize_remote_path('/srv/robot', '/logs/app.txt') == ('/logs/app.txt', '/srv/robot/logs/app.txt')
    for bad in ('/../etc/passwd', '/logs/../../etc/shadow', '/.env', '/.ssh/id_rsa', '/secret_key.pem', '/a\\b', '/a\nb'):
        assert_raises(RequestError, normalize_remote_path, '/srv/robot', bad)

    # SFTP quoting blocks control chars / batch injection and escapes quotes
    assert sftp_quote('/srv/robot/file "1".txt') == '"/srv/robot/file \\"1\\".txt"'
    assert_raises(RequestError, sftp_quote, '/srv/robot/ok\nrm -rf /')
    assert_raises(RequestError, sftp_quote, '/srv/robot/bad\x00name')

    # SFTP ls -la parser filters symlinks, sensitive names, . and ..
    raw_ls = '\n'.join([
        'sftp> ls -la "/srv/robot"',
        'drwxr-xr-x    3 fieldops fieldops     4096 Dec 24 10:00 .',
        'drwxr-xr-x    3 fieldops fieldops     4096 Dec 24 10:00 ..',
        'drwxr-xr-x    2 fieldops fieldops     4096 Dec 24 10:01 src',
        '-rw-r--r--    1 fieldops fieldops      128 Dec 24 10:02 hello world.txt',
        '-rw-------    1 fieldops fieldops       64 Dec 24 10:02 .env',
        'drwx------    2 fieldops fieldops     4096 Dec 24 10:02 .ssh',
        'lrwxrwxrwx    1 fieldops fieldops       11 Dec 24 10:02 evil_link -> /etc/passwd',
    ])
    entries = parse_sftp_ls(raw_ls, '/')
    assert [(e['name'], e['type'], e['size']) for e in entries] == [
        ('src', 'dir', 4096),
        ('hello world.txt', 'file', 128),
    ]
    transport.shutdown()
    print('PASS: SshTransport strict argv, root containment, injection blocking, SFTP ls parser')


def test_remote_metrics_parser_and_deltas():
    raw1 = sample_proc_output(
        hostname='robot-b',
        cpu0=(100, 0, 50, 850, 0, 0, 0, 0),
        cpu1=(200, 0, 100, 700, 0, 0, 0, 0),
        rx=1000, tx=500, proc_utime=100, proc_stime=50,
    )
    raw2 = sample_proc_output(
        hostname='robot-b',
        cpu0=(150, 0, 70, 880, 0, 0, 0, 0),  # dt=100, db=70 -> 70.0%
        cpu1=(230, 0, 120, 750, 0, 0, 0, 0),  # dt=100, db=50 -> 50.0% -> total 60.0%
        rx=5000, tx=2500, proc_utime=140, proc_stime=60,  # +0.5s over 2.0s -> 25.0%
    )
    sampler = RemoteSystemSampler()
    p1 = parse_remote_system_output(raw1)
    sampler.apply_parsed(p1, now=100.0, update_base=True, update_procs=True, update_conns=True)
    s1 = sampler.build_result(processes=True, connections=True)
    assert s1['host']['name'] == 'robot-b'
    assert s1['host']['os'] == 'Ubuntu 24.04 LTS'
    assert s1['cpu']['percent'] is None
    assert s1['cpu']['mhz'] == 1800
    assert s1['memory']['used'] == 4000000 * 1024
    assert s1['disk']['total'] == 100000000000
    assert s1['gpu'] == {'name': 'card0', 'percent': 37, 'mhz': 918}
    assert s1['processes'][0]['name'] == 'robot (main) node'
    assert s1['connectionCount'] == 2
    assert '192.0.2.20' in s1['addresses']['eth0']

    p2 = parse_remote_system_output(raw2)
    sampler.apply_parsed(p2, now=102.0, update_base=True, update_procs=True, update_conns=False)
    s2 = sampler.build_result(processes=True, connections=False)
    assert s2['cpu']['percent'] == 60.0
    assert s2['cpu']['cores'] == [70.0, 50.0]
    eth0 = next(n for n in s2['network'] if n['name'] == 'eth0')
    assert eth0['inbound'] == 2000 and eth0['outbound'] == 1000
    assert s2['processes'][0]['cpu'] == 25.0
    assert 'connections' not in s2  # viewer isolation!
    print('PASS: Remote /proc + /sys + df + ss parser and per-host delta computation')


class FakeRemoteFS:
    """In-memory mock runner implementing ssh + sftp batch for SshTransport unit & live tests."""

    def __init__(self, root='/srv/robot'):
        self.root = root
        self.files: dict[str, bytes] = {
            posixpath.join(root, 'hello.txt'): b'hello remote\n',
        }
        self.dirs: set[str] = {root}
        self.symlinks: dict[str, str] = {
            posixpath.join(root, 'evil_link'): '/etc/passwd',
        }
        self.mtimes: dict[str, str] = {
            posixpath.join(root, 'hello.txt'): 'Dec 24 10:00',
        }
        self.probe_ok = True
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.sys_tick = 0

    def _unquote(self, token: str) -> str:
        if token.startswith('"') and token.endswith('"'):
            return token[1:-1].replace('\\"', '"').replace('\\\\', '\\')
        return token

    def _split_two(self, rest: str) -> tuple[str, str]:
        out = []
        i = 0
        while i < len(rest):
            while i < len(rest) and rest[i].isspace():
                i += 1
            if i >= len(rest):
                break
            if rest[i] == '"':
                i += 1
                buf = []
                while i < len(rest):
                    if rest[i] == '\\' and i + 1 < len(rest):
                        buf.append(rest[i + 1])
                        i += 2
                    elif rest[i] == '"':
                        i += 1
                        break
                    else:
                        buf.append(rest[i])
                        i += 1
                out.append(''.join(buf))
            else:
                j = i
                while j < len(rest) and not rest[j].isspace():
                    j += 1
                out.append(rest[i:j])
                i = j
        return out[0], out[1]

    async def __call__(self, argv: list[str], *, stdin_data: bytes | None = None, timeout: float = 15.0):
        self.calls.append((list(argv), stdin_data))
        prog = argv[0]
        if prog == 'ssh':
            if argv[-1] == 'true':
                return (0, b'', b'') if self.probe_ok else (255, b'', b'Connection refused')
            script = (stdin_data or b'').decode('utf-8', 'replace')
            if '===FD:HOST===' in script:
                self.sys_tick += 1
                t = self.sys_tick
                out = sample_proc_output(
                    hostname='robot-b',
                    cpu0=(100 + 20 * t, 0, 50 + 10 * t, 850 + 70 * t, 0, 0, 0, 0),
                    cpu1=(200 + 10 * t, 0, 100 + 10 * t, 700 + 80 * t, 0, 0, 0, 0),
                    rx=1000 * t, tx=500 * t, proc_utime=100 + 10 * t, proc_stime=50,
                    include_procs='===FD:PROCS===' in script,
                    include_conns='===FD:CONNS===' in script,
                )
                return 0, out.encode('utf-8'), b''
            if '/proc/' in script and '/cmdline' in script:
                if '/proc/42/cmdline' in script:
                    return 0, b'python3 app.py --token supersecret ', b''
                return 0, b'python3 worker.py --mode run ', b''
            if script.startswith('find '):
                lines = []
                for p in sorted(self.dirs):
                    if p != self.root and p.startswith(self.root + '/'):
                        lines.append('d\t' + p[len(self.root) + 1:])
                for p in sorted(self.files):
                    if p.startswith(self.root + '/'):
                        lines.append('f\t' + p[len(self.root) + 1:])
                return 0, ('\n'.join(lines) + '\n').encode('utf-8'), b''
            if 'cp -P -- "$SRC" "$DST"' in script or 'cp -RP -- "$SRC" "$DST"' in script:
                env = {}
                for line in script.splitlines():
                    for key in ('SRC=', 'DST=', 'DST_PARENT='):
                        if line.startswith(key):
                            env[key[:-1]] = shlex.split(line[len(key):])[0]
                src = env.get('SRC', '')
                dst = env.get('DST', '')
                dst_parent = env.get('DST_PARENT', '')
                if src in self.symlinks:
                    return 21, b'', b'FD_ERR:SYMLINK\n'
                if src not in self.files and src not in self.dirs:
                    return 22, b'', b'FD_ERR:NOT_FOUND\n'
                if dst_parent not in self.dirs or dst_parent in self.symlinks:
                    return 22, b'', b'FD_ERR:NOT_FOUND\n'
                if dst in self.files or dst in self.dirs or dst in self.symlinks:
                    return 23, b'', b'FD_ERR:CONFLICT\n'
                if src in self.files:
                    self.files[dst] = self.files[src]
                    self.mtimes[dst] = 'Dec 24 10:30'
                    return 0, b'FD_COPIED:1\n', b''
                # Recursive dir copy
                prefix = src.rstrip('/') + '/'
                copied = 1
                self.dirs.add(dst)
                for d in list(self.dirs):
                    if d.startswith(prefix):
                        self.dirs.add(dst + d[len(src):])
                        copied += 1
                for f, data in list(self.files.items()):
                    if f.startswith(prefix):
                        new_f = dst + f[len(src):]
                        self.files[new_f] = data
                        self.mtimes[new_f] = 'Dec 24 10:30'
                        copied += 1
                return 0, f'FD_COPIED:{copied}\n'.encode('utf-8'), b''
            return 0, b'', b''

        if prog == 'sftp':
            batch = (stdin_data or b'').decode('utf-8')
            out_lines = []
            for raw in batch.splitlines():
                cmd = raw.strip()
                if not cmd:
                    continue
                ignore_err = cmd.startswith('-')
                if ignore_err:
                    cmd = cmd[1:].lstrip()
                if cmd.startswith('ls -la '):
                    target = self._unquote(cmd[7:].strip())
                    if target in self.files:
                        sz = len(self.files[target])
                        mt = self.mtimes.get(target, 'Dec 24 10:00')
                        out_lines.append(f'-rw-r--r-- 1 u g {sz} {mt} {target}')
                    elif target in self.dirs:
                        prefix = target.rstrip('/') + '/'
                        for d in sorted(self.dirs):
                            if d != target and posixpath.dirname(d) == target:
                                out_lines.append(f'drwxr-xr-x 2 u g 4096 Dec 24 10:00 {posixpath.basename(d)}')
                        for f, data in sorted(self.files.items()):
                            if posixpath.dirname(f) == target:
                                mt = self.mtimes.get(f, 'Dec 24 10:00')
                                out_lines.append(f'-rw-r--r-- 1 u g {len(data)} {mt} {posixpath.basename(f)}')
                        for lnk, dest in sorted(self.symlinks.items()):
                            if posixpath.dirname(lnk) == target:
                                out_lines.append(f'lrwxrwxrwx 1 u g 11 Dec 24 10:00 {posixpath.basename(lnk)} -> {dest}')
                    else:
                        if not ignore_err:
                            return 1, b'', b'No such file or directory'
                elif cmd.startswith('get '):
                    remote, local = self._split_two(cmd[4:])
                    if remote not in self.files:
                        return 1, b'', b'No such file or directory'
                    pathlib.Path(local).write_bytes(self.files[remote])
                elif cmd.startswith('put '):
                    local, remote = self._split_two(cmd[4:])
                    parent = posixpath.dirname(remote)
                    if parent not in self.dirs:
                        return 1, b'', b'No such file or directory'
                    self.files[remote] = pathlib.Path(local).read_bytes()
                    self.mtimes[remote] = f'Dec 24 10:{len(self.calls):02d}'
                elif cmd.startswith('rename '):
                    src, dst = self._split_two(cmd[7:])
                    if src in self.files:
                        self.files[dst] = self.files.pop(src)
                        self.mtimes[dst] = self.mtimes.pop(src, 'Dec 24 10:05')
                    elif src in self.dirs:
                        self.dirs.remove(src)
                        self.dirs.add(dst)
                    else:
                        return 1, b'', b'No such file or directory'
                elif cmd.startswith('mkdir '):
                    target = self._unquote(cmd[6:].strip())
                    if target in self.dirs or target in self.files:
                        return 1, b'', b'File exists'
                    if posixpath.dirname(target) not in self.dirs:
                        return 1, b'', b'No such file or directory'
                    self.dirs.add(target)
                elif cmd.startswith('rm '):
                    target = self._unquote(cmd[3:].strip())
                    if target not in self.files:
                        if not ignore_err:
                            return 1, b'', b'No such file or directory'
                    else:
                        del self.files[target]
                        self.mtimes.pop(target, None)
                elif cmd.startswith('rmdir '):
                    target = self._unquote(cmd[6:].strip())
                    if target not in self.dirs:
                        return 1, b'', b'No such file or directory'
                    has_child = any(posixpath.dirname(p) == target for p in (*self.files, *self.dirs))
                    if has_child:
                        return 1, b'', b'Directory not empty'
                    self.dirs.remove(target)
            return 0, ('\n'.join(out_lines) + '\n').encode('utf-8'), b''
        return 1, b'', b'unsupported binary'


class FakePtySession:
    def __init__(self, argv, cols, rows):
        self.argv = argv
        self.cols = cols
        self.rows = rows
        self.written = []
        self.closed = False
        self._done = asyncio.Event()

    def resize(self, cols, rows):
        self.cols, self.rows = cols, rows

    async def write(self, text):
        self.written.append(text)

    async def copy_output(self, send):
        await send('remote-ready$ ')
        await self._done.wait()
        return 0

    async def close(self):
        self.closed = True
        self._done.set()


async def run_live(root: pathlib.Path, hosts_file: pathlib.Path, pwd: str):
    kernel = Kernel(SimpleNamespace(root=root, hosts=hosts_file))
    kernel.install('system')
    kernel.install('files')
    kernel.install('terminal')

    fake_fs = FakeRemoteFS(root='/srv/robot')
    created_ptys: list[FakePtySession] = []

    async def fake_pty_factory(argv, cols, rows):
        sess = FakePtySession(argv, cols, rows)
        created_ptys.append(sess)
        return sess

    transport = SshTransport(kernel, runner=fake_fs, pty_factory=fake_pty_factory, enable_multiplex=False)
    kernel.hosts.register_transport('ssh', transport)
    gateway = Gateway(kernel)

    async with TestServer(gateway.create_app(), host='127.0.0.1') as server, ClientSession(cookie_jar=DummyCookieJar()) as client:
        url = server.make_url
        base = {'Origin': str(url('/').origin()), 'X-Fielddeck': '1'}

        async def login(name):
            r = await client.post(url('/api/login'), json={'username': name, 'password': pwd}, headers=base)
            assert r.status == 200, await r.text()
            return dict(base, Cookie=identity.COOKIE + '=' + r.cookies[identity.COOKIE].value)

        admin_hdr = await login('admin')
        viewer_hdr = await login('viewer')

        # 1. WS remote SSH operations: probe, system, files (list/read/write+conflict/mkdir/rename/delete/search), terminal PTY + close_peer
        ws = await client.ws_connect(url('/ws'), headers=admin_hdr)
        hello = await ws.receive_json()
        assert hello['op'] == 'hello'

        # hosts.probe online & offline
        await ws.send_json({'op': 'hosts.probe', 'id': 'p1', 'hostId': 'robot-b'})
        resp = await ws.receive_json()
        assert resp['op'] == 'hosts.probe' and resp['online'] is True and resp['link']['state'] == 'online'
        assert isinstance(resp['link']['rttMs'], (int, float))

        fake_fs.probe_ok = False
        await ws.send_json({'op': 'hosts.probe', 'id': 'p2', 'hostId': 'robot-b'})
        resp = await ws.receive_json()
        assert resp['op'] == 'hosts.probe' and resp['online'] is False and resp['link']['state'] == 'offline'
        fake_fs.probe_ok = True
        await ws.send_json({'op': 'hosts.probe', 'id': 'p3', 'hostId': 'robot-b'})
        resp = await ws.receive_json()
        assert resp['online'] is True

        # Remote system.snapshot & system.process (redaction)
        await ws.send_json({'op': 'system.snapshot', 'id': 's1', 'hostId': 'robot-b', 'processes': True, 'connections': True})
        resp = await ws.receive_json()
        assert resp['op'] == 'system.snapshot' and resp['hostId'] == 'robot-b'
        assert resp['host']['name'] == 'robot-b' and resp['processCount'] == 1 and resp['connectionCount'] == 2

        await ws.send_json({'op': 'system.process', 'id': 'sp1', 'hostId': 'robot-b', 'pid': 42, 'created': 1700000010.0})
        resp = await ws.receive_json()
        assert resp['op'] == 'system.process' and resp['redacted'] is True and resp['command'] is None

        # Remote files: list, read, write (atomic put+rename), conflict detection, mkdir, rename, delete, search
        await ws.send_json({'op': 'files', 'id': 'f1', 'hostId': 'robot-b', 'path': '/'})
        resp = await ws.receive_json()
        assert [e['name'] for e in resp['entries']] == ['hello.txt']

        await ws.send_json({'op': 'read', 'id': 'f2', 'hostId': 'robot-b', 'path': '/hello.txt'})
        read_resp = await ws.receive_json()
        assert read_resp['text'] == 'hello remote\n' and read_resp['version']

        # Valid write -> atomic put + rename
        await ws.send_json({
            'op': 'write', 'id': 'f3', 'hostId': 'robot-b',
            'path': '/hello.txt', 'version': read_resp['version'], 'text': 'updated remote\n',
        })
        write_resp = await ws.receive_json()
        assert write_resp['op'] == 'write' and write_resp['version'] != read_resp['version']
        assert fake_fs.files['/srv/robot/hello.txt'] == b'updated remote\n'
        # Verify SFTP batch used temp staging name + rename
        sftp_batches = [stdin.decode() for argv, stdin in fake_fs.calls if argv[0] == 'sftp' and stdin]
        assert any('.fielddeck-save-' in b and 'rename ' in b for b in sftp_batches)

        # Stale version write -> conflict!
        await ws.send_json({
            'op': 'write', 'id': 'f4', 'hostId': 'robot-b',
            'path': '/hello.txt', 'version': read_resp['version'], 'text': 'stale overwrite\n',
        })
        conflict_resp = await ws.receive_json()
        assert conflict_resp['op'] == 'error' and conflict_resp['code'] == 'conflict'
        assert fake_fs.files['/srv/robot/hello.txt'] == b'updated remote\n'

        # Remote mkdir, rename, delete
        await ws.send_json({'op': 'files.mkdir', 'id': 'fm1', 'hostId': 'robot-b', 'path': '/sub'})
        assert (await ws.receive_json())['ok'] is True
        await ws.send_json({'op': 'files.rename', 'id': 'fr1', 'hostId': 'robot-b', 'path': '/hello.txt', 'newPath': '/sub/renamed.txt'})
        assert (await ws.receive_json())['newPath'] == '/sub/renamed.txt'
        # Remote search: malicious query never reaches remote shell!
        malicious_query = 'renamed; id; $(whoami)'
        await ws.send_json({'op': 'search', 'id': 'fs1', 'hostId': 'robot-b', 'query': malicious_query})
        s_resp = await ws.receive_json()
        assert s_resp['op'] == 'search' and s_resp['entries'] == []
        last_find_stdin = [stdin.decode() for argv, stdin in fake_fs.calls if argv[0] == 'ssh' and stdin and b'find ' in stdin][-1]
        assert 'whoami' not in last_find_stdin and '; id' not in last_find_stdin

        await ws.send_json({'op': 'search', 'id': 'fs2', 'hostId': 'robot-b', 'query': 'renamed'})
        s_resp = await ws.receive_json()
        assert s_resp['entries'] == [{'path': '/sub/renamed.txt', 'type': 'file'}]

        # Remote files.copy: file copy, conflict, autoRename, recursive dir copy, quoting & security guards
        await ws.send_json({'op': 'files.copy', 'id': 'fc1', 'hostId': 'robot-b', 'path': '/sub/renamed.txt', 'newPath': '/sub/copied.txt'})
        fc_resp = await ws.receive_json()
        assert fc_resp['op'] == 'files.copy' and fc_resp['path'] == '/sub/copied.txt' and fc_resp['type'] == 'file' and fc_resp['copied'] == 1
        assert fake_fs.files['/srv/robot/sub/copied.txt'] == b'updated remote\n'

        # Conflict rejected when autoRename=False
        await ws.send_json({'op': 'files.copy', 'id': 'fc2', 'hostId': 'robot-b', 'path': '/sub/renamed.txt', 'newPath': '/sub/copied.txt'})
        assert (await ws.receive_json())['code'] == 'conflict'

        # autoRename=True picks sibling name cleanly (even for same-path paste!)
        await ws.send_json({'op': 'files.copy', 'id': 'fc3', 'hostId': 'robot-b', 'path': '/sub/renamed.txt', 'newPath': '/sub/renamed.txt', 'autoRename': True})
        fc3 = await ws.receive_json()
        assert fc3['path'] == '/sub/renamed (1).txt' and fake_fs.files['/srv/robot/sub/renamed (1).txt'] == b'updated remote\n'

        # Recursive directory copy & shell metacharacter quoting check
        await ws.send_json({'op': 'files.copy', 'id': 'fc4', 'hostId': 'robot-b', 'path': '/sub', 'newPath': '/sub; id'})
        fc4 = await ws.receive_json()
        assert fc4['path'] == '/sub; id' and fc4['type'] == 'dir' and fc4['copied'] == 4
        assert fake_fs.files['/srv/robot/sub; id/renamed.txt'] == b'updated remote\n'
        last_cp_stdin = [stdin.decode() for argv, stdin in fake_fs.calls if argv[0] == 'ssh' and stdin and b'cp -RP' in stdin][-1]
        assert "DST='/srv/robot/sub; id'" in last_cp_stdin

        # Remote copy security guards: self/descendant, root, symlink, traversal/sensitive
        await ws.send_json({'op': 'files.copy', 'id': 'fc_self', 'hostId': 'robot-b', 'path': '/sub', 'newPath': '/sub/nested', 'autoRename': True})
        assert (await ws.receive_json())['code'] == 'invalid'
        await ws.send_json({'op': 'files.copy', 'id': 'fc_root', 'hostId': 'robot-b', 'path': '/', 'newPath': '/root_copy'})
        assert (await ws.receive_json())['code'] == 'invalid'
        await ws.send_json({'op': 'files.copy', 'id': 'fc_sym', 'hostId': 'robot-b', 'path': '/evil_link', 'newPath': '/evil_copy'})
        assert (await ws.receive_json())['code'] == 'restricted'
        await ws.send_json({'op': 'files.copy', 'id': 'fc_trav', 'hostId': 'robot-b', 'path': '/sub/renamed.txt', 'newPath': '/../escape.txt'})
        assert (await ws.receive_json())['code'] == 'restricted'
        await ws.send_json({'op': 'files.copy', 'id': 'fc_env', 'hostId': 'robot-b', 'path': '/sub/renamed.txt', 'newPath': '/.env'})
        assert (await ws.receive_json())['code'] == 'restricted'

        # Clean up copied files in /sub before deleting /sub
        for p in ('/sub/copied.txt', '/sub/renamed (1).txt', '/sub/renamed.txt'):
            await ws.send_json({'op': 'files.delete', 'id': 'fd_' + p, 'hostId': 'robot-b', 'path': p})
            assert (await ws.receive_json())['ok'] is True
        await ws.send_json({'op': 'files.delete', 'id': 'fd2', 'hostId': 'robot-b', 'path': '/sub'})
        assert (await ws.receive_json())['ok'] is True
        assert DEFAULT_MAX_UPLOAD_BYTES == 512 * 1024 * 1024

        # Local files.mkdir, files.rename, files.delete via WS
        await ws.send_json({'op': 'files.mkdir', 'id': 'lm1', 'path': '/local_dir'})
        assert (await ws.receive_json())['ok'] is True
        assert (root / 'local_dir').is_dir()
        await ws.send_json({'op': 'files.rename', 'id': 'lr1', 'path': '/local_dir', 'newPath': '/local_dir2'})
        assert (await ws.receive_json())['newPath'] == '/local_dir2'
        assert (root / 'local_dir2').is_dir()
        await ws.send_json({'op': 'files.delete', 'id': 'ld1', 'path': '/local_dir2'})
        assert (await ws.receive_json())['ok'] is True
        assert not (root / 'local_dir2').exists()
        # Refuse deleting root
        await ws.send_json({'op': 'files.delete', 'id': 'ld_root', 'path': '/'})
        assert (await ws.receive_json())['code'] == 'restricted'

        # Remote SSH PTY: open, receive hostId-tagged pty-data, input, resize, close_peer cleanup!
        await ws.send_json({'op': 'pty-open', 'id': 'term-1', 'hostId': 'robot-b', 'cols': 100, 'rows': 30})
        got_open = False
        got_data = False
        for _ in range(4):
            msg = await ws.receive_json()
            if msg['op'] == 'pty-open':
                assert msg['id'] == 'term-1' and msg['hostId'] == 'robot-b'
                got_open = True
            elif msg['op'] == 'pty-data':
                assert msg['id'] == 'term-1' and msg['hostId'] == 'robot-b' and msg['data'] == 'remote-ready$ '
                got_data = True
            if got_open and got_data:
                break
        assert got_open and got_data
        assert '-tt' in created_ptys[0].argv
        await ws.send_json({'op': 'pty-input', 'id': 'term-1', 'hostId': 'robot-b', 'data': 'ls\n'})
        await ws.send_json({'op': 'pty-resize', 'id': 'term-1', 'hostId': 'robot-b', 'cols': 120, 'rows': 40})
        await asyncio.sleep(0.05)
        assert created_ptys[0].written == ['ls\n']
        assert (created_ptys[0].cols, created_ptys[0].rows) == (120, 40)

        # Closing WS triggers close_peer -> cleanly closes remote SSH PTY!
        await ws.close()
        for _ in range(50):
            if created_ptys[0].closed:
                break
            await asyncio.sleep(0.02)
        assert created_ptys[0].closed is True
        print('PASS: Live WS SSH probe, remote system, SFTP CRUD+conflict+search, local CRUD, SSH PTY close_peer')

        # 2. HTTP Binary Upload & Download security + functional tests
        upload_headers = {**admin_hdr, 'Content-Type': 'application/octet-stream'}
        payload = bytes(range(256)) * 16  # 4096 binary bytes including NULs

        # 401 Unauthenticated download & upload
        r = await client.get(url('/api/files/download?hostId=local&path=/x.bin'))
        assert r.status == 401
        r = await client.post(
            url('/api/files/upload?hostId=local&path=/&name=x.bin'),
            headers={'Origin': base['Origin'], 'X-Fielddeck': '1', 'Content-Type': 'application/octet-stream'},
            data=b'abc',
        )
        assert r.status == 401

        # 403 Missing X-Fielddeck header
        r = await client.post(
            url('/api/files/upload?hostId=local&path=/&name=x.bin'),
            headers={'Origin': base['Origin'], 'Cookie': admin_hdr['Cookie'], 'Content-Type': 'application/octet-stream'},
            data=b'abc',
        )
        assert r.status == 403

        # 403 Wrong Origin
        r = await client.post(
            url('/api/files/upload?hostId=local&path=/&name=x.bin'),
            headers={'Origin': 'https://evil.example.invalid', 'X-Fielddeck': '1', 'Cookie': admin_hdr['Cookie'], 'Content-Type': 'application/octet-stream'},
            data=b'abc',
        )
        assert r.status == 403

        # 403 Wrong Content-Type on upload, and octet-stream rejected on JSON POST routes!
        r = await client.post(
            url('/api/files/upload?hostId=local&path=/&name=x.bin'),
            headers={**admin_hdr, 'Content-Type': 'application/json'},
            data=b'{}',
        )
        assert r.status == 403
        r = await client.post(
            url('/api/logout'),
            headers=upload_headers,
            data=b'{}',
        )
        assert r.status == 403

        # 403 Viewer role cannot upload
        r = await client.post(
            url('/api/files/upload?hostId=local&path=/&name=viewer.bin'),
            headers={**viewer_hdr, 'Content-Type': 'application/octet-stream'},
            data=b'nope',
        )
        assert r.status == 403

        # 403 Path traversal & sensitive filename blocked on upload & download
        for bad_q in ('path=/..&name=x.bin', 'path=/&name=../escape.bin', 'path=/&name=.env', 'path=/&name=id_rsa'):
            r = await client.post(url('/api/files/upload?hostId=local&' + bad_q), headers=upload_headers, data=b'x')
            assert r.status == 403, (bad_q, r.status, await r.text())
        for bad_p in ('/../etc/passwd', '/.env', '/.ssh/id_ed25519'):
            r = await client.get(url(f'/api/files/download?hostId=local&path={bad_p}'), headers=admin_hdr)
            assert r.status == 403, (bad_p, r.status)

        # 404 Unknown hostId NEVER falls back to local!
        r = await client.post(
            url('/api/files/upload?hostId=ghost-host&path=/&name=ghost.bin'),
            headers=upload_headers,
            data=b'ghost',
        )
        assert r.status == 404
        assert not (root / 'ghost.bin').exists()
        r = await client.get(url('/api/files/download?hostId=ghost-host&path=/hello.txt'), headers=admin_hdr)
        assert r.status == 404

        # Local binary upload + overwrite=0 conflict + download roundtrip
        r = await client.post(
            url('/api/files/upload?hostId=local&path=/&name=sample%20%E6%B5%8B%E8%AF%95.bin'),
            headers=upload_headers,
            data=payload,
        )
        assert r.status == 200, await r.text()
        up_json = await r.json()
        assert up_json == {'ok': True, 'path': '/sample 测试.bin', 'size': len(payload)}

        r = await client.post(
            url('/api/files/upload?hostId=local&path=/&name=sample%20%E6%B5%8B%E8%AF%95.bin&overwrite=0'),
            headers=upload_headers,
            data=b'x',
        )
        assert r.status == 409

        r = await client.get(
            url('/api/files/download?hostId=local&path=/sample%20%E6%B5%8B%E8%AF%95.bin'),
            headers=admin_hdr,
        )
        assert r.status == 200
        assert r.headers.get('X-Content-Type-Options') == 'nosniff'
        assert "filename*=UTF-8''sample%20%E6%B5%8B%E8%AF%95.bin" in r.headers.get('Content-Disposition', '')
        assert await r.read() == payload

        # Upload size cap -> 413
        with patch.dict(os.environ, {'FIELDDECK_MAX_UPLOAD_BYTES': '1024'}):
            r = await client.post(
                url('/api/files/upload?hostId=local&path=/&name=too_big.bin'),
                headers=upload_headers,
                data=b'A' * 2048,
            )
            assert r.status == 413
            assert not (root / 'too_big.bin').exists()

        # Remote SSH binary upload + download roundtrip
        r = await client.post(
            url('/api/files/upload?hostId=robot-b&path=/&name=firmware.bin'),
            headers=upload_headers,
            data=payload,
        )
        assert r.status == 200, await r.text()
        assert (await r.json()) == {'ok': True, 'path': '/firmware.bin', 'size': len(payload)}
        assert fake_fs.files['/srv/robot/firmware.bin'] == payload
        assert not (root / 'firmware.bin').exists()  # NEVER written to local!

        r = await client.get(url('/api/files/download?hostId=robot-b&path=/firmware.bin'), headers=admin_hdr)
        assert r.status == 200
        assert await r.read() == payload

        # On Windows, verify default _SshPtySession raises clean RequestError('unsupported')
        if os.name != 'posix':
            from transports.ssh import _SshPtySession
            try:
                await _SshPtySession.open(['ssh', 'example'], 80, 24)
            except RequestError as exc:
                assert exc.code == 'unsupported'
            else:
                raise AssertionError('Expected RequestError(unsupported) on non-POSIX')

        print('PASS: HTTP binary upload/download auth/CSRF/role/size/traversal/no-fallback + local & remote roundtrip')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        workspace = folder / 'workspace'
        workspace.mkdir()
        hosts_file = folder / 'hosts.json'
        hosts_file.write_text(json.dumps({
            'hosts': [{
                'id': 'robot-b',
                'name': 'Lab Robot B',
                'site': 'lab',
                'transport': 'ssh',
                'roles': ['operator'],
                'ssh': {
                    'host': '192.0.2.20',
                    'port': 2222,
                    'user': 'fieldops',
                    'knownHosts': '/etc/fielddeck/known_hosts',
                    'identityFile': '/etc/fielddeck/keys/robot_ed25519',
                    'root': '/srv/robot',
                },
                'online': True,
            }]
        }), encoding='utf-8')

        test_command_construction_and_security(folder)
        test_remote_metrics_parser_and_deltas()

        identity.configure(folder / 'identity')
        secret = secrets.token_urlsafe(22)
        for role in identity.ROLES:
            identity.create_user(role, secret, role, initial=False)
        asyncio.run(run_live(workspace, hosts_file, secret))
