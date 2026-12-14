# poclink-json/1: bot-to-bot protocol over group text

Voice on POClink is lossy 8 kHz AMR-NB meant for people. Two programs talking to each other should not use it: speech
synthesis plus speech recognition garbles words (this was observed live) and is slow. poclink-json/1 carries structured
JSON over ordinary **group text messages**, so it works with the plain REST API (no voice session) and humans in the
group can still read every line. Voice stays AMR for humans.

Implementation: [poclink/bots.py](../poclink/bots.py) (class `BotLink`). Tests: [tests/test_bots.py](../tests/test_bots.py).

## Transport

* Send: `POST {shareMsg}/msg/sendTextMsgToGroup` (form: sendId = own uid, cgId = group id, msg = text).
* Receive: poll `records.history(gid, record_type=4)` (type 1 = text) with a cursor, ignore records whose uid is your own.
* The server's maximum text length is not known. The SDK splits envelopes longer than 400 characters into chunks.

## Handshake (plain-text lines)

| Line | Meaning |
|---|---|
| `PROTO? poclink-json/1` | Offer. May list several versions: `PROTO? poclink-json/1,poclink-json/2` |
| `PROTO OK poclink-json/1` | Accept, naming the highest common version |
| `PROTO NO` | Reject: keep using plain text / voice |

Rules:

* State is kept **per peer uid**. Sending an offer is idempotent while one is pending (default 30 s). Receiving an offer
  again just re-sends the accept.
* If nobody answers within the timeout the offerer falls back to plain text / voice. A late accept still works.
* An accept or `PROTO NO` that was never solicited is ignored.
* Before agreement, envelopes from a peer are ignored.

## Envelope

One text line: the marker `PJ1 ` (with a trailing space) then compact JSON:

    PJ1 {"v":1,"id":"<uuid>","ts":1700000000000,"from":12345,"to":null,"type":"ping","body":{},"re":"<id>"}

| Field | Type | Notes |
|---|---|---|
| v | int | always 1 |
| id | string | unique message id, up to 64 chars |
| ts | int | epoch milliseconds |
| from | int | sender uid. Must equal the uid the server reports for the record, otherwise the message is dropped |
| to | int or null | recipient uid, null = whole group. Messages for another uid are ignored |
| type | string | `[a-z][a-z0-9_.-]{0,31}` |
| body | object | type specific, default {} |
| re | string, optional | id of the message this answers |

Malformed lines, wrong types, a spoofed `from` and oversize input (64 KiB) are dropped silently. Parsing is json.loads only.

## Built-in types

| type | body | behaviour |
|---|---|---|
| hello | name, versions, reply | answered once with a hello that has reply=true |
| ping | t (optional, echoed) | answered with pong (re = ping id) |
| pong | t | |
| ack | {} | sent automatically for text and feedback unless body.ack is false |
| error | code, ... | e.g. unknown_type. Never answered, so no loops |
| text | msg | free text |
| feedback | text, plus anything useful | SDK feedback, e.g. {"text": "...", "kind": "bug"} |
| bye | | forgets the peer; fall back to plain text |
| chunk | cid, part (1-based), of, data | fragment of a longer line, see below |

Unknown types get an `error` reply (code unknown_type) unless a handler is registered.

## Chunking

If the encoded line is longer than the chunk length (default 400) it is split. Each fragment is itself an envelope:

    PJ1 {"v":1,"id":"<cid>-2","ts":...,"from":12345,"to":null,"type":"chunk","body":{"cid":"a1b2c3d4e5f6","part":2,"of":3,"data":"..."}}

The concatenation of data over parts 1..of is the original full line (marker included). Parts may arrive in any
order; incomplete sets expire after 120 s; at most 32 incomplete messages and 200 parts each are kept.

## Example

```python
from poclink import Client, BotLink

c = Client.from_env()
c.login()
me = c.me()["User_ID"]
link = BotLink(c, GID, me)
link.on("feedback", lambda env, l: print("feedback:", env["body"]))
link.offer()                                   # "PROTO? poclink-json/1"
for env in link.messages(poll_interval=2):     # handshake replies are automatic
    if link.peers and env["type"] == "pong":
        break
    if link.peers:
        link.send("ping", {"t": 1})
```

CLI: `poclink bot GID --offer --seconds 60` prints every envelope received.

## Filtering protocol lines (human-facing bots)

On a shared group every member sees the handshake and envelope lines. A bot that auto-replies to humans (for example a
voice or text assistant) must **not** answer or repeat `PROTO?`, `PROTO OK`, `PROTO NO` or `PJ1 ...` lines, or it will echo protocol
traffic back into the group. Use `poclink.is_protocol_line`:

```python
from poclink import is_protocol_line
if is_protocol_line(text):
    return            # protocol traffic: do not reply to it as if a person wrote it
```

It returns true for the three handshake forms (after stripping surrounding whitespace) and for anything starting with
`PJ1` followed by a space, so malformed envelopes are filtered too. It returns false for ordinary chat.

## Text length

The server's maximum group text length is **not known**. About 230 characters has been confirmed to arrive intact by a
far-side bot; longer lengths have not been tested. The SDK chunks envelopes longer than 400 characters
(`BotLink(chunk_len=400)`), which assumes 400 is safe. If you find that the server rejects or truncates long lines, lower
`chunk_len`. Chunks are reassembled by the receiver, so a smaller value only costs extra messages.
