"""Pluggable remote host transport adapters."""
from .ssh import SshTransport

__all__ = ['SshTransport']
