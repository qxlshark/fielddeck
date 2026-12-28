"""Create a source deployment from a commit or a staging tree, excluding credentials and build tools."""
from __future__ import annotations
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import time

ROOT = Path(__file__).resolve().parents[1]


def deployed(path):
    parts = Path(path).parts
    return ((parts[0] in ('server','web','scripts','checks','docs') or
             path in ('README.md','LICENSE','VERSION','requirements.txt','pyproject.toml','.fdeck/tasks.json'))
            and 'node_modules' not in parts and '__pycache__' not in parts
            and not path.endswith(('.key','.pem','.crt','.log','.pyc','.env','.sqlite3')))


def git(*args):
    return subprocess.check_output(['git',*args],cwd=ROOT)


def sources(revision):
    if revision:
        with tarfile.open(fileobj=io.BytesIO(git('archive','--format=tar',revision))) as archive:
            for member in archive:
                if member.isfile() and deployed(member.name):
                    yield member.name,archive.extractfile(member).read()
    else:
        listed=git('ls-files','-c','-o','--exclude-standard','-z').decode().split('\0')
        for name in sorted(set(listed)):
            path=ROOT/name
            if not name or not deployed(name) or not path.is_file():
                continue
            if path.is_symlink():
                raise ValueError('No links in a release: '+name)
            data=path.read_bytes()
            if b'\0' not in data:
                data=data.replace(b'\r\n',b'\n')
            yield name,data


def record(name,data,mtime):
    header=tarfile.TarInfo(name)
    header.mtime=mtime
    header.size=len(data)
    header.mode=0o755 if name.endswith('.sh') else 0o644
    return header,io.BytesIO(data)


def hashes(items):
    return {name:hashlib.sha256(data).hexdigest() for name,data in items}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('archive',type=Path)
    parser.add_argument('--revision',help='Git revision, default includes uncommitted development changes')
    parser.add_argument('--previous',help='Git revision previously deployed')
    args=parser.parse_args()
    files=dict(sources(args.revision))
    mtime=int(git('log','-1','--format=%ct',args.revision)) if args.revision else int(time.time())
    before=hashes(sources(args.previous)) if args.previous else {}
    version=files['VERSION'].decode().strip()
    manifest=dict(version=version,revision=git('rev-parse',args.revision).decode().strip() if args.revision else None,
                  files=hashes(files.items()),previous=before)
    with tarfile.open(args.archive,'w:gz') as archive:
        for name,data in files.items():
            archive.addfile(*record('app/'+name,data,mtime))
        archive.addfile(*record('manifest.json',json.dumps(manifest,indent=2,sort_keys=True).encode(),mtime))
    print(version,len(files),'files',args.archive.stat().st_size,'bytes')


if __name__=='__main__':
    main()
