"""Realtime PTT ("etclient") protocol for POClink, reconstructed from a PCAPdroid capture (2026-12-13)
plus DWARF-recovered schemas (proto/*.proto).

Wire format
-----------
Control frame (TCP, and inside UDP/RTP PT 100) -- the muduo-style protobuf codec::

    uint32_be  len            # bytes after this field
    uint16_be  name_len       # includes trailing NUL
    char[]     type_name\0    # e.g. "et.rr.Login"
    bytes      protobuf body
    uint32_be  adler32        # over everything before it (len field included).
                              # Client->server uses a signed-char Adler-32 variant (adler32_signed), server->client
                              # uses standard Adler-32. Both are accepted on receive.

Transports
----------
* TCP "rr" server (account login/session): 18.209.208.116:11000 in the capture. Normally returned by the dispatcher
  (et.disp.QueryServer to disp(-us).poclink.com:9099); that exchange was not in the capture, so the SDK tries it
  and falls back to the captured address.
* UDP media server per group: returned in JoinGroupAck.gruntime {ip (uint32 little-endian), port (byte-swapped
  uint16)} -> 44.212.138.26:21000. Every UDP datagram has a 12-byte RTP header with SSRC = sender uid:
    PT 100 = control frame (as above), seq 0, ts 0
    PT 101 = AMR-NB media: 5 storage-format frames (TOC byte + speech bits) = 100 ms; ts += 800; seq += 1

Session flow (all observed)
---------------------------
TCP: et.rr.Login{auth{account, pri=MD5("1").upper(), role=0}, client{ctx="std", version, support_invite},
     device{os="Android-App", device_id, cards}} -> LoginAck{result=0, self{uid,...}}
TCP: et.rr.JoinGroup{gid, expect_pt=101, accept_pt=[105,101]} -> JoinGroupAck{result, gruntime{group, ip, port}}
UDP: et.net.Ping{timestamp, seq, uid, gid} -> Pong (registers the NAT mapping; every ~17.5 s, also on TCP)
UDP: et.net.HeartBeat{timestamp, seq, uid, gid} every 5 s while someone else holds the floor
Talk: UDP et.aud.Request{gid, uid, payload=101, type=0} -> RequestAck{result, gid, sid} + MemberGetMic
      media PT 101 every 100 ms -> et.aud.Release{sid, gid, uid} -> ReleaseAck + MemberLostMic{speech_info}
Listen: MemberGetMic{gid, uid, sid, payload, name} -> media from SSRC=uid -> MemberLostMic
"""
import hashlib
import json
import logging
import os
import random
import select
import socket
import struct
import subprocess
import tempfile
import threading
import time

DISPATCHERS = [("disp-us.poclink.com", 9099), ("disp.poclink.com", 9099)]
FALLBACK_RR = ("18.209.208.116", 11000)     # seen in capture1 (2026-12-13)
DEFAULT_SERVER_CACHE = os.path.expanduser("~/.cache/poclink/rr_server.json")
CLIENT_VERSION = "4061006.0.2-20260623-b2c-release"
PAYLOAD_AMR_NB = 101
_log = logging.getLogger("poclink.voice")
_bitrate_logged = False

DEFAULT_BITRATE = "12.2k"   # AMR-NB MR122. The phone app sends 7.4k, but 12.2k was clearer for bot/STT listeners
ACCEPT_PT = (105, 101)
PT_CONTROL = 100
FRAMES_PER_PACKET = 5
SAMPLES_PER_PACKET = 800
AMR_FRAME_BYTES = {0: 12, 1: 13, 2: 15, 3: 17, 4: 19, 5: 20, 6: 26, 7: 31, 8: 5, 15: 0}
AMR_MAGIC = b"#!AMR\n"

# ----------------------------------------------------------------------------- checksums / framing


def adler32_signed(data):
    """Adler-32 with bytes treated as signed char (what the native client sends)."""
    a, b = 1, 0
    for c in data:
        if c > 127:
            c -= 256
        a = ((a + c) & 0xFFFFFFFF) % 65521
        b = ((b + a) & 0xFFFFFFFF) % 65521
    return (b << 16) | a


