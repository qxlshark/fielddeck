"""Safe local directory/file mutations and binary upload/download helpers."""
from __future__ import annotations

import asyncio
import contextlib
import errno
import os
from pathlib import Path
import secrets
import stat

from host_tools import dir_flags, directory, parts_of, public_name, regular
from kernel import RequestError

MAX_COPY_ENTRIES = 10_000
MAX_COPY_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_COPY_DEPTH = 64
_COPY_CHUNK_SIZE = 65536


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


def auto_rename_candidate(name: str, index: int, *, is_dir: bool = False) -> str:
    """Return a sibling collision-avoidance name such as ``foo (1).txt`` or ``dir (1)``."""
    suffix = f' ({index})'
    if not is_dir:
        dot = name.rfind('.')
        if dot > 0:
            stem, ext = name[:dot], name[dot:]
            max_stem = max(1, 255 - len(suffix) - len(ext))
            candidate = f'{stem[:max_stem]}{suffix}{ext}'
            return validate_filename(candidate)
    max_base = max(1, 255 - len(suffix))
    candidate = f'{name[:max_base]}{suffix}'
    return validate_filename(candidate)


def _is_descendant_parts(src_parts: list[str], dst_parts: list[str]) -> bool:
    return len(dst_parts) > len(src_parts) and dst_parts[:len(src_parts)] == src_parts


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


def _copy_stream_to_fd(src_read, dst_fd: int, bytes_budget: int) -> int:
    written = 0
    while True:
        chunk = src_read(_COPY_CHUNK_SIZE)
        if not chunk:
            break
        written += len(chunk)
        if written > bytes_budget:
            raise RequestError('size', '复制内容超过大小上限')
        _write_all(dst_fd, chunk)
    return written


