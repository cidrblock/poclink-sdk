"""Offline tests for poclink.bots (no network)."""
import json

import pytest

from poclink import bots as B

ME, PEER = 111, 222


class Clock(object):
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_offer_accept_reject_parsing():
    assert B.format_offer() == "PROTO? poclink-json/1"
    assert B.format_offer([2, 1]) == "PROTO? poclink-json/1,poclink-json/2"
    assert B.parse_offer("PROTO? poclink-json/1,poclink-json/2") == [1, 2]
    assert B.parse_offer("PROTO? other/9,poclink-json/1") == [1]
    assert B.parse_offer("PROTO? other/9") == []
    assert B.parse_offer("hello there") is None
    assert B.parse_accept("PROTO OK poclink-json/1") == 1
    assert B.parse_accept("PROTO OK nope/1") is None
    assert B.parse_accept("PROTO NO") is None
    assert B.is_reject(" PROTO NO ") and not B.is_reject("PROTO NOPE")


def test_envelope_roundtrip_and_validation():
    env = B.new_envelope("text", {"msg": "h\u00e9llo \"q\""}, ME, to=PEER, re_="abc")
    line = B.encode_line(env)
    assert line.startswith("PJ1 ") and "\n" not in line and line.isascii()
    assert B.decode_line(line) == env
    bad = [
        "PJ1 not json", "PJ1 []", "PJ1 {}", "hello", "PJ2 " + line[4:], None,
        'PJ1 {"v":2,"id":"a","ts":1,"from":1,"type":"x","body":{}}',
        'PJ1 {"v":1,"id":"a","ts":1,"from":"1","type":"x","body":{}}',
        'PJ1 {"v":1,"id":"a","ts":1,"from":true,"type":"x","body":{}}',
        'PJ1 {"v":1,"id":"a","ts":1,"from":1,"type":"X Y","body":{}}',
        'PJ1 {"v":1,"id":"a","ts":1,"from":1,"type":"x","body":[1]}',
        'PJ1 {"v":1,"id":"","ts":1,"from":1,"type":"x","body":{}}',
        'PJ1 {"v":1,"id":"a","ts":1,"from":1,"to":"x","type":"x","body":{}}',
    ]
    for b in bad:
        assert B.decode_line(b) is None, b
    ok = B.decode_line('PJ1 {"v":1,"id":"a","ts":1,"from":1,"type":"x"}')
    assert ok["body"] == {}


def test_malformed_is_never_evaluated():
    assert B.decode_line('PJ1 __import__("os").system("true")') is None
    assert B.decode_line("PJ1 " + "[" * 10000) is None


def test_chunking_roundtrip():
    env = B.new_envelope("feedback", {"text": "x\"\\y " * 300}, ME)
    lines = B.chunk_lines(env, 400)
    assert len(lines) > 1 and all(len(l) <= 400 for l in lines)
    asm = B.Reassembler()
    out = None
    for l in reversed(lines):                       # out of order is fine
        e = B.decode_line(l)
        assert e["type"] == "chunk" and e["from"] == ME
        out = asm.add(e) or out
    assert out == env
    assert B.chunk_lines(B.new_envelope("ping", {}, ME), 400)[0].startswith("PJ1 ")
    with pytest.raises(B.ProtocolError):
        B.chunk_lines(env, 100)


def test_reassembler_rejects_junk_and_expires():
    clk = Clock()
    asm = B.Reassembler(ttl=10, clock=clk)
    def ch(part, of, data, cid="c1", frm=PEER):
        return {"v": 1, "id": "x", "ts": 1, "from": frm, "to": None, "type": "chunk",
                "body": {"cid": cid, "part": part, "of": of, "data": data}}
    assert asm.add(ch(0, 2, "a")) is None
    assert asm.add(ch(3, 2, "a")) is None
    assert asm.add(ch(1, 2, 5)) is None
    assert asm.add(ch(1, 2, "PJ1 {")) is None
    clk.t += 11
    assert asm.add(ch(2, 2, "}")) is None             # part 1 expired -> incomplete
    whole = B.encode_line(B.new_envelope("ping", {}, PEER))
    assert asm.add(ch(1, 2, whole[:10], cid="c2")) is None
    assert asm.add(ch(2, 2, whole[10:], cid="c2"))["type"] == "ping"
    # claimed sender must match the inner envelope
    other = B.encode_line(B.new_envelope("ping", {}, 999))
    assert asm.add(ch(1, 1, other, cid="c3")) is None


def test_handshake_offer_idempotent_timeout_and_accept():
    clk = Clock()
    hs = B.Handshake(timeout=30, clock=clk)
    assert hs.make_offer() == "PROTO? poclink-json/1"
    assert hs.make_offer() is None                      # pending -> idempotent
    clk.t += 10
    assert hs.on_text(PEER, "PROTO OK poclink-json/1") == (None, "agreed")
    assert hs.agreed(PEER) and hs.agreed() == [PEER]
    clk.t += 100
    assert hs.tick() is False and not hs.fallback       # someone agreed -> no fallback
    assert hs.make_offer() is not None                  # expired -> may re-offer

    hs2 = B.Handshake(timeout=30, clock=clk)
    hs2.make_offer()
    clk.t += 31
    assert hs2.tick() is True and hs2.fallback and not hs2.agreed()
    assert hs2.make_offer() is not None and not hs2.fallback


