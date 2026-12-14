"""Session: host discovery, login, token cache/refresh, request envelope handling."""
import hashlib
import json
import os
import stat
import time

import requests

from .errors import ApiError, AuthError, PoclinkError, TokenExpired

AGENT_HOST = "https://proxy.poclink.com/proxy"        # assets/fitter.json agentHost
UPGRADE_HOST = "http://upgrade.poclink.com"            # assets/fitter.json upgradeHost
HTML_HOST = "https://proxy.poclink.com/ys"             # assets/fitter.json htmlHost
DISPATCHERS = [("disp-us.poclink.com", 9099), ("disp.poclink.com", 9099)]  # native PTT
HOST_TYPES = ("extend", "soundRecord", "shareMsg", "sos", "fence")
TOKEN_EXPIRED_CODES = (1000, 1025)


def md5_upper(s):
    """The app's password hash: uppercase hex MD5 of the plaintext."""
    return hashlib.md5(s.encode("utf-8")).hexdigest().upper()


class Client(object):
    """POClink REST client.

    Identifiers: REST password login (account=) takes the login E-MAIL address; the numeric account number (returned as
    Client.account after login) is what the native voice protocol uses (VoiceSession(account=...)).
    timeout/connect_timeout apply to every request, including host discovery and login.

    Sub-APIs: auth, terminal, groups, gps, messages, records, sos, fence, upgrade.
    """

    def __init__(self, account=None, password=None, agent_host=AGENT_HOST, timeout=20, connect_timeout=10,
                 token_cache=None, session=None, password_is_hashed=False):
        self.account = account
        self._pw_hash = (password if password_is_hashed else md5_upper(password)) if password else None
        self.agent_host = agent_host.rstrip("/")
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        self.hosts = {}
        self.token = None
        self.token_expires_at = 0.0
        self.region_id = None
        self.token_cache = token_cache
        self.http = session or requests.Session()
        self.http.headers.update({"Connection": "close"})
        from . import api
        self.auth = api.AuthAPI(self)
        self.terminal = api.TerminalAPI(self)
        self.groups = api.GroupsAPI(self)
        self.gps = api.GpsAPI(self)
        self.messages = api.MessagesAPI(self)
        self.records = api.RecordsAPI(self)
        self.sos = api.SosAPI(self)
        self.fence = api.FenceAPI(self)
        self.upgrade = api.UpgradeAPI(self)

    @classmethod
    def from_env(cls, **kw):
        acct = os.environ.get("POCLINK_USER")
        pw = os.environ.get("POCLINK_PASS")
        missing = [n for n, v in (("POCLINK_USER", acct), ("POCLINK_PASS", pw)) if not v]
        if missing:
            raise AuthError("missing environment variable(s): %s. POCLINK_USER is the account's login e-mail address "
                            "(REST password login does not accept the numeric account number); POCLINK_PASS is its "
                            "password." % ", ".join(missing))
        kw.setdefault("token_cache", os.environ.get("POCLINK_TOKEN_CACHE") or os.path.expanduser("~/.cache/poclink/session.json"))
        kw.setdefault("agent_host", os.environ.get("POCLINK_AGENT", AGENT_HOST))
        return cls(acct, pw, **kw)

    def _timeout(self):
        """(connect, read) timeout tuple for every HTTP call (discovery, login and API calls alike)."""
        return (min(self.connect_timeout, self.timeout), self.timeout)

    def __repr__(self):  # never leak token
        return "<poclink.Client account=%r hosts=%s logged_in=%s>" % (self.account, sorted(self.hosts), bool(self.token))

    # ------------------------------------------------------------------ hosts
    def url(self, kind, path):
        if kind == "agent":
            base = self.agent_host
        elif kind == "upgrade":
            base = UPGRADE_HOST
        else:
            if kind not in self.hosts:
                self.discover()
            if kind not in self.hosts:
                raise PoclinkError("server type %r not offered for this account" % kind)
            base = self.hosts[kind]
        return base.rstrip("/") + path

    def discover(self, account=None):
        """POST {agent}/v1/terminal/queryUrlByAccount -> {serverType: serverUrl}."""
        data = self.request("agent", "/v1/terminal/queryUrlByAccount", json={"account": account or self.account}, auth=False)
        self.hosts = {d["serverType"]: d["serverUrl"] for d in (data or []) if d.get("serverUrl")}
        return dict(self.hosts)

    # ------------------------------------------------------------------ token cache
    def _load_cache(self):
        if not self.token_cache or not os.path.exists(self.token_cache):
            return False
        try:
            with open(self.token_cache) as f:
                c = json.load(f)
        except (OSError, ValueError):
            return False
        if c.get("account") != self.account or c.get("expires_at", 0) < time.time() + 300:
            return False
        self.token, self.token_expires_at = c["token"], c["expires_at"]
        self.hosts, self.region_id = c.get("hosts") or {}, c.get("regionId")
        return True

    def _save_cache(self):
        if not self.token_cache:
            return
        d = os.path.dirname(self.token_cache)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = self.token_cache + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w") as f:
            json.dump({"account": self.account, "token": self.token, "expires_at": self.token_expires_at,
                       "hosts": self.hosts, "regionId": self.region_id}, f)
        os.replace(tmp, self.token_cache)

    def _store_login(self, data):
        if not data or not data.get("token"):
            raise AuthError("login returned no token")
        self.token = data["token"]
        self.account = data.get("account") or self.account
        self.region_id = data.get("regionId", self.region_id)
        self.token_expires_at = time.time() + float(data.get("effectiveTime") or 172800)
        self._save_cache()
        return {k: v for k, v in data.items() if k != "token"}

    # ------------------------------------------------------------------ login
    def login(self, force=False):
        """Password login (cached). Returns login info without the token."""
        if not force and self._load_cache():
            return {"account": self.account, "regionId": self.region_id, "cached": True}
        if not self.account or not self._pw_hash:
            raise AuthError("account/password required")
        self.discover()
        data = self.request("extend", "/v1/terminal/login", json={"account": self.account, "password": self._pw_hash},
                            auth=False, retry=False)
        return self._store_login(data)

    def login_with_code(self, code):
        """E-mail one-time code login (see auth.send_email_code)."""
        self.discover()
        return self._store_login(self.request("extend", "/v1/terminal/login",
                                              json={"account": self.account, "code": code}, auth=False, retry=False))

    def login_with_phone(self, phone, code=None, token=None):
        body = {"phone": phone}
        if code:
            body["code"] = code
        if token:
            body["token"] = token
        return self._store_login(self.request("extend", "/v1/terminal/login", json=body, auth=False, retry=False))

    def refresh(self):
        """Token refresh = login {account, token}. Falls back to password login."""
        try:
            data = self.request("extend", "/v1/terminal/login", json={"account": self.account, "token": self.token},
                                auth=False, retry=False)
            return self._store_login(data)
        except ApiError:
            if self._pw_hash:
                return self.login(force=True)
            raise

    def ensure_token(self):
        if not self.token:
            self.login()
        elif self.token_expires_at and time.time() > self.token_expires_at - 300:
            self.refresh()

    # ------------------------------------------------------------------ core request
    def request(self, host, path, json=None, form=None, files=None, params=None, method="POST",
                ok=0, auth=True, retry=True, raw=False):
        """Send a request and unwrap the {code,msg,data} envelope.

        host: agent|extend|soundRecord|shareMsg|sos|fence|upgrade. ok: success code (0, soundRecord 200, upgrade 1).
        """
        if auth:
            self.ensure_token()
        url = self.url(host, path)
        headers = {"token": self.token} if (self.token and auth) else {}
        if method == "GET":
            r = self.http.get(url, params=params, headers=headers, timeout=self._timeout())
        elif json is not None:
            r = self.http.post(url, json=json, headers=headers, timeout=self._timeout())
        else:
            r = self.http.post(url, data=form if form is not None else {}, files=files, headers=headers, timeout=self._timeout())
        try:
            body = r.json()
        except ValueError:
            raise ApiError(url, r.status_code, None, "non-JSON response: %r" % r.text[:200])
        code = body.get("code") if isinstance(body, dict) else None
        if code != ok:
            if auth and (r.status_code == 419 or code in TOKEN_EXPIRED_CODES):
                if retry:
                    self.refresh()
                    return self.request(host, path, json, form, files, params, method, ok, auth, False, raw)
                raise TokenExpired(url, r.status_code, code, body.get("msg"), body)
            raise ApiError(url, r.status_code, code, body.get("msg") if isinstance(body, dict) else None, body)
        return body if raw else body.get("data")

    # ------------------------------------------------------------------ convenience
    def me(self):
        """Own terminal row (uid etc.) via queryTerminal {account}."""
        return self.terminal.query_terminal(self.account)