def _copy_file_posix(
    src_parent_fd: int,
    src_name: str,
    dst_parent_fd: int,
    dst_name: str,
    *,
    overwrite: bool,
    auto_rename: bool,
    bytes_budget: int,
) -> tuple[str, int]:
    try:
        src_info = os.stat(src_name, dir_fd=src_parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        raise RequestError('not_found', '源文件或目录不存在') from None
    if stat.S_ISLNK(src_info.st_mode):
        raise RequestError('restricted', '禁止操作符号链接')
    if not regular(src_info):
        raise RequestError('restricted', '只允许复制普通文件或目录')
    if src_info.st_size > bytes_budget:
        raise RequestError('size', '复制内容超过大小上限')

    src_fd = os.open(src_name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY, dir_fd=src_parent_fd)
    try:
        actual = os.fstat(src_fd)
        if not regular(actual) or not os.path.samestat(src_info, actual):
            raise RequestError('conflict', '源文件状态已变更，请重试')
        if actual.st_size > bytes_budget:
            raise RequestError('size', '复制内容超过大小上限')

        temp = '.fielddeck-copy-' + secrets.token_hex(16)
        tmp_fd = os.open(temp, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dst_parent_fd)
        committed = False
        try:
            try:
                written = _copy_stream_to_fd(lambda n: os.read(src_fd, n), tmp_fd, bytes_budget)
                mode = (stat.S_IMODE(actual.st_mode) & 0o777) or 0o644
                with contextlib.suppress(OSError):
                    os.fchmod(tmp_fd, mode)
                os.fsync(tmp_fd)
            finally:
                os.close(tmp_fd)

            if overwrite and not auto_rename:
                try:
                    existing = os.stat(dst_name, dir_fd=dst_parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    existing = None
                if existing is not None:
                    if stat.S_ISLNK(existing.st_mode) or not regular(existing):
                        raise RequestError('restricted', '目标不是可替换的普通文件')
                os.replace(temp, dst_name, src_dir_fd=dst_parent_fd, dst_dir_fd=dst_parent_fd)
                committed = True
                final_name = dst_name
            else:
                candidates = (
                    [dst_name, *(auto_rename_candidate(dst_name, i, is_dir=False) for i in range(1, 1000))]
                    if auto_rename
                    else [dst_name]
                )
                final_name = ''
                for cand in candidates:
                    try:
                        os.link(temp, cand, src_dir_fd=dst_parent_fd, dst_dir_fd=dst_parent_fd)
                    except FileExistsError:
                        if not auto_rename:
                            raise RequestError('conflict', '目标路径已存在') from None
                        continue
                    except OSError as exc:
                        if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EXDEV, getattr(errno, 'EOPNOTSUPP', -1)):
                            raise
                        try:
                            os.stat(cand, dir_fd=dst_parent_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            os.replace(temp, cand, src_dir_fd=dst_parent_fd, dst_dir_fd=dst_parent_fd)
                            committed = True
                            final_name = cand
                            break
                        if not auto_rename:
                            raise RequestError('conflict', '目标路径已存在') from None
                        continue
                    else:
                        with contextlib.suppress(OSError):
                            os.unlink(temp, dir_fd=dst_parent_fd)
                        committed = True
                        final_name = cand
                        break
                if not committed:
                    raise RequestError('conflict', '目标目录存在过多同名文件，请手动重命名')
            os.fsync(dst_parent_fd)
            return final_name, written
        finally:
            if not committed:
                with contextlib.suppress(OSError):
                    os.unlink(temp, dir_fd=dst_parent_fd)
    finally:
        os.close(src_fd)


def _copy_dir_posix(
    src_parent_fd: int,
    src_name: str,
    src_info: os.stat_result,
    dst_parent_fd: int,
    dst_name: str,
    *,
    overwrite: bool,
    auto_rename: bool,
    max_entries: int,
    max_bytes: int,
) -> tuple[str, int]:
    mode = ((stat.S_IMODE(src_info.st_mode) & 0o777) or 0o755) | 0o700
    final_name = ''
    if auto_rename:
        for cand in [dst_name, *(auto_rename_candidate(dst_name, i, is_dir=True) for i in range(1, 1000))]:
            try:
                os.mkdir(cand, mode, dir_fd=dst_parent_fd)
            except FileExistsError:
                continue
            final_name = cand
            break
        if not final_name:
            raise RequestError('conflict', '目标目录存在过多同名目录，请手动重命名')
    else:
        try:
            os.mkdir(dst_name, mode, dir_fd=dst_parent_fd)
            final_name = dst_name
        except FileExistsError:
            if not overwrite:
                raise RequestError('conflict', '目标路径已存在') from None
            existing = os.stat(dst_name, dir_fd=dst_parent_fd, follow_symlinks=False)
            if not stat.S_ISDIR(existing.st_mode):
                raise RequestError('conflict', '目标路径已存在') from None
            final_name = dst_name

    src_root_fd = os.open(src_name, dir_flags(), dir_fd=src_parent_fd)
    dst_root_fd = -1
    try:
        dst_root_fd = os.open(final_name, dir_flags(), dir_fd=dst_parent_fd)
        dst_root_stat = os.fstat(dst_root_fd)
        if os.path.samestat(os.fstat(src_root_fd), dst_root_stat):
            raise RequestError('invalid', '不能将目录复制到自身或子目录中')
    except BaseException:
        os.close(src_root_fd)
        if dst_root_fd >= 0:
            os.close(dst_root_fd)
        raise

    stack: list[tuple[int, int, int]] = [(src_root_fd, dst_root_fd, 0)]
    copied = 1
    total_bytes = 0
    try:
        while stack:
            cur_src_fd, cur_dst_fd, depth = stack.pop()
            try:
                with os.scandir(cur_src_fd) as items:
                    for item in items:
                        if not public_name(item.name):
                            continue
                        try:
                            info = item.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        if stat.S_ISLNK(info.st_mode):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            if depth + 1 > MAX_COPY_DEPTH:
                                raise RequestError('invalid', '目录嵌套层级过深，已中止复制')
                            copied += 1
                            if copied > max_entries:
                                raise RequestError('size', f'复制条目超过上限 ({max_entries})')
                            child_src_fd = os.open(item.name, dir_flags(), dir_fd=cur_src_fd)
                            try:
                                if os.path.samestat(os.fstat(child_src_fd), dst_root_stat):
                                    os.close(child_src_fd)
                                    continue
                                child_mode = ((stat.S_IMODE(info.st_mode) & 0o777) or 0o755) | 0o700
                                try:
                                    os.mkdir(item.name, child_mode, dir_fd=cur_dst_fd)
                                except FileExistsError:
                                    if not overwrite:
                                        raise RequestError('conflict', '目标路径已存在') from None
                                    ex = os.stat(item.name, dir_fd=cur_dst_fd, follow_symlinks=False)
                                    if not stat.S_ISDIR(ex.st_mode):
                                        raise RequestError('conflict', '目标路径已存在') from None
                                child_dst_fd = os.open(item.name, dir_flags(), dir_fd=cur_dst_fd)
                            except BaseException:
                                os.close(child_src_fd)
                                raise
                            stack.append((child_src_fd, child_dst_fd, depth + 1))
                        elif regular(info):
                            copied += 1
                            if copied > max_entries:
                                raise RequestError('size', f'复制条目超过上限 ({max_entries})')
                            _, written = _copy_file_posix(
                                cur_src_fd,
                                item.name,
                                cur_dst_fd,
                                item.name,
                                overwrite=overwrite,
                                auto_rename=False,
                                bytes_budget=max_bytes - total_bytes,
                            )
                            total_bytes += written
            finally:
                os.close(cur_src_fd)
                os.close(cur_dst_fd)
        os.fsync(dst_parent_fd)
        return final_name, copied
    finally:
        for s_fd, d_fd, _ in stack:
            with contextlib.suppress(OSError):
                os.close(s_fd)
            with contextlib.suppress(OSError):
                os.close(d_fd)


def _copy_file_win(
    src_path: Path,
    dst_parent: Path,
    dst_name: str,
    *,
    overwrite: bool,
    auto_rename: bool,
    bytes_budget: int,
) -> tuple[str, int]:
    src_info = _check_not_symlink(src_path)
    if src_info is None:
        raise RequestError('not_found', '源文件或目录不存在')
    if not regular(src_info):
        raise RequestError('restricted', '只允许复制普通文件或目录')
    if src_info.st_size > bytes_budget:
        raise RequestError('size', '复制内容超过大小上限')

    bin_flag = getattr(os, 'O_BINARY', 0)
    with open(src_path, 'rb') as src_fh:
        actual = os.fstat(src_fh.fileno())
        if not regular(actual):
            raise RequestError('restricted', '只允许复制普通文件或目录')
        if actual.st_size > bytes_budget:
            raise RequestError('size', '复制内容超过大小上限')

        if overwrite and not auto_rename:
            dest = dst_parent / dst_name
            existing = _check_not_symlink(dest)
            if existing is not None and not regular(existing):
                raise RequestError('restricted', '目标不是可替换的普通文件')
            tmp_path = dst_parent / ('.fielddeck-copy-' + secrets.token_hex(16))
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | bin_flag, 0o600)
            committed = False
            try:
                try:
                    written = _copy_stream_to_fd(src_fh.read, fd, bytes_budget)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(tmp_path, dest)
                committed = True
                return dst_name, written
            finally:
                if not committed:
                    with contextlib.suppress(OSError):
                        os.unlink(tmp_path)

        candidates = (
            [dst_name, *(auto_rename_candidate(dst_name, i, is_dir=False) for i in range(1, 1000))]
            if auto_rename
            else [dst_name]
        )
        for cand in candidates:
            dest = dst_parent / cand
            if dest.is_symlink():
                if not auto_rename:
                    raise RequestError('conflict', '目标路径已存在')
                continue
            try:
                fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | bin_flag, 0o600)
            except FileExistsError:
                if not auto_rename:
                    raise RequestError('conflict', '目标路径已存在') from None
                continue
            completed = False
            try:
                try:
                    written = _copy_stream_to_fd(src_fh.read, fd, bytes_budget)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                completed = True
                return cand, written
            finally:
                if not completed:
                    with contextlib.suppress(OSError):
                        os.unlink(dest)
        raise RequestError('conflict', '目标目录存在过多同名文件，请手动重命名')