def test_handshake_incoming_offer_and_reject():
    hs = B.Handshake(versions=(1, 2))
    assert hs.on_text(PEER, "PROTO? poclink-json/1,poclink-json/2") == ("PROTO OK poclink-json/2", "offer-accepted")
    assert hs.on_text(PEER, "PROTO? poclink-json/1")[0] == "PROTO OK poclink-json/1"      # re-offer: idempotent
    assert hs.peers[PEER]["version"] == 1
    assert hs.on_text(333, "PROTO? poclink-json/7") == ("PROTO NO", "offer-rejected")
    assert not hs.agreed(333)
    no = B.Handshake(auto_accept=False)
    assert no.on_text(PEER, "PROTO? poclink-json/1") == ("PROTO NO", "offer-rejected")
    # unsolicited accept/NO are ignored
    assert B.Handshake().on_text(PEER, "PROTO OK poclink-json/1") == (None, None)
    h3 = B.Handshake()
    h3.make_offer()
    assert h3.on_text(PEER, "PROTO NO") == (None, "rejected") and not h3.agreed(PEER)


class Wire(object):
    """In-memory group: two BotLinks share one record list."""

    def __init__(self):
        self.recs = []

    def link(self, uid, **kw):
        cursor = {"i": 0}
        def send(text):
            self.recs.append({"id": "r%d" % len(self.recs), "uid": uid, "content": text, "type": 1})
        def fetch():
            new = self.recs[cursor["i"]:]
            cursor["i"] = len(self.recs)
            return new
        return B.BotLink(None, 1, uid, send_text=send, fetch=fetch, **kw)


def test_botlink_end_to_end_ping_and_feedback():
    w = Wire()
    a, b = w.link(ME), w.link(PEER)
    got = []
    b.on("feedback", lambda env, l: got.append(env["body"]))
    with pytest.raises(B.ProtocolError):
        a.send("ping", {})                            # before handshake
    assert a.offer() is True and a.offer() is False   # idempotent
    b.step()                                          # b answers the offer
    assert w.recs[-1]["content"] == "PROTO OK poclink-json/1"
    a.step()
    assert a.peers == [PEER] and b.peers == [ME]
    ping = a.send("ping", {"t": 5})
    b.step()
    pong = [d for d in a.step() if d["type"] == "pong"]
    assert pong and pong[0]["re"] == ping["id"] and pong[0]["body"] == {"t": 5}
    long_text = "feedback " * 200
    a.send("feedback", {"text": long_text})           # chunked
    assert sum(1 for r in w.recs if r["content"].startswith("PJ1 ") and '"type":"chunk"' in r["content"]) > 1
    b.step()
    assert got == [{"text": long_text}]
    acks = [d for d in a.step() if d["type"] == "ack"]
    assert len(acks) == 1


def test_botlink_ignores_spoof_malformed_and_non_agreed():
    w = Wire()
    b = w.link(PEER)
    seen = []
    b.on("*", lambda env, l: seen.append(env))
    # not agreed yet: ignored
    assert b.feed(ME, B.encode_line(B.new_envelope("ping", {}, ME))) == []
    b.feed(ME, "PROTO? poclink-json/1")
    # spoofed "from"
    assert b.feed(ME, B.encode_line(B.new_envelope("ping", {}, 999))) == []
    assert b.feed(ME, "PJ1 garbage") == []
    assert b.feed(ME, None) == []
    # addressed to someone else
    assert b.feed(ME, B.encode_line(B.new_envelope("ping", {}, ME, to=12345))) == []
    assert seen == []
    assert len(b.feed(ME, B.encode_line(B.new_envelope("text", {"msg": "hi", "ack": False}, ME)))) == 1


def test_botlink_unknown_type_replies_error_once():
    w = Wire()
    a, b = w.link(ME), w.link(PEER)
    a.offer(); b.step(); a.step()
    a.send("weird", {})
    b.step()
    errs = [d for d in a.step() if d["type"] == "error"]
    assert errs and errs[0]["body"]["code"] == "unknown_type"
    assert b.step() == []                              # error is not answered -> no loop


def test_botlink_rest_transport_uses_client(monkeypatch):
    calls = []

    class Msgs(object):
        def send_text(self, uid, gid, text):
            calls.append((uid, gid, text))

    hist = [[{"id": "a", "createAt": 1, "type": 1, "content": "old", "uid": 9}],
            [{"id": "b", "createAt": 2, "type": 1, "content": "PROTO? poclink-json/1", "uid": PEER},
             {"id": "v", "createAt": 3, "type": 0, "path": "x.amr", "uid": PEER}]]

    class Rec(object):
        def history(self, gid, **kw):
            return hist.pop(0) if hist else []

    class C(object):
        messages, records = Msgs(), Rec()

    link = B.BotLink(C(), 77, ME)
    assert link.step() == []                           # first poll only sets the cursor
    link.step()
    assert calls == [(ME, 77, "PROTO OK poclink-json/1")] and link.peers == [PEER]
