"""Safe local directory/file mutations and binary upload/download helpers."""
from __future__ import annotations

import asyncio
import contextlib
import errno
import os
from pathlib import Path
import secrets
import stat

from host_tools import directory, parts_of, public_name, regular
from kernel import RequestError


def _use_dir_fd() -> bool:
    return os.name == 'posix' and os.open in os.supports_dir_fd


def validate_filename(filename: str) -> str:
    if not isinstance(filename, str) or not filename or len(filename) > 255:
        raise RequestError('invalid', '文件名无效')
    if '/' in filename or '\\' in filename or filename in ('.', '..'):
        raise RequestError('restricted', '文件名不能包含路径分隔符')
    if not public_name(filename):
        raise RequestError('restricted', '此文件名受保护或包含非法字符')
    return filename


def _display_path(parts: list[str]) -> str:
    return '/' + '/'.join(parts)


def _win_dir(root: Path, parts: list[str]) -> Path:
    base = Path(root).resolve(strict=True)
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise RequestError('restricted', '禁止访问符号链接')
        if not current.exists():
            raise RequestError('not_found', '目标目录不存在')
        if not current.is_dir():
            raise RequestError('invalid', '路径组件不是目录')
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(base):
        raise RequestError('restricted', '此路径受保护或超出工作目录')
    return current


def _check_not_symlink(path: Path) -> os.stat_result | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise RequestError('restricted', '禁止操作符号链接')
    return info


def mkdir_local(root: Path, path: str) -> dict:
    parts = parts_of(path)
    if not parts:
        raise RequestError('invalid', '不能创建根目录')
    parent_parts, name = parts[:-1], parts[-1]
    if _use_dir_fd():
        try:
            with directory(root, parent_parts) as parent:
                try:
                    os.mkdir(name, 0o755, dir_fd=parent)
                except FileExistsError:
                    raise RequestError('exists', '目标目录或文件已存在') from None
                os.fsync(parent)
        except FileNotFoundError:
            raise RequestError('not_found', '父目录不存在') from None
        except NotADirectoryError:
            raise RequestError('invalid', '父路径不是目录') from None
    else:
        parent_dir = _win_dir(root, parent_parts)
        target = parent_dir / name
        if target.exists() or target.is_symlink():
            raise RequestError('exists', '目标目录或文件已存在')
        os.mkdir(target)
    return {'ok': True, 'path': _display_path(parts)}


