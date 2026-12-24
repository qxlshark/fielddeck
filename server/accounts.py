#!/usr/bin/env python3
"""Local administration. Passwords never travel through command-line arguments."""
import argparse
import getpass
import os
from pathlib import Path
import secrets
import sys

import identity


def password():
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip('\r\n')
    value = getpass.getpass('新密码：')
    if value != getpass.getpass('请再次输入：'):
        raise ValueError('两次密码不一致')
    return value


def default_state_dir():
    canonical = Path.home() / '.config/fielddeck/identity'
    legacy = Path.home() / '.config/robot-console/identity'
    if canonical.exists() or not legacy.exists():
        return canonical
    return legacy


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, default=default_state_dir())
    parser.add_argument('action', choices=('init', 'list', 'add', 'password', 'role', 'revoke', 'disable', 'enable', 'delete'))
    parser.add_argument('name', nargs='?')
    parser.add_argument('--role', choices=identity.ROLES)
    args = parser.parse_args()
    identity.configure(args.state)
    from django.contrib.auth.models import User
    from django.db import transaction
    if args.action == 'init':
        if User.objects.exists():
            print('账号已初始化')
            return
        credential = args.state / 'initial-password'
        value = secrets.token_urlsafe(24)
        with credential.open('x', encoding='ascii') as stream:
            stream.write(value+'\n')
        try:
            identity.create_user('admin', value, 'admin', initial=True)
        except Exception:
            credential.unlink(missing_ok=True)
            raise
        print('已创建 admin。初始密码仅保存在', credential)
        return
    if args.action == 'list':
        for user in User.objects.all():
            print(user.username, identity.role_of(user), 'active' if user.is_active else 'disabled')
        return
    if not args.name:
        parser.error('需要用户名')
    if args.action == 'add':
        identity.create_user(args.name, password(), args.role or 'viewer')
        return
    user = User.objects.filter(username=args.name).first()
    if not user:
        raise ValueError('账号不存在')
    if (args.action in ('disable','delete') or args.action=='role' and args.role!='admin') and user.is_superuser:
        if not User.objects.exclude(pk=user.pk).filter(is_superuser=True, is_active=True).exists():
            raise ValueError('至少保留一个可用管理员')
    new = password() if args.action == 'password' else None
    with transaction.atomic():
        if args.action == 'role':
            identity.set_role(user, args.role)
        elif args.action == 'password':
            identity.validate(user, new)
            user.set_password(new)
            user.groups.remove(*user.groups.filter(name=identity.FIRST))
            user.save(update_fields=['password'])
        elif args.action in ('enable','disable'):
            user.is_active = args.action == 'enable'
            user.save(update_fields=['is_active'])
        identity.revoke(user)
        if args.action == 'delete':
            user.delete()
    if args.name == 'admin' and args.action in ('password', 'delete'):
        (args.state / 'initial-password').unlink(missing_ok=True)


if __name__ == '__main__':
    try:
        main()
    except ValueError as exc:
        sys.exit(str(exc))
