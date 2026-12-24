"""Interactive Bash in a Linux pseudo-terminal."""

import asyncio
import codecs
import contextlib
import errno
import fcntl
import os
import signal
import struct
import sys
import termios


def window_size(cols, rows):
    if type(cols) is not int or type(rows) is not int:
        raise ValueError('无效的终端尺寸')
    return struct.pack('HHHH', max(2, min(300, rows)), max(2, min(600, cols)), 0, 0)


async def fd_ready(fd, writing=False):
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    register = loop.add_writer if writing else loop.add_reader
    unregister = loop.remove_writer if writing else loop.remove_reader

    def wake():
        if not ready.done():
            ready.set_result(None)

    register(fd, wake)
    try:
        await ready
    finally:
        unregister(fd)


class Terminal:
    def __init__(self, master, process):
        self.master = master
        self.process = process

    @classmethod
    async def open(cls, cwd, cols, rows, command=None):
        master, slave = os.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, window_size(cols, rows))
            os.set_blocking(master, False)
            env = os.environ.copy()
            for key in list(env):
                if key.startswith(('FIELDDECK_', 'ROBOT_CONSOLE_')):
                    env.pop(key)
            env['TERM'] = 'xterm-256color'
            env.setdefault('LANG', 'C.UTF-8')
            # Acquire the controlling terminal after setsid in the fresh interpreter.
            # No Python preexec hook runs in the ROS executor's multithreaded process.
            launch = 'import fcntl,termios,os,sys;fcntl.ioctl(0,termios.TIOCSCTTY,0);os.execv("/bin/bash",sys.argv[1:])'
            args = ['bash', '-i']
            if command is not None:
                # Pass the operator's Bash source as a separate argument. A completed task
                # leaves a prompt in its working directory, with its exported environment.
                args.extend(['-c', 'eval "$1"; rc=$?; printf "\\n[exit %d]\\n" "$rc"; exec /bin/bash -i',
                             'fielddeck', command])
            process = await asyncio.create_subprocess_exec(sys.executable, '-I', '-c', launch, *args,
                        cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
            return cls(master, process)
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)

    def resize(self, cols, rows):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, window_size(cols, rows))

    async def write(self, text):
        data = memoryview(text.encode())
        while data:
            try:
                data = data[os.write(self.master, data):]
            except BlockingIOError:
                await fd_ready(self.master, writing=True)

    async def copy_output(self, send):
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        while True:
            await fd_ready(self.master)
            try:
                block = os.read(self.master, 16384)
            except BlockingIOError:
                continue
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not block:
                break
            text = decoder.decode(block)
            if text:
                await send(text)
        tail = decoder.decode(b'', final=True)
        if tail:
            await send(tail)
        return await self.process.wait()

    async def close(self):
        if self.master is not None:
            os.close(self.master)
            self.master = None
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGHUP)
            try:
                await asyncio.wait_for(self.process.wait(), 0.5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
                await self.process.wait()
