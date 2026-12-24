"""Ephemeral Linux gateway for dev_plugins_browser.mjs. No production state or ROS."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from types import SimpleNamespace

from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
import identity
from bridge import Gateway
from kernel import Kernel


async def run(root, password):
    kernel = Kernel(SimpleNamespace(root=root))
    kernel.install('terminal')
    kernel.install('files')
    gateway = Gateway(kernel)
    async with TestServer(gateway.create_app(), host='127.0.0.1') as server:
        print(json.dumps(dict(url=str(server.make_url('/')), password=password)), flush=True)
        while True:
            request = (await asyncio.to_thread(sys.stdin.readline)).strip()
            if request == 'drop':
                await asyncio.gather(*(peer.ws.close(code=1001) for peer in tuple(kernel.clients)))
            elif request == 'inspect':
                print(json.dumps(dict(content=(root / 'sample.py').read_text(),
                                      launches=(root / 'launches').read_text() if (root / 'launches').exists() else '')),
                      flush=True)
            else:
                return


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        root = base / 'workspace'
        root.mkdir()
        os.environ.update(HOME=temp, HISTFILE='/dev/null')
        (root / 'sample.py').write_text("print('hello')\n")
        (root / 'notes.txt').write_text('text preview')
        (root / '.env').write_text('private')
        (root / '.fdeck').mkdir()
        task = dict(type='bash', title='Fixture task', command="printf 't' >> launches; printf 'TASK_%s\\n' 42")
        (root / '.fdeck/tasks.json').write_text(json.dumps(dict(tasks=[task])))
        identity.configure(base / 'identity')
        secret = secrets.token_urlsafe(25)
        identity.create_user('admin', secret, 'admin')
        asyncio.run(run(root, secret))
