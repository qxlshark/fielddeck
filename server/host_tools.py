"""Shared, descriptor-relative Linux workspace access for Files and Bash tasks."""
import codecs
from contextlib import contextmanager
import hashlib
import os
import re
import stat

from kernel import RequestError

TEXT_LIMIT = 256 * 1024
_PRIVATE = re.compile(
    r'(^|[._-])(credentials?|secrets?|tokens?|passwords?|passwds?|api[-_]?key|private[-_]?key|'
    r'id_(?:rsa|dsa|ecdsa|ed25519)|authorized_keys|known_hosts)(?:$|[._-])'
    r'|\.(?:pem|key|p8|p12|pfx|ppk|jks|keystore|der|crt|kdbx|ovpn|sqlite3?|db)(?:$|[.-])'
)
_DENIED = frozenset({
    '.git', '.gitconfig', '.git-credentials', '.netrc', '.npmrc', '.pypirc', '.ssh', '.gnupg',
    '.aws', '.docker', '.kube', '.config', '.runtime', '.venv', '.azure', '.vault', '.htpasswd',
})


def public_name(name):
    lower = name.casefold()
    return (name.isprintable() and '\\' not in name and ':' not in name and lower not in _DENIED
            and not lower.startswith(('.env', '.fielddeck-save-', '.fielddeck-upload-', '.fielddeck-copy-'))
            and not _PRIVATE.search(lower))


def parts_of(path):
    if not isinstance(path, str) or not path or len(path) > 4096:
        raise ValueError('无效的工作区路径')
    parts = [part for part in path.split('/') if part not in ('', '.')]
    if any(part == '..' or not public_name(part) for part in parts):
        raise RequestError('restricted', '此路径受保护或超出工作目录')
    return parts


def dir_flags():
    if os.name != 'posix' or os.open not in os.supports_dir_fd:
        raise RequestError('unsupported', '工作区文件操作需要 Linux 主机')
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def directory(root, parts):
    """Only the root is a host path. Never resolve a client path with Path.resolve()."""
    fd = os.open(root, dir_flags())
    try:
        for part in parts:
            child = os.open(part, dir_flags(), dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


@contextmanager
def open_text(parent, name):
    # Reject links, special devices and FIFOs before opening. Check again on the
    # opened descriptor to catch a concurrent replacement during traversal.
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not regular(info):
        raise RequestError('restricted', '只允许无链接的普通文件')
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY, dir_fd=parent)
    try:
        actual = os.fstat(fd)
        if not regular(actual) or not os.path.samestat(info, actual):
            conflict()
        yield fd
    finally:
        os.close(fd)


def conflict():
    raise RequestError('conflict', '磁盘文件已变更。请保留草稿副本，重新载入后合并更改。')


def stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_mode, info.st_uid, info.st_gid, info.st_nlink)


def version(info, data):
    # Incorporate the inode and nanosecond timestamps as well as the actual bytes.
    return hashlib.sha256(repr(stamp(info)).encode('ascii') + data).hexdigest()


def check_text(text):
    if re.search(r'[\x00-\x08\x0b\x0e-\x1f\x7f]', text):
        raise RequestError('binary', '此文件含二进制控制字符，仅支持 UTF-8 文本')
    if re.search(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----', text):
        raise RequestError('restricted', '禁止读取或写入私钥')


def snapshot(fd):
    info = os.fstat(fd)
    with os.fdopen(os.dup(fd), 'rb') as stream:
        data = stream.read(TEXT_LIMIT + 1)
    if stamp(info) != stamp(os.fstat(fd)):
        conflict()
    truncated = len(data) > TEXT_LIMIT
    try:
        # Only a full BOM may be stripped. The incremental utf-8-sig decoder
        # silently accepts a bare EF or EF BB at EOF as an empty document.
        decoder = codecs.getincrementaldecoder('utf-8')()
        text = decoder.decode(data[:TEXT_LIMIT].removeprefix(codecs.BOM_UTF8), final=not truncated)
    except UnicodeError:
        raise RequestError('encoding', '文件无法按 UTF-8 解码') from None
    check_text(text)
    return info, data, text, truncated


def read_only_reason(fd, info, text, truncated):
    if truncated:
        return '仅预览前 256 KiB'
    if '\r' in text and not (text.count('\r\n') == text.count('\r') == text.count('\n')):
        return '换行符混用或不支持'
    if (info.st_uid != os.geteuid() or not info.st_mode & stat.S_IWUSR
            or info.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX)):
        return '文件权限不允许安全替换'
    try:
        if os.listxattr(fd):
            return '文件带有扩展属性'
    except OSError:
        return '文件属性无法核实'
    return ''


def read_text(root, path):
    parts = parts_of(path)
    if not parts:
        raise ValueError('请选择文本文件')
    with directory(root, parts[:-1]) as parent, open_text(parent, parts[-1]) as fd:
        info, data, text, truncated = snapshot(fd)
        reason = read_only_reason(fd, info, text, truncated)
        return dict(path='/' + '/'.join(parts), text=text, truncated=truncated, size=info.st_size,
                    version=None if reason else version(info, data), readOnly=reason,
                    bom=data.startswith(codecs.BOM_UTF8), eol='CRLF' if '\r\n' in text else 'LF')
