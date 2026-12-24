"""Temporary credentials for isolated, non-production integration tests."""
from pathlib import Path
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def prepare(directory: Path):
    state = directory / 'identity'
    password = secrets.token_urlsafe(25)
    subprocess.run([sys.executable, str(ROOT/'server/accounts.py'), '--state', str(state),
                    'add', 'bench', '--role', 'admin'], input=password+'\n', text=True, check=True)
    return state, password


async def login(client, base, password):
    origin = base.rstrip('/')
    headers = {'Origin': origin,'X-Fielddeck':'1'}
    async with client.post(origin+'/api/login', headers=headers,
                           json={'username':'bench','password':password}) as r:
        assert r.status==200, f'login HTTP {r.status}'
        assert not (await r.json())['changeRequired']
        cookie = r.cookies['__Host-fielddeck']
        return {**headers,'Cookie':'__Host-fielddeck='+cookie.value}
