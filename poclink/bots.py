"""Bot-to-bot protocol "poclink-json/1" over POClink group TEXT messages.

Voice on POClink is AMR-NB for humans. Two programs talking to each other do better with structured text, so this
module layers a small JSON protocol on ordinary group text messages (shareMsg /msg/sendTextMsgToGroup, read back
through records.history). Humans in the group can still read every line.

Handshake (plain-text lines)::

    PROTO? poclink-json/1[,poclink-json/2 ...]     offer (any member may send)
    PROTO OK poclink-json/1                        accept (highest common version)
    PROTO NO                                       reject: stay with plain text / voice

After agreement, messages are one text line: the marker "PJ1 " followed by a JSON envelope::

    {"v":1,"id":"<uuid>","ts":<epoch ms>,"from":<uid>,"to":<uid|null>,"type":"<str>","body":{...},"re":"<id>"}

Built-in types: hello, ping, pong, ack, error, text, feedback, bye, chunk. Long envelopes are split into "chunk"
envelopes (body = cid, part, of, data) and reassembled by the receiver. Everything is parsed with json.loads and
validated; nothing is ever evaluated. See docs/BOTS.md for the spec.
"""
import json
import re
import time
import uuid

PROTO_NAME = "poclink-json"
SUPPORTED_VERSIONS = (1,)
MARKER = "PJ1 "
OFFER_PREFIX = "PROTO?"
ACCEPT_PREFIX = "PROTO OK"
REJECT_LINE = "PROTO NO"
DEFAULT_CHUNK_LEN = 400          # server max text length is unknown; 400 chars is conservative
MAX_LINE_LEN = 64 * 1024         # ignore absurd lines
MAX_CHUNKS = 200
BUILTIN_TYPES = ("hello", "ping", "pong", "ack", "error", "text", "feedback", "bye", "chunk")

_VER_RE = re.compile(r"^" + re.escape(PROTO_NAME) + r"/(\d{1,3})$")


class ProtocolError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- handshake lines


def format_offer(versions=SUPPORTED_VERSIONS):
    return "%s %s" % (OFFER_PREFIX, ",".join("%s/%d" % (PROTO_NAME, v) for v in sorted(set(versions))))


def format_accept(version):
    return "%s %s/%d" % (ACCEPT_PREFIX, PROTO_NAME, version)


def parse_offer(text):
    """'PROTO? poclink-json/1,poclink-json/2' -> [1, 2] (versions of OUR protocol only); [] if none; None if not an offer."""
    t = (text or "").strip()
    if not t.startswith(OFFER_PREFIX):
        return None
    vers = []
    for item in t[len(OFFER_PREFIX):].split(","):
        m = _VER_RE.match(item.strip())
        if m:
            vers.append(int(m.group(1)))
    return sorted(set(vers))


def parse_accept(text):
    """'PROTO OK poclink-json/1' -> 1, else None."""
    t = (text or "").strip()
    if not t.startswith(ACCEPT_PREFIX):
        return None
    m = _VER_RE.match(t[len(ACCEPT_PREFIX):].strip())
    return int(m.group(1)) if m else None


def is_protocol_line(text):
    """True if text is a poclink-json protocol line: a handshake line (PROTO? ..., PROTO OK ..., PROTO NO) or a
    PJ1 envelope. Human-facing auto-replies should skip these lines so they are not echoed back into the group."""
    if not isinstance(text, str):
        return False
    t = text.strip()
    if t.startswith(MARKER.strip()) and t[len(MARKER.strip()):len(MARKER.strip()) + 1] in (" ", "\t", "{", ""):
        return True
    if t.startswith(OFFER_PREFIX) or is_reject(t) or t.startswith(ACCEPT_PREFIX):
        return parse_offer(t) is not None or is_reject(t) or parse_accept(t) is not None
    return False


def is_reject(text):
    return (text or "").strip() == REJECT_LINE


# ----------------------------------------------------------------------------- envelopes


def new_envelope(type_, body=None, from_uid=None, to=None, re_=None, id_=None, ts=None):
    env = {"v": 1, "id": id_ or str(uuid.uuid4()), "ts": int(ts if ts is not None else time.time() * 1000),
           "from": from_uid, "to": to, "type": type_, "body": body if body is not None else {}}
    if re_:
        env["re"] = re_
    return env