def rename_local(root: Path, path: str, new_path: str) -> dict:
    src_parts = parts_of(path)
    dst_parts = parts_of(new_path)
    if not src_parts or not dst_parts:
        raise RequestError('invalid', '不能重命名根目录')
    if src_parts == dst_parts:
        return {'ok': True, 'path': _display_path(src_parts), 'newPath': _display_path(dst_parts)}
    if len(dst_parts) > len(src_parts) and dst_parts[:len(src_parts)] == src_parts:
        raise RequestError('invalid', '不能将目录移动到其自身内部')

    src_parent_parts, src_name = src_parts[:-1], src_parts[-1]
    dst_parent_parts, dst_name = dst_parts[:-1], dst_parts[-1]

    if _use_dir_fd():
        try:
            with directory(root, src_parent_parts) as src_parent, directory(root, dst_parent_parts) as dst_parent:
                try:
                    src_info = os.stat(src_name, dir_fd=src_parent, follow_symlinks=False)
                except FileNotFoundError:
                    raise RequestError('not_found', '源文件或目录不存在') from None
                if not (stat.S_ISDIR(src_info.st_mode) or regular(src_info)):
                    raise RequestError('restricted', '只允许重命名普通文件或目录')
                try:
                    os.stat(dst_name, dir_fd=dst_parent, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise RequestError('exists', '目标路径已存在')
                os.rename(src_name, dst_name, src_dir_fd=src_parent, dst_dir_fd=dst_parent)
                os.fsync(src_parent)
                if not os.path.samestat(os.fstat(src_parent), os.fstat(dst_parent)):
                    os.fsync(dst_parent)
        except FileNotFoundError:
            raise RequestError('not_found', '父目录不存在') from None
        except NotADirectoryError:
            raise RequestError('invalid', '父路径不是目录') from None
    else:
        src_parent = _win_dir(root, src_parent_parts)
        dst_parent = _win_dir(root, dst_parent_parts)
        src_target = src_parent / src_name
        dst_target = dst_parent / dst_name
        src_info = _check_not_symlink(src_target)
        if src_info is None:
            raise RequestError('not_found', '源文件或目录不存在')
        if not (stat.S_ISDIR(src_info.st_mode) or regular(src_info)):
            raise RequestError('restricted', '只允许重命名普通文件或目录')
        if dst_target.exists() or dst_target.is_symlink():
            raise RequestError('exists', '目标路径已存在')
        os.rename(src_target, dst_target)

    return {'ok': True, 'path': _display_path(src_parts), 'newPath': _display_path(dst_parts)}


def delete_local(root: Path, path: str) -> dict:
    parts = parts_of(path)
    if not parts:
        raise RequestError('restricted', '禁止删除工作区根目录')
    parent_parts, name = parts[:-1], parts[-1]
    if _use_dir_fd():
        try:
            with directory(root, parent_parts) as parent:
                try:
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    raise RequestError('not_found', '文件或目录不存在') from None
                if stat.S_ISDIR(info.st_mode):
                    try:
                        os.rmdir(name, dir_fd=parent)
                    except OSError as exc:
                        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                            raise RequestError('not_empty', '只能删除空目录') from None
                        raise
                elif regular(info):
                    os.unlink(name, dir_fd=parent)
                else:
                    raise RequestError('restricted', '只允许删除普通文件或空目录')
                os.fsync(parent)
        except FileNotFoundError:
            raise RequestError('not_found', '父目录不存在') from None
        except NotADirectoryError:
            raise RequestError('invalid', '父路径不是目录') from None
    else:
        parent_dir = _win_dir(root, parent_parts)
        target = parent_dir / name
        info = _check_not_symlink(target)
        if info is None:
            raise RequestError('not_found', '文件或目录不存在')
        if stat.S_ISDIR(info.st_mode):
            try:
                os.rmdir(target)
            except OSError as exc:
                if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    raise RequestError('not_empty', '只能删除空目录') from None
                raise
        elif regular(info):
            os.unlink(target)
        else:
            raise RequestError('restricted', '只允许删除普通文件或空目录')
    return {'ok': True, 'path': _display_path(parts)}


def download_file(root: Path, rel_path: str):
    """Open a regular local file safely for streaming download.

    Returns ``(filename, size, file_obj)``. Caller must close ``file_obj``.
    """
    parts = parts_of(rel_path)
    if not parts:
        raise RequestError('invalid', '请选择要下载的文件')
    parent_parts, name = parts[:-1], parts[-1]
    if _use_dir_fd():
        try:
            with directory(root, parent_parts) as parent:
                try:
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    raise RequestError('not_found', '文件不存在') from None
                if not regular(info):
                    raise RequestError('restricted', '只允许下载无链接的普通文件')
                fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY, dir_fd=parent)
                try:
                    actual = os.fstat(fd)
                    if not regular(actual) or not os.path.samestat(info, actual):
                        raise RequestError('conflict', '文件状态已变更，请重试')
                    stream = os.fdopen(fd, 'rb')
                except BaseException:
                    os.close(fd)
                    raise
                return name, actual.st_size, stream
        except FileNotFoundError:
            raise RequestError('not_found', '目录或文件不存在') from None
        except NotADirectoryError:
            raise RequestError('invalid', '路径不是目录') from None
    else:
        parent_dir = _win_dir(root, parent_parts)
        target = parent_dir / name
        info = _check_not_symlink(target)
        if info is None:
            raise RequestError('not_found', '文件不存在')
        if not regular(info):
            raise RequestError('restricted', '只允许下载无链接的普通文件')
        stream = open(target, 'rb')
        try:
            actual = os.fstat(stream.fileno())
            if not regular(actual):
                raise RequestError('restricted', '只允许下载无链接的普通文件')
        except BaseException:
            stream.close()
            raise
        return name, actual.st_size, stream


