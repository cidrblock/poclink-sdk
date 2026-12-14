# POCLINK voice / PTT protocol

> Status (2026-12-13): the protocol is **reconstructed from a PCAPdroid capture** (a PCAPdroid capture, not included in this repo) and implemented in `poclink/voice.py`. Every client message the app sent in the capture is rebuilt **byte-for-byte** by the SDK (Login, JoinGroup, Ping, HeartBeat, aud.Request, aud.Release, and the media packets). **Live-verified:** TCP login, JoinGroup, and UDP ping/pong with the shadow account. Live talk (TX) was later verified in both directions (see below).

## Transport

| Leg | Where | What |
|---|---|---|
| Dispatcher | `disp(-us).poclink.com:9099` TCP (44.212.138.26) | `et.disp.QueryServer` → rr server list. **Not in the capture.** The live server accepts TCP and then closes on our guessed request. The SDK falls back to the captured rr address. |
| rr / session | **TCP 18.209.208.116:11000** | login, groups, members, contacts, Deliver (LBS reports), pings |
| media | **UDP 44.212.138.26:21000** (from JoinGroupAck) | RTP-wrapped control (PT 100) and AMR-NB audio (PT 101) |

There is no TLS and no encryption. Everything is plaintext protobuf.

## Framing (TCP, and the payload of UDP PT 100)

```
uint32_be len          # bytes after this field
uint16_be name_len     # incl. NUL
char      name[]\0     # "et.rr.Login"
bytes     protobuf
uint32_be checksum     # Adler-32 over [len .. end of protobuf]
```

The checksum differs by direction. Client→server uses a **signed-char Adler-32** (bytes ≥0x80 are added as negative, then reduced mod 65521 per byte). Server→client uses standard zlib Adler-32. The SDK sends the signed variant and accepts either.

## UDP / RTP

A 12-byte RFC 3550 header with V=2, no marker, and **SSRC = sender uid**.

* **PT 100**: control frame. seq=0, ts=0. Server SSRC 0xc2e00897.
* **PT 101**: AMR-NB. The payload is **5 storage-format frames** (TOC byte + speech bits), 100 ms per packet, seq +1, ts +800. DTX NO_DATA frames are 1 byte each. The phone app sends 7.4 kbit/s (FT4); the SDK defaults to 12.2 kbit/s (FT7), which the server relays fine and which was clearer for speech-to-text listeners. The POC-2 radio sends 10.2 kbit/s (FT6).
* What arrives on the wire for one transmission is **byte-identical to the history file** `{soundRecord}/audio/file/{path}` for that speech. Checked for both captured transmissions: 2009 bytes (TX) and 5358 bytes (RX), equal to `SpeechInfo.media_bytes`.

## Messages and field numbers (verified)

The DWARF struct order ⇒ sequential numbering guess was **correct for every message seen**, except `MemberGetMic`, which uses 1 gid, 3 uid, 4 sid, 5 payload, 7 name.

| Message | Leg | Fields as sent |
|---|---|---|
| et.rr.Login | TCP | 1 auth{1 account, 4 pri = **UPPER(MD5("1"))**, 5 role=0}; 2 client{1 ctx="std", 3 version="4061006.0.2-20260623-b2c-release", 4 support_invite=1}; 3 device{1 os="Android-App", 2 device_id (16-hex Android ID), 3 cards[{1 operator,2,3,4}]} |
| et.rr.LoginAck | TCP | 1 result, 3 self(User{1 uid, 2 account, 3 name, …, 13 configure, 21 func_switchs[]}), 4 conf, 5 pri |
| et.rr.JoinGroup | TCP | 1 gid, 3 expect_pt=101, 4 accept_pt=[105,101] |
| et.rr.JoinGroupAck | TCP | 1 result, 2 gruntime{1 group{1 gid, 2 name, …}, 2 ip (uint32 **little-endian**), 3 port (**byte-swapped** u16: 2130 ⇒ 21000)} |
| et.net.Ping / Pong | TCP + UDP | 1 timestamp (ms counter), 2 seq, 3 uid, 4 suspend (TCP), 5 gid (UDP). Pong echoes 1 and 3, and adds 6 ts_res (TCP) |
| et.net.HeartBeat | UDP | 1 timestamp, 2 seq, 3 uid, 4 gid. Sent every 5 s while someone else is talking |
| et.aud.Request | UDP | 1 gid, 2 uid, 3 payload=101, 4 type=0 |
| et.aud.RequestAck / ReleaseAck | UDP | 1 result, 2 gid, 3 sid |
| et.aud.Release | UDP | 1 sid, 2 gid, 3 uid |
| et.aud.MemberGetMic | UDP | 1 gid, 3 uid, 4 sid, 5 payload, 7 name |
| et.aud.MemberLostMic | UDP | 1 gid, 2 uid, 3 sid, 4 payload, 5 speech_info{1 elapsed_ms, 2 pkg_count, 3 media_bytes}, 7 name |

`VoiceSession.query_groups()` sends `et.rr.QueryGroup` with an **empty body** after login and gets `QueryGroupAck{groups[]}` (the list of groups the account belongs to; verified live). `query_invitations()` does the same with `et.rr.QueryGroupInvition`.

The app also sends `et.rr.QueryGroup/QueryListenGroup/QueryContacts/QueryUserNotes/QueryMembers/QueryUserGroups/QueryDeviceMembers/QueryUserStatus` (body = uid or gid), and `et.rr.Deliver` carrying `terminal.lbs.et.lbs.Report` location reports.

### Authentication note (security)