def encode_line(env):
    """Envelope dict -> single text line (marker + compact ASCII JSON; never contains a raw newline)."""
    return MARKER + json.dumps(env, separators=(",", ":"), ensure_ascii=True)


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def decode_line(text):
    """Text -> validated envelope dict, or None if it is not a well-formed poclink-json/1 envelope."""
    if not isinstance(text, str) or not text.startswith(MARKER) or len(text) > MAX_LINE_LEN:
        return None
    try:
        env = json.loads(text[len(MARKER):])
    except (ValueError, RecursionError):
        return None
    if not isinstance(env, dict) or env.get("v") != 1:
        return None
    if not isinstance(env.get("id"), str) or not env["id"] or len(env["id"]) > 64:
        return None
    if not isinstance(env.get("type"), str) or not re.match(r"^[a-z][a-z0-9_.-]{0,31}$", env["type"]):
        return None
    if not _is_int(env.get("from")) or not _is_int(env.get("ts")):
        return None
    if env.get("to") is not None and not _is_int(env["to"]):
        return None
    if env.get("body") is None:
        env["body"] = {}
    if not isinstance(env["body"], dict):
        return None
    if env.get("re") is not None and not isinstance(env["re"], str):
        return None
    return env


def chunk_lines(env, max_len=DEFAULT_CHUNK_LEN):
    """Envelope -> list of text lines, each <= max_len characters. One line if it fits, else "chunk" envelopes whose
    body is {"cid", "part" (1-based), "of", "data"}; the concatenated data is the original line."""
    line = encode_line(env)
    if len(line) <= max_len:
        return [line]
    cid = uuid.uuid4().hex[:12]

    def build(part, of, data):
        e = new_envelope("chunk", {"cid": cid, "part": part, "of": of, "data": data}, env["from"], env.get("to"),
                         id_="%s-%d" % (cid, part))
        return encode_line(e)

    size = max_len - len(build(MAX_CHUNKS, MAX_CHUNKS, ""))
    while size >= 20:
        parts = [line[i:i + size] for i in range(0, len(line), size)]
        if len(parts) > MAX_CHUNKS:
            raise ProtocolError("message too large (%d chunks)" % len(parts))
        out = [build(n, len(parts), d) for n, d in enumerate(parts, 1)]
        if all(len(s) <= max_len for s in out):
            return out
        size -= max(1, max(len(s) for s in out) - max_len)      # JSON escaping expanded a slice: shrink
    raise ProtocolError("max_len %d too small to chunk" % max_len)


class Reassembler(object):
    """Collects "chunk" envelopes per (sender, cid); returns the full envelope once all parts arrived."""

    def __init__(self, ttl=120.0, max_pending=32, clock=time.time):
        self.ttl, self.max_pending, self.clock = ttl, max_pending, clock
        self._p = {}

    def add(self, env):
        b = env.get("body", {})
        cid, part, of, data = b.get("cid"), b.get("part"), b.get("of"), b.get("data")
        if (not isinstance(cid, str) or not isinstance(data, str) or not _is_int(part) or not _is_int(of)
                or not (1 <= part <= of <= MAX_CHUNKS)):
            return None
        now = self.clock()
        for k in [k for k, v in self._p.items() if now - v["t"] > self.ttl]:
            del self._p[k]
        key = (env["from"], cid)
        if key not in self._p:
            if len(self._p) >= self.max_pending:
                return None
            self._p[key] = {"t": now, "of": of, "parts": {}}
        ent = self._p[key]
        if ent["of"] != of:
            del self._p[key]
            return None
        ent["parts"][part] = data
        if len(ent["parts"]) < of:
            return None
        del self._p[key]
        full = decode_line("".join(ent["parts"][i] for i in range(1, of + 1)))
        if full is None or full["from"] != env["from"] or full["type"] == "chunk":
            return None
        return full


# ----------------------------------------------------------------------------- handshake state machine


