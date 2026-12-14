"""Offline tests for poclink.voice using frames captured from the real app (capture1, 2026-12-13).
Vectors contain only shadow-account ids and group names; no tokens, device ids or login frames."""
import struct

from poclink import voice as V

VEC = {'et.net.Ping': '0000001f000c65742e6e65742e50696e6700088ffcd772100018bbc90a200051e403e8', 'et.net.Pong': '00000025000c65742e6e65742e506f6e6700088ffcd772100018bbc90a200030c6c2fcd806bf5a0c86', 'et.rr.JoinGroup': '00000026001065742e72722e4a6f696e47726f75700008979180979cbeacbb1018652069206576b00490', 'et.rr.JoinGroupAck': '00000090001365742e72722e4a6f696e47726f757041636b00080012730a5b08979180979cbeacbb10120b676220747261696e696e67180120a98306280130ffd1a5ff0738c80140004a04080210025001680078008001048a010c08001000180022002800300090013c9801bbb8fcd806a20100b80100d0010010aca8abd40118d210220b080010001800208080800804c72879', 'et.rr.QueryGroup': '00000017001165742e72722e517565727947726f7570003c420665', 'udp:et.aud.Request': '80640000000000000002a4bb00000027000f65742e6175642e526571756573740008979180979cbeacbb1010bbc90a186520006a6d02e2', 'udp:et.aud.MemberGetMic': '8064000000000000c2e0089700000049001465742e6175642e4d656d6265724765744d69630008979180979cbeacbb1018bbc90a208ca3e2a1a1beac9b10286530003a1169645f776368323738386e786d686d7761ab5d1af3', 'udp:et.aud.RequestAck': '8064000000000000c2e008970000002e001265742e6175642e5265717565737441636b00080010979180979cbeacbb10188ca3e2a1a1beac9b1043d51150', 'media_tx': '806500010000f0200002a4bb24633c67e0001ff501f0fc3f771861860000000024374de7e0001f3d01f0fc3f771861860000000024363c67e0001f3d01f0fc3f771861860000000024ff4de7e0001f3d01f0fc3f771861860000000024363c67e0001f3d01f0fc3f7718618600000000', 'udp:et.aud.Release': '80640000000000000002a4bb0000002d000f65742e6175642e52656c6561736500088ca3e2a1a1beac9b1010979180979cbeacbb1018bbc90a67650084', 'udp:et.aud.MemberLostMic': '8064000000000000c2e0089700000054001565742e6175642e4d656d6265724c6f73744d69630008979180979cbeacbb1010bbc90a188ca3e2a1a1beac9b1020652a0808e419102218d90f30003a1169645f776368323738386e786d686d7761d9a71dd2'}
GID = 1186331203773401239
UID = 173243


def b(k):
    return bytes.fromhex(VEC[k])


def test_tcp_frames_roundtrip_and_checksums():
    for k in ("et.net.Ping", "et.rr.JoinGroup", "et.rr.QueryGroup"):   # client->server: signed adler
        name, body, n = V.decode_frame(b(k))
        assert name == k and n == len(b(k))
        assert V.encode_frame(name, body) == b(k)
    for k in ("et.net.Pong", "et.rr.JoinGroupAck"):                    # server->client: std adler
        assert V.decode_frame(b(k))[0] == k


def test_bad_checksum_rejected():
    f = bytearray(b("et.net.Ping"))
    f[-1] ^= 1
    try:
        V.decode_frame(bytes(f))
        assert False
    except V.FrameError:
        pass


def test_builders_match_capture():
    assert V.decode_frame(b("et.rr.JoinGroup"))[1] == V.msg_join_group(GID)
    req = V.rtp_unpack(b("udp:et.aud.Request"))
    assert req["pt"] == 100 and req["ssrc"] == UID
    assert V.decode_frame(req["payload"])[1] == V.msg_aud_request(GID, UID)
    rel = V.decode_frame(V.rtp_unpack(b("udp:et.aud.Release"))["payload"])[1]
    sid = V.pb_decode(rel)[1][0]
    assert V.msg_aud_release(sid, GID, UID) == rel
    ping = V.pb_decode(V.decode_frame(b("et.net.Ping"))[1])
    assert V.msg_ping(ping[1][0], ping[2][0], UID, suspend=0) == V.decode_frame(b("et.net.Ping"))[1]