Native login carries **no secret**: just the numeric account plus MD5 of the constant `"1"` (`Account.login(account, "1")`). The REST token is not used. Anyone who knows an account number can probably open a PTT session as that user. This has not been tested against any other account and must not be.

## Sequences (from capture, times relative)

* **Login/join:** TCP connect → Login → LoginAck (0.1 s) → queries → JoinGroup → JoinGroupAck (0.25 s) → UDP Ping → Pong. This registers the NAT mapping for media.
* **Keepalive:** a Ping on TCP and on UDP every **~17.5 s**, plus a UDP HeartBeat every **5 s** while receiving.
* **Talk (phone app):** aud.Request → RequestAck{sid} + MemberGetMic(self) in ~110 ms → first media 0.46 s later → 34 packets / 3.3 s → Release → ReleaseAck + MemberLostMic{3300 ms, 34 pkts, 2009 B}.
* **Receive (radio TX):** MemberGetMic{uid <radio-uid>} → 60 PT-101 packets from SSRC <radio-uid> → MemberLostMic{5900 ms, 60, 5358 B}.

## SDK

```python
from poclink.voice import VoiceSession, wav_to_amr
v = VoiceSession("<numeric-account>")          # numeric account from REST login (Client.account)
v.connect(); v.login(); v.join_group(1186331203773401239)
print(v.ping())                             # UDP RTT seconds
for sp in v.listen(duration=120, out_dir="/tmp"):
    print(sp["name"], sp.get("wav"), sp["elapsed_ms"])
# v.talk_file("hello.wav")                  # LIVE TX: only with Bradley's OK. Needs ffmpeg with the libopencore_amrnb *encoder*
v.close()
```

* `talk()`: Request → wait for RequestAck → stream 5-frame packets paced at 100 ms → Release → wait for ReleaseAck.
* `listen()`: keeps the pings and heartbeats going, reassembles each speaker's packets by seq, and decodes to WAV on MemberLostMic.
* The decoded WAV duration counts speech frames only, because libopencore drops DTX NO_DATA frames. The radio clip is 3.8 s of audio from a 5.9 s transmission.
* `device_id` defaults to a random 16-hex value, not the phone's Android ID.

## Live verification (2026-12-13, shadow account, from the agent box)

* query_server: the dispatcher closed the connection (on both hosts and with 4 request variants). Falling back worked.
* connect 18.209.208.116:11000 → Login result 0 (uid <uid>) → JoinGroup result 0, media 44.212.138.26:21000 → UDP Ping/Pong OK.
* Listened for 25 s. Nobody transmitted, so no live RX audio has been tested. RX is verified offline from the capture.
* No `et.session.Kick` was seen, so the phone app (same account) was not kicked during the test.

## Still unknown

1. The `et.disp.QueryServer` request format: the dispatcher hangs up on ours. A second capture taken **while the app resolves servers from scratch** would show it.
2. Whether 18.209.208.116:11000 is stable or per-account/region. It is hardcoded as a fallback.
3. The meaning of accept_pt 105 (likely Opus or another codec) and the `type` values in aud.Request (0 = normal; broadcast is `startBroadcaseEx`).
4. How the server reacts to a third-party client talking: floor priority, max speech time (the group shows 60 s), and whether the radio plays our FT4 frames. **This needs one supervised live TX.**

## A second capture, only if needed for the dispatcher

Start PCAPdroid first. Then in Android settings, **Force stop** POClink and **Clear storage** (this logs out; log back in with the shadow account). Open the app and log in. A capture of just that minute is enough.

## Supervised live TX (2026-12-13 3:06 PM PST)

* Shadow account, one session: login, join gb training, one TX of a 3.2 s TTS clip ("POClink SDK test, Bradley please respond").
* RequestAck result 0, sid 1168316807633213090; 33 packets / 3240 bytes; ReleaseAck result 0; MemberLostMic elapsed_ms 3200, packets 33, media_bytes 3240.
* History shows our TX (uid <uid>, same sid); the stored file is byte-identical to what was sent.
* Radio (uid <radio-uid>) replied ~3.7 s later: 104 packets, 12316 bytes, 10.3 s. Decoded WAV 10.4 s, mean -28.6 dB, peak -8.3 dB. Whisper (base.en): "Yep, I can hear you just fine, although you're cut off at the very end, so you may need to extend your transmit window a little longer."
* Cause of the cut-off: the clip ends on speech and Release was sent right after the last packet. Fix: talk()/talk_file() now append tail_ms=600 of NO_DATA silence frames (paced) before Release. Not yet re-tested live.
* Also fixed: POCLINK_FFMPEG was read at import time; it is now read at call time.

## Session server discovery and reconnects

The TCP session server ("rr" server) is not a documented stable address. `VoiceSession.connect()` finds it in this order:

1. `rr_server=` if you passed one.
2. The last server that accepted a `login()` in an earlier session, cached in `~/.cache/poclink/rr_server.json`
   (`server_cache=` to change the path, `server_cache=None` to disable). It is tried with a 3 s timeout and skipped if it refuses.
3. The dispatcher (`et.disp.QueryServer` to `disp-us.poclink.com:9099` / `disp.poclink.com:9099`), `dispatcher_timeout=3` s per host.
   In practice the dispatcher has accepted TCP and then closed the connection, so this step often fails.
4. `FALLBACK_RR` (`18.209.208.116:11000`), the address seen in a capture on 2026-12-13. It may change without notice.

The cache exists because a restart was reported to lose about 23 s of voice while both dispatchers timed out.
Do not hard-code the fallback address in your own code; let `connect()` choose.