class Handshake(object):
    """Pure (no network) per-peer handshake state. Peer states: "agreed", "rejected". An offer of ours that gets
    no answer within timeout seconds puts us in fallback (plain text / voice)."""

    def __init__(self, versions=SUPPORTED_VERSIONS, timeout=30.0, clock=time.time, auto_accept=True):
        self.versions = tuple(sorted(set(versions)))
        self.timeout, self.clock, self.auto_accept = timeout, clock, auto_accept
        self.peers = {}              # uid -> {"state": "agreed"|"rejected", "version": int|None}
        self._offered_at = None
        self.fallback = False

    @property
    def pending(self):
        return self._offered_at is not None and self.clock() - self._offered_at <= self.timeout

    def make_offer(self, force=False):
        """Offer line to send, or None when an offer is already pending (idempotent re-offer)."""
        if self.pending and not force:
            return None
        self._offered_at = self.clock()
        self.fallback = False
        return format_offer(self.versions)

    def tick(self):
        """Expire an unanswered offer -> fallback. Returns True the moment it times out."""
        if self._offered_at is not None and self.clock() - self._offered_at > self.timeout:
            self._offered_at = None
            if not self.agreed():
                self.fallback = True
                return True
        return False

    def on_text(self, peer, text):
        """Feed a plain text message from peer. Returns (reply_line_or_None, event_or_None); event is one of
        "offer-accepted", "offer-rejected", "agreed", "rejected"."""
        offered = parse_offer(text)
        if offered is not None:
            common = sorted(set(offered) & set(self.versions))
            if common and self.auto_accept:
                v = common[-1]
                self.peers[peer] = {"state": "agreed", "version": v}
                self.fallback = False
                return format_accept(v), "offer-accepted"
            self.peers[peer] = {"state": "rejected", "version": None}
            return REJECT_LINE, "offer-rejected"
        waiting = self._offered_at is not None or self.fallback
        v = parse_accept(text)
        if v is not None and waiting:
            if v in self.versions:
                self.peers[peer] = {"state": "agreed", "version": v}
                self.fallback = False
                return None, "agreed"
            return None, None
        if is_reject(text) and waiting:
            self.peers[peer] = {"state": "rejected", "version": None}
            return None, "rejected"
        return None, None

    def agreed(self, peer=None):
        if peer is None:
            return sorted(u for u, p in self.peers.items() if p["state"] == "agreed")
        return self.peers.get(peer, {}).get("state") == "agreed"

    def end(self, peer):
        self.peers.pop(peer, None)


# ----------------------------------------------------------------------------- BotLink