def test_parsers():
    ack = V.parse_join_group_ack(V.decode_frame(b("et.rr.JoinGroupAck"))[1])
    assert ack["media"] == ("44.212.138.26", 21000) and ack["gid"] == GID and ack["result"] == 0
    ra = V.parse_aud_ack(V.decode_frame(V.rtp_unpack(b("udp:et.aud.RequestAck"))["payload"])[1])
    assert ra["result"] == 0 and ra["gid"] == GID and ra["sid"]
    lost = V.parse_mic(V.decode_frame(V.rtp_unpack(b("udp:et.aud.MemberLostMic"))["payload"])[1], lost=True)
    assert lost["uid"] == UID and lost["elapsed_ms"] == 3300 and lost["packets"] == 34
    got = V.parse_mic(V.decode_frame(V.rtp_unpack(b("udp:et.aud.MemberGetMic"))["payload"])[1])
    assert got["uid"] == UID and got["sid"] == lost["sid"]


def test_media_packet_rebuild():
    p = V.rtp_unpack(b("media_tx"))
    assert p["pt"] == 101 and p["ssrc"] == UID
    frames = list(V.amr_frames(p["payload"]))
    assert len(frames) == 5 and all(ft == 4 for ft, _ in frames)
    pkts = list(V.media_packets(p["payload"], UID, seq0=p["seq"], ts0=p["ts"]))
    assert pkts == [b("media_tx")]
    two = list(V.media_packets(p["payload"] * 2, UID, seq0=1, ts0=0))
    assert [V.rtp_unpack(x)["ts"] for x in two] == [0, 800]


def test_reassemble_seq_wrap():
    pk = [{"seq": 65535, "payload": b"a"}, {"seq": 0, "payload": b"b"}, {"seq": 65534, "payload": b"z"}]
    assert V.reassemble([pk[2], pk[0], pk[1]]) == b"zab"
    assert V.reassemble([pk[2], pk[1], pk[0]]) == b"zab"



def test_talk_against_fake_media_server():
    """Full talk() flow over loopback UDP: Request -> RequestAck, paced media, Release -> ReleaseAck."""
    import socket
    import threading
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    got = []

    def serve():
        srv.settimeout(5)
        while True:
            try:
                data, addr = srv.recvfrom(4096)
            except socket.timeout:
                return
            p = V.rtp_unpack(data)
            got.append(p)
            if p["pt"] == 100:
                name, body, _ = V.decode_frame(p["payload"])
                if name in ("et.aud.Request", "et.aud.Release"):
                    ack = V.pb_encode([(1, 0), (2, GID), (3, 777)])
                    srv.sendto(V.rtp_pack(100, 0, 0, 0xC2E00897, V.encode_frame(name + "Ack", ack)), addr)
                    if name == "et.aud.Release":
                        return

    t = threading.Thread(target=serve)
    t.start()
    v = V.VoiceSession("1", timeout=3)
    v.uid, v.gid, v.media = UID, GID, srv.getsockname()
    v.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    amr = V.rtp_unpack(b("media_tx"))["payload"] * 3
    res = v.talk(amr, pace=False, tail_ms=0)
    t.join()
    v.close()
    srv.close()
    assert res["sid"] == 777 and res["packets"] == 3 and res["release"]["result"] == 0
    names = [V.decode_frame(p["payload"])[0] if p["pt"] == 100 else "media" for p in got]
    assert names == ["et.aud.Request", "media", "media", "media", "et.aud.Release"]
    assert all(p["ssrc"] == UID for p in got)


def test_wav_to_amr_encoder(tmp_path):
    import shutil
    import subprocess
    import pytest
    ff = V._ffmpeg()
    if not shutil.which(ff) or b"libopencore_amrnb" not in subprocess.run(
            [ff, "-hide_banner", "-encoders"], capture_output=True).stdout:
        pytest.skip("ffmpeg AMR-NB encoder not available")
    wav = str(tmp_path / "tone.wav")
    subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-ar", "8000", wav], check=True)
    amr = V.wav_to_amr(wav, bitrate="7.4k")
    fts = [ft for ft, _ in V.amr_frames(amr)]
    assert 50 <= len(fts) <= 52 and set(fts) == {4}          # 1 s of 20 ms frames at 7.4 kbit/s (+encoder padding)
    assert len(list(V.media_packets(amr, UID))) == (len(fts) + 4) // 5