def _open_upload_staging(root: Path, dir_parts: list[str], filename: str, overwrite: bool):
    temp = '.fielddeck-upload-' + secrets.token_hex(16)
    if _use_dir_fd():
        try:
            parent_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in dir_parts:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                    os.close(parent_fd)
                    parent_fd = child
                try:
                    existing = os.stat(filename, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    existing = None
                if existing is not None:
                    if not overwrite:
                        raise RequestError('exists', '目标文件已存在')
                    if not regular(existing):
                        raise RequestError('restricted', '目标不是可替换的普通文件')
                flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL
                fd = os.open(temp, flags, 0o600, dir_fd=parent_fd)
                return ('posix', parent_fd, fd, temp, None)
            except BaseException:
                os.close(parent_fd)
                raise
        except FileNotFoundError:
            raise RequestError('not_found', '上传目标目录不存在') from None
        except NotADirectoryError:
            raise RequestError('invalid', '上传目标不是目录') from None
    else:
        parent_dir = _win_dir(root, dir_parts)
        dest = parent_dir / filename
        existing = _check_not_symlink(dest)
        if existing is not None:
            if not overwrite:
                raise RequestError('exists', '目标文件已存在')
            if not regular(existing):
                raise RequestError('restricted', '目标不是可替换的普通文件')
        tmp_path = parent_dir / temp
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
        fd = os.open(tmp_path, flags, 0o600)
        return ('win', parent_dir, fd, temp, tmp_path)


def _commit_upload_staging(state, root: Path, dir_parts: list[str], filename: str, overwrite: bool) -> None:
    mode, parent, fd, temp, tmp_path = state
    if mode == 'posix':
        os.fchmod(fd, 0o644)
        os.fsync(fd)
        with directory(root, dir_parts) as current:
            if not os.path.samestat(os.fstat(parent), os.fstat(current)):
                raise RequestError('conflict', '目标目录已变更，请重试')
            try:
                existing = os.stat(filename, dir_fd=current, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None:
                if not overwrite:
                    raise RequestError('exists', '目标文件已存在')
                if not regular(existing):
                    raise RequestError('restricted', '目标不是可替换的普通文件')
            os.replace(temp, filename, src_dir_fd=parent, dst_dir_fd=current)
        os.fsync(parent)
    else:
        os.fsync(fd)
        os.close(fd)
        dest = parent / filename
        existing = _check_not_symlink(dest)
        if existing is not None:
            if not overwrite:
                raise RequestError('exists', '目标文件已存在')
            if not regular(existing):
                raise RequestError('restricted', '目标不是可替换的普通文件')
        os.replace(tmp_path, dest)


def _cleanup_upload_staging(state, committed: bool) -> None:
    mode, parent, fd, temp, tmp_path = state
    if mode == 'posix':
        with contextlib.suppress(OSError):
            os.close(fd)
        if not committed:
            with contextlib.suppress(OSError):
                os.unlink(temp, dir_fd=parent)
        with contextlib.suppress(OSError):
            os.close(parent)
    else:
        if not committed:
            with contextlib.suppress(OSError):
                os.close(fd)
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


async def upload_file(
    root: Path,
    rel_dir: str,
    filename: str,
    reader,
    max_bytes: int,
    *,
    overwrite: bool = True,
) -> dict:
    """Stream bytes from ``reader`` into an atomic staged file inside ``root``."""
    dir_parts = parts_of(rel_dir or '/')
    clean_name = validate_filename(filename)
    state = await asyncio.to_thread(_open_upload_staging, root, dir_parts, clean_name, overwrite)
    committed = False
    total = 0
    fd = state[2]
    try:
        if isinstance(reader, (bytes, bytearray, memoryview)):
            chunk = bytes(reader)
            if len(chunk) > max_bytes:
                raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
            if chunk:
                await asyncio.to_thread(os.write, fd, chunk)
            total = len(chunk)
        elif hasattr(reader, 'iter_chunked'):
            async for chunk in reader.iter_chunked(65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
                await asyncio.to_thread(_write_all, fd, chunk)
        elif hasattr(reader, 'read'):
            while True:
                maybe = reader.read(65536)
                chunk = await maybe if asyncio.iscoroutine(maybe) else maybe
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
                await asyncio.to_thread(_write_all, fd, chunk)
        else:
            async for chunk in reader:
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
                await asyncio.to_thread(_write_all, fd, chunk)
        await asyncio.to_thread(_commit_upload_staging, state, root, dir_parts, clean_name, overwrite)
        committed = True
    finally:
        await asyncio.to_thread(_cleanup_upload_staging, state, committed)

    return {'path': _display_path([*dir_parts, clean_name]), 'size': total}


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]
