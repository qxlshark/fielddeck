"""Host-level custom theme discovery, validation, and safe asset resolution."""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re

LOG = logging.getLogger('fielddeck')

THEME_ID_RE = re.compile(r'^[a-z][a-z0-9_-]{0,47}$')
VALID_SCHEMES = frozenset({'dark', 'light'})
VALID_DENSITIES = frozenset({'compact', 'comfortable', 'spacious'})
MAX_CSS_BYTES = 512 * 1024
ALLOWED_ASSET_SUFFIXES = frozenset({
    '.css', '.png', '.jpg', '.jpeg', '.webp', '.svg', '.woff2', '.woff',
})


@dataclass(frozen=True)
class ThemeSpec:
    id: str
    title: str
    scheme: str
    description: str
    pair: str | None
    density: str | None
    css: str
    source_dir: Path

    def to_public(self) -> dict:
        item = {
            'id': self.id,
            'title': self.title,
            'scheme': self.scheme,
            'description': self.description,
            'cssUrl': f'/themes/{self.id}/{self.css}',
        }
        if self.pair:
            item['pair'] = self.pair
        if self.density:
            item['density'] = self.density
        return item


def parse_theme_dirs(raw: str | None) -> tuple[Path, ...]:
    if not raw:
        return ()
    dirs = []
    for part in raw.split(os.pathsep):
        cleaned = part.strip()
        if cleaned:
            dirs.append(Path(cleaned))
    return tuple(dirs)


def _validate_rel_path(value, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field_name} must be a non-empty relative path')
    if '\x00' in value or '\\' in value or ':' in value or value.startswith('/'):
        raise ValueError(f'{field_name} must be a relative POSIX path: {value!r}')
    if Path(value).is_absolute():
        raise ValueError(f'{field_name} must not be absolute: {value!r}')
    posix = PurePosixPath(value)
    parts = [p for p in posix.parts if p != '.']
    if not parts or any(p in ('', '..') for p in parts):
        raise ValueError(f'{field_name} must not escape theme directory: {value!r}')
    return '/'.join(parts)


def resolve_theme_asset(source_dir: Path, rel_path: str, *, require_css: bool = False) -> Path:
    norm = _validate_rel_path(rel_path, 'css' if require_css else 'asset')
    suffix = PurePosixPath(norm).suffix.lower()
    if require_css:
        if suffix != '.css':
            raise ValueError(f'css must have a .css suffix: {rel_path!r}')
    elif suffix not in ALLOWED_ASSET_SUFFIXES:
        raise PermissionError(f'Unsupported theme asset type: {rel_path!r}')

    base = Path(source_dir).resolve(strict=True)
    current = base
    for part in PurePosixPath(norm).parts:
        current = current / part
        if current.is_symlink():
            raise PermissionError(f'Theme asset must not traverse symlinks: {rel_path!r}')
    try:
        resolved = current.resolve(strict=True)
    except OSError as exc:
        raise FileNotFoundError(f'Theme asset not found: {rel_path!r}') from exc
    if not resolved.is_relative_to(base):
        raise PermissionError(f'Theme asset escapes theme directory: {rel_path!r}')
    if not resolved.is_file():
        raise FileNotFoundError(f'Theme asset is not a file: {rel_path!r}')
    if suffix == '.css' and resolved.stat().st_size > MAX_CSS_BYTES:
        raise ValueError(f'Theme CSS exceeds max size ({MAX_CSS_BYTES} bytes): {rel_path!r}')
    return resolved


