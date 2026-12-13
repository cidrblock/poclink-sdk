"""Unofficial POClink SDK (reverse-engineered from com.poclink.radio 4.06.100).

Quick start::

    from poclink import Client
    c = Client.from_env()          # POCLINK_USER / POCLINK_PASS
    c.login()
    for rec in c.records.iter_history(gid, limit=50): ...
"""
from .errors import PoclinkError, ApiError, AuthError, TokenExpired
from .client import Client, AGENT_HOST, UPGRADE_HOST, HTML_HOST, DISPATCHERS

__all__ = ["Client", "PoclinkError", "ApiError", "AuthError", "TokenExpired",
           "AGENT_HOST", "UPGRADE_HOST", "HTML_HOST", "DISPATCHERS"]
__version__ = "0.1.0"
