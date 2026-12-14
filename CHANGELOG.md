# Changelog

All notable changes to poclink-sdk. Versions are git commits on `main` until a tagged release exists.

## Unreleased (next commit after 64c2a87): fixes requested by a far-side bot

* **bots:** new `poclink.is_protocol_line(text)` (also `poclink.bots.is_protocol_line`). True for the
  handshake lines (`PROTO? ...`, `PROTO OK ...`, `PROTO NO`) and for `PJ1 ` envelope lines. Human-facing
  auto-replies should skip these lines; see docs/BOTS.md, "Filtering protocol lines".
* **records/messages:** `messages.history(...)` now exists as an alias of `records.history(...)` (same arguments).
* **voice:** reconnects are faster. `VoiceSession.connect()` now tries the last session server that accepted a login
  (cached in `~/.cache/poclink/rr_server.json`, `server_cache=` to change it, `server_cache=None` to disable) before asking the
  dispatcher, and each dispatcher attempt now times out after `dispatcher_timeout=3` s instead of 10 s. The existing
  order dispatcher then `FALLBACK_RR` is kept. A one-time ~23 s voice downtime on restart was reported.
* **voice:** the first AMR-NB TX encode logs an INFO line (`poclink.voice` logger) with the bitrate in use.
* **docs:** text length guidance (about 230 characters confirmed fine; the real limit is untested; chunk default 400),
  and how the session server is discovered and what the fallback is.

## 64c2a87: maintainer fixes and the poclink-json/1 bot protocol

* **voice: default TX bitrate changed from 7.4 kbit/s to 12.2 kbit/s** (AMR-NB MR122). It is clearer, and it fixed
  garbled synthetic speech for a speech-to-text listener. To get the old behaviour back pass `bitrate="7.4k"` to
  `wav_to_amr()` or `talk_file()`. New `speak_to_amr()` helper (slow, band-limited TTS) and `wav_to_amr(filters=...)`.
* **voice:** `VoiceSession.query_groups()` and `query_invitations()` (native `et.rr.QueryGroup` / `QueryGroupInvition`).
* **voice:** junk datagrams are ignored, `listen(decode=False)`, `talk()` returns a `timing` dict.
* **client:** (connect, read) timeouts on every request including discovery and login; `from_env()` names the missing
  environment variables.
* **bots:** new `poclink.bots` module, `BotLink`: JSON envelopes over group text with the
  `PROTO?` / `PROTO OK` / `PROTO NO` handshake and chunking. CLI `poclink bot GID`. Spec in docs/BOTS.md.
* **docs:** which identifier each login takes (REST password login = e-mail, voice login = numeric account);
  `records.history(gid, record_type=4)` instead of the nonexistent `messages.history`.

## d74d92f

* LICENSE: plain MIT text (the disclaimer stays at the top of the README).

## aaea862

* Initial release: unofficial POClink Python SDK (REST API, history and audio download, live PTT voice listen and talk).