def adler32(data):
    import zlib
    return zlib.adler32(data) & 0xFFFFFFFF


def encode_frame(name, body):
    nm = name.encode() + b"\0"
    inner = struct.pack(">H", len(nm)) + nm + body
    head = struct.pack(">I", len(inner) + 4) + inner
    return head + struct.pack(">I", adler32_signed(head))


class FrameError(ValueError):
    pass


def decode_frame(buf, verify=True):
    """Decode one frame from the start of buf. Returns (name, body, consumed) or None if incomplete."""
    if len(buf) < 4:
        return None
    n = struct.unpack(">I", buf[:4])[0]
    if n < 6 or n > 1 << 22:
        raise FrameError("bad length %d" % n)
    if len(buf) < 4 + n:
        return None
    fr = buf[:4 + n]
    nl = struct.unpack(">H", fr[4:6])[0]
    name = fr[6:6 + nl].rstrip(b"\0").decode("ascii", "replace")
    body = fr[6 + nl:-4]
    ck = struct.unpack(">I", fr[-4:])[0]
    if verify and ck not in (adler32(fr[:-4]), adler32_signed(fr[:-4])):
        raise FrameError("checksum mismatch on %s" % name)
    return name, body, 4 + n


# ----------------------------------------------------------------------------- minimal protobuf


def _varint(v):
    v &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def pb_encode(fields):
    """fields: list of (num, value). int/bool -> varint, str/bytes -> len-delimited, list -> repeated,
    list-of-tuples (a nested message) -> encoded recursively when wrapped as ('msg', [...])."""
    out = bytearray()
    for num, val in fields:
        if val is None:
            continue
        vals = val if isinstance(val, list) else [val]
        for v in vals:
            if isinstance(v, tuple) and len(v) == 2 and v[0] == "msg":
                data = pb_encode(v[1])
                out += _varint(num << 3 | 2) + _varint(len(data)) + data
            elif isinstance(v, (bool, int)):
                out += _varint(num << 3) + _varint(int(v))
            elif isinstance(v, (str, bytes)):
                data = v.encode() if isinstance(v, str) else v
                out += _varint(num << 3 | 2) + _varint(len(data)) + data
            else:
                raise TypeError(v)
    return bytes(out)


