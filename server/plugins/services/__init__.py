"""Scoped systemd inventory, administrator controls, and ephemeral journal subscriptions."""
from __future__ import annotations

import asyncio
import os
import re
import time

from kernel import RequestError
from . import journal, units


def get_scope(req):
    scope = req.get('scope')
    if scope not in units.SCOPES:
        raise RequestError('invalid', '请选择系统或用户服务')
    return scope


def stream_id(req):
    stream = req.get('stream')
    if not isinstance(stream, str) or not re.fullmatch(r'[\w.-]{1,64}', stream, re.ASCII):
        raise RequestError('invalid', '日志流标识无效')
    return stream


def setup(api):
    api.capability('services.read', roles=('viewer', 'operator'))
    api.capability('services.logs')
    api.capability('services.manage')
    managed = units.allowlist(os.getenv('FIELDDECK_MANAGED_UNITS', ''), units.own_groups())
    cache = {}
    locks = {scope: asyncio.Lock() for scope in units.SCOPES}
    action_lock = asyncio.Lock()

    async def listing(peer, req):
        scope = get_scope(req)
        async with locks[scope]:
            stamp, rows = cache.get(scope, (0, None))
            if rows is None or time.monotonic() - stamp >= 2:
                rows = await asyncio.to_thread(units.inventory, scope, managed)
                cache[scope] = (time.monotonic(), rows)
        admin = peer.can('services.manage')
        return dict(scope=scope, units=[dict(row, managed=admin and (scope, row['unit']) in managed)
                                      for row in rows])

    async def action(peer, req):
        scope, unit, verb = get_scope(req), req.get('unit'), req.get('action')
        if not units.is_unit(unit) or verb not in units.ACTIONS or req.get('confirm') is not True:
            raise RequestError('invalid', '需要确认具体的服务和操作')
        if (scope, unit) not in managed:
            raise RequestError('forbidden', '此服务不在可管理的白名单中')
        if action_lock.locked() or locks[scope].locked():
            raise RequestError('busy', '正在处理其他服务请求，请稍后重试')
        async with action_lock, locks[scope]:
            try:
                await asyncio.to_thread(units.change, scope, unit, verb)
            finally:
                cache.pop(scope, None)
        return dict(ok=True)

    async def start(peer, req):
        stream, scope, unit = stream_id(req), get_scope(req), req.get('unit')
        rows = cache.get(scope, (0, ()))[1]
        if not units.is_unit(unit) or not any(row['unit'] == unit for row in rows):
            raise RequestError('invalid', '请先刷新列表并选择其中一个服务')
        streams = peer.state.setdefault('services', {})
        if stream in streams or len(streams) >= 4:
            raise RequestError('busy', '日志流重复或已达到并发上限')
        job = peer.spawn(journal.follow(peer, stream, scope, unit))
        streams[stream] = job

        def done(task):
            if streams.get(stream) is task:
                streams.pop(stream)
        job.add_done_callback(done)
        return dict(ok=True)

    async def stop(peer, req):
        job = peer.state.get('services', {}).pop(stream_id(req), None)
        if job:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        return dict(ok=True)

    async def disconnect(peer):
        jobs = list(peer.state.pop('services', {}).values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    api.operation('services.list', 'services.read', listing, background=True)
    api.operation('services.action', 'services.manage', action, background=True)
    api.operation('services.follow', 'services.logs', start)
    api.operation('services.unfollow', 'services.logs', stop)
    api.on('disconnect', disconnect)