def _copy_dir_win(
    src_root: Path,
    dst_parent: Path,
    dst_name: str,
    *,
    overwrite: bool,
    auto_rename: bool,
    max_entries: int,
    max_bytes: int,
) -> tuple[str, int]:
    final_name = ''
    dst_root: Path | None = None
    created_root = False
    if auto_rename:
        for cand in [dst_name, *(auto_rename_candidate(dst_name, i, is_dir=True) for i in range(1, 1000))]:
            candidate_path = dst_parent / cand
            if candidate_path.is_symlink():
                continue
            try:
                os.mkdir(candidate_path)
            except FileExistsError:
                continue
            final_name = cand
            dst_root = candidate_path
            created_root = True
            break
        if dst_root is None:
            raise RequestError('conflict', '目标目录存在过多同名目录，请手动重命名')
    else:
        dst_root = dst_parent / dst_name
        existing = _check_not_symlink(dst_root)
        if existing is not None:
            if not overwrite or not stat.S_ISDIR(existing.st_mode):
                raise RequestError('conflict', '目标路径已存在')
            final_name = dst_name
        else:
            try:
                os.mkdir(dst_root)
            except FileExistsError:
                raise RequestError('conflict', '目标路径已存在') from None
            final_name = dst_name
            created_root = True

    dst_root_resolved = dst_root.resolve(strict=True)
    if src_root.resolve(strict=True) == dst_root_resolved:
        raise RequestError('invalid', '不能将目录复制到自身或子目录中')

    created_files: list[Path] = []
    created_dirs: list[Path] = [dst_root] if created_root else []
    stack: list[tuple[Path, Path, int]] = [(src_root, dst_root, 0)]
    copied = 1
    total_bytes = 0
    try:
        while stack:
            cur_src, cur_dst, depth = stack.pop()
            with os.scandir(cur_src) as items:
                for item in items:
                    if not public_name(item.name):
                        continue
                    try:
                        # On Windows DirEntry.stat() leaves st_nlink=0; os.lstat populates st_nlink.
                        info = os.lstat(item.path)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISLNK(info.st_mode):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth + 1 > MAX_COPY_DEPTH:
                            raise RequestError('invalid', '目录嵌套层级过深，已中止复制')
                        copied += 1
                        if copied > max_entries:
                            raise RequestError('size', f'复制条目超过上限 ({max_entries})')
                        child_src = Path(item.path)
                        if child_src.resolve(strict=True) == dst_root_resolved:
                            continue
                        child_dst = cur_dst / item.name
                        ex = _check_not_symlink(child_dst)
                        if ex is None:
                            os.mkdir(child_dst)
                            created_dirs.append(child_dst)
                        elif not overwrite or not stat.S_ISDIR(ex.st_mode):
                            raise RequestError('conflict', '目标路径已存在')
                        stack.append((child_src, child_dst, depth + 1))
                    elif regular(info):
                        copied += 1
                        if copied > max_entries:
                            raise RequestError('size', f'复制条目超过上限 ({max_entries})')
                        fname, written = _copy_file_win(
                            Path(item.path),
                            cur_dst,
                            item.name,
                            overwrite=overwrite,
                            auto_rename=False,
                            bytes_budget=max_bytes - total_bytes,
                        )
                        created_files.append(cur_dst / fname)
                        total_bytes += written
        return final_name, copied
    except BaseException:
        if created_root:
            for path in reversed(created_files):
                with contextlib.suppress(OSError):
                    os.unlink(path)
            for path in reversed(created_dirs):
                with contextlib.suppress(OSError):
                    os.rmdir(path)
        raise


