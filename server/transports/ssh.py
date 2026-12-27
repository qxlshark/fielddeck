"""Zero-agent OpenSSH & SFTP transport adapter for Multi-Host Layer 1."""
from __future__ import annotations

import asyncio
import codecs
import contextlib
import errno
import hashlib
import logging
import math
import os
from pathlib import Path
import posixpath
import re
import secrets
import shlex
import shutil
import signal
import struct
import tempfile
import time

from host_tools import TEXT_LIMIT, check_text, parts_of, public_name
from kernel import RequestError

LOG = logging.getLogger('fielddeck.ssh')

_SENSITIVE = re.compile(
    r'password|passwd|passphrase|(?:^|\W)(?:pwd|pass|key|auth)(?:\W|$)|token|secret|cookie|'
    r'credential|api[-_]?key|private[-_]?key|access[-_]?key|authorization|bearer\s|'
    r'://[^/\s]*@|(?:github_pat|gh[pousr])_|sk-[a-z\d_-]{12,}|eyJ[\w-]+\.[\w-]+\.|'
    r'密码|密钥|令牌', re.I
)


def _clean_label(value) -> str:
    return str(value or '').encode('utf8', 'replace').decode().replace('\0', '')[:192]


def _cpu_delta(previous, current):
    if previous is None or len(previous) != len(current):
        return None, [None] * len(current)
    total = busy = 0
    per_core = []
    for old, new in zip(previous, current):
        dt, db = new[0] - old[0], new[1] - old[1]
        if dt <= 0 or db < 0:
            per_core.append(None)
            continue
        busy += min(dt, db)
        total += dt
        per_core.append(round(min(100, 100 * db / dt), 1))
    return (round(100 * busy / total, 1) if total else None), per_core


def _rate(old, new, seconds):
    return round((new - old) / seconds) if old is not None and new >= old and seconds > 0 else None


def _validate_filename(filename: str) -> str:
    if not isinstance(filename, str) or not filename or len(filename) > 255:
        raise RequestError('invalid', '文件名无效')
    if '/' in filename or '\\' in filename or filename in ('.', '..'):
        raise RequestError('restricted', '文件名不能包含路径分隔符')
    if not public_name(filename):
        raise RequestError('restricted', '此文件名受保护或包含非法字符')
    return filename


def _remote_auto_rename_candidate(name: str, index: int, *, is_dir: bool = False) -> str:
    suffix = f' ({index})'
    if not is_dir:
        dot = name.rfind('.')
        if dot > 0:
            stem, ext = name[:dot], name[dot:]
            max_stem = max(1, 255 - len(suffix) - len(ext))
            return _validate_filename(f'{stem[:max_stem]}{suffix}{ext}')
    max_base = max(1, 255 - len(suffix))
    return _validate_filename(f'{name[:max_base]}{suffix}')


def _parse_sftp_all_names(output: str) -> set[str]:
    names: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.rstrip('\r\n')
        if not line or line.startswith(('sftp>', 'total ')):
            continue
        match = _SFTP_LS_RE.match(line)
        if not match:
            continue
        kind_char, _perms, _size, _mtime, name = match.groups()
        clean = name.split(' -> ', 1)[0] if kind_char == 'l' and ' -> ' in name else name
        leaf = posixpath.basename(clean) if '/' in clean else clean
        if leaf not in ('', '.', '..'):
            names.add(leaf)
    return names


def _encode_text(text: str, source: bytes, crlf: bool) -> bytes:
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

BASE_SSH_OPTS = (
    '-o', 'BatchMode=yes',
    '-o', 'StrictHostKeyChecking=yes',
    '-o', 'ForwardAgent=no',
    '-o', 'ConnectTimeout=8',
    '-o', 'ServerAliveInterval=15',
    '-o', 'ServerAliveCountMax=3',
)

_HANDLE_RE = re.compile(r'^[a-zA-Z0-9_.:-]{1,96}$')
_SFTP_LS_RE = re.compile(
    r'^([dlcbps-])([rwxstST-]{9})[@+.]?\s+\d+\s+\S+\s+\S+\s+(\d+)\s+'
    r'([A-Za-z]{3}\s+\d{1,2}\s+(?:\d{2}:\d{2}|\d{4}))\s+(.+)$'
)
_PROC_STATES = {
    'R': 'running',
    'S': 'sleeping',
    'D': 'disk-sleep',
    'I': 'idle',
    'T': 'stopped',
    't': 'stopped',
    'Z': 'zombie',
    'X': 'dead',
    'x': 'dead',
    'P': 'parked',
}
_SS_PID_RE = re.compile(r'pid=(\d+)')
_MAX_REMOTE_READ_DOWNLOAD = 4 * 1024 * 1024  # 4 MiB safety cap for text preview reads


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _check_ssh_arg(value: str, label: str, *, allow_spaces: bool = False) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise RequestError('invalid', f'SSH 配置字段 {label} 无效')
    if _has_control_chars(value):
        raise RequestError('invalid', f'SSH 配置字段 {label} 含控制字符')
    if not allow_spaces and any(ch.isspace() for ch in value):
        raise RequestError('invalid', f'SSH 配置字段 {label} 不能含空白字符')
    if value.lstrip().startswith('-'):
        raise RequestError('invalid', f'SSH 配置字段 {label} 不能以 "-" 开头')
    return value


def normalize_remote_root(raw_root: str | None) -> str:
    if not raw_root:
        return '/'
    if not isinstance(raw_root, str) or _has_control_chars(raw_root) or '\\' in raw_root:
        raise RequestError('invalid', '无效的远端根目录配置')
    if not raw_root.startswith('/'):
        raise RequestError('invalid', '远端根目录必须为绝对 POSIX 路径')
    if any(seg == '..' for seg in raw_root.split('/')):
        raise RequestError('restricted', '远端根目录不能包含上级路径引用')
    norm = posixpath.normpath(raw_root)
    if not norm.startswith('/'):
        raise RequestError('invalid', '远端根目录必须为绝对 POSIX 路径')
    return norm


def normalize_remote_path(root: str | None, rel_path: str) -> tuple[str, str]:
    """Validate and resolve a client-supplied path strictly within ``root``.

    Returns ``(display_rel_path, remote_abs_path)``.
    """
    norm_root = normalize_remote_root(root)
    parts = parts_of(rel_path)
    display = '/' + '/'.join(parts)
    if not parts:
        return display, norm_root
    joined = posixpath.normpath(posixpath.join(norm_root, *parts))
    prefix = '/' if norm_root == '/' else norm_root + '/'
    if joined != norm_root and not joined.startswith(prefix):
        raise RequestError('restricted', '此路径受保护或超出工作目录')
    return display, joined


def sftp_quote(path: str) -> str:
    """Safely double-quote a path for an OpenSSH SFTP batch command."""
    if not isinstance(path, str) or not path or _has_control_chars(path):
        raise RequestError('invalid', 'SFTP 路径包含非法控制字符')
    escaped = path.replace('\\', '\\\\').replace('"', '\\"')
    return f'"{escaped}"'


def parse_sftp_ls(output: str, base_display: str) -> list[dict]:
    """Parse OpenSSH ``sftp`` ``ls -la`` output into sanitized directory entries."""
    entries: list[dict] = []
    prefix = base_display.rstrip('/')
    for raw_line in output.splitlines():
        line = raw_line.rstrip('\r\n')
        if not line or line.startswith(('sftp>', 'total ')):
            continue
        match = _SFTP_LS_RE.match(line)
        if not match:
            continue
        kind_char, _perms, size_str, mtime_str, name = match.groups()
        if name in ('.', '..'):
            continue
        # When ls -la is given a single path, OpenSSH prints the full path as name.
        leaf = posixpath.basename(name) if '/' in name else name
        if leaf in ('', '.', '..') or not public_name(leaf):
            continue
        if kind_char == 'd':
            entry_type = 'dir'
        elif kind_char == '-':
            entry_type = 'file'
        else:
            # Never expose symlinks, FIFOs, sockets, or device nodes.
            continue
        entries.append({
            'name': leaf,
            'path': f'{prefix}/{leaf}',
            'type': entry_type,
            'size': int(size_str),
            'mtime': mtime_str.strip(),
        })
        if len(entries) > 10000:
            raise RequestError('invalid', '目录条目超过上限，请用 ? 搜索具体文件')
    entries.sort(key=lambda item: (item['type'] != 'dir', item['name'].casefold()))
    return entries


