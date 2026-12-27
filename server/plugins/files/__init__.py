"""Files plugin. Read-only access and writes can be granted independently."""
import asyncio
import threading

from host_tools import read_text
from kernel import RequestError
from .browse import list_files, search_workspace
from .manage import copy_local, delete_local, download_file, mkdir_local, rename_local, upload_file
from .save import save_text


async def browse_request(peer, req):
    result = await asyncio.to_thread(list_files if req['op'] == 'files' else read_text,
                                     peer.root, req.get('path', '/'))
    if req['op'] == 'read' and not peer.can('files.write'):
        result.update(version=None, readOnly='当前账号没有写入权限')
    return result


async def save_request(peer, req):
    return await asyncio.to_thread(save_text, peer.root, req.get('path'), req.get('version'), req.get('text'))


async def mkdir_request(peer, req):
    return await asyncio.to_thread(mkdir_local, peer.root, req.get('path'))


async def rename_request(peer, req):
    return await asyncio.to_thread(rename_local, peer.root, req.get('path'), req.get('newPath'))


async def copy_request(peer, req):
    auto_rename = req.get('autoRename', False)
    if not isinstance(auto_rename, bool):
        raise RequestError('invalid', 'autoRename 参数无效')
    return await asyncio.to_thread(
        copy_local,
        peer.root,
        req.get('path'),
        req.get('newPath'),
        auto_rename=auto_rename,
    )


async def delete_request(peer, req):
    return await asyncio.to_thread(delete_local, peer.root, req.get('path'))


async def search(peer, req):
    previous = peer.state.get('files')
    if previous:
        previous.set()
    cancel = peer.state['files'] = threading.Event()
    try:
        result = await asyncio.to_thread(search_workspace, peer.root, req.get('query'), cancel)
        return dict(entries=[], truncated=False, cancelled=True) if cancel.is_set() else result
    finally:
        cancel.set()
        if peer.state.get('files') is cancel:
            peer.state.pop('files')


def setup(api):
    api.capability('files.read')
    api.capability('files.write')
    for op in ('files', 'read'):
        api.operation(op, 'files.read', browse_request, background=True)
    api.operation('search', 'files.read', search, background=True)
    api.operation('write', 'files.write', save_request, background=True)
    api.operation('files.mkdir', 'files.write', mkdir_request, background=True)
    api.operation('files.rename', 'files.write', rename_request, background=True)
    api.operation('files.copy', 'files.write', copy_request, background=True)
    api.operation('files.delete', 'files.write', delete_request, background=True)
