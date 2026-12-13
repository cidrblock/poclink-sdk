class PoclinkError(RuntimeError):
    """Base error."""


class ApiError(PoclinkError):
    """Server returned a non-success envelope code."""

    def __init__(self, url, http_status, code, msg, body=None):
        self.url, self.http_status, self.code, self.msg, self.body = url, http_status, code, msg, body
        super().__init__("%s -> HTTP %s code=%s msg=%s" % (url, http_status, code, msg))


class TokenExpired(ApiError):
    """code 1000 (HTTP 419) short token expired, or 1025 long token expired."""


class AuthError(PoclinkError):
    """Login failed / no credentials."""