def parse_sftp_stat_entry(output: str, target_name: str | None = None) -> dict | None:
    """Parse ``ls -la`` output to locate metadata for ``target_name`` (or single file)."""
    first_match = None
    dot_dir = None
    for raw_line in output.splitlines():
        line = raw_line.rstrip('\r\n')
        if not line or line.startswith(('sftp>', 'total ')):
            continue
        match = _SFTP_LS_RE.match(line)
        if not match:
            continue
        kind_char, perms, size_str, mtime_str, name = match.groups()
        entry_type = {'-': 'file', 'd': 'dir', 'l': 'symlink'}.get(kind_char, 'other')
        clean_name = name.split(' -> ', 1)[0] if entry_type == 'symlink' and ' -> ' in name else name
        leaf = posixpath.basename(clean_name) if '/' in clean_name else clean_name
        record = {
            'type': entry_type,
            'perms': perms,
            'size': int(size_str),
            'mtime': mtime_str.strip(),
            'name': leaf,
        }
        if clean_name == '.':
            if entry_type == 'dir':
                dot_dir = record
            continue
        if clean_name == '..':
            continue
        if target_name is not None:
            if leaf == target_name or clean_name == target_name:
                return record
        elif first_match is None:
            first_match = record
    if target_name is None:
        return dot_dir if dot_dir is not None else first_match
    return None


def remote_version(size: int, mtime: str, data: bytes) -> str:
    token = f'{size}:{mtime}'.encode('utf-8', 'replace') + b'\x00' + data
    return hashlib.sha256(token).hexdigest()


def _build_remote_system_script(*, include_processes: bool, include_connections: bool) -> str:
    parts = [
        'LC_ALL=C; export LC_ALL',
        'echo "===FD:HOST==="',
        'hostname 2>/dev/null || echo unknown',
        'uname -s 2>/dev/null || echo Linux',
        'uname -r 2>/dev/null || echo ""',
        'uname -m 2>/dev/null || echo ""',
        'getconf CLK_TCK 2>/dev/null || echo 100',
        'getconf PAGESIZE 2>/dev/null || echo 4096',
        'echo "===FD:OS==="',
        'cat /etc/os-release 2>/dev/null || true',
        'echo "===FD:MODEL==="',
        'tr -d "\\0" < /proc/device-tree/model 2>/dev/null || cat /sys/class/dmi/id/product_name 2>/dev/null || cat /sys/class/dmi/id/board_name 2>/dev/null || true',
        'echo ""',
        'echo "===FD:CPUINFO==="',
        'head -c 65536 /proc/cpuinfo 2>/dev/null || true',
        'echo "===FD:CPUFREQ==="',
        'cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq 2>/dev/null || true',
        'echo "===FD:UPTIME==="',
        'cat /proc/uptime 2>/dev/null || true',
        'echo "===FD:LOADAVG==="',
        'cat /proc/loadavg 2>/dev/null || true',
        'echo "===FD:STAT==="',
        'cat /proc/stat 2>/dev/null || true',
        'echo "===FD:MEMINFO==="',
        'cat /proc/meminfo 2>/dev/null || true',
        'echo "===FD:DF==="',
        'df -PB1 -T / 2>/dev/null || df -Pk / 2>/dev/null || true',
        'echo "===FD:NETDEV==="',
        'cat /proc/net/dev 2>/dev/null || true',
        'echo "===FD:NETMETA==="',
        'for d in /sys/class/net/*; do [ -e "$d" ] || continue; n=${d##*/}; '
        'st=$(cat "$d/operstate" 2>/dev/null || echo ""); '
        'sp=$(cat "$d/speed" 2>/dev/null || echo ""); '
        'fl=$(cat "$d/flags" 2>/dev/null || echo ""); '
        'printf "%s\\t%s\\t%s\\t%s\\n" "$n" "$st" "$sp" "$fl"; done',
        'echo "===FD:THERMAL==="',
        'for z in /sys/class/thermal/thermal_zone*; do [ -d "$z" ] || continue; '
        'ty=$(cat "$z/type" 2>/dev/null || echo "${z##*/}"); '
        'tp=$(cat "$z/temp" 2>/dev/null || echo ""); '
        'printf "%s\\t%s\\n" "$ty" "$tp"; done',
        'echo "===FD:GPU==="',
        'for p in /sys/class/drm/card*/device/gpu_busy_percent; do [ -r "$p" ] || continue; '
        'printf "drm\\t%s\\t%s\\n" "$p" "$(cat "$p" 2>/dev/null)"; done',
        'for p in /sys/class/devfreq/*gpu*/device/load; do [ -r "$p" ] || continue; '
        'printf "devfreq_load\\t%s\\t%s\\n" "$p" "$(cat "$p" 2>/dev/null)"; done',
        'for p in /sys/class/devfreq/*gpu*/cur_freq; do [ -r "$p" ] || continue; '
        'printf "devfreq_freq\\t%s\\t%s\\n" "$p" "$(cat "$p" 2>/dev/null)"; done',
    ]
    if include_processes:
        parts.extend([
            'echo "===FD:PROCS==="',
            'cat /proc/[0-9]*/stat 2>/dev/null || true',
        ])
    if include_connections:
        parts.extend([
            'echo "===FD:CONNS==="',
            'ss -tunapH 2>/dev/null || true',
            'echo "===FD:ADDRS==="',
            'ip -o addr show 2>/dev/null || true',
        ])
    return '\n'.join(parts) + '\n'


