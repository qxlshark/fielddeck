"""Django identity and expiring DB-backed sessions for the aiohttp gateway."""
from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
import os
from pathlib import Path
import secrets
import time

from django.conf import settings

COOKIE = '__Host-fielddeck'
FIRST = 'fielddeck:first-login'
ROLES = ('viewer', 'operator', 'admin')


def configure(directory: Path):
    import django
    directory = directory.expanduser().resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'posix' and directory.stat().st_mode & 0o077:
        raise PermissionError(f'请将认证目录权限设为 700，路径为 {directory}')
    key = directory / 'secret'
    try:
        with open(key, 'x', encoding='ascii', opener=lambda p, f: os.open(p, f, 0o600)) as handle:
            handle.write(secrets.token_urlsafe(64))
    except FileExistsError:
        pass
    secret = key.read_text(encoding='ascii').strip()
    if len(secret) < 40:
        raise ValueError('无效的应用密钥')
    settings.configure(
        SECRET_KEY=secret, USE_TZ=True, TIME_ZONE='UTC', LANGUAGE_CODE='zh-hans',
        INSTALLED_APPS=['django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions'],
        DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': directory / 'identity.sqlite3',
                               'OPTIONS': {'timeout': 8}}},
        PASSWORD_HASHERS=['django.contrib.auth.hashers.PBKDF2PasswordHasher'],
        AUTH_PASSWORD_VALIDATORS=[
            {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 10}},
            {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
            {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
            {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
        ],
        SESSION_ENGINE='django.contrib.sessions.backends.db',
        SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict', SESSION_COOKIE_AGE=7*86400,
        FDECK_IDENTITY_DIR=directory,
    )
    django.setup()
    from django.core.management import call_command
    from django.contrib.sessions.backends.db import SessionStore
    call_command('migrate', verbosity=0, interactive=False)
    SessionStore.clear_expired()


@dataclass(frozen=True)
class Identity:
    username: str
    role: str
    user_id: int
    expires: int
    first: bool


def database(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        from django.db import close_old_connections
        close_old_connections()
        try:
            return fn(*args, **kwargs)
        finally:
            close_old_connections()
    return call


def role_of(user):
    if user.is_superuser:
        return 'admin'
    names = set(user.groups.values_list('name', flat=True))
    return next((r for r in ('operator', 'viewer') if 'fielddeck:' + r in names), None)


def session_request(key=None):
    from django.http import HttpRequest
    from django.contrib.sessions.backends.db import SessionStore
    request = HttpRequest()
    request.session = SessionStore(session_key=key)
    return request


def establish(request, user, remember):
    from django.contrib.auth import login
    role = role_of(user)
    if not role or not user.is_active:
        return None
    login(request, user)
    first = user.groups.filter(name=FIRST).exists()
    ttl = 600 if first else (settings.SESSION_COOKIE_AGE if remember else 12*3600)
    request.session['role'] = role
    request.session['deadline'] = int(time.time()) + ttl
    request.session['first'] = first
    request.session['remember'] = bool(remember)
    request.session.set_expiry(ttl)
    request.session.save()
    return request.session.session_key, ttl, first


@database
def sign_in(name, password, remember):
    from django.contrib.auth import authenticate
    user = authenticate(username=name, password=password)
    if user:
        return establish(session_request(), user, remember)
    return None


@database
def lookup(key):
    from django.contrib.auth import get_user
    if not key or len(key) != 32 or not key.isalnum():
        return None
    request = session_request(key)
    user = get_user(request)
    if not user.is_authenticated or not user.is_active:
        return None
    session = request.session
    role = role_of(user)
    expires = session.get('deadline', 0)
    if not role or role != session.get('role') or time.time() >= expires:
        return None
    return Identity(user.username, role, user.pk, expires, session.get('first', False))


@database
def sign_out(key):
    from django.contrib.auth import logout
    if key:
        request = session_request(key)
        logout(request)


def validate(user, password):
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError
    if not isinstance(password, str) or len(password) > 512:
        raise ValueError('密码长度须为 10 至 512 个字符')
    try:
        validate_password(password, user)
    except ValidationError as exc:
        raise ValueError(' '.join(exc.messages)) from None


@database
def change_password(key, old, new):
    from django.contrib.auth import get_user
    from django.db import transaction
    request = session_request(key)
    user = get_user(request)
    if not user.is_authenticated or not user.check_password(old):
        raise ValueError('当前密码不正确')
    if old == new:
        raise ValueError('新密码必须与原密码不同')
    validate(user, new)
    remember = request.session.get('remember', False)
    with transaction.atomic():
        user.set_password(new)
        user.save(update_fields=['password'])
        user.groups.remove(*user.groups.filter(name=FIRST))
        request.session.flush()
    if user.username == 'admin':
        (settings.FDECK_IDENTITY_DIR / 'initial-password').unlink(missing_ok=True)
    return establish(session_request(), user, remember)


def revoke(user):
    from django.contrib.sessions.models import Session
    from django.contrib.auth import SESSION_KEY
    for row in Session.objects.all().iterator():
        if row.get_decoded().get(SESSION_KEY) == str(user.pk):
            row.delete()


def set_role(user, role):
    from django.contrib.auth.models import Group
    if role not in ROLES:
        raise ValueError('无效角色')
    user.is_superuser = role == 'admin'
    user.save(update_fields=['is_superuser'])
    user.groups.remove(*user.groups.filter(name__in=['fielddeck:' + r for r in ROLES]))
    user.groups.add(Group.objects.get_or_create(name='fielddeck:'+role)[0])
    revoke(user)


def create_user(name, password, role, *, initial=False):
    import re
    from django.contrib.auth.models import Group, User
    from django.db import transaction
    if not re.fullmatch(r'[\w.@+-]{1,64}', name) or User.objects.filter(username=name).exists():
        raise ValueError('用户名无效或已存在')
    user = User(username=name)
    validate(user, password)
    with transaction.atomic():
        user.set_password(password)
        user.save()
        set_role(user, role)
        if initial:
            user.groups.add(Group.objects.get_or_create(name=FIRST)[0])
    return user
