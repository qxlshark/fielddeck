"""Read-only, demand-driven host samples. All counters are differenced on the host."""
from __future__ import annotations

import math
import os
from pathlib import Path
import platform
import re
import socket
import time

import psutil


def read_text(path):
    try:
        return Path(path).read_bytes()[:16384].decode('utf8', 'replace').strip('\0 \n\t')
    except OSError:
        return ''


def number(path, scale=1):
    try:
        return int(read_text(path)) / scale
    except (ValueError, OverflowError):
        return None


def optional(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (psutil.Error, OSError, ValueError, NotImplementedError, RuntimeError):
        return None


def clean(value):
    # Linux process names and interface labels can contain non-UTF-8 bytes.
    return str(value or '').encode('utf8', 'replace').decode().replace('\0', '')[:192]


_gpu_probes = []
_host_probes = []


def register_gpu_probe(fn):
    """Register a hardware-specific GPU probe returning a dict or None."""
    if fn not in _gpu_probes:
        _gpu_probes.append(fn)
    return fn


def register_host_probe(fn):
    """Register a hardware-specific host probe returning extra fields or None."""
    if fn not in _host_probes:
        _host_probes.append(fn)
    return fn


def host_info():
    model = (read_text('/proc/device-tree/model') or read_text('/sys/class/dmi/id/product_name')
             or read_text('/sys/class/dmi/id/board_name'))
    cpu_info = read_text('/proc/cpuinfo')
    cpu = re.search(r'^(?:model name|Processor|Hardware)\s*:\s*(.+)$', cpu_info, re.M)
    compatible = read_text('/proc/device-tree/cpus/cpu@0/compatible').split('\0')[0]
    cpu_name = cpu[1].strip() if cpu else compatible.replace('arm,', 'Arm ')
    system = platform.system()
    os_release = optional(platform.freedesktop_os_release) if system == 'Linux' else None
    disk = Path.cwd().anchor
    volume = next((p for p in optional(psutil.disk_partitions) or [] if p.mountpoint == disk), None)
    info = dict(name=clean(socket.gethostname()), model=clean(model), arch=platform.machine(),
                processor=clean(cpu_name or platform.processor() or platform.machine()),
                physical=optional(psutil.cpu_count, logical=False), logical=psutil.cpu_count(),
                os=(os_release or {}).get('PRETTY_NAME') or system + ' ' + platform.release(),
                kernel=platform.release(),
                volume=clean(volume.device if volume else disk), fs=clean(volume.fstype if volume else ''))
    for probe in _host_probes:
        extra = optional(probe)
        if isinstance(extra, dict):
            info.update(extra)
    return info


def gpu_info():
    """Query registered GPU probes, then generic DRM and devfreq sysfs interfaces."""
    gpu = dict(name=None, percent=None, mhz=None)
    for probe in _gpu_probes:
        result = optional(probe)
        if isinstance(result, dict):
            for key in ('name', 'percent', 'mhz'):
                if gpu[key] is None and result.get(key) is not None:
                    gpu[key] = result[key]
            if gpu['percent'] is not None and gpu['mhz'] is not None:
                return gpu
    if gpu['percent'] is None:
        for path in sorted(Path('/sys/class/drm').glob('card*/device/gpu_busy_percent')):
            value = number(path)
            if value is not None and 0 <= value <= 100:
                gpu.update(name=gpu['name'] or clean(path.parents[1].name), percent=value)
                break
    if gpu['percent'] is None:
        for path in sorted(Path('/sys/class/devfreq').glob('*gpu*/device/load')):
            value = number(path, 10)
            if value is not None and 0 <= value <= 100:
                gpu.update(name=gpu['name'] or clean(path.parents[1].name), percent=value)
                break
    if gpu['mhz'] is None:
        for path in sorted(Path('/sys/class/devfreq').glob('*gpu*/cur_freq')):
            freq = number(path, 1_000_000)
            if freq is not None and freq > 0:
                gpu['mhz'] = round(freq)
                break
    return gpu


def temperatures():
    readings, seen = [], set()
    for zone in sorted(Path('/sys/class/thermal').glob('thermal_zone*')):
        celsius = number(zone / 'temp', 1000)
        if celsius is None or not 0 < celsius < 150:
            continue
        label = clean((read_text(zone / 'type') or zone.name).removesuffix('-thermal'))
        val = round(celsius, 1)
        if (label, val) not in seen:
            seen.add((label, val))
            readings.append(dict(name=label, celsius=val))
    if hasattr(psutil, 'sensors_temperatures'):
        for source, rows in (optional(psutil.sensors_temperatures) or {}).items():
            for row in rows:
                if row.current is not None and 0 < row.current < 150:
                    base = f'{source}:{row.label}' if row.label and row.label.lower() != source.lower() else (row.label or source)
                    label = clean(base)
                    val = round(row.current, 1)
                    if (label, val) not in seen and (clean(source), val) not in seen:
                        seen.add((label, val))
                        readings.append(dict(name=label, celsius=val))
    return readings[:24]


def cpu_counters(row):
    # guest/guest_nice are already included in Linux user/nice. Windows interrupt
    # and dpc are included in system.
    idle = row.idle + getattr(row, 'iowait', 0)
    busy = sum(getattr(row, field, 0) for field in
               ('user', 'system', 'nice', 'irq', 'softirq', 'steal'))
    return busy + idle, busy


def cpu_delta(previous, current):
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


def rate(old, new, seconds):
    return round((new - old) / seconds) if old is not None and new >= old and seconds > 0 else None


def network_stats(previous, seconds):
    rows = []
    counters = optional(psutil.net_io_counters, pernic=True, nowrap=False) or {}
    stats = optional(psutil.net_if_stats) or {}
    for name, current in counters.items():
        old, meta = previous.get(name), stats.get(name)
        flags = (getattr(meta, 'flags', '') or '').split(',')
        loop = name == 'lo' or name.lower().startswith('loopback') or 'loopback' in flags
        rows.append(dict(name=clean(name), loop=loop, up=meta.isup if meta else None,
                         speed=meta.speed if meta and meta.speed > 0 else None,
                         rx=current.bytes_recv, tx=current.bytes_sent,
                         inbound=rate(getattr(old, 'bytes_recv', None), current.bytes_recv, seconds),
                         outbound=rate(getattr(old, 'bytes_sent', None), current.bytes_sent, seconds),
                         errors=current.errin + current.errout, drops=current.dropin + current.dropout))
    rows.sort(key=lambda row: (row['loop'], not row['up'], row['name']))
    return rows[:128], counters


def process_rows(previous, seconds):
    counters, rows = {}, []
    attrs = ['pid', 'name', 'status', 'cpu_times', 'memory_info', 'create_time', 'num_threads']
    for proc in psutil.process_iter(attrs=attrs):
        info = proc.info
        pid, created = info['pid'], info['create_time']
        cpu, memory = info['cpu_times'], info['memory_info']
        percent = None
        if cpu is not None and created is not None:
            key = (pid, created)
            counters[key] = cpu.user + cpu.system
            before = previous.get(key)
            if before is not None and counters[key] >= before and seconds > 0:
                percent = round((counters[key] - before) * 100 / seconds, 1)
        rows.append(dict(pid=pid, created=created, name=clean(info['name']), status=info['status'],
                         cpu=percent, rss=memory.rss if memory else None, threads=info['num_threads']))
    rows.sort(key=lambda p: (-(p['cpu'] or 0), -(p['rss'] or 0), p['pid']))
    return dict(processes=rows[:2048], processCount=len(rows)), counters


def endpoint(address):
    if not address:
        return ''
    return f'[{address.ip}]:{address.port}' if ':' in address.ip else f'{address.ip}:{address.port}'


def connection_rows():
    items = optional(psutil.net_connections, kind='inet')
    rows = []
    for conn in items or ():
        rows.append(dict(pid=conn.pid, local=endpoint(conn.laddr), remote=endpoint(conn.raddr),
                         protocol='TCP' if conn.type == socket.SOCK_STREAM else 'UDP', status=conn.status))
    rows.sort(key=lambda c: (not c['remote'], c['local'], c['remote']))
    addresses = {clean(key): [clean(a.address) for a in values if a.family in (socket.AF_INET, socket.AF_INET6)]
                 for key, values in (optional(psutil.net_if_addrs) or {}).items()}
    return dict(connections=rows[:1024] if items is not None else None, connectionCount=len(rows),
                addresses=addresses)


class Sampler:
    """Cache each group independently. A viewer can never receive a cached admin group."""
    def __init__(self):
        self.host = host_info()
        self.cores, self.net, self.process = None, {}, {}
        self.cache, self.stamps = {}, {}

    def basic(self, seconds):
        self.cores, before = [cpu_counters(row) for row in psutil.cpu_times(percpu=True)], self.cores
        percent, cores = cpu_delta(before, self.cores)
        freq = optional(psutil.cpu_freq)
        memory = psutil.virtual_memory()
        swap = optional(psutil.swap_memory)
        disk = optional(psutil.disk_usage, Path.cwd().anchor)
        network, self.net = network_stats(self.net, seconds)
        return dict(host=self.host, timestamp=round(time.time() * 1000),
                    uptime=max(0, int(time.time() - psutil.boot_time())),
                    load=list(map(lambda n: round(n, 2), os.getloadavg())) if hasattr(os, 'getloadavg') else None,
                    cpu=dict(percent=percent, cores=cores, mhz=round(freq.current)
                             if freq and math.isfinite(freq.current) and freq.current > 0 else None),
                    memory=dict(total=memory.total, available=memory.available,
                                used=memory.total - memory.available, percent=memory.percent),
                    swap=dict(total=swap.total, used=swap.used, percent=swap.percent) if swap else None,
                    disk=dict(total=disk.total, free=disk.free, used=disk.used,
                              percent=disk.percent) if disk else None,
                    temperatures=temperatures(), gpu=gpu_info(), network=network)

    def sample(self, processes=False, connections=False):
        now = time.monotonic()
        for key, wanted, ttl in [('base', True, .7), ('processes', processes, .8),
                                 ('connections', connections, 2)]:
            if not wanted:
                continue
            elapsed = now - self.stamps.get(key, now)
            if key in self.cache and elapsed < ttl:
                continue
            if elapsed > 8:
                if key == 'base':
                    self.cores, self.net = None, {}
                elif key == 'processes':
                    self.process = {}
            if key == 'base':
                self.cache[key] = self.basic(elapsed)
            elif key == 'processes':
                self.cache[key], self.process = process_rows(self.process, elapsed)
            else:
                self.cache[key] = connection_rows()
            self.stamps[key] = now
        result = self.cache['base'].copy()
        if processes:
            result.update(self.cache['processes'])
        if connections:
            result.update(self.cache['connections'])
        return result
