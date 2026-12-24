"""Small systemd adapter. No shell, prompt, privilege escalation or implicit --now."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

from kernel import RequestError


SCOPES = ('system', 'user')
ACTIONS = ('start', 'stop', 'restart', 'enable', 'disable')
UNIT = re.compile(r'[a-zA-Z0-9_](?:[a-zA-Z0-9_.:@-]|\\x[0-9a-fA-F]{2})*\.service')
GATEWAY = re.compile(
    r'(?:fielddeck(?:-gateway|-console|@gateway)?|robot-console(?:@gateway)?)\.service', re.I)


def is_unit(value):
    return isinstance(value, str) and len(value) <= 255 and bool(UNIT.fullmatch(value))


def own_groups():
    try:
        rows = Path('/proc/self/cgroup').read_text(encoding='utf8').splitlines()
    except OSError:
        return ()
    return tuple(row.split(':', 2)[-1] for row in rows)


def protected(name, groups):
    return bool(GATEWAY.fullmatch(name)) or any(name in path.split('/') for path in groups)


def allowlist(text, groups):
    result = set()
    for item in text.split(','):
        scope, _, unit = item.strip().partition(':')
        if (scope in SCOPES and is_unit(unit) and not unit.endswith('@.service')
                and '\\' not in unit and not protected(unit, groups)):
            result.add((scope, unit))
    return frozenset(result)


def run(scope, *args, timeout=4):
    try:
        completed = subprocess.run(
            ['/usr/bin/systemctl', '--' + scope, '--no-pager', '--no-ask-password', *args],
            stdin=subprocess.DEVNULL, capture_output=True, encoding='utf8', errors='replace',
            timeout=timeout, check=False,
            env={**os.environ, 'LC_ALL': 'C', 'SYSTEMD_COLORS': '0', 'SYSTEMD_URLIFY': '0'})
    except subprocess.TimeoutExpired:
        raise RequestError('timeout', 'systemd 响应超时，请刷新核实实际状态') from None
    except OSError:
        raise RequestError('unavailable', '设备上没有可用的 systemctl') from None
    if completed.returncode:
        stderr = completed.stderr.lower()
        if 'denied' in stderr or 'authentication' in stderr or 'not permitted' in stderr:
            raise RequestError('forbidden', '网关账号没有所需的 systemd 权限')
        if 'bus' in stderr or 'not been booted' in stderr:
            raise RequestError('unavailable', '无法连接此范围的 systemd 管理器')
        raise RequestError('failed', 'systemd 未完成请求，请核实服务名称、状态和账号权限')
    return completed.stdout


def parse_units(loaded, files):
    """Merge loaded (including transient) units and installed inactive unit files."""
    rows = {}
    for line in files.splitlines():
        columns = line.split()
        if len(columns) < 2 or not is_unit(columns[0]):
            continue
        unit, enabled = columns[:2]
        rows[unit] = dict(unit=unit, description='', load='unloaded',
                          active='unknown', sub='', enabled=enabled)
    for line in loaded.splitlines():
        columns = line.lstrip(' \t●*').split(None, 4)
        if len(columns) < 4 or not is_unit(columns[0]):
            continue
        unit, load, active, sub = columns[:4]
        rows[unit] = dict(unit=unit, description=columns[4][:300] if len(columns) == 5 else '',
                          load=load, active=active, sub=sub,
                          enabled=rows.get(unit, {}).get('enabled', 'unknown'))
    return sorted(rows.values(), key=lambda row: row['unit'].casefold())


def inventory(scope, managed):
    flags = ('--type=service', '--no-legend', '--plain', '--full', '--all')
    rows = parse_units(run(scope, 'list-units', *flags, timeout=3),
                       run(scope, 'list-unit-files', *flags, timeout=3))
    # Disabled services can exist only on disk. Resolve descriptions and actual
    # state for configured targets in one query, not one subprocess per row.
    unloaded = {r['unit']: r for r in rows if r['load'] == 'unloaded'
                and (scope, r['unit']) in managed}
    if unloaded:
        try:
            fields = '--property=Id,Description,LoadState,ActiveState,SubState'
            text = run(scope, 'show', fields, '--', *unloaded, timeout=3)
        except RequestError:
            return rows
        for block in text.split('\n\n'):
            props = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
            row = unloaded.get(props.get('Id'))
            if row is not None:
                row.update(description=props.get('Description', '')[:300],
                           load=props.get('LoadState', 'unloaded'),
                           active=props.get('ActiveState', 'unknown'), sub=props.get('SubState', ''))
    return rows


def change(scope, unit, action):
    # Check the manager's canonical ID as well as the configured name. In
    # particular a symlink alias must not be usable to stop the gateway.
    props = run(scope, 'show', '--property=Id,Names,MainPID,ControlGroup', '--', unit, timeout=2)
    info = dict(line.split('=', 1) for line in props.splitlines() if '=' in line)
    groups, control = own_groups(), info.get('ControlGroup', '')
    if (info.get('Id') != unit or info.get('MainPID') == str(os.getpid())
            or any(protected(n, groups) for n in [unit, *info.get('Names', '').split()])
            or control and any(path == control or path.startswith(control + '/') for path in groups)):
        raise RequestError('forbidden', '不能操作网关自身、所在服务或服务别名')
    run(scope, action, '--', unit, timeout=7)
