# poclink-sdk

Unofficial Python SDK for the **POClink** push-to-talk app (`com.poclink.radio`, tested against 4.06.100): the REST API, history/audio download, and live PTT voice (listen and talk).

> ## ⚠️ DISCLAIMER: please read
>
> * **Unofficial and unaffiliated.** This project is reverse-engineered, independent client software. It is **not** made, endorsed, sponsored or supported by Poclink Radio, Broad, Shanli, or any related company. All product names and trademarks belong to their owners.
> * **May violate terms of service.** Using this software may breach the POClink / service terms of use and could get your account suspended or banned. You are solely responsible for checking and complying with the terms and the laws that apply to you.
> * **Personal interoperability only.** It was written so the author could use an account and radios he owns from his own scripts. Do not use it to access accounts, groups or radios you are not authorized to use, to impersonate anyone, to scrape or disrupt the service, or for any safety-critical or emergency use (do not rely on it for SOS / dispatch).
> * **Use at your own risk.** The protocol was reconstructed by static analysis and a single packet capture, so it may be incomplete or wrong, and any server-side change can break it without notice. Use a throwaway/shadow account while testing. Voice transmissions go out to real people on real radios.
> * **The native voice login has no real secret.** The PTT (voice) session logs in with just the numeric account number and the MD5 of the constant string `"1"`. The REST token is not involved. **Treat POClink account numbers as credentials**: anyone who knows one can very likely open a voice session as that user. Do not publish yours (including in logs, issues, pcaps or screenshots), and do not probe accounts that are not yours.
> * **No warranty, no liability.** See [LICENSE](LICENSE). The software is provided "as is".
>
> This repository contains no APK, decompiled app code, native libraries, credentials, tokens or captures. Hardcoded secrets found in the app are described by location only in `docs/API.md`.

## Contents

* `CHANGELOG.md`: changes per commit, including the TX bitrate default change
* `poclink/`: the SDK (`Client` for REST, `poclink.voice.VoiceSession` for live voice, `poclink.bots.BotLink` for bot-to-bot messaging) and a `poclink` CLI
* `docs/BOTS.md`: the bot-to-bot protocol `poclink-json/1` (handshake + JSON envelopes over group text)
* `docs/API.md`: hosts, auth flow and an endpoint reference (82 calls)
* `docs/VOICE.md`: the native PTT protocol (TCP control + UDP RTP/AMR-NB media)
* `docs/examples/curl_examples.sh`: curl + jq walkthrough
* `proto/`: protobuf schemas reconstructed from the native library's debug info (field numbers verified for the messages in VOICE.md; others are guesses)
* `re-scripts/`: helper scripts used for the reconstruction
* `tests/`: offline tests (mocked HTTP, byte-exact voice vectors)

## Install

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[test,voice]"
export POCLINK_USER=you@example.com POCLINK_PASS=...     # login E-MAIL + password; use a throwaway/shadow account
.venv/bin/poclink login                 # hosts + region (never prints the token)
.venv/bin/poclink devices               # bound radios
.venv/bin/poclink history <GID> 10      # last voice records
.venv/bin/poclink listen <GID>          # stream new voice + text records (REST polling)
.venv/bin/poclink download <GID> 1 /tmp # newest clip (.amr)
.venv/bin/pytest -q tests               # offline tests
```

## Which identifier goes where

| Used by | Identifier | Example |
|---|---|---|
| REST password login (`Client(account=...)`, `Client.from_env()` / `POCLINK_USER`) | the login **e-mail address** | `you@example.com` |
| Native voice login (`VoiceSession(account=...)`), `query_groups()` | the **numeric account number**, i.e. `Client.account` after `login()` | `12345678901234` |
| group REST calls (`messages.send_text`, `records.history` ...) | numeric group id (`gId`) and numeric user id (`uid`, `c.me()["User_ID"]`) | |

`Client.from_env()` reads `POCLINK_USER` and `POCLINK_PASS` and names whichever is missing. Every HTTP call (host discovery, login, API) uses a (connect, read) timeout: `Client(timeout=20, connect_timeout=10)`.

## REST

```python
from poclink import Client
from poclink.api import RECORD_ALL
c = Client.from_env()        # token cached (0600) in ~/.cache/poclink/session.json, auto-refreshed
c.login()
me = c.me()                  # {'User_ID': uid, ...}
g = c.groups.join_by_code("123456", [me["User_ID"]])["gId"]
c.messages.send_text(me["User_ID"], int(g), "hello")
for rec in c.records.iter_history(int(g), limit=20, record_type=RECORD_ALL):
    if rec.get("path"):
        wav = c.records.to_wav(c.records.download(rec, "/tmp/x.amr"))   # needs ffmpeg (libopencore_amrnb works best)
