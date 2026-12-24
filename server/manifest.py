"""Plugin manifest validation, external discovery and dependency resolution."""
from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys

PLUGIN_ID = re.compile(r'^[a-z][a-z0-9_]{0,30}$')
MODULE_NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$')
SCOPES = ('both', 'server', 'client')
SUPPORTED_API_VERSIONS = (1, 2)


@dataclass(frozen=True)
class PluginManifest:
    id: str
    version: str
    api_version: int = 2
    scope: str = 'both'
    title: str = ''
    description: str = ''
    requires: tuple[str, ...] = ()
    external_requirements: tuple[dict, ...] = ()
    server_entry: str | None = None
    client_dir: Path | None = None
    client_entry: str | None = None
    source_dir: Path = Path('.')


def _validate_rel_path(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field_name} must be a non-empty relative path')
    if '\x00' in value or '\\' in value or ':' in value or value.startswith('/'):
        raise ValueError(f'{field_name} must be a relative POSIX path: {value!r}')
    if Path(value).is_absolute():
        raise ValueError(f'{field_name} must not be absolute: {value!r}')
    posix = PurePosixPath(value)
    parts = [p for p in posix.parts if p != '.']
    if not parts or any(p == '..' for p in parts):
        raise ValueError(f'{field_name} must not escape plugin directory: {value!r}')
    return '/'.join(parts)


def _contained_path(base_dir: Path, rel_path: str, field_name: str, *, expect_dir: bool = False) -> Path:
    base = base_dir.resolve(strict=True)
    current = base
    for part in PurePosixPath(rel_path).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f'{field_name} must not traverse symlinks: {rel_path!r}')
    try:
        resolved = current.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f'{field_name} does not exist: {rel_path!r}') from exc
    if not resolved.is_relative_to(base):
        raise ValueError(f'{field_name} escapes plugin directory: {rel_path!r}')
    if expect_dir and not resolved.is_dir():
        raise ValueError(f'{field_name} must be a directory: {rel_path!r}')
    if not expect_dir and not resolved.is_file():
        raise ValueError(f'{field_name} must be a file: {rel_path!r}')
    return resolved


def _validate_external_requirement(item, index):
    if not isinstance(item, dict):
        raise ValueError(f'externalRequirements[{index}] must be an object')
    name = item.get('name')
    check = item.get('check')
    hint = item.get('hint')
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f'externalRequirements[{index}].name must be a non-empty string')
    if not isinstance(check, str) or ':' not in check:
        raise ValueError(f'externalRequirements[{index}].check must use bin:, module:, or file:')
    kind, target = check.split(':', 1)
    if kind == 'bin':
        if not target or '/' in target or '\\' in target or '\x00' in target:
            raise ValueError(f'externalRequirements[{index}].check has invalid binary name: {check!r}')
    elif kind == 'module':
        if not MODULE_NAME.fullmatch(target):
            raise ValueError(f'externalRequirements[{index}].check has invalid module name: {check!r}')
    elif kind == 'file':
        if not target.strip() or '\x00' in target:
            raise ValueError(f'externalRequirements[{index}].check has invalid file path: {check!r}')
    else:
        raise ValueError(f'externalRequirements[{index}].check has unsupported prefix {kind!r}')
    if not isinstance(hint, str) or not hint.strip():
        raise ValueError(f'externalRequirements[{index}].hint must be a non-empty string')
    req = {'name': name.strip(), 'check': check, 'hint': hint.strip()}
    if 'required' in item:
        if type(item['required']) is not bool:
            raise ValueError(f'externalRequirements[{index}].required must be a boolean')
        if item['required']:
            req['required'] = True
    return req


