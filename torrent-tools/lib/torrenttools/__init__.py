"""Torrent commands for Transmission running behind a WireGuard VPN."""


class UserError(Exception):
    """A problem to report to the user as a message, without a traceback."""