def parse_theme(data, source_dir: Path) -> ThemeSpec:
    if not isinstance(data, dict):
        raise ValueError('theme.json must be a JSON object')
    resolved_dir = Path(source_dir).resolve(strict=True)

    theme_id = data.get('id')
    if not isinstance(theme_id, str) or not THEME_ID_RE.fullmatch(theme_id):
        raise ValueError(f'Invalid theme id: {theme_id!r}')

    title = data.get('title')
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 64:
        raise ValueError(f'{theme_id}: title must be a non-empty string (<= 64 chars)')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in title):
        raise ValueError(f'{theme_id}: title must not contain control characters')

    scheme = data.get('scheme')
    if not isinstance(scheme, str) or scheme not in VALID_SCHEMES:
        raise ValueError(f'{theme_id}: invalid scheme {scheme!r}; expected dark or light')

    description = data.get('description', '')
    if description is None:
        description = ''
    if not isinstance(description, str) or len(description) > 200:
        raise ValueError(f'{theme_id}: description must be a string (<= 200 chars)')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in description):
        raise ValueError(f'{theme_id}: description must not contain control characters')

    pair = data.get('pair')
    if pair is not None:
        if not isinstance(pair, str) or not THEME_ID_RE.fullmatch(pair):
            raise ValueError(f'{theme_id}: invalid pair id {pair!r}')
        if pair == theme_id:
            raise ValueError(f'{theme_id}: theme cannot pair with itself')

    density = data.get('density')
    if density is not None:
        if not isinstance(density, str) or density not in VALID_DENSITIES:
            raise ValueError(f'{theme_id}: invalid density {density!r}')

    raw_css = data.get('css')
    css_rel = _validate_rel_path(raw_css, 'css')
    try:
        resolve_theme_asset(resolved_dir, css_rel, require_css=True)
    except (FileNotFoundError, PermissionError) as exc:
        raise ValueError(f'{theme_id}: {exc}') from exc

    return ThemeSpec(
        id=theme_id,
        title=title.strip(),
        scheme=scheme,
        description=description.strip(),
        pair=pair,
        density=density,
        css=css_rel,
        source_dir=resolved_dir,
    )


def load_theme(manifest_path: Path) -> ThemeSpec:
    path = Path(manifest_path)
    if path.is_symlink():
        raise ValueError(f'theme.json must not be a symlink: {path}')
    try:
        raw = path.read_text(encoding='utf-8')
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f'Failed to read theme manifest {path}: {exc}') from exc
    return parse_theme(data, path.parent)


class ThemeRegistry:
    def __init__(self):
        self._themes: dict[str, ThemeSpec] = {}

    def clear(self) -> None:
        self._themes.clear()

    def discover(self, dirs=(), *, strict: bool = False) -> list[ThemeSpec]:
        self._themes.clear()
        loaded: list[ThemeSpec] = []
        seen_dirs: set[Path] = set()
        for raw_dir in dirs:
            if not raw_dir:
                continue
            base = Path(raw_dir)
            if not base.exists() or not base.is_dir():
                continue
            try:
                resolved_base = base.resolve(strict=True)
            except OSError:
                continue
            if resolved_base in seen_dirs:
                continue
            seen_dirs.add(resolved_base)

            direct = resolved_base / 'theme.json'
            if direct.is_file() or direct.is_symlink():
                candidates = [direct]
            else:
                candidates = []
                for child in sorted(resolved_base.iterdir(), key=lambda p: p.name):
                    if child.is_symlink() or not child.is_dir():
                        continue
                    manifest = child / 'theme.json'
                    if manifest.is_file() or manifest.is_symlink():
                        candidates.append(manifest)

            for manifest_file in candidates:
                try:
                    spec = load_theme(manifest_file)
                    if spec.id in self._themes:
                        raise ValueError(f'Duplicate theme id {spec.id!r} in {manifest_file}')
                except ValueError as exc:
                    if strict:
                        raise
                    LOG.warning('Skipping invalid host theme %s: %s', manifest_file, exc)
                    continue
                self._themes[spec.id] = spec
                loaded.append(spec)
        return loaded

    def get(self, theme_id: str) -> ThemeSpec | None:
        return self._themes.get(theme_id)

    def resolve_asset(self, theme_id: str, rel_path: str) -> Path:
        if not isinstance(theme_id, str) or not THEME_ID_RE.fullmatch(theme_id):
            raise PermissionError('Invalid theme id')
        spec = self._themes.get(theme_id)
        if spec is None:
            raise FileNotFoundError(f'Unknown theme: {theme_id}')
        return resolve_theme_asset(spec.source_dir, rel_path, require_css=False)

    def list_public(self) -> list[dict]:
        return [spec.to_public() for spec in self._themes.values()]
