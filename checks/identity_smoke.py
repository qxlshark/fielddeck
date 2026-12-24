"""Unit and integration smoke tests for stdlib SQLite + scrypt identity & accounts CLI."""
import base64
import contextlib
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
import identity


def django_pbkdf2_hash(password: str, iterations: int = 120000) -> str:
    salt = secrets.token_hex(11)
    dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('utf-8'), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${base64.b64encode(dk).decode('ascii')}"


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / 'identity'
        identity.configure(self.state)

    def _query(self, sql, params=()):
        with contextlib.closing(sqlite3.connect(self.state / 'identity.sqlite3')) as conn:
            return conn.execute(sql, params).fetchall()

    def _exec(self, sql, params=()):
        with contextlib.closing(sqlite3.connect(self.state / 'identity.sqlite3')) as conn:
            conn.execute(sql, params)
            conn.commit()

    def test_password_validation(self):
        for bad in (
            '', 'short1234', 'x' * 513, 12345678901,
            '1234567890', '987654321098',
            'zzzzzzzzzz', 'password123', 'qwertyuiop', 'admin12345',
            'my_alice_pass!', 'alicesmith1',
        ):
            with self.assertRaises(ValueError, msg=f'should reject {bad!r}'):
                identity.validate('alice.smith', bad)
        identity.validate('alice.smith', 'K9!vQ2#mL8@pR4xZ')

    def test_lifecycle_sessions_and_initial_password_cleanup(self):
        initial_pw = secrets.token_urlsafe(24)
        initial_file = self.state / 'initial-password'
        initial_file.write_text(initial_pw + '\n', encoding='ascii')

        admin = identity.create_user('admin', initial_pw, 'admin', initial=True)
        self.assertEqual(admin.username, 'admin')
        self.assertEqual(admin.role, 'admin')
        self.assertTrue(admin.first_login)

        # Duplicate / invalid usernames and roles
        with self.assertRaises(ValueError):
            identity.create_user('admin', secrets.token_urlsafe(20), 'admin')
        with self.assertRaises(ValueError):
            identity.create_user('bad user!', secrets.token_urlsafe(20), 'viewer')
        with self.assertRaises(ValueError):
            identity.create_user('bob', secrets.token_urlsafe(20), 'superuser')

        # Stored hash is scrypt
        stored_hash = self._query("SELECT password_hash FROM users WHERE username = 'admin'")[0][0]
        self.assertTrue(stored_hash.startswith('scrypt$16384$8$1$'))

        # First-login session TTL is 600s
        key1, ttl1, first1 = identity.sign_in('admin', initial_pw, remember=True)
        self.assertEqual(ttl1, 600)
        self.assertTrue(first1)
        ident = identity.lookup(key1)
        self.assertIsNotNone(ident)
        self.assertEqual(ident.username, 'admin')
        self.assertEqual(ident.role, 'admin')
        self.assertTrue(ident.first)

        # Second session exists too, so we verify change_password revokes ALL prior sessions
        key_other, _, _ = identity.sign_in('admin', initial_pw, remember=False)
        self.assertIsNotNone(identity.lookup(key_other))

        # Reject wrong old password, identical new password, weak new password
        with self.assertRaises(ValueError):
            identity.change_password(key1, 'wrong-password-1234', 'N8!kP3#rT9@wZ2qX')
        with self.assertRaises(ValueError):
            identity.change_password(key1, initial_pw, initial_pw)
        with self.assertRaises(ValueError):
            identity.change_password(key1, initial_pw, '1234567890')

        # Change password -> deletes initial-password, revokes old sessions, preserves remember=True (7d)
        new_pw = secrets.token_urlsafe(24)
        key2, ttl2, first2 = identity.change_password(key1, initial_pw, new_pw)
        self.assertEqual(ttl2, 7 * 86400)
        self.assertFalse(first2)
        self.assertFalse(initial_file.exists())
        self.assertIsNone(identity.lookup(key1))
        self.assertIsNone(identity.lookup(key_other))
        ident2 = identity.lookup(key2)
        self.assertIsNotNone(ident2)
        self.assertFalse(ident2.first)

        # Short session (12h) and sign_out
        key3, ttl3, first3 = identity.sign_in('admin', new_pw, remember=False)
        self.assertEqual(ttl3, 12 * 3600)
        self.assertFalse(first3)
        identity.sign_out(key3)
        self.assertIsNone(identity.lookup(key3))
        self.assertIsNotNone(identity.lookup(key2))

        # Invalid session key shapes are rejected cleanly
        for bad_key in (None, '', 'short', '!' * 32, 'a' * 65):
            self.assertIsNone(identity.lookup(bad_key))

    def test_constant_time_nonexistent_user_dummy_verify(self):
        with patch.object(identity, '_dummy_verify', wraps=identity._dummy_verify) as spy:
            self.assertIsNone(identity.sign_in('no-such-user', 'SomeStrongPass!234', False))
            self.assertEqual(spy.call_count, 1)

    def test_roles_revocation_disable_delete_and_last_admin(self):
        pw = secrets.token_urlsafe(22)
        a1 = identity.create_user('admin1', pw, 'admin')
        op = identity.create_user('op1', pw, 'operator')

        # Cannot demote, disable, or delete the only active admin
        with self.assertRaises(ValueError):
            identity.set_role(a1, 'operator')
        with self.assertRaises(ValueError):
            identity.set_active(a1, False)
        with self.assertRaises(ValueError):
            identity.delete_user(a1)

        # Active session revoked on role change, disable, and password reset
        op_key, _, _ = identity.sign_in('op1', pw, False)
        self.assertIsNotNone(identity.lookup(op_key))
        identity.set_role('op1', 'admin')
        self.assertIsNone(identity.lookup(op_key))
        self.assertEqual(identity.get_user('op1').role, 'admin')

        # Now admin1 can be disabled, demoted, or deleted because op1 is an active admin
        a1_key, _, _ = identity.sign_in('admin1', pw, False)
        identity.set_active('admin1', False)
        self.assertIsNone(identity.lookup(a1_key))
        self.assertIsNone(identity.sign_in('admin1', pw, False))

        # While admin1 is disabled, op1 is the ONLY active admin and stays protected
        with self.assertRaises(ValueError):
            identity.set_active('op1', False)

        # Re-enable admin1, verify revoke & delete
        identity.set_active('admin1', True)
        a1_key2, _, _ = identity.sign_in('admin1', pw, False)
        self.assertEqual(identity.revoke(a1.user_id), 1)
        self.assertIsNone(identity.lookup(a1_key2))

        pw2 = secrets.token_urlsafe(22)
        identity.set_password('admin1', pw2)
        self.assertIsNone(identity.sign_in('admin1', pw, False))
        self.assertIsNotNone(identity.sign_in('admin1', pw2, False))

        identity.delete_user('admin1')
        self.assertIsNone(identity.get_user('admin1'))
        self.assertEqual([u.username for u in identity.list_users()], ['op1'])

    def test_session_expiry_and_startup_cleanup(self):
        pw = secrets.token_urlsafe(22)
        identity.create_user('viewer1', pw, 'viewer')
        k1, _, _ = identity.sign_in('viewer1', pw, False)
        k2, _, _ = identity.sign_in('viewer1', pw, False)

        # Expire k1 and check lookup deletes it
        self._exec('UPDATE sessions SET expires_at = 1 WHERE session_key = ?', (k1,))
        self.assertIsNone(identity.lookup(k1))
        self.assertEqual(self._query('SELECT session_key FROM sessions WHERE session_key = ?', (k1,)), [])

        # Expire k2 and check configure() cleans it up
        self._exec('UPDATE sessions SET expires_at = 1 WHERE session_key = ?', (k2,))
        identity.configure(self.state)
        self.assertEqual(self._query('SELECT session_key FROM sessions'), [])

    def test_legacy_django_migration_and_rehash(self):
        legacy_dir = Path(self.temp.name) / 'legacy_django'
        legacy_dir.mkdir(mode=0o700)
        db_path = legacy_dir / 'identity.sqlite3'

        admin_pw = 'LegacyAdmin!Pass99'
        op_pw = 'LegacyOper!Pass88'
        viewer_pw = 'LegacyView!Pass77'

        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            conn.executescript(
                '''
                CREATE TABLE auth_user (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    password TEXT NOT NULL,
                    last_login TEXT,
                    is_superuser INTEGER NOT NULL,
                    username TEXT NOT NULL UNIQUE,
                    first_name TEXT NOT NULL,
                    last_name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    is_staff INTEGER NOT NULL,
                    is_active INTEGER NOT NULL,
                    date_joined TEXT NOT NULL
                );
                CREATE TABLE auth_group (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE
                );
                CREATE TABLE auth_user_groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    group_id INTEGER NOT NULL
                );
                '''
            )
            conn.executemany(
                'INSERT INTO auth_group (id, name) VALUES (?, ?)',
                [
                    (1, 'fielddeck:admin'),
                    (2, 'fielddeck:operator'),
                    (3, 'fielddeck:viewer'),
                    (4, 'fielddeck:first-login'),
                ],
            )
            conn.executemany(
                'INSERT INTO auth_user '
                '(id, password, last_login, is_superuser, username, first_name, last_name, email, is_staff, is_active, date_joined) '
                'VALUES (?, ?, NULL, ?, ?, "", "", "", 0, ?, "2026-12-01 00:00:00")',
                [
                    (1, django_pbkdf2_hash(admin_pw), 1, 'admin', 1),
                    (2, django_pbkdf2_hash(op_pw), 0, 'ops', 1),
                    (3, django_pbkdf2_hash(viewer_pw), 0, 'view', 1),
                    (4, django_pbkdf2_hash(op_pw), 0, 'retired', 0),
                    (5, django_pbkdf2_hash(op_pw), 0, 'orphan', 1),
                ],
            )
            conn.executemany(
                'INSERT INTO auth_user_groups (user_id, group_id) VALUES (?, ?)',
                [
                    (1, 1),
                    (1, 4),
                    (2, 2),
                    (3, 3),
                    (4, 2),
                ],
            )
            conn.commit()

        identity.configure(legacy_dir)
        users = {u.username: u for u in identity.list_users()}
        self.assertEqual(set(users), {'admin', 'ops', 'view', 'retired'})
        self.assertEqual(users['admin'].role, 'admin')
        self.assertTrue(users['admin'].first_login)
        self.assertEqual(users['ops'].role, 'operator')
        self.assertFalse(users['ops'].first_login)
        self.assertEqual(users['view'].role, 'viewer')
        self.assertFalse(users['retired'].is_active)

        # Sign in with legacy Django PBKDF2 password -> succeeds and upgrades hash to scrypt
        op_key, op_ttl, op_first = identity.sign_in('ops', op_pw, remember=False)
        self.assertEqual(op_ttl, 12 * 3600)
        self.assertFalse(op_first)
        self.assertEqual(identity.lookup(op_key).role, 'operator')

        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            upgraded = conn.execute("SELECT password_hash FROM users WHERE username = 'ops'").fetchone()[0]
        self.assertTrue(upgraded.startswith('scrypt$'))

        # Second sign-in works with upgraded scrypt hash; wrong password fails
        self.assertIsNotNone(identity.sign_in('ops', op_pw, remember=True))
        self.assertIsNone(identity.sign_in('ops', 'WrongLegacyPass!12', remember=False))
        self.assertIsNone(identity.sign_in('retired', op_pw, remember=False))

        # Admin preserves first_login=True and can change password to scrypt
        adm_key, adm_ttl, adm_first = identity.sign_in('admin', admin_pw, remember=True)
        self.assertEqual(adm_ttl, 600)
        self.assertTrue(adm_first)
        new_adm_pw = secrets.token_urlsafe(24)
        adm_key2, adm_ttl2, adm_first2 = identity.change_password(adm_key, admin_pw, new_adm_pw)
        self.assertEqual(adm_ttl2, 7 * 86400)
        self.assertFalse(adm_first2)
        self.assertIsNotNone(identity.lookup(adm_key2))

        # Re-configuring is idempotent and does not re-import over migrated users
        identity.configure(legacy_dir)
        self.assertIsNotNone(identity.sign_in('admin', new_adm_pw, remember=False))
        self.assertIsNone(identity.sign_in('admin', admin_pw, remember=False))

    def test_accounts_cli(self):
        cli_state = Path(self.temp.name) / 'cli_identity'
        script = str(ROOT / 'server' / 'accounts.py')

        def run_cli(*args, stdin_text=None, check=True):
            return subprocess.run(
                [sys.executable, script, '--state', str(cli_state), *args],
                input=stdin_text,
                text=True,
                capture_output=True,
                check=check,
            )

        res = run_cli('init')
        self.assertIn('admin', res.stdout)
        self.assertTrue((cli_state / 'initial-password').exists())
        res2 = run_cli('init')
        self.assertIn('账号已初始化', res2.stdout)

        op_pw = secrets.token_urlsafe(22)
        run_cli('add', 'bob', '--role', 'operator', stdin_text=op_pw + '\n')
        listed = run_cli('list').stdout
        self.assertIn('admin admin active', listed)
        self.assertIn('bob operator active', listed)

        # Cannot disable last admin via CLI
        bad = run_cli('disable', 'admin', check=False)
        self.assertNotEqual(bad.returncode, 0)

        # Reset admin password removes initial-password
        new_admin_pw = secrets.token_urlsafe(22)
        run_cli('password', 'admin', stdin_text=new_admin_pw + '\n')
        self.assertFalse((cli_state / 'initial-password').exists())

        run_cli('role', 'bob', '--role', 'viewer')
        run_cli('revoke', 'bob')
        run_cli('disable', 'bob')
        self.assertIn('bob viewer disabled', run_cli('list').stdout)
        run_cli('enable', 'bob')
        self.assertIn('bob viewer active', run_cli('list').stdout)
        run_cli('delete', 'bob')
        self.assertNotIn('bob', run_cli('list').stdout)

    def test_posix_permissions_enforced(self):
        if os.name != 'posix':
            return
        loose = Path(self.temp.name) / 'loose_dir'
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        with self.assertRaises(PermissionError):
            identity.configure(loose)


if __name__ == '__main__':
    unittest.main()