def _split_sections(raw_text: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in raw_text.splitlines():
        if line.startswith('===FD:') and line.endswith('==='):
            current = line[6:-3]
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {k: '\n'.join(v) for k, v in sections.items()}


def parse_remote_system_output(raw_text: str) -> dict:
    """Parse raw collector output into structured counters/metadata (pre-delta)."""
    sec = _split_sections(raw_text)

    # HOST section
    host_lines = [line.strip() for line in sec.get('HOST', '').splitlines()]
    hostname = host_lines[0] if len(host_lines) > 0 and host_lines[0] else 'remote'
    sys_name = host_lines[1] if len(host_lines) > 1 and host_lines[1] else 'Linux'
    kernel_rel = host_lines[2] if len(host_lines) > 2 else ''
    arch = host_lines[3] if len(host_lines) > 3 else ''
    try:
        clk_tck = max(1, int(host_lines[4])) if len(host_lines) > 4 else 100
    except ValueError:
        clk_tck = 100
    try:
        pagesize = max(1, int(host_lines[5])) if len(host_lines) > 5 else 4096
    except ValueError:
        pagesize = 4096

    # OS release
    pretty_os = ''
    for line in sec.get('OS', '').splitlines():
        if line.startswith('PRETTY_NAME='):
            pretty_os = line.split('=', 1)[1].strip().strip('"').strip("'")
            break
    os_name = pretty_os or f'{sys_name} {kernel_rel}'.strip()

    model = sec.get('MODEL', '').strip()

    # CPUINFO
    cpuinfo = sec.get('CPUINFO', '')
    cpu_match = re.search(r'^(?:model name|Processor|Hardware)\s*:\s*(.+)$', cpuinfo, re.M)
    processor = cpu_match.group(1).strip() if cpu_match else arch
    logical_count = len(re.findall(r'^processor\s*:', cpuinfo, re.M))
    core_pairs = set()
    phys_id = None
    for line in cpuinfo.splitlines():
        if line.startswith('physical id'):
            phys_id = line.split(':', 1)[1].strip()
        elif line.startswith('core id') and phys_id is not None:
            core_pairs.add((phys_id, line.split(':', 1)[1].strip()))
    physical_count = len(core_pairs) or None

    cpu_mhz = None
    freq_raw = sec.get('CPUFREQ', '').strip().splitlines()
    if freq_raw:
        try:
            khz = int(freq_raw[0].strip())
            if khz > 0:
                cpu_mhz = round(khz / 1000)
        except ValueError:
            pass
    if cpu_mhz is None:
        mhz_match = re.search(r'^cpu MHz\s*:\s*([0-9.]+)', cpuinfo, re.M)
        if mhz_match:
            try:
                val = float(mhz_match.group(1))
                if math.isfinite(val) and val > 0:
                    cpu_mhz = round(val)
            except ValueError:
                pass

    # UPTIME & LOADAVG
    uptime = 0
    up_tokens = sec.get('UPTIME', '').split()
    if up_tokens:
        try:
            uptime = max(0, int(float(up_tokens[0])))
        except ValueError:
            uptime = 0

    load = None
    load_tokens = sec.get('LOADAVG', '').split()
    if len(load_tokens) >= 3:
        try:
            load = [round(float(load_tokens[i]), 2) for i in range(3)]
        except ValueError:
            load = None

    # /proc/stat: per-core CPU counters + btime
    core_counters: list[tuple[int, int]] = []
    btime = None
    for line in sec.get('STAT', '').splitlines():
        if line.startswith('btime '):
            with contextlib.suppress(ValueError):
                btime = int(line.split()[1])
        elif re.match(r'^cpu\d+\s+', line):
            cols = line.split()[1:]
            nums = []
            for item in cols[:8]:
                try:
                    nums.append(int(item))
                except ValueError:
                    nums.append(0)
            while len(nums) < 8:
                nums.append(0)
            # user, nice, system, idle, iowait, irq, softirq, steal
            user, nice, system, idle, iowait, irq, softirq, steal = nums[:8]
            busy = user + nice + system + irq + softirq + steal
            total = busy + idle + iowait
            core_counters.append((total, busy))
    if not logical_count and core_counters:
        logical_count = len(core_counters)

    # /proc/meminfo
    mem_kb: dict[str, int] = {}
    for line in sec.get('MEMINFO', '').splitlines():
        if ':' not in line:
            continue
        k, rest = line.split(':', 1)
        tokens = rest.split()
        if tokens:
            with contextlib.suppress(ValueError):
                mem_kb[k.strip()] = int(tokens[0])
    mem_total = mem_kb.get('MemTotal', 0) * 1024
    if 'MemAvailable' in mem_kb:
        mem_avail = mem_kb['MemAvailable'] * 1024
    else:
        mem_avail = (mem_kb.get('MemFree', 0) + mem_kb.get('Buffers', 0) + mem_kb.get('Cached', 0)) * 1024
    mem_used = max(0, mem_total - mem_avail)
    mem_percent = round(mem_used * 100 / mem_total, 1) if mem_total > 0 else 0.0
    memory = {'total': mem_total, 'available': mem_avail, 'used': mem_used, 'percent': mem_percent}

    swap_total = mem_kb.get('SwapTotal', 0) * 1024
    swap_free = mem_kb.get('SwapFree', 0) * 1024
    swap_used = max(0, swap_total - swap_free)
    swap = (
        {
            'total': swap_total,
            'used': swap_used,
            'percent': round(swap_used * 100 / swap_total, 1) if swap_total > 0 else 0.0,
        }
        if swap_total > 0
        else None
    )

    # DF
    disk = None
    volume, fs_type = '/', ''
    df_lines = [line.strip() for line in sec.get('DF', '').splitlines() if line.strip()]
    if len(df_lines) >= 2:
        header = df_lines[0].split()
        row = df_lines[-1].split()
        if len(row) >= 7 and ('Type' in header or len(header) >= 7):
            volume, fs_type = row[0], row[1]
            try:
                total_b, used_b, free_b = int(row[2]), int(row[3]), int(row[4])
                pct = round(used_b * 100 / total_b, 1) if total_b > 0 else 0.0
                disk = {'total': total_b, 'free': free_b, 'used': used_b, 'percent': pct}
            except ValueError:
                pass
        elif len(row) >= 6:
            volume = row[0]
            try:
                total_b, used_b, free_b = int(row[1]) * 1024, int(row[2]) * 1024, int(row[3]) * 1024
                pct = round(used_b * 100 / total_b, 1) if total_b > 0 else 0.0
                disk = {'total': total_b, 'free': free_b, 'used': used_b, 'percent': pct}
            except ValueError:
                pass

    # Network metadata + /proc/net/dev
    net_meta: dict[str, tuple[bool | None, int | None, bool]] = {}
    for line in sec.get('NETMETA', '').splitlines():
        parts = line.split('\t')
        if not parts or not parts[0]:
            continue
        iface = parts[0].strip()
        oper = parts[1].strip().lower() if len(parts) > 1 else ''
        speed_s = parts[2].strip() if len(parts) > 2 else ''
        flags_s = parts[3].strip() if len(parts) > 3 else ''
        flags_int = 0
        with contextlib.suppress(ValueError):
            flags_int = int(flags_s, 0)
        is_loop = iface == 'lo' or bool(flags_int & 0x8)
        is_up = True if oper == 'up' or (flags_int & 0x1 and oper != 'down') else (False if oper == 'down' else None)
        speed = None
        with contextlib.suppress(ValueError):
            sp_val = int(speed_s)
            if sp_val > 0:
                speed = sp_val
        net_meta[iface] = (is_up, speed, is_loop)

    net_counters: dict[str, dict] = {}
    for line in sec.get('NETDEV', '').splitlines():
        if ':' not in line:
            continue
        iface, rest = line.split(':', 1)
        iface = iface.strip()
        cols = rest.split()
        if len(cols) < 16:
            continue
        try:
            rx_bytes = int(cols[0])
            rx_errs = int(cols[2])
            rx_drop = int(cols[3])
            tx_bytes = int(cols[8])
            tx_errs = int(cols[10])
            tx_drop = int(cols[11])
        except ValueError:
            continue
        is_up, speed, is_loop = net_meta.get(iface, (None, None, iface == 'lo'))
        net_counters[iface] = {
            'name': _clean_label(iface),
            'loop': is_loop,
            'up': is_up,
            'speed': speed,
            'rx': rx_bytes,
            'tx': tx_bytes,
            'errors': rx_errs + tx_errs,
            'drops': rx_drop + tx_drop,
        }

    # Thermal
    temperatures: list[dict] = []
    for line in sec.get('THERMAL', '').splitlines():
        parts = line.split('\t')
        if len(parts) < 2:
            continue
        label = parts[0].strip().removesuffix('-thermal')
        try:
            celsius = int(parts[1].strip()) / 1000.0
        except ValueError:
            continue
        if 0 < celsius < 150:
            temperatures.append({'name': _clean_label(label), 'celsius': round(celsius, 1)})
    temperatures = temperatures[:24]

    # GPU
    gpu: dict[str, object] = {'name': None, 'percent': None, 'mhz': None}
    for line in sec.get('GPU', '').splitlines():
        parts = line.split('\t')
        if len(parts) < 3:
            continue
        kind, src, val_s = parts[0], parts[1], parts[2].strip()
        try:
            raw_num = int(val_s)
        except ValueError:
            continue
        if kind == 'drm' and gpu['percent'] is None and 0 <= raw_num <= 100:
            card_name = posixpath.basename(posixpath.dirname(posixpath.dirname(src)))
            gpu['name'] = gpu['name'] or _clean_label(card_name)
            gpu['percent'] = raw_num
        elif kind == 'devfreq_load' and gpu['percent'] is None:
            pct = raw_num / 10.0
            if 0 <= pct <= 100:
                dev_name = posixpath.basename(posixpath.dirname(posixpath.dirname(src)))
                gpu['name'] = gpu['name'] or _clean_label(dev_name)
                gpu['percent'] = pct
        elif kind == 'devfreq_freq' and gpu['mhz'] is None and raw_num > 0:
            gpu['mhz'] = round(raw_num / 1_000_000)

    host_info = {
        'name': _clean_label(hostname),
        'model': _clean_label(model),
        'arch': _clean_label(arch),
        'processor': _clean_label(processor),
        'physical': physical_count,
        'logical': logical_count or None,
        'os': _clean_label(os_name),
        'kernel': _clean_label(kernel_rel),
        'volume': _clean_label(volume),
        'fs': _clean_label(fs_type),
    }

    # Optional processes from /proc/[0-9]*/stat
    raw_procs = None
    if 'PROCS' in sec:
        raw_procs = []
        base_btime = btime if btime is not None else int(time.time() - uptime)
        for line in sec['PROCS'].splitlines():
            lparen = line.find('(')
            rparen = line.rfind(')')
            if lparen <= 0 or rparen <= lparen:
                continue
            try:
                pid = int(line[:lparen].strip())
            except ValueError:
                continue
            comm = line[lparen + 1:rparen]
            rest = line[rparen + 2:].split()
            if len(rest) < 22:
                continue
            try:
                state_ch = rest[0]
                utime = int(rest[11])
                stime = int(rest[12])
                num_threads = int(rest[17])
                starttime = int(rest[19])
                rss_pages = int(rest[21])
            except ValueError:
                continue
            created = round(base_btime + starttime / clk_tck, 2)
            raw_procs.append({
                'pid': pid,
                'created': created,
                'name': _clean_label(comm),
                'status': _PROC_STATES.get(state_ch, state_ch),
                'cpu_seconds': (utime + stime) / clk_tck,
                'rss': max(0, rss_pages) * pagesize,
                'threads': num_threads,
            })

    # Optional connections + addresses
    raw_conns = None
    if 'CONNS' in sec or 'ADDRS' in sec:
        conn_rows = []
        for line in sec.get('CONNS', '').splitlines():
            cols = line.split()
            if len(cols) < 6:
                continue
            proto = cols[0].upper()
            if proto.startswith('TCP'):
                proto = 'TCP'
            elif proto.startswith('UDP'):
                proto = 'UDP'
            state = cols[1]
            local_addr = cols[4]
            remote_addr = cols[5]
            if remote_addr in ('*:*', '0.0.0.0:*', '[::]:*'):
                remote_addr = ''
            pid_match = _SS_PID_RE.search(line)
            pid = int(pid_match.group(1)) if pid_match else None
            conn_rows.append({
                'pid': pid,
                'local': _clean_label(local_addr),
                'remote': _clean_label(remote_addr),
                'protocol': proto,
                'status': _clean_label(state),
            })
        conn_rows.sort(key=lambda c: (not c['remote'], c['local'], c['remote']))
        addresses: dict[str, list[str]] = {}
        for line in sec.get('ADDRS', '').splitlines():
            cols = line.split()
            if len(cols) < 4:
                continue
            iface = _clean_label(cols[1])
            family = cols[2]
            if family not in ('inet', 'inet6'):
                continue
            addr = cols[3].split('/', 1)[0]
            addresses.setdefault(iface, []).append(_clean_label(addr))
        raw_conns = {
            'connections': conn_rows[:1024],
            'connectionCount': len(conn_rows),
            'addresses': addresses,
        }

    return {
        'host': host_info,
        'uptime': uptime,
        'load': load,
        'core_counters': core_counters,
        'cpu_mhz': cpu_mhz,
        'memory': memory,
        'swap': swap,
        'disk': disk,
        'net_counters': net_counters,
        'temperatures': temperatures,
        'gpu': gpu,
        'raw_procs': raw_procs,
        'raw_conns': raw_conns,
    }


class RemoteSystemSampler:
    """Per-host cache and delta calculator mirroring local ``Sampler``."""

    def __init__(self):
        self.cores: list[tuple[int, int]] | None = None
        self.net: dict[str, dict] = {}
        self.process: dict[tuple[int, float], float] = {}
        self.cache: dict[str, dict] = {}
        self.stamps: dict[str, float] = {}
        self.lock = asyncio.Lock()

    def needed_groups(self, processes: bool, connections: bool, now: float) -> tuple[bool, bool, bool]:
        need_base = 'base' not in self.cache or (now - self.stamps.get('base', 0.0)) >= 0.7
        need_procs = processes and ('processes' not in self.cache or (now - self.stamps.get('processes', 0.0)) >= 0.8)
        need_conns = connections and ('connections' not in self.cache or (now - self.stamps.get('connections', 0.0)) >= 2.0)
        return need_base, need_procs, need_conns

    def apply_parsed(
        self,
        parsed: dict,
        *,
        now: float,
        update_base: bool,
        update_procs: bool,
        update_conns: bool,
    ) -> None:
        if update_base:
            elapsed = now - self.stamps.get('base', now)
            if elapsed > 8:
                self.cores, self.net = None, {}
            before_cores, self.cores = self.cores, parsed['core_counters']
            percent, per_core = _cpu_delta(before_cores, self.cores)

            net_rows = []
            prev_net = self.net
            cur_net = parsed['net_counters']
            for name, cur in cur_net.items():
                old = prev_net.get(name)
                net_rows.append({
                    'name': cur['name'],
                    'loop': cur['loop'],
                    'up': cur['up'],
                    'speed': cur['speed'],
                    'rx': cur['rx'],
                    'tx': cur['tx'],
                    'inbound': _rate(old['rx'] if old else None, cur['rx'], elapsed),
                    'outbound': _rate(old['tx'] if old else None, cur['tx'], elapsed),
                    'errors': cur['errors'],
                    'drops': cur['drops'],
                })
            net_rows.sort(key=lambda row: (row['loop'], not row['up'], row['name']))
            self.net = cur_net

            self.cache['base'] = {
                'host': parsed['host'],
                'timestamp': round(time.time() * 1000),
                'uptime': parsed['uptime'],
                'load': parsed['load'],
                'cpu': {'percent': percent, 'cores': per_core, 'mhz': parsed['cpu_mhz']},
                'memory': parsed['memory'],
                'swap': parsed['swap'],
                'disk': parsed['disk'],
                'temperatures': parsed['temperatures'],
                'gpu': parsed['gpu'],
                'network': net_rows[:128],
            }
            self.stamps['base'] = now

        if update_procs and parsed['raw_procs'] is not None:
            elapsed = now - self.stamps.get('processes', now)
            if elapsed > 8:
                self.process = {}
            new_counters: dict[tuple[int, float], float] = {}
            rows = []
            for proc in parsed['raw_procs']:
                key = (proc['pid'], proc['created'])
                new_counters[key] = proc['cpu_seconds']
                before = self.process.get(key)
                cpu_pct = None
                if before is not None and proc['cpu_seconds'] >= before and elapsed > 0:
                    cpu_pct = round((proc['cpu_seconds'] - before) * 100 / elapsed, 1)
                rows.append({
                    'pid': proc['pid'],
                    'created': proc['created'],
                    'name': proc['name'],
                    'status': proc['status'],
                    'cpu': cpu_pct,
                    'rss': proc['rss'],
                    'threads': proc['threads'],
                })
            rows.sort(key=lambda p: (-(p['cpu'] or 0), -(p['rss'] or 0), p['pid']))
            self.process = new_counters
            self.cache['processes'] = {'processes': rows[:2048], 'processCount': len(rows)}
            self.stamps['processes'] = now

        if update_conns and parsed['raw_conns'] is not None:
            self.cache['connections'] = parsed['raw_conns']
            self.stamps['connections'] = now

    def build_result(self, *, processes: bool, connections: bool) -> dict:
        result = self.cache['base'].copy()
        if processes and 'processes' in self.cache:
            result.update(self.cache['processes'])
        if connections and 'connections' in self.cache:
            result.update(self.cache['connections'])
        return result


class _TempDownloadFile:
    """File-like wrapper that removes its backing temp file upon close."""

    def __init__(self, path: Path):
        self._path = path
        self._fh = open(path, 'rb')

    def read(self, size: int = -1) -> bytes:
        return self._fh.read(size)

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            with contextlib.suppress(OSError):
                self._path.unlink()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class _SshPtySession:
    """POSIX local PTY bridged to ``ssh -tt`` for interactive remote Bash."""

    def __init__(self, master: int, process):
        self.master: int | None = master
        self.process = process

    @staticmethod
    def _window_size(cols: int, rows: int) -> bytes:
        if type(cols) is not int or type(rows) is not int:
            raise ValueError('无效的终端尺寸')
        return struct.pack('HHHH', max(2, min(300, rows)), max(2, min(600, cols)), 0, 0)

    @staticmethod
    async def _fd_ready(fd: int, writing: bool = False) -> None:
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        register = loop.add_writer if writing else loop.add_reader
        unregister = loop.remove_writer if writing else loop.remove_reader

        def wake():
            if not ready.done():
                ready.set_result(None)

        register(fd, wake)
        try:
            await ready
        finally:
            unregister(fd)

    @classmethod
    async def open(cls, argv: list[str], cols: int, rows: int) -> _SshPtySession:
        if os.name != 'posix':
            raise RequestError('unsupported', 'SSH 交互终端需要在 POSIX 网关主机上运行')
        import fcntl
        import pty
        import termios

        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, cls._window_size(cols, rows))
            os.set_blocking(master, False)
            env = os.environ.copy()
            for key in list(env):
                if key.startswith(('FIELDDECK_', 'ROBOT_CONSOLE_')):
                    env.pop(key)
            env['TERM'] = 'xterm-256color'
            env.setdefault('LANG', 'C.UTF-8')
            import sys
            launch = 'import fcntl,termios,os,sys;fcntl.ioctl(0,termios.TIOCSCTTY,0);os.execvp(sys.argv[1],sys.argv[1:])'
            process = await asyncio.create_subprocess_exec(
                sys.executable, '-I', '-c', launch, *argv,
                env=env,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                start_new_session=True,
            )
            return cls(master, process)
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)

    def resize(self, cols: int, rows: int) -> None:
        if self.master is None or os.name != 'posix':
            return
        import fcntl
        import termios

        fcntl.ioctl(self.master, termios.TIOCSWINSZ, self._window_size(cols, rows))

    async def write(self, text: str) -> None:
        if self.master is None:
            raise RequestError('closed', '终端已关闭')
        data = memoryview(text.encode('utf-8'))
        while data:
            try:
                data = data[os.write(self.master, data):]
            except BlockingIOError:
                await self._fd_ready(self.master, writing=True)

    async def copy_output(self, send) -> int:
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        while self.master is not None:
            await self._fd_ready(self.master)
            try:
                block = os.read(self.master, 16384)
            except BlockingIOError:
                continue
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not block:
                break
            text = decoder.decode(block)
            if text:
                await send(text)
        tail = decoder.decode(b'', final=True)
        if tail:
            await send(tail)
        return await self.process.wait()

    async def close(self) -> None:
        if self.master is not None:
            with contextlib.suppress(OSError):
                os.close(self.master)
            self.master = None
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                if os.name == 'posix':
                    os.killpg(self.process.pid, signal.SIGHUP)
                else:
                    self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 0.5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    if os.name == 'posix':
                        os.killpg(self.process.pid, signal.SIGKILL)
                    else:
                        self.process.kill()
                await self.process.wait()


