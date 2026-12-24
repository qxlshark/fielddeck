"""Per-peer Bash PTYs. Hiding a pane does not release its shell."""
import asyncio
import re
import sys

from kernel import RequestError
from .tasks import read_tasks, valid_command


async def list_tasks(peer, _):
    return {'tasks': await asyncio.to_thread(read_tasks, peer.root, peer.can)}


async def pump(peer, sessions, handle, term):
    async def send(data):
        await peer.send(dict(op='pty-data', id=handle, data=data))
        # Python 3.10's wait_for inside Peer.send can consume a cancellation if
        # sending completes in the same turn. Never start another read after close.
        if sessions.get(handle, (None,))[0] is not term:
            raise asyncio.CancelledError
    try:
        code = await term.copy_output(send)
        await peer.send(dict(op='pty-exit', id=handle, code=code))
    except (OSError, asyncio.TimeoutError):
        await peer.ws.close()
    finally:
        if sessions.get(handle, (None,))[0] is term:
            sessions.pop(handle)
            await term.close()


async def close_session(sessions, handle):
    entry = sessions.pop(handle, None)
    if entry:
        term, task = entry
        task.cancel()
        try:
            await asyncio.gather(task, return_exceptions=True)
        finally:
            await term.close()


async def disconnect(peer):
    state = peer.state.pop('terminal', None)
    if state:
        sessions = state['sessions']
        await asyncio.gather(*(close_session(sessions, key) for key in tuple(sessions)))


async def operate(peer, req):
    handle = req.get('id')
    if not isinstance(handle, str) or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,96}', handle):
        raise ValueError('无效的终端标识')
    op = req['op']
    state = peer.state.setdefault('terminal', {'sessions': {}, 'launched': set()})
    sessions, launched = state['sessions'], state['launched']
    entry = sessions.get(handle)
    cols, rows = req.get('cols', 80), req.get('rows', 24)
    if op == 'pty-open':
        command = req.get('command')
        if command is not None:
            if not valid_command(command):
                raise ValueError('Bash 命令需要非空文本，最多 8192 字符')
            if entry or handle in launched:
                raise RequestError('already_run', '请在新的终端运行命令，此终端不允许重放')
        if not entry:
            if len(sessions) >= 8:
                raise RequestError('limit', '每个连接最多打开 8 个 Bash 终端')
            if not sys.platform.startswith('linux'):
                raise RequestError('unsupported', '交互式 Bash 需要 Linux 主机')
            from .session import Terminal
            term = await Terminal.open(peer.root, cols, rows, command)
            if command is not None:
                launched.add(handle)
            sessions[handle] = term, peer.spawn(pump(peer, sessions, handle, term))
        return {}
    if op == 'pty-close':
        await close_session(sessions, handle)
    elif not entry:
        raise RequestError('closed', '终端已关闭')
    elif op == 'pty-resize':
        entry[0].resize(cols, rows)
    else:
        data = req.get('data')
        if not isinstance(data, str) or len(data) > 32768:
            raise ValueError('无效的终端输入')
        await asyncio.wait_for(entry[0].write(data), 2)


def setup(api):
    api.capability('terminal.run')
    api.operation('tasks', 'terminal.run', list_tasks, background=True)
    for op in ('pty-open', 'pty-close', 'pty-input', 'pty-resize'):
        api.operation(op, 'terminal.run', operate)
    api.on('disconnect', disconnect)