def test_talk_tail_padding(monkeypatch):
    """talk() appends NO_DATA silence frames before Release when tail_ms > 0."""
    import socket
    import threading
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    media = []

    def serve():
        srv.settimeout(5)
        while True:
            try:
                data, addr = srv.recvfrom(4096)
            except socket.timeout:
                return
            p = V.rtp_unpack(data)
            if p["pt"] == 101:
                media.append(p["payload"])
            else:
                name, body, _ = V.decode_frame(p["payload"])
                if name in ("et.aud.Request", "et.aud.Release"):
                    ack = V.pb_encode([(1, 0), (2, GID), (3, 777)])
                    srv.sendto(V.rtp_pack(100, 0, 0, 1, V.encode_frame(name + "Ack", ack)), addr)
                    if name == "et.aud.Release":
                        return

    t = threading.Thread(target=serve)
    t.start()
    v = V.VoiceSession("1", timeout=3)
    v.uid, v.gid, v.media = UID, GID, srv.getsockname()
    v.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    amr = V.rtp_unpack(b("media_tx"))["payload"] * 2
    res = v.talk(amr, pace=False, tail_ms=600)
    t.join()
    v.close()
    srv.close()
    fts = [ft for ft, _ in V.amr_frames(b"".join(media))]
    assert res["packets"] == 2 + 6 and fts[:10] == [4] * 10 and set(fts[10:]) == {15} and len(fts[10:]) == 30


# ---------------------------------------------------------------- maintainer additions (group list, defaults)


def test_parse_group_list_and_invitations():
    g1 = V.pb_encode([(1, GID), (2, "gb training"), (4, 98729)])
    g2 = V.pb_encode([(1, 2222222222222222222), (2, "test group"), (4, 4242)])
    ack = V.pb_encode([(1, [("msg", [(1, GID), (2, "gb training"), (4, 98729)]),
                            ("msg", [(1, 2222222222222222222), (2, "test group"), (4, 4242)])])])
    assert g1 and g2
    assert V.parse_group_list(ack) == [{"gid": GID, "name": "gb training", "creator": 98729},
                                       {"gid": 2222222222222222222, "name": "test group", "creator": 4242}]
    assert V.parse_group_list(b"") == []
    inv = V.pb_encode([(1, [("msg", [(1, 5), (3, "a@x"), (4, "b@x"), (5, GID), (6, "join us"), (7, 1)])])])
    assert V.parse_invitations(inv)[0]["gid"] == GID and V.parse_invitations(inv)[0]["msg"] == "join us"
    assert V.parse_invitations(b"") == []


def test_query_groups_sends_native_request(monkeypatch):
    sent = []
    s = V.VoiceSession("<numeric-account>")
    monkeypatch.setattr(s, "send_tcp", lambda name, body=b"": sent.append((name, body)))
    ack = V.pb_encode([(1, [("msg", [(1, GID), (2, "g")])])])
    monkeypatch.setattr(s, "_await_tcp", lambda want, wait=None: ack if want == "et.rr.QueryGroupAck" else b"")
    assert s.query_groups() == [{"gid": GID, "name": "g", "creator": None}]
    assert s.query_invitations() == []
    assert sent == [("et.rr.QueryGroup", b""), ("et.rr.QueryGroupInvition", b"")]


def test_default_tx_bitrate_is_12k2():
    assert V.DEFAULT_BITRATE == "12.2k"
    import inspect
    assert inspect.signature(V.wav_to_amr).parameters["bitrate"].default == "12.2k"
    assert inspect.signature(V.VoiceSession.talk_file).parameters["bitrate"].default == "12.2k"
    assert "length_scale" in inspect.signature(V.speak_to_amr).parameters
    assert inspect.signature(V.speak_to_amr).parameters["length_scale"].default > 1.0


def test_default_encode_is_mr122(tmp_path):
    import shutil
    import subprocess
    import pytest
    ff = V._ffmpeg()
    if not shutil.which(ff) or b"libopencore_amrnb" not in subprocess.run(
            [ff, "-hide_banner", "-encoders"], capture_output=True).stdout:
        pytest.skip("ffmpeg AMR-NB encoder not available")
    wav = str(tmp_path / "tone.wav")
    subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-ar", "8000", wav], check=True)
    fts = [ft for ft, _ in V.amr_frames(V.wav_to_amr(wav))]
    assert set(fts) == {7}                                # MR122
    fts = [ft for ft, _ in V.amr_frames(V.wav_to_amr(wav, filters=V.SPEECH_FILTERS))]
    assert set(fts) == {7}


# ---------------------------------------------------------------- requests from the far-side bot (2026-12-13)


def test_is_protocol_line():
    from poclink import bots as B, is_protocol_line
    for t in ("PROTO? poclink-json/1", "PROTO? poclink-json/1,poclink-json/2", " PROTO OK poclink-json/1 ", "PROTO NO",
              'PJ1 {"v":1}', "PJ1 not json"):
        assert is_protocol_line(t), t
    for t in ("hello", "", "protocol?", "PROTO OK nope/1", "PJ10 x", None, 5):
        assert not is_protocol_line(t), t
    assert B.is_protocol_line("PROTO NO")