def parse_manifest(data, source_dir: Path, *, default_client_dir: Path | None = None) -> PluginManifest:
    if not isinstance(data, dict):
        raise ValueError('plugin.json must be a JSON object')
    source_dir = Path(source_dir).resolve(strict=True)

    plugin_id = data.get('id')
    if not isinstance(plugin_id, str) or not PLUGIN_ID.fullmatch(plugin_id):
        raise ValueError(f'Invalid plugin id: {plugin_id!r}')

    version = data.get('version')
    if not isinstance(version, str) or not version.strip() or len(version) > 64:
        raise ValueError(f'{plugin_id}: version must be a non-empty string')

    api_version = data.get('apiVersion', 2)
    if type(api_version) is not int or api_version not in SUPPORTED_API_VERSIONS:
        raise ValueError(f'{plugin_id}: unsupported apiVersion {api_version!r}')

    scope = data.get('scope', 'both')
    if scope not in SCOPES:
        raise ValueError(f'{plugin_id}: invalid scope {scope!r}; expected one of {SCOPES}')

    title = data.get('title', plugin_id)
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f'{plugin_id}: title must be a non-empty string')

    description = data.get('description', '')
    if not isinstance(description, str):
        raise ValueError(f'{plugin_id}: description must be a string')

    raw_requires = data.get('requires', [])
    if not isinstance(raw_requires, list):
        raise ValueError(f'{plugin_id}: requires must be a list of plugin IDs')
    requires = []
    seen_req = set()
    for dep in raw_requires:
        if not isinstance(dep, str) or not PLUGIN_ID.fullmatch(dep):
            raise ValueError(f'{plugin_id}: invalid dependency id {dep!r}')
        if dep == plugin_id:
            raise ValueError(f'{plugin_id}: plugin cannot require itself')
        if dep not in seen_req:
            seen_req.add(dep)
            requires.append(dep)

    raw_ext = data.get('externalRequirements', [])
    if not isinstance(raw_ext, list):
        raise ValueError(f'{plugin_id}: externalRequirements must be a list')
    external_requirements = tuple(_validate_external_requirement(item, i) for i, item in enumerate(raw_ext))

    server_entry = None
    if 'serverEntry' in data and data['serverEntry'] is not None:
        if scope == 'client':
            raise ValueError(f'{plugin_id}: client-only plugin must not declare serverEntry')
        server_entry = _validate_rel_path(data['serverEntry'], 'serverEntry')
        _contained_path(source_dir, server_entry, 'serverEntry')
    elif scope in ('both', 'server'):
        for candidate in ('server/__init__.py', '__init__.py', 'server.py'):
            if (source_dir / candidate).is_file():
                _contained_path(source_dir, candidate, 'serverEntry')
                server_entry = candidate
                break

    client_dir = None
    if 'clientDir' in data and data['clientDir'] is not None:
        if scope == 'server':
            raise ValueError(f'{plugin_id}: server-only plugin must not declare clientDir')
        rel_client_dir = _validate_rel_path(data['clientDir'], 'clientDir')
        client_dir = _contained_path(source_dir, rel_client_dir, 'clientDir', expect_dir=True)
    elif scope in ('both', 'client'):
        if default_client_dir is not None and Path(default_client_dir).is_dir():
            client_dir = Path(default_client_dir).resolve(strict=True)
        else:
            for candidate in ('web', 'client'):
                if (source_dir / candidate).is_dir():
                    client_dir = _contained_path(source_dir, candidate, 'clientDir', expect_dir=True)
                    break

    client_entry = None
    if 'clientEntry' in data and data['clientEntry'] is not None:
        if scope == 'server':
            raise ValueError(f'{plugin_id}: server-only plugin must not declare clientEntry')
        client_entry = _validate_rel_path(data['clientEntry'], 'clientEntry')
        if client_dir is None:
            client_dir = source_dir
        _contained_path(client_dir, client_entry, 'clientEntry')
    elif scope in ('both', 'client') and client_dir is not None:
        if (client_dir / 'index.js').is_file():
            _contained_path(client_dir, 'index.js', 'clientEntry')
            client_entry = 'index.js'

    return PluginManifest(
        id=plugin_id,
        version=version.strip(),
        api_version=api_version,
        scope=scope,
        title=title.strip(),
        description=description,
        requires=tuple(requires),
        external_requirements=external_requirements,
        server_entry=server_entry,
        client_dir=client_dir,
        client_entry=client_entry,
        source_dir=source_dir,
    )


def load_manifest(manifest_path: Path, *, default_client_dir: Path | None = None) -> PluginManifest:
    path = Path(manifest_path)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'Failed to read manifest {path}: {exc}') from exc
    return parse_manifest(data, path.parent, default_client_dir=default_client_dir)


def check_external_requirements(manifest: PluginManifest) -> list[dict]:
    """Check external binary/module/file requirements without installing anything."""
    missing = []
    for item in manifest.external_requirements:
        kind, target = item['check'].split(':', 1)
        present = False
        if kind == 'bin':
            present = shutil.which(target) is not None
        elif kind == 'module':
            if target in sys.modules:
                present = True
            else:
                try:
                    present = importlib.util.find_spec(target) is not None
                except (ImportError, ModuleNotFoundError, ValueError):
                    present = False
        elif kind == 'file':
            present = Path(target).exists()
        if not present:
            missing.append(dict(item))
    return missing


