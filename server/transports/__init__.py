"""Pluggable remote host transport adapters."""
from .remote import RemoteTransport
from .ssh import SshTransport

__all__ = ['SshTransport', 'RemoteTransport']