def _rv(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def pb_decode(b):
    """Generic decode -> {field: [values]} (len-delimited values stay bytes; use pb_decode again for messages)."""
    out = {}
    i = 0
    while i < len(b):
        k, i = _rv(b, i)
        f, w = k >> 3, k & 7
        if w == 0:
            v, i = _rv(b, i)
        elif w == 1:
            v = b[i:i + 8]
            i += 8
        elif w == 5:
            v = b[i:i + 4]
            i += 4
        elif w == 2:
            n, i = _rv(b, i)
            v = b[i:i + n]
            i += n
        else:
            raise ValueError("wire type %d" % w)
        out.setdefault(f, []).append(v)
    return out


def _one(d, f, default=None):
    v = d.get(f)
    return v[0] if v else default


def _s(d, f):
    v = _one(d, f)
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


def _signed32(v):
    return v - (1 << 64) if v is not None and v >= 1 << 63 else v


# ----------------------------------------------------------------------------- messages (field numbers verified)


def msg_login(account, device_id, password="1", version=CLIENT_VERSION, operator=""):
    auth = [(1, account), (4, hashlib.md5(password.encode()).hexdigest().upper()), (5, 0)]
    client = [(1, "std"), (3, version), (4, True)]
    device = [(1, "Android-App"), (2, device_id), (3, ("msg", [(1, operator), (2, ""), (3, ""), (4, "")]))]
    return pb_encode([(1, ("msg", auth)), (2, ("msg", client)), (3, ("msg", device))])


def msg_query_server(account, version=CLIENT_VERSION, type_=4):
    return pb_encode([(1, version), (2, account), (3, ("msg", [(1, "Android-App")])), (6, type_)])


def msg_join_group(gid, expect_pt=PAYLOAD_AMR_NB, accept_pt=ACCEPT_PT):
    return pb_encode([(1, gid), (3, expect_pt), (4, list(accept_pt))])


def msg_ping(ts, seq, uid, gid=None, suspend=None):
    return pb_encode([(1, ts), (2, seq), (3, uid), (4, suspend), (5, gid)])


def msg_heartbeat(ts, seq, uid, gid):
    return pb_encode([(1, ts), (2, seq), (3, uid), (4, gid)])


def msg_aud_request(gid, uid, payload=PAYLOAD_AMR_NB, type_=0):
    return pb_encode([(1, gid), (2, uid), (3, payload), (4, type_)])


def msg_aud_release(sid, gid, uid):
    return pb_encode([(1, sid), (2, gid), (3, uid)])


def parse_login_ack(body):
    d = pb_decode(body)
    me = pb_decode(_one(d, 3, b""))
    return {"result": _signed32(_one(d, 1, 0)), "what": _s(d, 2), "uid": _one(me, 1), "account": _s(me, 2), "name": _s(me, 3)}


def _ip_le(v):
    return socket.inet_ntoa(struct.pack("<I", v))


def _port_swapped(v):
    return struct.unpack("<H", struct.pack(">H", v))[0]


def parse_join_group_ack(body):
    d = pb_decode(body)
    rt = pb_decode(_one(d, 2, b""))
    g = pb_decode(_one(rt, 1, b""))
    ip, port = _one(rt, 2), _one(rt, 3)
    return {"result": _signed32(_one(d, 1, 0)), "gid": _one(g, 1), "name": _s(g, 2),
            "media": (_ip_le(ip), _port_swapped(port)) if ip else None}


def parse_query_server_ack(body):
    d = pb_decode(body)
    servers = []
    for s in d.get(2, []):
        sd = pb_decode(s)
        servers.append((_ip_le(_one(sd, 1)), _port_swapped(_one(sd, 2)), _s(sd, 4), _s(sd, 5)))
    return {"result": _signed32(_one(d, 1, 0)), "servers": servers, "what": _s(d, 4), "login_account": _s(d, 5)}


def parse_group_list(body):
    """et.rr.QueryGroupAck -> [{"gid", "name", "creator"}, ...]: the groups the logged-in account belongs to."""
    out = []
    for g in pb_decode(body).get(1, []):
        gd = pb_decode(g)
        out.append({"gid": _one(gd, 1), "name": _s(gd, 2), "creator": _one(gd, 4)})
    return out


def parse_invitations(body):
    """et.rr.QueryGroupInvitionAck -> [{"invite_id", "time", "inviter", "invitee", "gid", "msg", "response"}, ...]."""
    out = []
    for i in pb_decode(body).get(1, []):
        d = pb_decode(i)
        out.append({"invite_id": _one(d, 1), "time": _one(d, 2), "inviter": _s(d, 3), "invitee": _s(d, 4),
                    "gid": _one(d, 5), "msg": _s(d, 6), "response": _signed32(_one(d, 7, 0))})
    return out


def parse_mic(body, lost=False):
    """MemberGetMic {1 gid, 3 uid, 4 sid, 5 payload, 7 name} (observed numbering differs from struct order:
    sid/payload shifted); MemberLostMic {1 gid, 2 uid, 3 sid, 4 payload, 5 speech_info, 7 name}."""
    d = pb_decode(body)
    if lost:
        si = pb_decode(_one(d, 5, b""))
        return {"gid": _one(d, 1), "uid": _one(d, 2), "sid": _one(d, 3), "payload": _one(d, 4), "name": _s(d, 7),
                "elapsed_ms": _one(si, 1), "packets": _one(si, 2), "media_bytes": _one(si, 3)}
    return {"gid": _one(d, 1), "uid": _one(d, 3), "sid": _one(d, 4), "payload": _one(d, 5), "name": _s(d, 7)}


def parse_aud_ack(body):
    d = pb_decode(body)
    return {"result": _signed32(_one(d, 1, 0)), "gid": _one(d, 2), "sid": _one(d, 3)}


# ----------------------------------------------------------------------------- RTP + AMR


def rtp_pack(pt, seq, ts, ssrc, payload, marker=False):
    return struct.pack("!BBHII", 0x80, (0x80 if marker else 0) | (pt & 0x7F), seq & 0xFFFF, ts & 0xFFFFFFFF,
                       ssrc & 0xFFFFFFFF) + payload


def rtp_unpack(pkt):
    if len(pkt) < 12 or pkt[0] >> 6 != 2:
        raise ValueError("not RTP")
    b1, seq, ts, ssrc = struct.unpack("!xBHII", pkt[:12])
    return {"pt": b1 & 0x7F, "marker": bool(b1 & 0x80), "seq": seq, "ts": ts, "ssrc": ssrc, "payload": pkt[12:]}


def amr_frames(data):
    """Split AMR-NB storage-format bytes into frames (TOC + speech bits). Yields (frame_type, frame_bytes)."""
    i = len(AMR_MAGIC) if data.startswith(AMR_MAGIC) else 0
    while i < len(data):
        ft = (data[i] >> 3) & 0x0F
        n = 1 + AMR_FRAME_BYTES.get(ft, 0)
        yield ft, data[i:i + n]
        i += n


def packetize_amr(data, frames_per_packet=FRAMES_PER_PACKET):
    buf = []
    for _, fr in amr_frames(data):
        buf.append(fr)
        if len(buf) == frames_per_packet:
            yield b"".join(buf)
            buf = []
    if buf:
        yield b"".join(buf)


def _ffmpeg():
    return os.environ.get("POCLINK_FFMPEG", "ffmpeg")


# needs the libopencore_amrnb encoder for TX (static builds have it)


def wav_to_amr(wav_path, bitrate=DEFAULT_BITRATE, ffmpeg=None, filters=None):
    """Encode any audio file to AMR-NB storage bytes (no magic). Needs ffmpeg with libopencore_amrnb encoder.
    Default 12.2 kbit/s (MR122). The phone app sends 7.4 kbit/s (FT4); pass bitrate="7.4k" to match it.
    filters: optional ffmpeg -af chain (e.g. SPEECH_FILTERS) applied before the 8 kHz mono resample."""
    ffmpeg = ffmpeg or _ffmpeg()
    global _bitrate_logged
    if not _bitrate_logged:
        _bitrate_logged = True
        _log.info("AMR-NB TX encode bitrate %s (SDK default 12.2k since 64c2a87; the phone app uses 7.4k: "
                  "pass bitrate='7.4k')", bitrate)
    with tempfile.NamedTemporaryFile(suffix=".amr", delete=False) as t:
        out = t.name
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", wav_path] + (["-af", filters] if filters else []) + ["-ar", "8000", "-ac", "1",
                            "-c:a", "libopencore_amrnb", "-b:a", bitrate, "-dtx", "0", out], capture_output=True)
        if r.returncode:
            raise RuntimeError("ffmpeg AMR encode failed: %s" % r.stderr.decode()[-300:])
        data = open(out, "rb").read()
    finally:
        os.unlink(out)
    return data[len(AMR_MAGIC):] if data.startswith(AMR_MAGIC) else data