newest = c.records.history(int(g), size=10, record_type=RECORD_ALL)   # text + voice history (there is no messages.history)
for rec in c.records.poll_new(int(g)):   # receive voice + text
    print(rec.get("userName"), rec.get("content") or rec.get("path"))
```

Sub-APIs: `auth`, `terminal`, `groups`, `gps`, `messages`, `records`, `sos`, `fence`, `upgrade`. Non-success codes raise `ApiError`. Code 1000/419 or 1025 trigger one token refresh and a retry. Destructive calls (`auth.destroy_user`, `terminal.unbind`, `groups.destroy`, `records.clear`) need `confirm=True`.

## Live voice

`poclink.voice.VoiceSession` implements the native PTT protocol (login, join, ping, listen, talk). It was verified live in both directions against a shadow account and radio. See [docs/VOICE.md](docs/VOICE.md). TX needs an ffmpeg with the `libopencore_amrnb` encoder; set `POCLINK_FFMPEG` to its path. The session server address falls back to a value seen in a capture and may change.

```python
from poclink import Client
from poclink.voice import VoiceSession, speak_to_amr

c = Client.from_env(); c.login()
v = VoiceSession.from_client(c)         # numeric account is taken from the REST login
v.connect(); v.login()
print(v.query_groups())                 # [{"gid": ..., "name": ..., "creator": ...}]  (native list; REST has none)
print(v.query_invitations())            # pending group invitations
v.join_group(gid)
amr = speak_to_amr("Hello, this is a test.", "en_US-amy-medium.onnx")   # slow, band-limited, 12.2 kbit/s
v.talk(amr)
```

TX defaults to AMR-NB **12.2 kbit/s** (MR122); the phone app uses 7.4 kbit/s, pass `bitrate="7.4k"` to `wav_to_amr` / `talk_file` to match it. `speak_to_amr` (needs `piper-tts` and a Piper voice) slows the speech (`length_scale=1.4`), adds sentence pauses and band-limits and normalises the audio, which made synthetic speech understandable to a speech-to-text listener where fast 7.4 kbit/s TTS was garbled. Voice is for humans: for bot-to-bot use the text protocol below.

## Bot-to-bot protocol (poclink-json/1)

Two programs should not talk over AMR voice. `poclink.bots.BotLink` implements a small JSON protocol over group **text** messages with a plain-text handshake that humans can read:

```
PROTO? poclink-json/1          offer (several versions may be listed, comma separated)
PROTO OK poclink-json/1        accept
PROTO NO                       reject: stay with plain text / voice
```

After agreement every message is one line, the marker `PJ1 ` followed by a JSON envelope:

```
PJ1 {"v":1,"id":"<uuid>","ts":1700000000000,"from":12345,"to":null,"type":"ping","body":{},"re":"<id>"}
```

Built-in types: `hello`, `ping`/`pong`, `ack`, `error`, `text`, `feedback`, `bye`, `chunk` (lines over 400 characters are split and reassembled). The handshake is per peer, offers are idempotent, an unanswered offer times out after 30 s into plain text, and malformed or spoofed envelopes are dropped (parsing is json.loads only). Full spec: [docs/BOTS.md](docs/BOTS.md).

```python
from poclink import Client, BotLink
c = Client.from_env(); c.login()
link = BotLink(c, gid, c.me()["User_ID"])
link.on("feedback", lambda env, l: print(env["body"]))
link.offer()                    # sends "PROTO? poclink-json/1"; incoming offers are answered automatically
for env in link.messages():     # polls records.history, dispatches handlers
    if link.peers:
        link.send("ping", {})
```

CLI: `poclink bot GID --offer --seconds 60`.

## License

MIT. See [LICENSE](LICENSE). Copyright (c) 2026 Bradley Thornton.

TX bitrate: the SDK defaults to 12.2 kbit/s (was 7.4 kbit/s before `64c2a87`); pass `bitrate="7.4k"` to `wav_to_amr` / `talk_file`
for the old value. History: `c.records.history(gid, ...)` or its alias `c.messages.history(gid, ...)`.
Reconnects: `VoiceSession.connect()` reuses the last session server that worked (see [docs/VOICE.md](docs/VOICE.md)).
