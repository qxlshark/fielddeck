"""Device information, load, processes and network counters for Fielddeck."""
from __future__ import annotations

import asyncio
import math
import re
import threading

from kernel import RequestError


# Keep complex shell text intact only when it contains no credential markers.
_SENSITIVE = re.compile(
    r'password|passwd|passphrase|(?:^|\W)(?:pwd|pass|key|auth)(?:\W|$)|token|secret|cookie|'
    r'credential|api[-_]?key|private[-_]?key|access[-_]?key|authorization|bearer\s|'
    r'://[^/\s]*@|(?:github_pat|gh[pousr])_|sk-[a-z\d_-]{12,}|eyJ[\w-]+\.[\w-]+\.|'
    r'密码|密钥|令牌', re.I)


def process_detail(pid, created):
    import psutil

    try:
        proc = psutil.Process(pid)
        if proc.create_time() != created or not proc.is_running():
            raise RequestError('gone', '进程已退出或标识已变更')
        command = proc.cmdline()
        if not proc.is_running():
            raise RequestError('gone', '进程已退出或标识已变更')
    except psutil.AccessDenied:
        raise RequestError('forbidden', '网关账号无权读取此进程命令行') from None
    except (psutil.NoSuchProcess, ValueError, OverflowError):
        raise RequestError('gone', '进程已退出或标识已变更') from None
    value = ' '.join(command).encode('utf8', 'replace').decode()
    if _SENSITIVE.search(value):
        return dict(command=None, redacted=True)
    return dict(command=value[:4096] or None, redacted=False, truncated=len(value) > 4096)


def setup(api):
    api.capability('system.read', roles=('viewer', 'operator'))
    api.capability('system.details')
    lock = threading.Lock()
    sampler = None

    def collect(processes, connections):
        nonlocal sampler
        from .metrics import Sampler
        # A cancelled WebSocket request does not kill its worker thread.
        with lock:
            if sampler is None:
                sampler = Sampler()
            return sampler.sample(processes, connections)

    async def snapshot(peer, req):
        processes, connections = req.get('processes', False), req.get('connections', False)
        if type(processes) is not bool or type(connections) is not bool:
            raise RequestError('invalid', '采集选项无效')
        if connections and not peer.can('system.details'):
            raise RequestError('forbidden', '查看网络连接明细需要管理员权限')
        return await asyncio.to_thread(collect, processes, connections)

    async def process(peer, req):
        pid, created = req.get('pid'), req.get('created')
        if (type(pid) is not int or not 0 < pid < 2**31 or
                type(created) not in (int, float) or not 0 < created < 2**40 or not math.isfinite(created)):
            raise RequestError('invalid', '进程标识无效')
        return await asyncio.to_thread(process_detail, pid, created)

    api.operation('system.snapshot', 'system.read', snapshot, background=True)
    api.operation('system.process', 'system.details', process, background=True)