def test_messages_history_alias(tmp_path):
    calls = []

    class C(object):
        class records(object):
            @staticmethod
            def history(gid, size=20, cursor=None, newer=None, record_type=None, uid=None):
                calls.append((gid, size, record_type))
                return [{"id": "x"}]
    from poclink.api import MessagesAPI
    m = MessagesAPI.__new__(MessagesAPI)
    m.c = C()
    assert m.history(5, size=3, record_type=4) == [{"id": "x"}]
    assert calls == [(5, 3, 4)]


def test_bitrate_logged_once(tmp_path, caplog):
    import logging
    import shutil
    import subprocess
    import pytest
    ff = V._ffmpeg()
    if not shutil.which(ff) or b"libopencore_amrnb" not in subprocess.run(
            [ff, "-hide_banner", "-encoders"], capture_output=True).stdout:
        pytest.skip("ffmpeg AMR-NB encoder not available")
    wav = str(tmp_path / "t.wav")
    subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3", "-ar", "8000", wav], check=True)
    V._bitrate_logged = False
    with caplog.at_level(logging.INFO, logger="poclink.voice"):
        V.wav_to_amr(wav)
        V.wav_to_amr(wav)
    msgs = [r.getMessage() for r in caplog.records if "bitrate" in r.getMessage()]
    assert len(msgs) == 1 and "12.2k" in msgs[0]


class _Sock(object):
    def close(self):
        pass


def _session(tmp_path, **kw):
    return V.VoiceSession("<numeric-account>", server_cache=str(tmp_path / "rr.json"), **kw)


def test_connect_uses_cached_server_first(tmp_path, monkeypatch):
    s = _session(tmp_path)
    s._save_cached_server(("10.0.0.9", 11000))
    tried, queried = [], []
    monkeypatch.setattr(V.socket, "create_connection", lambda addr, timeout=None: tried.append((addr, timeout)) or _Sock())
    monkeypatch.setattr(s, "query_server", lambda *a, **k: queried.append(1))
    assert s.connect() == ("10.0.0.9", 11000)
    assert tried == [(("10.0.0.9", 11000), 3.0)] and queried == []


def test_connect_falls_back_when_cached_server_dead(tmp_path, monkeypatch):
    s = _session(tmp_path)
    s._save_cached_server(("10.0.0.9", 11000))
    def conn(addr, timeout=None):
        if tuple(addr) == ("10.0.0.9", 11000):
            raise OSError("refused")
        return _Sock()
    monkeypatch.setattr(V.socket, "create_connection", conn)
    monkeypatch.setattr(s, "query_server", lambda *a, **k: None)     # dispatcher gives nothing -> FALLBACK_RR
    assert s.connect() == V.FALLBACK_RR


def test_connect_without_cache_uses_dispatcher_then_fallback(tmp_path, monkeypatch):
    s = _session(tmp_path)
    monkeypatch.setattr(V.socket, "create_connection", lambda addr, timeout=None: _Sock())
    seen = []
    def qs(*a, **k):
        seen.append(1)
        s.rr_server = ("10.0.0.5", 11000)
        return {}
    monkeypatch.setattr(s, "query_server", qs)
    assert s.connect() == ("10.0.0.5", 11000) and seen == [1]
    assert s._load_cached_server() is None            # cached only after a successful login


def test_server_cache_disabled_and_corrupt(tmp_path, monkeypatch):
    s = V.VoiceSession("<numeric-account>", server_cache=None)
    assert s._load_cached_server() is None
    s._save_cached_server(("1.2.3.4", 1))
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    s2 = V.VoiceSession("<numeric-account>", server_cache=str(bad))
    assert s2._load_cached_server() is None


def test_cache_saved_after_successful_login(tmp_path, monkeypatch):
    s = _session(tmp_path)
    s.rr_server = ("10.0.0.7", 11000)
    monkeypatch.setattr(s, "send_tcp", lambda *a: None)
    monkeypatch.setattr(s, "_await_tcp", lambda *a, **k: V.pb_encode([(1, 0)]))
    s.login()
    assert s._load_cached_server() == ("10.0.0.7", 11000)


def test_dispatcher_timeout_is_short(tmp_path, monkeypatch):
    s = _session(tmp_path)
    timeouts = []
    def conn(addr, timeout=None):
        timeouts.append(timeout)
        raise OSError("x")
    monkeypatch.setattr(V.socket, "create_connection", conn)
    assert s.query_server() is None
    assert timeouts and all(t == 3.0 for t in timeouts)
