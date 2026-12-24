"""Bounded directory listing and path search, using the same filters as reads."""
import os
import stat
import time

from host_tools import directory, dir_flags, parts_of, public_name, regular


def classify(item):
    if not public_name(item.name):
        return None
    try:
        info = item.stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(info.st_mode):
        return 'dir', info.st_size
    if regular(info):
        return 'file', info.st_size


def list_files(root, path):
    parts = parts_of(path)
    base = '/' + '/'.join(parts)
    entries = []
    with directory(root, parts) as fd, os.scandir(fd) as items:
        for item in items:
            found = classify(item)
            if found:
                kind, size = found
                entries.append(dict(name=item.name, path=base.rstrip('/') + '/' + item.name,
                                    type=kind, size=size))
                if len(entries) > 10000:
                    raise ValueError('目录条目超过上限，请用 ? 搜索具体文件')
    entries.sort(key=lambda entry: (entry['type'] != 'dir', entry['name'].casefold()))
    return dict(path=base, entries=entries)


def search_workspace(root, query, cancel):
    if not isinstance(query, str) or len(query) > 512:
        raise ValueError('搜索词应为最多 512 字符的文本')
    needle = query.strip().casefold()
    matches = []
    visited = 0
    truncated = False
    deadline = time.monotonic() + 3

    def walk(fd, prefix, depth):
        nonlocal visited, truncated
        with os.scandir(fd) as items:
            for item in items:
                if cancel.is_set():
                    return False
                if visited >= 50000 or time.monotonic() >= deadline:
                    truncated = True
                    return False
                visited += 1
                try:
                    found = classify(item)
                    if not found:
                        continue
                    path = prefix + '/' + item.name
                    kind = found[0]
                    if needle in path.casefold():
                        if len(matches) >= 120:
                            truncated = True
                            return False
                        matches.append(dict(path=path, type=kind))
                    if kind == 'dir':
                        if depth >= 64:
                            truncated = True
                            continue
                        child = os.open(item.name, dir_flags(), dir_fd=fd)
                        try:
                            if not walk(child, path, depth + 1):
                                return False
                        finally:
                            os.close(child)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except PermissionError:
                    truncated = True
        return True

    if needle:
        with directory(root, []) as fd:
            walk(fd, '', 0)
    matches.sort(key=lambda entry: entry['path'].casefold())
    return dict(entries=matches, truncated=truncated)