def amr_to_wav(amr_bytes, wav_path, ffmpeg=None):
    ffmpeg = ffmpeg or _ffmpeg()
    with tempfile.NamedTemporaryFile(suffix=".amr", delete=False) as t:
        t.write(AMR_MAGIC + amr_bytes)
    try:
        for dec in (["-c:a", "libopencore_amrnb"], []):
            r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y"] + dec + ["-i", t.name, "-ar", "8000",
                               "-ac", "1", wav_path], capture_output=True)
            if r.returncode == 0:
                return wav_path
        raise RuntimeError("ffmpeg AMR decode failed: %s" % r.stderr.decode()[-300:])
    finally:
        os.unlink(t.name)


SPEECH_FILTERS = "highpass=f=120,lowpass=f=3300,dynaudnorm=f=150:g=7,volume=-3dB"


def speak_to_amr(text, piper_model, length_scale=1.4, sentence_silence=0.4, bitrate=DEFAULT_BITRATE,
                 ffmpeg=None, filters=SPEECH_FILTERS):
    """Text -> AMR-NB bytes for VoiceSession.talk(), tuned to stay intelligible over the 8 kHz AMR channel
    (including to speech-to-text listeners): slow Piper speech (length_scale > 1 is slower), pauses between
    sentences, band-limit and level normalisation, 12.2 kbit/s. Needs the piper-tts package, a Piper .onnx voice
    model (e.g. en_US-amy-medium) and an ffmpeg with the libopencore_amrnb encoder."""
    import sys
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as t:
        wav = t.name
    try:
        subprocess.run([sys.executable, "-m", "piper", "-m", piper_model, "-f", wav, "--length-scale", str(length_scale),
                        "--sentence-silence", str(sentence_silence)], input=text.encode("utf-8"), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return wav_to_amr(wav, bitrate=bitrate, ffmpeg=ffmpeg, filters=filters)
    finally:
        os.unlink(wav)



def media_packets(amr_bytes, ssrc, seq0=None, ts0=None):
    """Build the RTP PT101 datagrams the app would send for an AMR stream."""
    seq = random.randint(1, 1000) if seq0 is None else seq0
    ts = random.randint(0, 1 << 20) if ts0 is None else ts0
    for chunk in packetize_amr(amr_bytes):
        yield rtp_pack(PAYLOAD_AMR_NB, seq, ts, ssrc, chunk)
        seq += 1
        ts += SAMPLES_PER_PACKET


def reassemble(packets):
    """[rtp dict] for one speaker -> AMR storage bytes, ordered by seq (16-bit wrap-safe)."""
    if not packets:
        return b""
    base = packets[0]["seq"]
    return b"".join(p["payload"] for p in sorted(packets, key=lambda p: (p["seq"] - base) & 0xFFFF))


def probe_dispatcher(host=DISPATCHERS[0][0], port=DISPATCHERS[0][1], timeout=5.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _now_ms():
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


# ----------------------------------------------------------------------------- session


class VoiceError(RuntimeError):
    pass


class VoiceSession(object):
    """Native PTT session.

        v = VoiceSession(account="<numeric-account>")      # the numeric login account (Client.account after REST login)
        v.connect(); v.login(); v.join_group(gid)
        for speech in v.listen(duration=60): print(speech["name"], speech["wav"])
        v.talk_file("hello.wav")                         # live TX: only with the owner's OK
    """

    def __init__(self, account, rr_server=None, device_id=None, password="1", timeout=10.0, log=None,
                 server_cache=DEFAULT_SERVER_CACHE, dispatcher_timeout=3.0):
        self.account = str(account)
        self.rr_server = rr_server
        self.device_id = device_id or "%016x" % random.getrandbits(64)
        self.password = password
        self.timeout = timeout
        self.server_cache = server_cache
        self.dispatcher_timeout = dispatcher_timeout
        self.log = log or (lambda *a: None)
        self.tcp = None
        self.udp = None
        self.uid = None
        self.gid = None
        self.media = None
        self._rx = b""
        self._tcp_seq = 0
        self._udp_seq = 0
        self._hb_seq = 0
        self._last_ping = 0.0
        self._last_hb = 0.0
        self.events = []
        self._lock = threading.Lock()

    @classmethod
    def from_client(cls, client, **kw):
        if not client.token:
            client.login()
        return cls(client.account, **kw)

    # ---- dispatcher
    def query_server(self, dispatchers=DISPATCHERS, timeout=None):
        """et.disp.QueryServer over TCP to the dispatcher. Returns the ack dict, or None (then connect() uses
        FALLBACK_RR). UNVERIFIED: the request was never captured; the live dispatcher closes the connection on it."""
        for host, port in dispatchers:
            try:
                s = socket.create_connection((host, port), timeout=timeout or self.dispatcher_timeout)
            except OSError as e:
                self.log("dispatcher %s:%d unreachable: %s" % (host, port, e))
                continue
            try:
                s.sendall(encode_frame("et.disp.QueryServer", msg_query_server(self.account)))
                name, body = self._read_one(s)
                if name == "et.disp.QueryServerAck":
                    ack = parse_query_server_ack(body)
                    if ack["servers"]:
                        self.rr_server = ack["servers"][0][:2]
                    return ack
            except (OSError, VoiceError, FrameError) as e:
                # 2026-12-13: the dispatcher accepts TCP but closes on this request (format unverified).
                self.log("dispatcher %s:%d: %s" % (host, port, e))
            finally:
                s.close()
        return None

    # ---- TCP
    def _read_one(self, s):
        buf = b""
        s.settimeout(self.timeout)
        while True:
            r = decode_frame(buf)
            if r:
                return r[0], r[1]
            chunk = s.recv(65536)
            if not chunk:
                raise VoiceError("connection closed")
            buf += chunk

    # ---- session server cache (shortens reconnects: the dispatcher has been seen to hang ~20 s)
    def _load_cached_server(self):
        if not self.server_cache or not os.path.exists(self.server_cache):
            return None
        try:
            with open(self.server_cache) as f:
                d = json.load(f)
            host, port = d["host"], int(d["port"])
            return (str(host), port)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save_cached_server(self, addr):
        if not self.server_cache:
            return
        try:
            d = os.path.dirname(self.server_cache)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = self.server_cache + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"host": addr[0], "port": int(addr[1]), "saved": int(time.time())}, f)
            os.replace(tmp, self.server_cache)
        except OSError as e:
            self.log("could not save session server cache: %s" % e)

    def _try_connect(self, addr, timeout):
        try:
            return socket.create_connection(tuple(addr), timeout=timeout)
        except OSError as e:
            self.log("session server %s:%s unreachable: %s" % (addr[0], addr[1], e))
            return None

    def connect(self):
        """Open the TCP session to the voice session server and return its (host, port).

        Order: explicit rr_server; else the last server that worked (cached in server_cache, tried with a short
        timeout); else the dispatcher (et.disp.QueryServer, dispatcher_timeout each); else FALLBACK_RR. Pass
        server_cache=None to disable the cache. The address is not guaranteed stable, so a cached server that
        refuses the connection is skipped and the normal discovery runs."""
        if self.rr_server:
            self.tcp = socket.create_connection(tuple(self.rr_server), timeout=self.timeout)
            return self.rr_server
        cached = self._load_cached_server()
        if cached:
            s = self._try_connect(cached, min(3.0, self.timeout))
            if s is not None:
                self.tcp, self.rr_server = s, cached
                return self.rr_server
        self.query_server()
        if not self.rr_server:
            self.rr_server = FALLBACK_RR
        self.tcp = socket.create_connection(tuple(self.rr_server), timeout=self.timeout)
        return self.rr_server


    def send_tcp(self, name, body=b""):
        self.tcp.sendall(encode_frame(name, body))

    def _tcp_frames(self, wait):
        """Read whatever TCP frames are available within wait seconds."""
        out = []
        end = time.time() + wait
        while True:
            r = decode_frame(self._rx)
            if r:
                out.append((r[0], r[1]))
                self._rx = self._rx[r[2]:]
                continue
            left = end - time.time()
            if left <= 0:
                return out
            rl, _, _ = select.select([self.tcp], [], [], left)
            if not rl:
                return out
            chunk = self.tcp.recv(65536)
            if not chunk:
                raise VoiceError("TCP closed by server")
            self._rx += chunk

    def _await_tcp(self, want, wait=None):
        end = time.time() + (wait or self.timeout)
        while time.time() < end:
            for name, body in self._tcp_frames(min(1.0, max(0.05, end - time.time()))):
                if name == want:
                    return body
                self.events.append(("tcp", name, body))
                if name == "et.session.Kick":
                    raise VoiceError("kicked by server (account logged in elsewhere?)")
        raise VoiceError("timeout waiting for %s" % want)

    def login(self):
        self.send_tcp("et.rr.Login", msg_login(self.account, self.device_id, self.password))
        ack = parse_login_ack(self._await_tcp("et.rr.LoginAck"))
        if ack["result"] != 0:
            raise VoiceError("login failed: %r" % ack)
        self.uid = ack["uid"]
        if self.rr_server:
            self._save_cached_server(self.rr_server)
        return ack

    def query_groups(self):
        """Groups this account belongs to (native et.rr.QueryGroup; REST has no 'list my groups'). Call after login().
        Returns [{"gid", "name", "creator"}, ...]."""
        self.send_tcp("et.rr.QueryGroup", b"")
        return parse_group_list(self._await_tcp("et.rr.QueryGroupAck"))

    def query_invitations(self):
        """Pending group invitations (native et.rr.QueryGroupInvition). Call after login()."""
        self.send_tcp("et.rr.QueryGroupInvition", b"")
        return parse_invitations(self._await_tcp("et.rr.QueryGroupInvitionAck"))

    def join_group(self, gid):
        self.send_tcp("et.rr.JoinGroup", msg_join_group(int(gid)))
        ack = parse_join_group_ack(self._await_tcp("et.rr.JoinGroupAck"))
        if ack["result"] != 0:
            raise VoiceError("join failed: %r" % ack)
        self.gid = int(gid)
        self.media = ack["media"]
        if self.udp is None:
            self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.udp.settimeout(0.2)
        self.udp_ping()
        return ack

    # ---- UDP
    def send_udp_control(self, name, body):
        self.udp.sendto(rtp_pack(PT_CONTROL, 0, 0, self.uid, encode_frame(name, body)), tuple(self.media))

    def udp_ping(self):
        self.send_udp_control("et.net.Ping", msg_ping(_now_ms(), self._udp_seq, self.uid, gid=self.gid))
        self._udp_seq += 1

    def tcp_ping(self):
        self.send_tcp("et.net.Ping", msg_ping(_now_ms(), self._tcp_seq, self.uid, suspend=0))
        self._tcp_seq += 1

    def ping(self):
        """TCP + UDP ping; returns round-trip seconds for the UDP Pong (None if no pong within timeout)."""
        self.tcp_ping()
        while self._udp_recv(0.05):
            pass
        t = time.time()
        ts = _now_ms()
        self.send_udp_control("et.net.Ping", msg_ping(ts, self._udp_seq, self.uid, gid=self.gid))
        self._udp_seq += 1
        self._last_ping = t
        end = t + self.timeout
        while time.time() < end:
            ev = self._udp_recv(0.2)
            if ev and ev[0] == "ctl" and ev[1] == "et.net.Pong" and _one(pb_decode(ev[2]), 1) == ts:
                return time.time() - t
        return None

    def _udp_recv(self, wait):
        self.udp.settimeout(wait)
        try:
            data, addr = self.udp.recvfrom(4096)
        except socket.timeout:
            return None
        try:
            p = rtp_unpack(data)
            if p["pt"] == PT_CONTROL:
                r = decode_frame(p["payload"])
                return ("ctl", r[0], r[1]) if r else None
        except (ValueError, FrameError):
            return None          # junk / corrupt datagram: ignore
        return ("media", p)

    def _keepalive(self, speaking_other):
        now = time.time()
        if now - self._last_ping > 17.5:
            self.tcp_ping()
            self.udp_ping()
            self._last_ping = now
        if speaking_other and now - self._last_hb > 5:
            self.send_udp_control("et.net.HeartBeat", msg_heartbeat(_now_ms(), self._hb_seq, self.uid, self.gid))
            self._hb_seq += 1
            self._last_hb = now

    def listen(self, duration=None, out_dir=".", stop=None, decode=True):
        """Receive transmissions; yields one dict per finished speech (MemberLostMic fields + "amr" bytes,
        + "t_lost" = time.time() when the end-of-speech notice arrived, + "wav" path when decode=True).
        decode=False skips the WAV conversion (use for low-latency pipelines that decode in memory)."""
        end = time.time() + duration if duration else None
        cur = {}
        talkers = {}
        while not (stop and stop()) and not (end and time.time() > end):
            self._keepalive(bool(talkers))
            for name, body in self._tcp_frames(0):
                self.events.append(("tcp", name, body))
            ev = self._udp_recv(0.2)
            if not ev:
                continue
            if ev[0] == "media":
                cur.setdefault(ev[1]["ssrc"], []).append(ev[1])
            elif ev[1] == "et.aud.MemberGetMic":
                m = parse_mic(ev[2])
                talkers[m["uid"]] = m
                cur[m["uid"]] = []
                self._last_hb = 0
            elif ev[1] == "et.aud.MemberLostMic":
                m = parse_mic(ev[2], lost=True)
                m["t_lost"] = time.time()
                talkers.pop(m["uid"], None)
                amr = reassemble(cur.pop(m["uid"], []))
                if amr and m["uid"] != self.uid:
                    m["amr"] = amr
                    if decode:
                        m["wav"] = amr_to_wav(amr, os.path.join(out_dir, "rx-%s-%s.wav" % (m["uid"], m["sid"])))
                yield m
            else:
                self.events.append(("udp", ev[1], ev[2]))

    def talk(self, amr_bytes, pace=True, tail_ms=600):
        """Request the floor, stream AMR frames (100 ms packets), release. LIVE TX -- get the owner's OK first.

        tail_ms: silence (AMR NO_DATA frames, 0x7c) appended and paced before Release. The app itself keeps
        sending DTX frames briefly after speech; releasing right after the last speech packet cut off the end
        of the clip on the radio (live test 2026-12-13). tail_ms=0 restores the old behaviour."""
        timing = {"t_request": time.time()}
        self.send_udp_control("et.aud.Request", msg_aud_request(self.gid, self.uid))
        sid = None
        end = time.time() + self.timeout
        while time.time() < end and sid is None:
            ev = self._udp_recv(0.2)
            if ev and ev[0] == "ctl" and ev[1] == "et.aud.RequestAck":
                ack = parse_aud_ack(ev[2])
                if ack["result"] != 0:
                    raise VoiceError("floor denied: %r" % ack)
                sid = ack["sid"]
                timing["t_granted"] = time.time()
        if sid is None:
            raise VoiceError("no RequestAck")
        if tail_ms:
            frames = list(amr_frames(amr_bytes))
            pad = (-len(frames)) % FRAMES_PER_PACKET
            amr_bytes = amr_bytes + b"\x7c" * (pad + int(round(tail_ms / 20.0)))
        t0 = time.time()
        n = 0
        try:
            for pkt in media_packets(amr_bytes, self.uid):
                if pace:
                    delay = t0 + n * 0.1 - time.time()
                    if delay > 0:
                        time.sleep(delay)
                self.udp.sendto(pkt, tuple(self.media))
                if n == 0:
                    timing["t_first_packet"] = time.time()
                n += 1
        finally:
            self.send_udp_control("et.aud.Release", msg_aud_release(sid, self.gid, self.uid))
        rel = None
        end = time.time() + self.timeout
        while time.time() < end and rel is None:
            ev = self._udp_recv(0.2)
            if ev and ev[0] == "ctl" and ev[1] == "et.aud.ReleaseAck":
                rel = parse_aud_ack(ev[2])
        timing["t_end"] = time.time()
        return {"sid": sid, "packets": n, "release": rel, "timing": timing}

    def talk_file(self, path, bitrate=DEFAULT_BITRATE, tail_ms=600):
        return self.talk(wav_to_amr(path, bitrate), tail_ms=tail_ms)

    def close(self):
        for s in (self.tcp, self.udp):
            if s:
                try:
                    s.close()
                except OSError:
                    pass
        self.tcp = self.udp = None
