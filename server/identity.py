"""Zero-dependency SQLite + scrypt identity and expiring sessions for Fielddeck."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

COOKIE = '__Host-fielddeck'
ROLES = ('viewer', 'operator', 'admin')

FIRST_TTL = 600
SHORT_TTL = 12 * 3600
REMEMBER_TTL = 7 * 86400

SCRYPT_N = 1 << 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_MAXMEM = 64 * 1024 * 1024

_USERNAME_RE = re.compile(r'[\w.@+-]{1,64}')
_SESSION_KEY_RE = re.compile(r'[A-Za-z0-9_-]{32,64}')
_DUMMY_SALT = b'fielddeck-dummy-salt-16b'

_COMMON_PASSWORDS = frozenset({
    '0000000000', '0123456789', '1111111111', '1234567890', '12345678901',
    '123456789012', '1q2w3e4r5t', '1qaz2wsx3edc', '9876543210', 'aaaaaaaaaa',
    'abc1234567', 'abcd123456', 'admin12345', 'admin123456', 'administrator',
    'changeme123', 'fielddeck1', 'fielddeck123', 'iloveyou123', 'letmein123',
    'letmein1234', 'passw0rd123', 'password123', 'password123!', 'password1234',
    'password12345', 'qwerty1234', 'qwerty12345', 'qwerty123456', 'qwertyuiop',
    'robot12345', 'welcome123', 'welcome1234',
})

_lock = threading.RLock()
_state_dir: Path | None = None
_db_path: Path | None = None


@dataclass(frozen=True)
class Identity:
    username: str
    role: str
    user_id: int
    expires: int
    first: bool


@dataclass(frozen=True)
class UserRecord:
    user_id: int
    username: str
    role: str
    is_active: bool
    first_login: bool
    created_at: int
    updated_at: int


def _require_db() -> Path:
    with _lock:
        if _db_path is None:
            raise RuntimeError('身份认证尚未初始化')
        return _db_path


@contextmanager
def _db(*, write: bool = False):
    db_path = _require_db()
    if write:
        _lock.acquire()
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=8.0, isolation_level=None)
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=8000')
        if write:
            conn.execute('BEGIN IMMEDIATE')
        yield conn
        if write:
            conn.execute('COMMIT')
    except Exception:
        if write and conn is not None and conn.in_transaction:
            try:
                conn.execute('ROLLBACK')
            except sqlite3.Error:
                pass
        raise
    finally:
        if conn is not None:
            conn.close()
        if write:
            _lock.release()


def _migrate_legacy_django(conn: sqlite3.Connection, tables: set[str]) -> None:
    """Import existing accounts from a 0.1.x Django identity.sqlite3 database."""
    groups_by_user: dict[int, set[str]] = {}
    if 'auth_group' in tables and 'auth_user_groups' in tables:
        for uid, group_name in conn.execute(
            'SELECT ug.user_id, g.name '
            'FROM auth_user_groups ug '
            'JOIN auth_group g ON g.id = ug.group_id'
        ):
            groups_by_user.setdefault(int(uid), set()).add(str(group_name))

    now = int(time.time())
    rows = conn.execute(
        'SELECT id, username, password, is_superuser, is_active FROM auth_user ORDER BY id'
    ).fetchall()
    for uid, username, password_hash, is_superuser, is_active in rows:
        if not username or not password_hash:
            continue
        names = groups_by_user.get(int(uid), set())
        if is_superuser:
            role = 'admin'
        elif 'fielddeck:operator' in names:
            role = 'operator'
        elif 'fielddeck:viewer' in names:
            role = 'viewer'
        else:
            continue
        first_login = 1 if 'fielddeck:first-login' in names else 0
        conn.execute(
            'INSERT OR IGNORE INTO users '
            '(id, username, password_hash, role, is_active, first_login, created_at, updated_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (int(uid), str(username), str(password_hash), role, int(bool(is_active)), first_login, now, now),
        )


def configure(directory: Path) -> None:
    global _state_dir, _db_path
    directory = Path(directory).expanduser().resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'posix' and directory.stat().st_mode & 0o077:
        raise PermissionError(f'请将认证目录权限设为 700，路径为 {directory}')
    db_path = directory / 'identity.sqlite3'
    with _lock:
        _state_dir = directory
        _db_path = db_path
        conn = sqlite3.connect(str(db_path), timeout=8.0, isolation_level=None)
        try:
            if os.name == 'posix':
                os.chmod(db_path, 0o600)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('PRAGMA busy_timeout=8000')
            conn.execute('BEGIN IMMEDIATE')
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            needs_migration = ('auth_user' in tables) and ('users' not in tables)
            conn.execute(
                'CREATE TABLE IF NOT EXISTS users ('
                'id INTEGER PRIMARY KEY AUTOINCREMENT, '
                'username TEXT UNIQUE NOT NULL, '
                'password_hash TEXT NOT NULL, '
                "role TEXT NOT NULL CHECK(role IN ('viewer', 'operator', 'admin')), "
                'is_active INTEGER NOT NULL DEFAULT 1, '
                'first_login INTEGER NOT NULL DEFAULT 0, '
                'created_at INTEGER NOT NULL, '
                'updated_at INTEGER NOT NULL'
                ')'
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS sessions ('
                'session_key TEXT PRIMARY KEY, '
                'user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, '
                'role TEXT NOT NULL, '
                'expires_at INTEGER NOT NULL, '
                'first_login INTEGER NOT NULL DEFAULT 0, '
                'remember INTEGER NOT NULL DEFAULT 0, '
                'created_at INTEGER NOT NULL'
                ')'
            )
            conn.execute('CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at)')
            if needs_migration:
                _migrate_legacy_django(conn, tables)
            conn.execute('DELETE FROM sessions WHERE expires_at <= ?', (int(time.time()),))
            conn.execute('COMMIT')
        except Exception:
            if conn.in_transaction:
                try:
                    conn.execute('ROLLBACK')
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode('utf-8'),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode('ascii')
    dk_b64 = base64.b64encode(dk).decode('ascii')
    return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${dk_b64}'


def verify_password(password: str, encoded: str) -> tuple[bool, bool]:
    """Return (matched, needs_rehash). Supports scrypt and legacy Django pbkdf2_sha256."""
    if not isinstance(password, str) or not isinstance(encoded, str):
        return False, False
    try:
        if encoded.startswith('scrypt$'):
            _, n_s, r_s, p_s, salt_b64, dk_b64 = encoded.split('$', 5)
            n, r, p = int(n_s), int(r_s), int(p_s)
            if n < 1024 or n > (1 << 20) or (n & (n - 1)) != 0 or not (1 <= r <= 32) or not (1 <= p <= 16):
                return False, False
            salt = base64.b64decode(salt_b64.encode('ascii'), validate=True)
            expected = base64.b64decode(dk_b64.encode('ascii'), validate=True)
            if not salt or not expected or len(expected) > 128:
                return False, False
            mem = max(SCRYPT_MAXMEM, min(256 * 1024 * 1024, 128 * r * n * 2))
            dk = hashlib.scrypt(
                password.encode('utf-8'),
                salt=salt,
                n=n,
                r=r,
                p=p,
                maxmem=mem,
                dklen=len(expected),
            )
            matched = hmac.compare_digest(dk, expected)
            needs_rehash = matched and (
                n != SCRYPT_N or r != SCRYPT_R or p != SCRYPT_P or len(expected) != SCRYPT_DKLEN
            )
            return matched, needs_rehash
        if encoded.startswith('pbkdf2_sha256$'):
            _, it_s, salt, dk_b64 = encoded.split('$', 3)
            iterations = int(it_s)
            if not (1 <= iterations <= 10_000_000) or not salt:
                return False, False
            expected = base64.b64decode(dk_b64.encode('ascii'), validate=True)
            if not expected or len(expected) > 128:
                return False, False
            dk = hashlib.pbkdf2_hmac(
                'sha256',
                password.encode('utf-8'),
                salt.encode('utf-8'),
                iterations,
                dklen=len(expected),
            )
            matched = hmac.compare_digest(dk, expected)
            return matched, matched
    except (ValueError, TypeError):
        return False, False
    return False, False


def _dummy_verify(password: str) -> None:
    hashlib.scrypt(
        password.encode('utf-8'),
        salt=_DUMMY_SALT,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_DKLEN,
    )


def validate(username: str | UserRecord | Identity, password: str) -> None:
    if not isinstance(password, str) or len(password) < 10 or len(password) > 512:
        raise ValueError('密码长度须为 10 至 512 个字符')
    if password.isdigit():
        raise ValueError('密码不能全为数字')
    if len(set(password)) == 1:
        raise ValueError('密码过于简单，请更换更复杂的密码')
    pw_low = password.lower()
    if pw_low in _COMMON_PASSWORDS:
        raise ValueError('密码过于常见，请更换更复杂的密码')
    raw_name = username.username if hasattr(username, 'username') else str(username or '')
    name_low = raw_name.strip().lower()
    if name_low:
        candidates = {name_low}
        candidates.update(part for part in re.split(r'[\W_]+', name_low) if len(part) >= 3)
        for token in candidates:
            if len(token) >= 3 and token in pw_low:
                raise ValueError('密码与用户名过于相似')
            matcher = SequenceMatcher(a=pw_low, b=token)
            if matcher.quick_ratio() >= 0.7 and matcher.ratio() >= 0.7:
                raise ValueError('密码与用户名过于相似')


def _row_to_user(row) -> UserRecord:
    return UserRecord(
        user_id=int(row[0]),
        username=str(row[1]),
        role=str(row[2]),
        is_active=bool(row[3]),
        first_login=bool(row[4]),
        created_at=int(row[5]),
        updated_at=int(row[6]),
    )


def _resolve_user(conn: sqlite3.Connection, target) -> UserRecord | None:
    if isinstance(target, (Identity, UserRecord)):
        row = conn.execute(
            'SELECT id, username, role, is_active, first_login, created_at, updated_at '
            'FROM users WHERE id = ?',
            (target.user_id,),
        ).fetchone()
    elif isinstance(target, int) and not isinstance(target, bool):
        row = conn.execute(
            'SELECT id, username, role, is_active, first_login, created_at, updated_at '
            'FROM users WHERE id = ?',
            (target,),
        ).fetchone()
    elif isinstance(target, str):
        row = conn.execute(
            'SELECT id, username, role, is_active, first_login, created_at, updated_at '
            'FROM users WHERE username = ?',
            (target,),
        ).fetchone()
    else:
        return None
    return _row_to_user(row) if row else None


def _ensure_another_active_admin(conn: sqlite3.Connection, user_id: int) -> None:
    other = conn.execute(
        "SELECT 1 FROM users WHERE id != ? AND role = 'admin' AND is_active = 1 LIMIT 1",
        (user_id,),
    ).fetchone()
    if not other:
        raise ValueError('至少保留一个可用管理员')


def _create_session(
    conn: sqlite3.Connection,
    user_id: int,
    role: str,
    first_login: bool,
    remember: bool,
) -> tuple[str, int, bool]:
    now = int(time.time())
    ttl = FIRST_TTL if first_login else (REMEMBER_TTL if remember else SHORT_TTL)
    expires_at = now + ttl
    key = secrets.token_urlsafe(24)
    conn.execute(
        'INSERT INTO sessions (session_key, user_id, role, expires_at, first_login, remember, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        (key, user_id, role, expires_at, int(first_login), int(bool(remember)), now),
    )
    return key, ttl, bool(first_login)


def _clear_initial_password(username: str) -> None:
    if username == 'admin' and _state_dir is not None:
        (_state_dir / 'initial-password').unlink(missing_ok=True)


def has_users() -> bool:
    with _db() as conn:
        return conn.execute('SELECT 1 FROM users LIMIT 1').fetchone() is not None


def list_users() -> list[UserRecord]:
    with _db() as conn:
        rows = conn.execute(
            'SELECT id, username, role, is_active, first_login, created_at, updated_at '
            'FROM users ORDER BY id'
        ).fetchall()
    return [_row_to_user(row) for row in rows]


def get_user(target) -> UserRecord | None:
    with _db() as conn:
        return _resolve_user(conn, target)


def create_user(name: str, password: str, role: str, *, initial: bool = False) -> UserRecord:
    if not isinstance(name, str) or not _USERNAME_RE.fullmatch(name):
        raise ValueError('用户名无效或已存在')
    if role not in ROLES:
        raise ValueError('无效角色')
    with _db() as conn:
        if conn.execute('SELECT 1 FROM users WHERE username = ?', (name,)).fetchone():
            raise ValueError('用户名无效或已存在')
    validate(name, password)
    pw_hash = hash_password(password)
    now = int(time.time())
    with _db(write=True) as conn:
        try:
            cursor = conn.execute(
                'INSERT INTO users (username, password_hash, role, is_active, first_login, created_at, updated_at) '
                'VALUES (?, ?, ?, 1, ?, ?, ?)',
                (name, pw_hash, role, int(bool(initial)), now, now),
            )
        except sqlite3.IntegrityError:
            raise ValueError('用户名无效或已存在') from None
        user_id = int(cursor.lastrowid)
    return UserRecord(
        user_id=user_id,
        username=name,
        role=role,
        is_active=True,
        first_login=bool(initial),
        created_at=now,
        updated_at=now,
    )


def sign_in(name: str, password: str, remember: bool = False) -> tuple[str, int, bool] | None:
    if not isinstance(name, str) or not isinstance(password, str) or not name or len(name) > 64 or len(password) > 512:
        return None
    with _db() as conn:
        row = conn.execute(
            'SELECT id, password_hash, role, is_active, first_login FROM users WHERE username = ?',
            (name,),
        ).fetchone()
    if not row or not row[3] or row[2] not in ROLES:
        _dummy_verify(password)
        return None
    user_id, password_hash = int(row[0]), str(row[1])
    matched, needs_rehash = verify_password(password, password_hash)
    if not matched:
        return None
    new_hash = hash_password(password) if needs_rehash else None
    now = int(time.time())
    with _db(write=True) as conn:
        fresh = conn.execute(
            'SELECT role, is_active, first_login FROM users WHERE id = ?',
            (user_id,),
        ).fetchone()
        if not fresh or not fresh[1] or fresh[0] not in ROLES:
            return None
        if new_hash is not None:
            conn.execute(
                'UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?',
                (new_hash, now, user_id),
            )
        return _create_session(conn, user_id, str(fresh[0]), bool(fresh[2]), bool(remember))


def lookup(key: str | None) -> Identity | None:
    if not isinstance(key, str) or not _SESSION_KEY_RE.fullmatch(key):
        return None
    with _db() as conn:
        row = conn.execute(
            'SELECT s.user_id, s.role, s.expires_at, s.first_login, u.username, u.role, u.is_active '
            'FROM sessions s '
            'JOIN users u ON u.id = s.user_id '
            'WHERE s.session_key = ?',
            (key,),
        ).fetchone()
    if not row:
        return None
    user_id, sess_role, expires_at, first_login, username, user_role, is_active = row
    if time.time() >= expires_at:
        with _db(write=True) as conn:
            conn.execute('DELETE FROM sessions WHERE session_key = ?', (key,))
        return None
    if not is_active or user_role not in ROLES or user_role != sess_role:
        return None
    return Identity(
        username=str(username),
        role=str(user_role),
        user_id=int(user_id),
        expires=int(expires_at),
        first=bool(first_login),
    )


def sign_out(key: str | None) -> None:
    if not isinstance(key, str) or not _SESSION_KEY_RE.fullmatch(key):
        return
    with _db(write=True) as conn:
        conn.execute('DELETE FROM sessions WHERE session_key = ?', (key,))


def change_password(key: str, old: str, new: str) -> tuple[str, int, bool]:
    if not isinstance(key, str) or not _SESSION_KEY_RE.fullmatch(key) or not isinstance(old, str):
        raise ValueError('当前密码不正确')
    with _db() as conn:
        row = conn.execute(
            'SELECT s.user_id, s.role, s.expires_at, s.remember, '
            'u.username, u.password_hash, u.role, u.is_active '
            'FROM sessions s '
            'JOIN users u ON u.id = s.user_id '
            'WHERE s.session_key = ?',
            (key,),
        ).fetchone()
    if not row:
        raise ValueError('当前密码不正确')
    user_id, sess_role, expires_at, remember, username, password_hash, user_role, is_active = row
    if not is_active or user_role not in ROLES or user_role != sess_role or time.time() >= expires_at:
        raise ValueError('当前密码不正确')
    matched, _ = verify_password(old, str(password_hash))
    if not matched:
        raise ValueError('当前密码不正确')
    if old == new:
        raise ValueError('新密码必须与原密码不同')
    validate(str(username), new)
    new_hash = hash_password(new)
    now = int(time.time())
    with _db(write=True) as conn:
        still = conn.execute(
            'SELECT u.role, u.is_active FROM sessions s '
            'JOIN users u ON u.id = s.user_id '
            'WHERE s.session_key = ? AND s.expires_at > ?',
            (key, now),
        ).fetchone()
        if not still or not still[1] or still[0] not in ROLES:
            raise ValueError('当前密码不正确')
        conn.execute(
            'UPDATE users SET password_hash = ?, first_login = 0, updated_at = ? WHERE id = ?',
            (new_hash, now, int(user_id)),
        )
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (int(user_id),))
        result = _create_session(conn, int(user_id), str(still[0]), False, bool(remember))
    _clear_initial_password(str(username))
    return result


def revoke(target) -> int:
    with _db(write=True) as conn:
        user = _resolve_user(conn, target)
        if not user:
            return 0
        cursor = conn.execute('DELETE FROM sessions WHERE user_id = ?', (user.user_id,))
        return cursor.rowcount


def set_role(target, role: str) -> UserRecord:
    if role not in ROLES:
        raise ValueError('无效角色')
    now = int(time.time())
    with _db(write=True) as conn:
        user = _resolve_user(conn, target)
        if not user:
            raise ValueError('账号不存在')
        if user.role == 'admin' and role != 'admin':
            _ensure_another_active_admin(conn, user.user_id)
        conn.execute(
            'UPDATE users SET role = ?, updated_at = ? WHERE id = ?',
            (role, now, user.user_id),
        )
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (user.user_id,))
        updated = _resolve_user(conn, user.user_id)
        assert updated is not None
        return updated


def set_password(target, new_password: str) -> UserRecord:
    with _db() as conn:
        user = _resolve_user(conn, target)
        if not user:
            raise ValueError('账号不存在')
    validate(user.username, new_password)
    pw_hash = hash_password(new_password)
    now = int(time.time())
    with _db(write=True) as conn:
        fresh = _resolve_user(conn, user.user_id)
        if not fresh:
            raise ValueError('账号不存在')
        conn.execute(
            'UPDATE users SET password_hash = ?, first_login = 0, updated_at = ? WHERE id = ?',
            (pw_hash, now, fresh.user_id),
        )
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (fresh.user_id,))
        updated = _resolve_user(conn, fresh.user_id)
        assert updated is not None
    _clear_initial_password(updated.username)
    return updated


def set_active(target, active: bool) -> UserRecord:
    now = int(time.time())
    with _db(write=True) as conn:
        user = _resolve_user(conn, target)
        if not user:
            raise ValueError('账号不存在')
        if not active and user.role == 'admin':
            _ensure_another_active_admin(conn, user.user_id)
        conn.execute(
            'UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?',
            (int(bool(active)), now, user.user_id),
        )
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (user.user_id,))
        updated = _resolve_user(conn, user.user_id)
        assert updated is not None
        return updated


def delete_user(target) -> None:
    with _db(write=True) as conn:
        user = _resolve_user(conn, target)
        if not user:
            raise ValueError('账号不存在')
        if user.role == 'admin':
            _ensure_another_active_admin(conn, user.user_id)
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (user.user_id,))
        conn.execute('DELETE FROM users WHERE id = ?', (user.user_id,))
        username = user.username
    _clear_initial_password(username)
