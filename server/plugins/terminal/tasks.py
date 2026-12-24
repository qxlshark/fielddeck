import json

from host_tools import read_text
from kernel import IDENTIFIER, RequestError


def read_tasks(root, can=None):
    path = '/.fdeck/tasks.json'
    try:
        file = read_text(root, path)
    except FileNotFoundError:
        return []
    except (ValueError, OSError, RequestError) as exc:
        raise ValueError(f'{path} 无法读取：{exc}') from exc
    if file['truncated']:
        raise ValueError(f'{path} 超过 256 KiB')
    try:
        config = json.loads(file['text'])
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'{path} 的 JSON 格式错误：{exc}') from exc
    items = config.get('tasks') if isinstance(config, dict) else config
    if not isinstance(items, list) or len(items) > 128:
        raise ValueError(f'{path} 需要 tasks 数组，最多包含 128 项')
    tasks = []
    for index, item in enumerate(items, 1):
        label = f'{path} 第 {index} 项'
        if not isinstance(item, dict) or item.get('type') != 'bash':
            raise ValueError(f'{label} 的 type 应为 bash')
        title, desc, command = item.get('title'), item.get('description', ''), item.get('command')
        if not valid_text(title, 200) or not title.strip():
            raise ValueError(f'{label} 需要非空 title（最多 200 字符）')
        if not valid_text(desc, 2000):
            raise ValueError(f'{label} 的 description 应为文本（最多 2000 字符）')
        if not valid_command(command):
            raise ValueError(f'{label} 需要非空 command（最多 8192 字符）')
        permission = item.get('requires')
        if permission is not None:
            if not isinstance(permission, str) or not IDENTIFIER.fullmatch(permission):
                raise ValueError(f'{label} 的 requires 应为单个能力名称')
            if can is None or not can(permission):
                continue
        tasks.append({'title': title, 'description': desc, 'type': 'bash', 'command': command})
    return tasks


def valid_text(value, limit):
    if not isinstance(value, str) or len(value) > limit or '\0' in value:
        return False
    try:
        value.encode('utf-8')
        return True
    except UnicodeError:
        return False


def valid_command(command):
    return valid_text(command, 8192) and bool(command.strip())