async def _default_exec(
    argv: list[str],
    *,
    stdin_data: bytes | None = None,
    timeout: float = 15.0,
) -> tuple[int, bytes, bytes]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise RequestError('transport_unavailable', f'未找到 OpenSSH 命令: {argv[0]}') from exc
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(stdin_data), timeout=timeout)
        return proc.returncode or 0, stdout, stderr
    except (asyncio.TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.communicate()
        raise


class SshTransport:
    """Zero-agent OpenSSH & SFTP transport adapter."""

    def __init__(
        self,
        kernel,
        *,
        runner=None,
        pty_factory=None,
        ssh_bin: str = 'ssh',
        sftp_bin: str = 'sftp',
        control_dir: str | Path | None = None,
        enable_multiplex: bool | None = None,
    ):
        self.kernel = kernel
        self._runner = runner or _default_exec
        self._pty_factory = pty_factory or _SshPtySession.open
        self.ssh_bin = ssh_bin
        self.sftp_bin = sftp_bin
        self._samplers: dict[str, RemoteSystemSampler] = {}
        self._owns_control_dir = False
        self._control_dir: Path | None = None
        self._control_path: str | None = None

        use_mux = (os.name == 'posix') if enable_multiplex is None else bool(enable_multiplex)
        if use_mux:
            if control_dir is not None:
                cdir = Path(control_dir)
                cdir.mkdir(parents=True, exist_ok=True)
                with contextlib.suppress(OSError):
                    os.chmod(cdir, 0o700)
                self._control_dir = cdir
            else:
                cdir = Path(tempfile.mkdtemp(prefix='fielddeck-ssh-'))
                with contextlib.suppress(OSError):
                    os.chmod(cdir, 0o700)
                self._control_dir = cdir
                self._owns_control_dir = True
            self._control_path = str(self._control_dir / 'fd-ssh-%C')

    def shutdown(self) -> None:
        if self._owns_control_dir and self._control_dir is not None:
            shutil.rmtree(self._control_dir, ignore_errors=True)
            self._control_dir = None
            self._control_path = None

    @staticmethod
    def _ssh_cfg(host) -> dict:
        cfg = getattr(host, 'ssh', None)
        if not isinstance(cfg, dict) or 'host' not in cfg:
            raise RequestError('invalid', f'主机 {getattr(host, "id", "?")} 缺少 SSH 配置')
        return cfg

    def _target(self, cfg: dict) -> str:
        hostname = _check_ssh_arg(cfg['host'], 'host', allow_spaces=False)
        user = cfg.get('user')
        if user is not None:
            clean_user = _check_ssh_arg(user, 'user', allow_spaces=False)
            return f'{clean_user}@{hostname}'
        return hostname

    def _common_opts(self, cfg: dict, *, port_flag: str, multiplex: bool) -> list[str]:
        opts = list(BASE_SSH_OPTS)
        if multiplex and self._control_path:
            opts.extend([
                '-o', 'ControlMaster=auto',
                '-o', 'ControlPersist=60',
                '-o', f'ControlPath={self._control_path}',
            ])
        port = cfg.get('port', 22)
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise RequestError('invalid', 'SSH 端口无效')
        opts.extend([port_flag, str(port)])
        if cfg.get('identityFile'):
            opts.extend(['-i', _check_ssh_arg(cfg['identityFile'], 'identityFile', allow_spaces=True)])
        if cfg.get('knownHosts'):
            kh = _check_ssh_arg(cfg['knownHosts'], 'knownHosts', allow_spaces=True)
            opts.extend(['-o', f'UserKnownHostsFile={kh}'])
        if cfg.get('proxyJump'):
            jump = _check_ssh_arg(cfg['proxyJump'], 'proxyJump', allow_spaces=False)
            for hop in jump.split(','):
                if not hop or hop.startswith('-'):
                    raise RequestError('invalid', 'SSH proxyJump 配置无效')
            opts.extend(['-J', jump])
        return opts

    def build_ssh_argv(self, host, remote_cmd=None, *, tty: bool = False, multiplex: bool = True) -> list[str]:
        cfg = self._ssh_cfg(host)
        argv = [self.ssh_bin]
        if tty:
            argv.append('-tt')
        argv.extend(self._common_opts(cfg, port_flag='-p', multiplex=multiplex))
        argv.extend(['--', self._target(cfg)])
        if remote_cmd is not None:
            if isinstance(remote_cmd, str):
                argv.append(remote_cmd)
            else:
                argv.extend(list(remote_cmd))
        return argv

    def build_sftp_argv(self, host, *, multiplex: bool = True) -> list[str]:
        cfg = self._ssh_cfg(host)
        argv = [self.sftp_bin]
        argv.extend(self._common_opts(cfg, port_flag='-P', multiplex=multiplex))
        argv.extend(['-b', '-', '--', self._target(cfg)])
        return argv

    async def _run_ssh(
        self,
        host,
        remote_cmd,
        *,
        stdin_data: bytes | None = None,
        timeout: float = 15.0,
    ) -> tuple[int, bytes, bytes]:
        argv = self.build_ssh_argv(host, remote_cmd)
        return await self._runner(argv, stdin_data=stdin_data, timeout=timeout)

    async def _run_sftp(self, host, batch_commands: list[str], *, timeout: float = 20.0) -> tuple[int, bytes, bytes]:
        for cmd in batch_commands:
            if '\n' in cmd or '\r' in cmd or '\x00' in cmd:
                raise RequestError('invalid', 'SFTP 批处理指令包含非法换行或控制字符')
        argv = self.build_sftp_argv(host)
        payload = ('\n'.join(batch_commands) + '\n').encode('utf-8')
        return await self._runner(argv, stdin_data=payload, timeout=timeout)

    @staticmethod
    def _raise_sftp_error(stderr_bytes: bytes, default_msg: str = '远端 SFTP 操作失败') -> None:
        text = stderr_bytes.decode('utf-8', 'replace').strip()
        lower = text.lower()
        if 'no such file' in lower or 'not found' in lower:
            raise RequestError('not_found', '远端文件或目录不存在')
        if 'permission denied' in lower:
            raise RequestError('forbidden', '远端 SSH 账号权限不足')
        if 'host key verification failed' in lower:
            raise RequestError('ssh_host_key', 'SSH 主机密钥校验失败，请先在服务端配置 known_hosts')
        if 'already exists' in lower or 'file exists' in lower:
            raise RequestError('exists', '目标文件或目录已存在')
        if 'not empty' in lower or 'directory not empty' in lower:
            raise RequestError('not_empty', '只能删除空目录')
        if 'connection refused' in lower or 'timed out' in lower or 'could not resolve' in lower:
            raise RequestError('offline', '无法连接到远端 SSH 主机')
        raise RequestError('ssh_error', f'{default_msg}: {text[:240]}' if text else default_msg)

    # ---- Probe ----

    async def probe(self, host) -> dict:
        started = time.monotonic()
        try:
            rc, _out, _err = await self._run_ssh(host, ['true'], timeout=10.0)
            elapsed_ms = round((time.monotonic() - started) * 1000, 1)
            if rc == 0:
                self.kernel.hosts.update_link(
                    host.id,
                    {'path': 'ssh', 'rttMs': elapsed_ms, 'state': 'online'},
                    online=True,
                )
            else:
                self.kernel.hosts.update_link(
                    host.id,
                    {'path': 'ssh', 'rttMs': None, 'state': 'offline'},
                    online=False,
                )
        except Exception:
            self.kernel.hosts.update_link(
                host.id,
                {'path': 'ssh', 'rttMs': None, 'state': 'offline'},
                online=False,
            )
        return dict(host.link)

    # ---- System telemetry ----

    def _sampler_for(self, host_id: str) -> RemoteSystemSampler:
        sampler = self._samplers.get(host_id)
        if sampler is None:
            sampler = self._samplers[host_id] = RemoteSystemSampler()
        return sampler

    async def _system_snapshot(self, peer, host, req: dict) -> dict:
        processes = req.get('processes', False)
        connections = req.get('connections', False)
        if type(processes) is not bool or type(connections) is not bool:
            raise RequestError('invalid', '采集选项无效')
        if connections and not peer.can('system.details'):
            raise RequestError('forbidden', '查看网络连接明细需要管理员权限')

        sampler = self._sampler_for(host.id)
        async with sampler.lock:
            now = time.monotonic()
            need_base, need_procs, need_conns = sampler.needed_groups(processes, connections, now)
            if need_base or need_procs or need_conns:
                script = _build_remote_system_script(
                    include_processes=need_procs,
                    include_connections=need_conns,
                )
                try:
                    rc, stdout, stderr = await self._run_ssh(
                        host, ['sh', '-s'], stdin_data=script.encode('utf-8'), timeout=12.0
                    )
                except asyncio.TimeoutError:
                    raise RequestError('timeout', '远端系统采样超时') from None
                if rc != 0:
                    self._raise_sftp_error(stderr, '远端系统采样失败')
                parsed = parse_remote_system_output(stdout.decode('utf-8', 'replace'))
                sampler.apply_parsed(
                    parsed,
                    now=time.monotonic(),
                    update_base=need_base,
                    update_procs=need_procs,
                    update_conns=need_conns,
                )
            return sampler.build_result(processes=processes, connections=connections)

    async def _system_process(self, _peer, host, req: dict) -> dict:
        pid, created = req.get('pid'), req.get('created')
        if (type(pid) is not int or not 0 < pid < 2**31
                or type(created) not in (int, float) or not 0 < created < 2**40 or not math.isfinite(created)):
            raise RequestError('invalid', '进程标识无效')
        # Strict integer pid only -> safe read-only /proc/<pid>/cmdline lookup
        script = f'tr "\\0" " " < /proc/{pid}/cmdline 2>/dev/null\n'
        rc, stdout, _stderr = await self._run_ssh(host, ['sh', '-s'], stdin_data=script.encode('utf-8'), timeout=8.0)
        if rc != 0:
            raise RequestError('gone', '进程已退出或无权读取命令行')
        value = stdout.decode('utf-8', 'replace').strip()
        if not value:
            return {'command': None, 'redacted': False, 'truncated': False}
        if _SENSITIVE.search(value):
            return {'command': None, 'redacted': True}
        return {'command': value[:4096], 'redacted': False, 'truncated': len(value) > 4096}

    # ---- Terminal PTY over SSH ----

    def _peer_pty_state(self, peer) -> dict:
        return peer.state.setdefault('ssh_terminal', {'sessions': {}, 'launched': set()})

    async def _pump_pty(self, peer, host_id: str, sessions: dict, session_key: tuple[str, str], handle: str, term) -> None:
        async def send(data: str):
            await peer.send({'op': 'pty-data', 'id': handle, 'hostId': host_id, 'data': data})
            if sessions.get(session_key, (None,))[0] is not term:
                raise asyncio.CancelledError

        try:
            code = await term.copy_output(send)
            await peer.send({'op': 'pty-exit', 'id': handle, 'hostId': host_id, 'code': code})
        except (OSError, asyncio.TimeoutError):
            await peer.ws.close()
        finally:
            if sessions.get(session_key, (None,))[0] is term:
                sessions.pop(session_key, None)
                await term.close()

    @staticmethod
    async def _close_pty_entry(sessions: dict, session_key: tuple[str, str]) -> None:
        entry = sessions.pop(session_key, None)
        if entry:
            term, task = entry
            task.cancel()
            try:
                await asyncio.gather(task, return_exceptions=True)
            finally:
                await term.close()

    async def _terminal_op(self, peer, host, req: dict):
        op = req['op']
        if op == 'tasks':
            return {'tasks': []}
        handle = req.get('id')
        if not isinstance(handle, str) or not _HANDLE_RE.fullmatch(handle):
            raise RequestError('invalid', '无效的终端标识')
        state = self._peer_pty_state(peer)
        sessions, launched = state['sessions'], state['launched']
        session_key = (host.id, handle)
        entry = sessions.get(session_key)
        cols, rows = req.get('cols', 80), req.get('rows', 24)

        if op == 'pty-open':
            command = req.get('command')
            if command is not None:
                if not isinstance(command, str) or not command.strip() or len(command) > 8192 or '\x00' in command:
                    raise RequestError('invalid', 'Bash 命令需要非空文本，最多 8192 字符')
                if entry or session_key in launched:
                    raise RequestError('already_run', '请在新的终端运行命令，此终端不允许重放')
            if not entry:
                if len(sessions) >= 8:
                    raise RequestError('limit', '每个连接最多打开 8 个远端 SSH 终端')
                cfg = self._ssh_cfg(host)
                remote_root = normalize_remote_root(cfg.get('root'))
                if command is not None:
                    remote_cmd = (
                        f'cd -- {shlex.quote(remote_root)} && '
                        f'eval {shlex.quote(command)}; rc=$?; '
                        f'printf "\\n[exit %d]\\n" "$rc"; exec ${{SHELL:-/bin/sh}} -i'
                    )
                elif cfg.get('root'):
                    remote_cmd = f'cd -- {shlex.quote(remote_root)} && exec ${{SHELL:-/bin/sh}} -l'
                else:
                    remote_cmd = None
                argv = self.build_ssh_argv(host, remote_cmd, tty=True, multiplex=False)
                term = await self._pty_factory(argv, cols, rows)
                if command is not None:
                    launched.add(session_key)
                sessions[session_key] = (
                    term,
                    peer.spawn(self._pump_pty(peer, host.id, sessions, session_key, handle, term)),
                )
            return {}
        if op == 'pty-close':
            await self._close_pty_entry(sessions, session_key)
            return None
        if not entry:
            raise RequestError('closed', '终端已关闭')
        if op == 'pty-resize':
            entry[0].resize(cols, rows)
            return None
        # pty-input
        data = req.get('data')
        if not isinstance(data, str) or len(data) > 32768:
            raise RequestError('invalid', '无效的终端输入')
        await asyncio.wait_for(entry[0].write(data), 2)
        return None

    async def close_peer(self, peer) -> None:
        state = peer.state.pop('ssh_terminal', None)
        if state:
            sessions = state['sessions']
            await asyncio.gather(*(self._close_pty_entry(sessions, key) for key in tuple(sessions)))

    # ---- Remote Files & SFTP ----

    async def _sftp_stat(self, host, remote_abs: str) -> dict | None:
        if remote_abs == '/':
            rc, stdout, _stderr = await self._run_sftp(host, [f'ls -la {sftp_quote("/")}'])
            if rc != 0:
                return None
            return parse_sftp_stat_entry(stdout.decode('utf-8', 'replace'))
        parent = posixpath.dirname(remote_abs) or '/'
        leaf = posixpath.basename(remote_abs)
        rc, stdout, _stderr = await self._run_sftp(host, [f'ls -la {sftp_quote(parent)}'])
        if rc != 0:
            return None
        return parse_sftp_stat_entry(stdout.decode('utf-8', 'replace'), target_name=leaf)

    async def _files_list(self, host, rel_path: str) -> dict:
        root = self._ssh_cfg(host).get('root')
        display, remote_abs = normalize_remote_path(root, rel_path or '/')
        rc, stdout, stderr = await self._run_sftp(host, [f'ls -la {sftp_quote(remote_abs)}'])
        if rc != 0:
            self._raise_sftp_error(stderr, '读取远端目录失败')
        entries = parse_sftp_ls(stdout.decode('utf-8', 'replace'), display)
        return {'path': display, 'entries': entries}

    async def _sftp_get_bytes(self, host, remote_abs: str, *, max_bytes: int | None = None) -> bytes:
        tmp_fd, tmp_name = tempfile.mkstemp(prefix='fielddeck-sftp-get-')
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        try:
            rc, _stdout, stderr = await self._run_sftp(
                host, [f'get {sftp_quote(remote_abs)} {sftp_quote(str(tmp_path))}']
            )
            if rc != 0:
                self._raise_sftp_error(stderr, '读取远端文件失败')
            with open(tmp_path, 'rb') as fh:
                return fh.read(max_bytes) if max_bytes is not None else fh.read()
        finally:
            with contextlib.suppress(OSError):
                tmp_path.unlink()

    async def _files_read(self, peer, host, rel_path: str) -> dict:
        root = self._ssh_cfg(host).get('root')
        display, remote_abs = normalize_remote_path(root, rel_path)
        if display == '/':
            raise RequestError('invalid', '请选择文本文件')
        meta = await self._sftp_stat(host, remote_abs)
        if meta is None:
            raise RequestError('not_found', '远端文件不存在')
        if meta['type'] != 'file':
            raise RequestError('restricted', '只允许读取普通文件')
        if meta['size'] > _MAX_REMOTE_READ_DOWNLOAD:
            raise RequestError('size', '远端文件过大，请使用下载功能查看')

        data = await self._sftp_get_bytes(host, remote_abs, max_bytes=TEXT_LIMIT + 1)
        truncated = len(data) > TEXT_LIMIT or meta['size'] > TEXT_LIMIT
        try:
            decoder = codecs.getincrementaldecoder('utf-8')()
            text = decoder.decode(data[:TEXT_LIMIT].removeprefix(codecs.BOM_UTF8), final=not truncated)
        except UnicodeError:
            raise RequestError('encoding', '文件无法按 UTF-8 解码') from None
        check_text(text)

        read_only = ''
        if truncated:
            read_only = '仅预览前 256 KiB'
        elif '\r' in text and not (text.count('\r\n') == text.count('\r') == text.count('\n')):
            read_only = '换行符混用或不支持'
        elif not peer.can('files.write'):
            read_only = '当前账号没有写入权限'

        ver = None if read_only else remote_version(meta['size'], meta['mtime'], data[:TEXT_LIMIT])
        return {
            'path': display,
            'text': text,
            'truncated': truncated,
            'size': meta['size'],
            'version': ver,
            'readOnly': read_only,
            'bom': data.startswith(codecs.BOM_UTF8),
            'eol': 'CRLF' if '\r\n' in text else 'LF',
        }

    async def _files_write(self, host, rel_path: str, expected: str, text: str) -> dict:
        root = self._ssh_cfg(host).get('root')
        display, remote_abs = normalize_remote_path(root, rel_path)
        if display == '/' or not isinstance(expected, str) or not expected:
            raise RequestError('version', '请先读取完整文件，保存时必须提供原始版本')

        meta = await self._sftp_stat(host, remote_abs)
        if meta is None:
            raise RequestError('conflict', '磁盘文件已变更。请保留草稿副本，重新载入后合并更改。')
        if meta['type'] != 'file':
            raise RequestError('restricted', '只允许保存普通文件')
        if meta['size'] > TEXT_LIMIT:
            raise RequestError('readonly', '文件超过 256 KiB，不允许在线覆盖')

        original = await self._sftp_get_bytes(host, remote_abs, max_bytes=TEXT_LIMIT + 1)
        if len(original) > TEXT_LIMIT:
            raise RequestError('conflict', '磁盘文件已变更。请保留草稿副本，重新载入后合并更改。')
        if remote_version(meta['size'], meta['mtime'], original) != expected:
            raise RequestError('conflict', '磁盘文件已变更。请保留草稿副本，重新载入后合并更改。')

        try:
            old_text = original.removeprefix(codecs.BOM_UTF8).decode('utf-8')
        except UnicodeError:
            raise RequestError('encoding', '原文件无法按 UTF-8 解码') from None
        check_text(old_text)
        encoded = _encode_text(text, original, '\r\n' in old_text)

        remote_tmp = posixpath.join(posixpath.dirname(remote_abs), '.fielddeck-save-' + secrets.token_hex(16))
        tmp_fd, tmp_name = tempfile.mkstemp(prefix='fielddeck-sftp-put-')
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(tmp_fd, 'wb') as fh:
                fh.write(encoded)
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, 0o600)
            rc, _stdout, stderr = await self._run_sftp(
                host,
                [
                    f'put {sftp_quote(str(tmp_path))} {sftp_quote(remote_tmp)}',
                    f'rename {sftp_quote(remote_tmp)} {sftp_quote(remote_abs)}',
                ],
            )
            if rc != 0:
                with contextlib.suppress(Exception):
                    await self._run_sftp(host, [f'-rm {sftp_quote(remote_tmp)}'], timeout=5.0)
                self._raise_sftp_error(stderr, '保存远端文件失败')
        finally:
            with contextlib.suppress(OSError):
                tmp_path.unlink()

        updated_meta = await self._sftp_stat(host, remote_abs)
        new_size = updated_meta['size'] if updated_meta else len(encoded)
        new_mtime = updated_meta['mtime'] if updated_meta else str(int(time.time()))
        return {
            'path': display,
            'size': len(encoded),
            'version': remote_version(new_size, new_mtime, encoded),
        }

    async def _files_mkdir(self, host, rel_path: str) -> dict:
        root = self._ssh_cfg(host).get('root')
        display, remote_abs = normalize_remote_path(root, rel_path)
        if display == '/':
            raise RequestError('invalid', '不能创建根目录')
        rc, _stdout, stderr = await self._run_sftp(host, [f'mkdir {sftp_quote(remote_abs)}'])
        if rc != 0:
            self._raise_sftp_error(stderr, '创建远端目录失败')
        return {'ok': True, 'path': display}

    async def _files_rename(self, host, rel_path: str, new_rel_path: str) -> dict:
        root = self._ssh_cfg(host).get('root')
        src_display, src_abs = normalize_remote_path(root, rel_path)
        dst_display, dst_abs = normalize_remote_path(root, new_rel_path)
        if src_display == '/' or dst_display == '/':
            raise RequestError('invalid', '不能重命名根目录')
        if src_abs == dst_abs:
            return {'ok': True, 'path': src_display, 'newPath': dst_display}
        if dst_abs.startswith(src_abs.rstrip('/') + '/'):
            raise RequestError('invalid', '不能将目录移动到其自身内部')

        src_meta = await self._sftp_stat(host, src_abs)
        if src_meta is None:
            raise RequestError('not_found', '远端源文件或目录不存在')
        if src_meta['type'] not in ('file', 'dir'):
            raise RequestError('restricted', '只允许重命名普通文件或目录')
        dst_meta = await self._sftp_stat(host, dst_abs)
        if dst_meta is not None:
            raise RequestError('exists', '目标路径已存在')

        rc, _stdout, stderr = await self._run_sftp(
            host, [f'rename {sftp_quote(src_abs)} {sftp_quote(dst_abs)}']
        )
        if rc != 0:
            self._raise_sftp_error(stderr, '重命名远端文件失败')
        return {'ok': True, 'path': src_display, 'newPath': dst_display}

    async def _files_copy(self, host, rel_path: str, new_rel_path: str, *, auto_rename: bool = False) -> dict:
        root = self._ssh_cfg(host).get('root')
        src_display, src_abs = normalize_remote_path(root, rel_path)
        dst_display, dst_abs = normalize_remote_path(root, new_rel_path)
        if src_display == '/' or dst_display == '/':
            raise RequestError('invalid', '不能复制根目录')
        src_prefix = src_abs.rstrip('/') + '/'
        if dst_abs.startswith(src_prefix):
            raise RequestError('invalid', '不能将目录复制到自身或子目录中')

        src_meta = await self._sftp_stat(host, src_abs)
        if src_meta is None:
            raise RequestError('not_found', '远端源文件或目录不存在')
        if src_meta['type'] == 'symlink':
            raise RequestError('restricted', '禁止操作符号链接')
        if src_meta['type'] not in ('file', 'dir'):
            raise RequestError('restricted', '只允许复制普通文件或目录')
        is_dir = src_meta['type'] == 'dir'

        if dst_abs == src_abs and not auto_rename:
            if is_dir:
                raise RequestError('invalid', '不能将目录复制到自身或子目录中')
            raise RequestError('conflict', '目标路径已存在')

        dst_parent_display = posixpath.dirname(dst_display) or '/'
        dst_leaf = _validate_filename(posixpath.basename(dst_display))
        dst_meta = await self._sftp_stat(host, dst_abs)
        if dst_meta is None and dst_abs != src_abs:
            final_display, final_abs = dst_display, dst_abs
        elif not auto_rename:
            raise RequestError('conflict', '目标路径已存在')
        else:
            dst_parent_abs = posixpath.dirname(dst_abs) or '/'
            rc, stdout, stderr = await self._run_sftp(host, [f'ls -la {sftp_quote(dst_parent_abs)}'])
            if rc != 0:
                self._raise_sftp_error(stderr, '读取目标目录失败')
            existing = _parse_sftp_all_names(stdout.decode('utf-8', 'replace'))
            final_display = final_abs = ''
            for i in range(1, 1000):
                cand = _remote_auto_rename_candidate(dst_leaf, i, is_dir=is_dir)
                if cand not in existing:
                    cand_display = dst_parent_display.rstrip('/') + '/' + cand
                    final_display, final_abs = normalize_remote_path(root, cand_display)
                    break
            if not final_abs:
                raise RequestError('conflict', '目标目录存在过多同名文件，请手动重命名')

        if final_abs == src_abs or final_abs.startswith(src_prefix):
            raise RequestError('invalid', '不能将目录复制到自身或子目录中')

        final_parent_abs = posixpath.dirname(final_abs) or '/'
        q_src = shlex.quote(src_abs)
        q_dst = shlex.quote(final_abs)
        q_parent = shlex.quote(final_parent_abs)
        cp_cmd = 'cp -RP -- "$SRC" "$DST"' if is_dir else 'cp -P -- "$SRC" "$DST"'
        script = '\n'.join([
            'LC_ALL=C; export LC_ALL',
            f'SRC={q_src}',
            f'DST={q_dst}',
            f'DST_PARENT={q_parent}',
            'if [ -L "$SRC" ]; then echo "FD_ERR:SYMLINK" >&2; exit 21; fi',
            'if [ ! -f "$SRC" ] && [ ! -d "$SRC" ]; then echo "FD_ERR:NOT_FOUND" >&2; exit 22; fi',
            'if [ -L "$DST_PARENT" ] || [ ! -d "$DST_PARENT" ]; then echo "FD_ERR:NOT_FOUND" >&2; exit 22; fi',
            'if [ -e "$DST" ] || [ -L "$DST" ]; then echo "FD_ERR:CONFLICT" >&2; exit 23; fi',
            f'{cp_cmd} || exit $?',
            'if [ -d "$DST" ]; then count=$(find "$DST" 2>/dev/null | wc -l); printf "FD_COPIED:%s\\n" "$count"; else echo "FD_COPIED:1"; fi',
            '',
        ])
        try:
            rc, stdout, stderr = await self._run_ssh(
                host, ['sh', '-s'], stdin_data=script.encode('utf-8'), timeout=60.0
            )
        except asyncio.TimeoutError:
            raise RequestError('timeout', '远端文件复制超时') from None

        if rc != 0:
            err_text = stderr.decode('utf-8', 'replace')
            if 'FD_ERR:SYMLINK' in err_text or rc == 21:
                raise RequestError('restricted', '禁止操作符号链接')
            if 'FD_ERR:NOT_FOUND' in err_text or rc == 22:
                raise RequestError('not_found', '远端源文件或目标父目录不存在')
            if 'FD_ERR:CONFLICT' in err_text or rc == 23:
                raise RequestError('conflict', '目标路径已存在')
            self._raise_sftp_error(stderr, '复制远端文件失败')

        copied = 1
        for line in stdout.decode('utf-8', 'replace').splitlines():
            if line.startswith('FD_COPIED:'):
                with contextlib.suppress(ValueError):
                    copied = max(1, int(line.split(':', 1)[1].strip()))
        return {'ok': True, 'path': final_display, 'type': src_meta['type'], 'copied': copied}

    async def _files_delete(self, host, rel_path: str) -> dict:
        root = self._ssh_cfg(host).get('root')
        display, remote_abs = normalize_remote_path(root, rel_path)
        if display == '/':
            raise RequestError('restricted', '禁止删除工作区根目录')
        meta = await self._sftp_stat(host, remote_abs)
        if meta is None:
            raise RequestError('not_found', '远端文件或目录不存在')
        if meta['type'] == 'dir':
            cmd = f'rmdir {sftp_quote(remote_abs)}'
        elif meta['type'] == 'file':
            cmd = f'rm {sftp_quote(remote_abs)}'
        else:
            raise RequestError('restricted', '只允许删除普通文件或空目录')
        rc, _stdout, stderr = await self._run_sftp(host, [cmd])
        if rc != 0:
            self._raise_sftp_error(stderr, '删除远端文件失败')
        return {'ok': True, 'path': display}

    async def _files_search(self, host, query: str) -> dict:
        if not isinstance(query, str) or len(query) > 512:
            raise RequestError('invalid', '搜索词应为最多 512 字符的文本')
        needle = query.strip().casefold()
        if not needle:
            return {'entries': [], 'truncated': False}
        norm_root = normalize_remote_root(self._ssh_cfg(host).get('root'))
        # Untrusted query never touches the remote shell: find enumerates under root
        # and filtering runs safely in Python on the gateway.
        q_root = shlex.quote(norm_root)
        script = (
            f'find {q_root} -maxdepth 12 '
            r'\( -name .git -o -name .ssh -o -name .venv -o -name .gnupg -o -name .aws '
            r'-o -name .docker -o -name .kube -o -name .config -o -name .runtime \) -prune '
            r'-o \( -type f -o -type d \) -printf "%y\t%P\n" 2>/dev/null | head -n 5000'
            '\n'
        )
        try:
            rc, stdout, stderr = await self._run_ssh(
                host, ['sh', '-s'], stdin_data=script.encode('utf-8'), timeout=8.0
            )
        except asyncio.TimeoutError:
            return {'entries': [], 'truncated': True}
        if rc != 0 and not stdout:
            self._raise_sftp_error(stderr, '远端搜索失败')

        matches = []
        truncated = False
        lines = stdout.decode('utf-8', 'replace').splitlines()
        if len(lines) >= 5000:
            truncated = True
        for line in lines:
            if '\t' not in line:
                continue
            kind_ch, rel = line.split('\t', 1)
            if not rel:
                continue
            segs = [s for s in rel.split('/') if s]
            if not segs or any(s in ('.', '..') or not public_name(s) for s in segs):
                continue
            display = '/' + '/'.join(segs)
            if needle in display.casefold():
                matches.append({'path': display, 'type': 'dir' if kind_ch == 'd' else 'file'})
                if len(matches) >= 120:
                    truncated = True
                    break
        matches.sort(key=lambda item: item['path'].casefold())
        return {'entries': matches, 'truncated': truncated}

    async def download_file(self, host, rel_path: str):
        """Fetch a remote regular file via SFTP into a private temp file for HTTP streaming.

        Returns ``(filename, size, file_obj)``. Closing ``file_obj`` deletes the temp file.
        """
        root = self._ssh_cfg(host).get('root')
        display, remote_abs = normalize_remote_path(root, rel_path)
        if display == '/':
            raise RequestError('invalid', '请选择要下载的文件')
        meta = await self._sftp_stat(host, remote_abs)
        if meta is None:
            raise RequestError('not_found', '远端文件不存在')
        if meta['type'] != 'file':
            raise RequestError('restricted', '只允许下载普通文件')

        tmp_fd, tmp_name = tempfile.mkstemp(prefix='fielddeck-sftp-dl-')
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        try:
            rc, _stdout, stderr = await self._run_sftp(
                host,
                [f'get {sftp_quote(remote_abs)} {sftp_quote(str(tmp_path))}'],
                timeout=120.0,
            )
            if rc != 0:
                self._raise_sftp_error(stderr, '下载远端文件失败')
            size = tmp_path.stat().st_size
            return posixpath.basename(display), size, _TempDownloadFile(tmp_path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise

    async def upload_file(
        self,
        host,
        rel_dir: str,
        filename: str,
        reader,
        max_bytes: int,
        *,
        overwrite: bool = True,
    ) -> dict:
        """Stream bytes into a bounded local temp file and atomically upload via SFTP put+rename."""
        root = self._ssh_cfg(host).get('root')
        dir_display, remote_dir = normalize_remote_path(root, rel_dir or '/')
        clean_name = _validate_filename(filename)
        display_target = (dir_display.rstrip('/') + '/' + clean_name)
        _, remote_target = normalize_remote_path(root, display_target)

        if not overwrite:
            existing = await self._sftp_stat(host, remote_target)
            if existing is not None:
                raise RequestError('exists', '目标文件已存在')

        tmp_fd, tmp_name = tempfile.mkstemp(prefix='fielddeck-sftp-ul-')
        tmp_path = Path(tmp_name)
        total = 0
        try:
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, 0o600)
            with os.fdopen(tmp_fd, 'wb') as fh:
                if isinstance(reader, (bytes, bytearray, memoryview)):
                    chunk = bytes(reader)
                    if len(chunk) > max_bytes:
                        raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
                    fh.write(chunk)
                    total = len(chunk)
                elif hasattr(reader, 'iter_chunked'):
                    async for chunk in reader.iter_chunked(65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
                        await asyncio.to_thread(fh.write, chunk)
                elif hasattr(reader, 'read'):
                    while True:
                        maybe = reader.read(65536)
                        chunk = await maybe if asyncio.iscoroutine(maybe) else maybe
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
                        await asyncio.to_thread(fh.write, chunk)
                else:
                    async for chunk in reader:
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise RequestError('size', f'上传文件超过上限 ({max_bytes} 字节)')
                        await asyncio.to_thread(fh.write, chunk)

            remote_tmp = posixpath.join(remote_dir, '.fielddeck-upload-' + secrets.token_hex(16))
            rc, _stdout, stderr = await self._run_sftp(
                host,
                [
                    f'put {sftp_quote(str(tmp_path))} {sftp_quote(remote_tmp)}',
                    f'rename {sftp_quote(remote_tmp)} {sftp_quote(remote_target)}',
                ],
                timeout=120.0,
            )
            if rc != 0:
                with contextlib.suppress(Exception):
                    await self._run_sftp(host, [f'-rm {sftp_quote(remote_tmp)}'], timeout=5.0)
                self._raise_sftp_error(stderr, '上传远端文件失败')
        finally:
            with contextlib.suppress(OSError):
                tmp_path.unlink()

        return {'path': display_target, 'size': total}

    # ---- Operation dispatch ----

    async def invoke(self, peer, host, operation, req: dict):
        op = req['op']
        if op == 'system.snapshot':
            return await self._system_snapshot(peer, host, req)
        if op == 'system.process':
            return await self._system_process(peer, host, req)
        if op in ('pty-open', 'pty-close', 'pty-input', 'pty-resize', 'tasks'):
            return await self._terminal_op(peer, host, req)
        if op == 'files':
            return await self._files_list(host, req.get('path', '/'))
        if op == 'read':
            return await self._files_read(peer, host, req.get('path', ''))
        if op == 'write':
            return await self._files_write(host, req.get('path', ''), req.get('version'), req.get('text'))
        if op == 'files.mkdir':
            return await self._files_mkdir(host, req.get('path', ''))
        if op == 'files.rename':
            return await self._files_rename(host, req.get('path', ''), req.get('newPath', ''))
        if op == 'files.copy':
            auto_rename = req.get('autoRename', False)
            if not isinstance(auto_rename, bool):
                raise RequestError('invalid', 'autoRename 参数无效')
            return await self._files_copy(
                host, req.get('path', ''), req.get('newPath', ''), auto_rename=auto_rename
            )
        if op == 'files.delete':
            return await self._files_delete(host, req.get('path', ''))
        if op == 'search':
            return await self._files_search(host, req.get('query', ''))
        raise RequestError('unsupported', f'SSH 传输暂不支持操作 {op}')
