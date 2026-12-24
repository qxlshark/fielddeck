"""Bounded, unit-scoped journal follower. Only scrubbed message text leaves the host."""
from __future__ import annotations

import asyncio
from collections import deque
import contextlib
import json
import os
import re


# Mask whole messages, including free-form tail text, JSON and quoted values.
# Never forward journal fields such as _CMDLINE, _EXE, _UID or _SYSTEMD_CGROUP.
SECRET = re.compile(
    r'password|passwd|passphrase|(?:^|\W)(?:pwd|pass|auth|key)(?:\W|$)|secret|token|'
    r'credential|authorization|cookie|session[-_]?id|bearer\s|api[-_]?key|'
    r'(?:private|access|signing|auth)[-_ ]?key|://[^/\s]*@|(?:gh[pousr]|github_pat)_|'
    r'sk-[\w-]{12,}|AKIA[A-Z\d]{16}|eyJ[\w-]+\.[\w-]+\.|密码|口令|密钥|令牌|凭证', re.I)
ANSI = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))')
CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]')
HIDDEN = '［已隐藏可能含凭据的日志］'
MAX_BYTES = 65536
BATCH = 48


class Decoder:
    def __init__(self):
        self.pending = b''
        self.skipping = self.private = False

    def row(self, value):
        try:
            record = json.loads(value)
            if not isinstance(record, dict):
                return None
            stamp = int(record.get('__REALTIME_TIMESTAMP', 0)) // 1000
            priority = int(record.get('PRIORITY', 6))
        except (ValueError, TypeError, OverflowError, RecursionError):
            return None
        message = record.get('MESSAGE')
        if not isinstance(message, str):
            message = '［二进制或超长日志］'
        # Text is always rendered as textContent, never interpreted as terminal commands.
        message = CONTROL.sub('', ANSI.sub('', message)).encode('utf8', 'replace').decode()
        if '-----BEGIN ' in message and 'PRIVATE KEY-----' in message:
            self.private = True
        if self.private or SECRET.search(message):
            if '-----END ' in message and 'PRIVATE KEY-----' in message:
                self.private = False
            message = HIDDEN
        else:
            message = message[:1024] + ('…' if len(message) > 1024 else '')
        return dict(time=stamp, priority=priority, message=message)

    def feed(self, chunk):
        parts = (self.pending + chunk).split(b'\n')
        self.pending = parts.pop()
        for value in parts:
            if self.skipping or len(value) > MAX_BYTES:
                self.skipping = False
                yield dict(time=0, priority=5, message='［超长日志已省略］')
                continue
            row = self.row(value)
            if row is not None:
                yield row
        if len(self.pending) > MAX_BYTES:
            self.skipping = True
            self.pending = b''


async def batches(stdout):
    # Drain the pipe even when a noisy service exceeds our UI budget. Send at most
    # four frames per second. Keep only the newest lines in each interval.
    decoder = Decoder()
    loop = asyncio.get_running_loop()
    while chunk := await stdout.read(8192):
        lines = deque(maxlen=BATCH)
        total = 0
        deadline = loop.time() + .25
        while chunk:
            for row in decoder.feed(chunk):
                lines.append(row)
                total += 1
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                chunk = await asyncio.wait_for(stdout.read(8192), remaining)
            except asyncio.TimeoutError:
                break
        if lines:
            yield list(lines), total - len(lines)


async def follow(peer, stream, scope, unit):
    meta = dict(op='services.log', stream=stream, scope=scope, unit=unit)
    proc = None
    try:
        # On hosts without SplitMode=uid, --user excludes the system journal
        # where user services may actually write. Constrain by both trusted
        # journal fields so another account's same-named unit cannot match.
        if scope == 'user':
            if not hasattr(os, 'getuid'):
                raise OSError()
            selector = ['_SYSTEMD_USER_UNIT=' + unit, '_UID=' + str(os.getuid())]
        else:
            selector = ['--system', '--unit=' + unit]
        proc = await asyncio.create_subprocess_exec(
            '/usr/bin/journalctl',
            '--no-pager', '--quiet', '--follow', '--lines=' + str(BATCH),
            '--output=json', '--output-fields=MESSAGE,PRIORITY', *selector,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        async for lines, dropped in batches(proc.stdout):
            await peer.send(dict(meta, lines=lines, dropped=dropped))
        await peer.send(dict(meta, error='日志流已结束，请检查 journal 访问权限后重试'))
    except OSError:
        await peer.send(dict(meta, error='设备上没有可用的 journalctl'))
    finally:
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.communicate(), 1)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.communicate()
