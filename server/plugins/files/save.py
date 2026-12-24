"""Optimistic concurrency and same-directory atomic replacement for UTF-8 files."""
import codecs
import contextlib
import os
import secrets
import stat

from host_tools import (TEXT_LIMIT, check_text, conflict, directory, open_text, parts_of,
                        read_only_reason, snapshot, stamp, version)
from kernel import RequestError


def encode_text(text, source, crlf):
    if not isinstance(text, str):
        raise ValueError('需要 UTF-8 文本')
    check_text(text)
    text = text.replace('\r\n', '\n')
    if '\r' in text:
        raise ValueError('仅支持 LF 或 CRLF 换行符')
    if crlf:
        text = text.replace('\n', '\r\n')
    try:
        data = text.encode('utf-8')
    except UnicodeError:
        raise ValueError('文本包含无效的 Unicode 字符') from None
    if source.startswith(codecs.BOM_UTF8):
        data = codecs.BOM_UTF8 + data
    if len(data) > TEXT_LIMIT:
        raise RequestError('size', '保存内容超过 256 KiB')
    return data


def replace_file(root, parts, parent, info, data):
    name = parts[-1]
    temp = '.fielddeck-save-' + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL
    fd = os.open(temp, flags, 0o600, dir_fd=parent)
    committed = False
    try:
        with os.fdopen(fd, 'wb', closefd=False) as stream:
            stream.write(data)
            stream.flush()
        if os.fstat(fd).st_gid != info.st_gid:
            os.fchown(fd, -1, info.st_gid)
        os.fchmod(fd, stat.S_IMODE(info.st_mode))
        staged = os.fstat(fd)
        if (staged.st_uid != info.st_uid or staged.st_gid != info.st_gid
                or staged.st_mode != info.st_mode or staged.st_nlink != 1 or os.listxattr(fd)):
            raise RequestError('readonly', '无法保留原文件的权限和属性')
        os.fsync(fd)
        # Reopen the parent from the configured root. Detect a moved directory,
        # a swapped staging file or a second writer before committing the rename.
        with directory(root, parts[:-1]) as current:
            if (not os.path.samestat(os.fstat(parent), os.fstat(current))
                    or stamp(os.stat(temp, dir_fd=parent, follow_symlinks=False)) != stamp(staged)
                    or stamp(os.stat(name, dir_fd=current, follow_symlinks=False)) != stamp(info)):
                conflict()
            os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=current)
            committed = True
        os.fsync(parent)
        return dict(path='/' + '/'.join(parts), size=len(data), version=version(os.fstat(fd), data))
    finally:
        os.close(fd)
        if not committed:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=parent)


def save_text(root, path, expected, text):
    parts = parts_of(path)
    if not parts or not isinstance(expected, str) or not expected:
        raise RequestError('version', '请先读取完整文件，保存时必须提供原始版本')
    try:
        with directory(root, parts[:-1]) as parent, open_text(parent, parts[-1]) as fd:
            import fcntl
            # Only one writer may compare/replace this inode, even across workers.
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                conflict()
            info, original, old_text, truncated = snapshot(fd)
            reason = read_only_reason(fd, info, old_text, truncated)
            if reason:
                raise RequestError('readonly', '文件只读，' + reason)
            if expected != version(info, original):
                conflict()
            data = encode_text(text, original, '\r\n' in old_text)
            return replace_file(root, parts, parent, info, data)
    except FileNotFoundError:
        conflict()
