#!/usr/bin/env python3
"""Command-line wrapper for Fielddeck gateway, account management, and simulation."""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path
import sys

SERVER_DIR = Path(__file__).resolve().parent
PROJECT = SERVER_DIR.parent


def _ensure_server_path() -> None:
    path = str(SERVER_DIR)
    if path not in sys.path:
        sys.path.insert(0, path)


def _version() -> str:
    version_file = PROJECT / 'VERSION'
    if version_file.is_file():
        return version_file.read_text(encoding='utf8').strip()
    try:
        return pkg_version('fielddeck')
    except PackageNotFoundError:
        return 'unknown'


def _usage() -> str:
    return (
        'usage: fielddeck <command> [args...]\n\n'
        'commands:\n'
        '  gateway        Start the Fielddeck HTTPS/WebSocket gateway\n'
        '  remote-server  Start the headless loopback-only remote worker\n'
        '  accounts       Manage local Fielddeck user accounts\n'
        '  sim            Start the standalone warehouse ROS 2 simulator\n'
        '  version        Print the Fielddeck version\n'
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ('-h', '--help'):
        print(_usage(), end='')
        return 0
    command, rest = args[0], args[1:]
    if command in ('version', '--version', '-V'):
        print(_version())
        return 0
    if command not in ('gateway', 'remote-server', 'accounts', 'sim'):
        print(f'fielddeck: unknown command: {command}\n{_usage()}', file=sys.stderr, end='')
        return 2
    _ensure_server_path()
    old_argv = sys.argv
    sys.argv = [f'fielddeck {command}', *rest]
    try:
        if command == 'gateway':
            import bridge
            bridge.main()
        elif command == 'remote-server':
            import remote_server
            remote_server.main()
        elif command == 'accounts':
            import accounts
            try:
                accounts.main()
            except ValueError as exc:
                sys.exit(str(exc))
        elif command == 'sim':
            import sim
            sim.main()
    finally:
        sys.argv = old_argv
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