def parse_plugin_dirs(raw: str | None) -> tuple[Path, ...]:
    if not raw:
        return ()
    dirs = []
    for part in raw.split(os.pathsep):
        cleaned = part.strip()
        if cleaned:
            dirs.append(Path(cleaned))
    return tuple(dirs)


def _legacy_manifest(plugin_id: str, source_dir: Path, web_dir: Path | None) -> PluginManifest:
    client_dir = web_dir.resolve(strict=True) if web_dir and web_dir.is_dir() else None
    client_entry = 'index.js' if client_dir and (client_dir / 'index.js').is_file() else None
    return PluginManifest(
        id=plugin_id,
        version='0.0.0',
        api_version=1,
        scope='both' if client_entry else 'server',
        title=plugin_id,
        description='',
        requires=(),
        external_requirements=(),
        server_entry='__init__.py',
        client_dir=client_dir,
        client_entry=client_entry,
        source_dir=source_dir.resolve(strict=True),
    )


def discover_plugins(
    builtin_server_dir: Path,
    builtin_web_dir: Path,
    extra_dirs=(),
) -> dict[str, PluginManifest]:
    registry: dict[str, PluginManifest] = {}
    builtin_server = Path(builtin_server_dir)
    builtin_web = Path(builtin_web_dir)

    if builtin_server.is_dir():
        for child in sorted(builtin_server.iterdir(), key=lambda p: p.name):
            if not child.is_dir() or not PLUGIN_ID.fullmatch(child.name):
                continue
            web_dir = builtin_web / child.name
            manifest_file = child / 'plugin.json'
            if manifest_file.is_file():
                manifest = load_manifest(
                    manifest_file,
                    default_client_dir=web_dir if web_dir.is_dir() else None,
                )
                if manifest.id != child.name:
                    raise ValueError(f'Built-in plugin directory {child.name!r} does not match manifest id {manifest.id!r}')
                registry[manifest.id] = manifest
            elif (child / '__init__.py').is_file():
                registry[child.name] = _legacy_manifest(child.name, child, web_dir)

    for raw_dir in extra_dirs:
        base = Path(raw_dir)
        if not base.exists() or not base.is_dir():
            continue
        direct_manifest = base / 'plugin.json'
        candidates = [direct_manifest] if direct_manifest.is_file() else [
            child / 'plugin.json'
            for child in sorted(base.iterdir(), key=lambda p: p.name)
            if child.is_dir() and (child / 'plugin.json').is_file()
        ]
        for manifest_file in candidates:
            manifest = load_manifest(manifest_file)
            if manifest.id in registry:
                raise ValueError(f'Duplicate plugin id {manifest.id!r} in {manifest_file}')
            registry[manifest.id] = manifest

    return registry


def resolve_load_order(requested_ids, registry: dict[str, PluginManifest]) -> list[PluginManifest]:
    requested = list(dict.fromkeys(requested_ids))
    requested_set = set(requested)
    for plugin_id in requested:
        if plugin_id not in registry:
            raise ValueError(f'Unknown plugin {plugin_id!r}')

    order: list[PluginManifest] = []
    visited: set[str] = set()
    visiting: list[str] = []
    visiting_set: set[str] = set()

    def visit(plugin_id: str):
        if plugin_id in visited:
            return
        if plugin_id in visiting_set:
            cycle_start = visiting.index(plugin_id)
            cycle = ' -> '.join([*visiting[cycle_start:], plugin_id])
            raise ValueError(f'Plugin dependency cycle detected: {cycle}')
        manifest = registry[plugin_id]
        visiting.append(plugin_id)
        visiting_set.add(plugin_id)
        for dep in manifest.requires:
            if dep not in registry:
                raise ValueError(f'Plugin {plugin_id!r} requires missing plugin {dep!r}')
            if dep not in requested_set:
                raise ValueError(f'Plugin {plugin_id!r} requires plugin {dep!r}, which is not enabled')
            visit(dep)
        visiting.pop()
        visiting_set.remove(plugin_id)
        visited.add(plugin_id)
        order.append(manifest)

    for plugin_id in requested:
        visit(plugin_id)
    return order