class BotLink(object):
    """poclink-json/1 endpoint on one group.

        link = BotLink(client, gid, my_uid)
        link.on("feedback", lambda env, l: print(env["body"]))
        link.offer()                      # sends "PROTO? poclink-json/1"
        link.run()                        # polls history, auto-answers offers, dispatches handlers
        link.send("ping", {})             # once a peer has agreed

    Transport hooks (tests or other transports): send_text(text) and fetch() -> new text records
    [{"id", "uid", "content"}, ...] oldest first. Own messages are filtered out by uid."""

    def __init__(self, client=None, gid=None, my_uid=None, versions=SUPPORTED_VERSIONS, handshake_timeout=30.0,
                 chunk_len=DEFAULT_CHUNK_LEN, send_text=None, fetch=None, clock=time.time, auto_accept=True):
        self.client, self.gid, self.uid = client, gid, my_uid
        self.hs = Handshake(versions, handshake_timeout, clock, auto_accept)
        self.chunk_len = chunk_len
        self.clock = clock
        self._send_text = send_text or self._rest_send
        self._fetch = fetch or self._rest_fetch
        self._cursor = None
        self._started = False
        self._seen = set()
        self._handlers = {}
        self._asm = Reassembler(clock=clock)
        self.log = lambda *a: None
        self.on("ping", self._h_ping)
        self.on("text", self._h_autoack)
        self.on("feedback", self._h_autoack)
        self.on("hello", self._h_hello)
        self.on("bye", self._h_bye)

    # -- REST transport
    def _rest_send(self, text):
        return self.client.messages.send_text(self.uid, int(self.gid), text)

    def _rest_fetch(self):
        from .api import RECORD_ALL
        h = self.client.records.history
        if not self._started:
            latest = h(self.gid, size=1, record_type=RECORD_ALL)
            self._cursor = latest[0]["id"] if latest else None
            self._started = True
            return []
        if self._cursor:
            page = h(self.gid, size=50, cursor=self._cursor, newer=True, record_type=RECORD_ALL)
        else:
            page = h(self.gid, size=50, record_type=RECORD_ALL)
        page = sorted((r for r in page if r.get("id") != self._cursor), key=lambda r: r.get("createAt", 0))
        if page:
            self._cursor = page[-1]["id"]
        return [r for r in page if r.get("type") == 1 and r.get("content")]

    # -- API
    def on(self, type_, handler):
        """Register handler(env, link) for an envelope type ("*" = every envelope). Returns handler."""
        self._handlers.setdefault(type_, []).append(handler)
        return handler

    def offer(self, force=False):
        """Send the handshake offer line. False if one is already pending (idempotent)."""
        line = self.hs.make_offer(force)
        if line is None:
            return False
        self._send_text(line)
        return True

    @property
    def peers(self):
        """Uids that agreed to poclink-json."""
        return self.hs.agreed()

    def send(self, type_, body=None, to=None, re_=None, require_agreed=True):
        """Send one envelope (chunked if long). Returns the envelope. Raises ProtocolError before any handshake."""
        if require_agreed:
            ok = self.hs.agreed(to) if to is not None else bool(self.hs.agreed())
            if not ok:
                raise ProtocolError("no agreed peer: call offer() and wait for 'PROTO OK'")
        env = new_envelope(type_, body, self.uid, to, re_)
        for line in chunk_lines(env, self.chunk_len):
            self._send_text(line)
        return env

    def step(self):
        """Poll once and handle everything new. Returns the envelopes dispatched."""
        out = []
        for rec in self._fetch():
            rid = rec.get("id")
            if rid in self._seen:
                continue
            self._seen.add(rid)
            if rec.get("uid") == self.uid:
                continue
            out.extend(self.feed(rec.get("uid"), rec.get("content")))
        if self.hs.tick():
            self.log("handshake timeout -> plain text/voice fallback")
        return out

    def feed(self, peer, text):
        """Process one received text line from peer uid. Returns dispatched envelopes (0 or 1)."""
        if not isinstance(text, str) or not _is_int(peer) or peer == self.uid:
            return []
        if not text.startswith(MARKER):
            reply, _event = self.hs.on_text(peer, text)
            if reply:
                self._send_text(reply)
            return []
        env = decode_line(text)
        if env is None or env["from"] != peer:
            return []                                     # malformed or spoofed "from"
        if env["type"] == "chunk":
            if not self.hs.agreed(peer):
                return []
            env = self._asm.add(env)
            if env is None:
                return []
        if not self.hs.agreed(peer):
            self.log("ignored envelope from non-agreed peer", peer)
            return []
        if env.get("to") not in (None, self.uid):
            return []
        handlers = list(self._handlers.get(env["type"], [])) + list(self._handlers.get("*", []))
        for h in handlers:
            h(env, self)
        if env["type"] not in BUILTIN_TYPES and not self._handlers.get(env["type"]):
            self.send("error", {"code": "unknown_type", "type": env["type"][:32]}, to=peer, re_=env["id"])
        return [env]

    def run(self, poll_interval=2.0, stop=None, duration=None):
        """Blocking loop: poll and dispatch until stop() is true or duration seconds pass."""
        end = self.clock() + duration if duration else None
        while not (stop and stop()) and not (end and self.clock() > end):
            self.step()
            time.sleep(poll_interval)

    def messages(self, poll_interval=2.0, stop=None):
        """Generator of received envelopes."""
        while not (stop and stop()):
            for env in self.step():
                yield env
            time.sleep(poll_interval)

    # -- built-in handlers
    def _h_ping(self, env, link):
        self.send("pong", {"t": env["body"].get("t")}, to=env["from"], re_=env["id"])

    def _h_autoack(self, env, link):
        if env["body"].get("ack", True):
            self.send("ack", {}, to=env["from"], re_=env["id"])

    def _h_hello(self, env, link):
        if not env["body"].get("reply"):
            self.send("hello", {"name": "poclink-sdk", "versions": list(self.hs.versions), "reply": True},
                      to=env["from"], re_=env["id"])

    def _h_bye(self, env, link):
        self.hs.end(env["from"])
