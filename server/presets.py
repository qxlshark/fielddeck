"""Declarative config-driven canvas preset registry and strict validator."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import re

from hosts import HOST_ID_RE

PRESET_KEY_RE = re.compile(r'^[a-z][a-z0-9_-]{0,47}$')
ICON_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]{0,31}$')
PANE_TYPE_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$')

MAX_DEPTH = 20
MAX_LEAVES = 24
MAX_PARAMS_DEPTH = 12

PRESET_KEYS = frozenset({'key', 'title', 'icon', 'order', 'tree', 'floats'})
SPLIT_KEYS = frozenset({'axis', 'ratio', 'a', 'b', 'folded'})
LEAF_KEYS = frozenset({'type', 'params', 'hostId', 'folded'})
CONTAINER_KEYS = frozenset({'type', 'title', 'child', 'folded'})
FLOAT_KEYS = frozenset({'type', 'x', 'y', 'w', 'h', 'pinned', 'folded', 'params', 'hostId'})
FLOAT_CONTAINER_KEYS = frozenset({'type', 'title', 'child', 'x', 'y', 'w', 'h', 'pinned', 'folded'})


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_finite_number(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _validate_json_value(value, field_name: str, depth: int = 0):
    if depth > MAX_PARAMS_DEPTH:
        raise ValueError(f'{field_name} exceeds maximum nesting depth')
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f'{field_name} must not contain non-finite numbers')
        return value
    if isinstance(value, list):
        return [_validate_json_value(item, field_name, depth + 1) for item in value]
    if isinstance(value, dict):
        cleaned = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError(f'{field_name} keys must be strings')
            cleaned[k] = _validate_json_value(v, field_name, depth + 1)
        return cleaned
    raise ValueError(f'{field_name} contains non-JSON-serializable value')


def _validate_params(raw, field_name: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f'{field_name} must be an object')
    cleaned = _validate_json_value(raw, field_name, 0)
    # Final guard ensuring strict JSON compliance (no NaN/Infinity or custom types).
    json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
    return cleaned


def _validate_host_id(raw, field_name: str) -> str:
    if not isinstance(raw, str) or not HOST_ID_RE.fullmatch(raw):
        raise ValueError(f'Invalid {field_name}: {raw!r}')
    return raw


def _validate_container_title(raw, field_name: str) -> str | None:
    if not isinstance(raw, str) or _has_control_chars(raw):
        raise ValueError(f'Invalid {field_name}')
    cleaned = raw.strip()
    if len(cleaned) > 64:
        raise ValueError(f'{field_name} must be at most 64 characters')
    return cleaned or None


def _validate_tree(node, depth: int, leaf_counter: list[int]) -> dict:
    if depth > MAX_DEPTH:
        raise ValueError(f'Preset tree exceeds maximum depth ({MAX_DEPTH})')
    if not isinstance(node, dict):
        raise ValueError('Preset tree node must be an object')

    if 'axis' in node:
        unknown = set(node) - SPLIT_KEYS
        if unknown:
            raise ValueError(f'Unknown split node fields: {sorted(unknown)}')
        axis = node.get('axis')
        if axis not in ('x', 'y'):
            raise ValueError(f'Invalid split axis: {axis!r}')
        ratio = node.get('ratio')
        if not _is_finite_number(ratio) or not (0.06 <= float(ratio) <= 0.94):
            raise ValueError(f'Invalid split ratio: {ratio!r}')
        if 'a' not in node or 'b' not in node:
            raise ValueError('Split node requires both "a" and "b" children')
        cleaned = {
            'axis': axis,
            'ratio': float(ratio),
            'a': _validate_tree(node['a'], depth + 1, leaf_counter),
            'b': _validate_tree(node['b'], depth + 1, leaf_counter),
        }
        if 'folded' in node and node['folded'] is not None:
            if not isinstance(node['folded'], bool):
                raise ValueError('Split node folded must be a boolean')
            cleaned['folded'] = node['folded']
        return cleaned

    pane_type = node.get('type')
    if pane_type == 'container':
        unknown = set(node) - CONTAINER_KEYS
        if unknown:
            raise ValueError(f'Unknown container node fields: {sorted(unknown)}')
        leaf_counter[0] += 1
        if leaf_counter[0] > MAX_LEAVES:
            raise ValueError(f'Preset exceeds maximum leaf count ({MAX_LEAVES})')
        cleaned = {'type': 'container'}
        if 'title' in node and node['title'] is not None:
            title = _validate_container_title(node['title'], 'container.title')
            if title is not None:
                cleaned['title'] = title
        if 'folded' in node and node['folded'] is not None:
            if not isinstance(node['folded'], bool):
                raise ValueError('Container node folded must be a boolean')
            cleaned['folded'] = node['folded']
        raw_child = node.get('child', None)
        cleaned['child'] = _validate_tree(raw_child, depth + 1, leaf_counter) if raw_child is not None else None
        return cleaned

    unknown = set(node) - LEAF_KEYS
    if unknown:
        raise ValueError(f'Unknown leaf node fields: {sorted(unknown)}')
    if not isinstance(pane_type, str) or not PANE_TYPE_RE.fullmatch(pane_type):
        raise ValueError(f'Invalid leaf pane type: {pane_type!r}')
    leaf_counter[0] += 1
    if leaf_counter[0] > MAX_LEAVES:
        raise ValueError(f'Preset exceeds maximum leaf count ({MAX_LEAVES})')

    cleaned = {'type': pane_type}
    if 'hostId' in node and node['hostId'] is not None:
        cleaned['hostId'] = _validate_host_id(node['hostId'], 'leaf.hostId')
    if 'params' in node and node['params'] is not None:
        cleaned['params'] = _validate_params(node['params'], 'leaf.params')
    if 'folded' in node and node['folded'] is not None:
        if not isinstance(node['folded'], bool):
            raise ValueError('Leaf node folded must be a boolean')
        cleaned['folded'] = node['folded']
    return cleaned


def _validate_floats(raw, leaf_counter: list[int]) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError('Preset floats must be a list')
    result: list[dict] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f'Float entry #{idx} must be an object')
        pane_type = item.get('type')
        is_container = pane_type == 'container'
        allowed_keys = FLOAT_CONTAINER_KEYS if is_container else FLOAT_KEYS
        unknown = set(item) - allowed_keys
        if unknown:
            raise ValueError(f'Unknown float fields on entry #{idx}: {sorted(unknown)}')
        if not isinstance(pane_type, str) or not PANE_TYPE_RE.fullmatch(pane_type):
            raise ValueError(f'Invalid float pane type: {pane_type!r}')
        leaf_counter[0] += 1
        if leaf_counter[0] > MAX_LEAVES:
            raise ValueError(f'Preset exceeds maximum leaf count ({MAX_LEAVES})')

        coords = {}
        for coord in ('x', 'y', 'w', 'h'):
            val = item.get(coord)
            if not _is_finite_number(val):
                raise ValueError(f'Float entry #{idx} field {coord!r} must be a finite number')
            coords[coord] = val
        if float(coords['w']) < 120 or float(coords['h']) < 80:
            raise ValueError(f'Float entry #{idx} dimensions must be at least 120x80')

        cleaned = {'type': pane_type, **coords}
        for flag in ('pinned', 'folded'):
            if flag in item and item[flag] is not None:
                if not isinstance(item[flag], bool):
                    raise ValueError(f'Float entry #{idx} field {flag!r} must be a boolean')
                cleaned[flag] = item[flag]
        if is_container:
            if 'title' in item and item['title'] is not None:
                title = _validate_container_title(item['title'], f'floats[{idx}].title')
                if title is not None:
                    cleaned['title'] = title
            raw_child = item.get('child', None)
            cleaned['child'] = _validate_tree(raw_child, 1, leaf_counter) if raw_child is not None else None
        else:
            if 'hostId' in item and item['hostId'] is not None:
                cleaned['hostId'] = _validate_host_id(item['hostId'], f'floats[{idx}].hostId')
            if 'params' in item and item['params'] is not None:
                cleaned['params'] = _validate_params(item['params'], f'floats[{idx}].params')
        result.append(cleaned)
    return result


def validate_preset(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError('Preset entry must be an object')
    unknown = set(raw) - PRESET_KEYS
    if unknown:
        raise ValueError(f'Unknown preset fields: {sorted(unknown)}')

    key = raw.get('key')
    if not isinstance(key, str) or not PRESET_KEY_RE.fullmatch(key):
        raise ValueError(f'Invalid preset key: {key!r}')

    title = raw.get('title')
    if not isinstance(title, str) or _has_control_chars(title):
        raise ValueError(f'Invalid preset title for {key!r}')
    title = title.strip()
    if not title or len(title) > 64:
        raise ValueError(f'Preset title for {key!r} must be 1..64 characters')

    icon = raw.get('icon', 'overview')
    if not isinstance(icon, str) or not ICON_RE.fullmatch(icon):
        raise ValueError(f'Invalid preset icon for {key!r}: {icon!r}')

    order = raw.get('order', 50)
    if not _is_finite_number(order):
        raise ValueError(f'Invalid preset order for {key!r}: {order!r}')

    leaf_counter = [0]
    raw_tree = raw.get('tree', None)
    tree = _validate_tree(raw_tree, 0, leaf_counter) if raw_tree is not None else None

    raw_floats = raw.get('floats', [])
    floats = _validate_floats(raw_floats, leaf_counter) if raw_floats is not None else []

    if tree is None and not floats:
        raise ValueError(f'Preset {key!r} must specify a tree or at least one float')

    return {
        'key': key,
        'title': title,
        'icon': icon,
        'order': order,
        'tree': tree,
        'floats': floats,
    }


class PresetRegistry:
    """In-memory store of validated declarative canvas presets."""

    def __init__(self):
        self._presets: list[dict] = []

    def load_data(self, raw) -> list[dict]:
        if isinstance(raw, dict):
            if 'presets' not in raw or not isinstance(raw['presets'], list):
                raise ValueError('presets.json object must contain a "presets" list')
            unknown = set(raw) - {'presets'}
            if unknown:
                raise ValueError(f'Unknown top-level presets.json fields: {sorted(unknown)}')
            items = raw['presets']
        elif isinstance(raw, list):
            items = raw
        else:
            raise ValueError('presets.json must be a JSON list or an object with a "presets" list')

        parsed: list[dict] = []
        seen_keys: set[str] = set()
        for item in items:
            entry = validate_preset(item)
            if entry['key'] in seen_keys:
                raise ValueError(f'Duplicate preset key: {entry["key"]!r}')
            seen_keys.add(entry['key'])
            parsed.append(entry)

        parsed.sort(key=lambda item: float(item['order']))
        self._presets = parsed
        return self.list_public()

    def load_file(self, path: Path | str, *, optional: bool = True) -> list[dict]:
        file_path = Path(path)
        if not file_path.exists():
            if optional:
                self._presets = []
                return []
            raise FileNotFoundError(f'Presets file not found: {file_path}')
        raw = json.loads(file_path.read_text(encoding='utf8'))
        return self.load_data(raw)

    def list_public(self) -> list[dict]:
        return copy.deepcopy(self._presets)