def copy_local(
    root: Path,
    src_rel: str,
    dst_rel: str,
    *,
    overwrite: bool = False,
    auto_rename: bool = False,
    max_entries: int = MAX_COPY_ENTRIES,
    max_bytes: int = MAX_COPY_BYTES,
) -> dict:
    """Safely copy a regular file or directory within ``root`` without following symlinks."""
    src_parts = parts_of(src_rel)
    dst_parts = parts_of(dst_rel)
    if not src_parts or not dst_parts:
        raise RequestError('invalid', '不能复制根目录')
    if _is_descendant_parts(src_parts, dst_parts):
        raise RequestError('invalid', '不能将目录复制到自身或子目录中')

    src_parent_parts, src_name = src_parts[:-1], src_parts[-1]
    dst_parent_parts, dst_name = dst_parts[:-1], dst_parts[-1]

    if _use_dir_fd():
        try:
            with directory(root, src_parent_parts) as src_parent, directory(root, dst_parent_parts) as dst_parent:
                try:
                    src_info = os.stat(src_name, dir_fd=src_parent, follow_symlinks=False)
                except FileNotFoundError:
                    raise RequestError('not_found', '源文件或目录不存在') from None
                if stat.S_ISLNK(src_info.st_mode):
                    raise RequestError('restricted', '禁止操作符号链接')
                if stat.S_ISDIR(src_info.st_mode):
                    if src_parts == dst_parts and not auto_rename:
                        raise RequestError('invalid', '不能将目录复制到自身或子目录中')
                    final_name, copied = _copy_dir_posix(
                        src_parent,
                        src_name,
                        src_info,
                        dst_parent,
                        dst_name,
                        overwrite=overwrite,
                        auto_rename=auto_rename,
                        max_entries=max_entries,
                        max_bytes=max_bytes,
                    )
                    kind = 'dir'
                elif regular(src_info):
                    if src_parts == dst_parts and not auto_rename:
                        if not overwrite:
                            raise RequestError('conflict', '目标路径已存在')
                        raise RequestError('invalid', '不能将文件复制到自身')
                    final_name, _ = _copy_file_posix(
                        src_parent,
                        src_name,
                        dst_parent,
                        dst_name,
                        overwrite=overwrite,
                        auto_rename=auto_rename,
                        bytes_budget=max_bytes,
                    )
                    kind = 'file'
                    copied = 1
                else:
                    raise RequestError('restricted', '只允许复制普通文件或目录')
        except FileNotFoundError:
            raise RequestError('not_found', '父目录不存在') from None
        except NotADirectoryError:
            raise RequestError('invalid', '父路径不是目录') from None
    else:
        src_parent = _win_dir(root, src_parent_parts)
        dst_parent = _win_dir(root, dst_parent_parts)
        src_target = src_parent / src_name
        src_info = _check_not_symlink(src_target)
        if src_info is None:
            raise RequestError('not_found', '源文件或目录不存在')
        if stat.S_ISDIR(src_info.st_mode):
            if src_parts == dst_parts and not auto_rename:
                raise RequestError('invalid', '不能将目录复制到自身或子目录中')
            final_name, copied = _copy_dir_win(
                src_target,
                dst_parent,
                dst_name,
                overwrite=overwrite,
                auto_rename=auto_rename,
                max_entries=max_entries,
                max_bytes=max_bytes,
            )
            kind = 'dir'
        elif regular(src_info):
            if src_parts == dst_parts and not auto_rename:
                if not overwrite:
                    raise RequestError('conflict', '目标路径已存在')
                raise RequestError('invalid', '不能将文件复制到自身')
            final_name, _ = _copy_file_win(
                src_target,
                dst_parent,
                dst_name,
                overwrite=overwrite,
                auto_rename=auto_rename,
                bytes_budget=max_bytes,
            )
            kind = 'file'
            copied = 1
        else:
            raise RequestError('restricted', '只允许复制普通文件或目录')

    final_rel = _display_path([*dst_parent_parts, final_name])
    return {'ok': True, 'path': final_rel, 'type': kind, 'copied': copied}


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
