import json
import os

import pytest
import responses

from poclink import Client, ApiError
from poclink.client import md5_upper
from poclink import voice

AGENT = "https://proxy.poclink.com/proxy"
EXT = "http://ext.example:36003"
SND = "http://snd.example:35003"
MSG = "http://msg.example:12000"


def _hosts():
    responses.add(responses.POST, AGENT + "/v1/terminal/queryUrlByAccount", json={"code": 0, "data": [
        {"serverType": "extend", "serverUrl": EXT}, {"serverType": "soundRecord", "serverUrl": SND},
        {"serverType": "shareMsg", "serverUrl": MSG}, {"serverType": "sos", "serverUrl": MSG}]})


def _login(tok="T1"):
    responses.add(responses.POST, EXT + "/v1/terminal/login", json={"code": 0, "data": {
        "token": tok, "account": "123", "regionId": 1, "effectiveTime": 172800}})


@pytest.fixture
def c(tmp_path):
    return Client("u@example.com", "secret", token_cache=str(tmp_path / "s.json"))


def test_md5():
    assert md5_upper("abc") == "900150983CD24FB0D6963F7D28E17F72"


@responses.activate
def test_login_and_cache(c, tmp_path):
    _hosts(); _login()
    info = c.login()
    assert "token" not in info and c.token == "T1" and c.account == "123"
    body = json.loads(responses.calls[1].request.body)
    assert body == {"account": "u@example.com", "password": md5_upper("secret")}
    assert oct(os.stat(tmp_path / "s.json").st_mode & 0o777) == "0o600"
    c2 = Client("123", "secret", token_cache=str(tmp_path / "s.json"))
    assert c2.login().get("cached") and c2.token == "T1"


@responses.activate
def test_token_header_and_refresh(c):
    _hosts(); _login("T1")
    responses.add(responses.POST, EXT + "/api/terminal/queryBind", json={"code": 1000, "msg": "expired"}, status=419)
    _login("T2")
    responses.add(responses.POST, EXT + "/api/terminal/queryBind", json={"code": 0, "data": [{"User_ID": 1}]})
    c.login()
    assert c.terminal.query_bind() == [{"User_ID": 1}]
    assert responses.calls[2].request.headers["token"] == "T1"
    assert json.loads(responses.calls[3].request.body) == {"account": "123", "token": "T1"}
    assert responses.calls[4].request.headers["token"] == "T2"


@responses.activate
def test_error_raises(c):
    _hosts(); _login()
    responses.add(responses.POST, EXT + "/api/group/addMember", json={"code": 5, "msg": "bad code"})
    c.login()
    with pytest.raises(ApiError) as e:
        c.groups.join_by_code(123456, [1])
    assert e.value.code == 5


@responses.activate
def test_history_code200_and_pagination(c):
    _hosts(); _login()
    responses.add(responses.GET, SND + "/v1/soundRecord/querySoundRecord", json={"code": 200, "data": [
        {"id": "b", "createAt": 2, "path": "p/2.amr"}, {"id": "a", "createAt": 1, "path": "p/1.amr"}]})
    responses.add(responses.GET, SND + "/v1/soundRecord/querySoundRecord", json={"code": 200, "data": []})
    c.login()
    ids = [r["id"] for r in c.records.iter_history(9)]
    assert ids == ["b", "a"]
    assert "type=1" in responses.calls[3].request.url and "id=a" in responses.calls[3].request.url
    assert c.records.audio_url({"path": "prod/x.amr"}) == SND + "/audio/file/prod/x.amr"


@responses.activate
def test_send_text_form(c):
    _hosts(); _login()
    responses.add(responses.POST, MSG + "/msg/sendTextMsgToGroup", json={"code": 0, "data": {"msgId": "m"}})
    c.login()
    assert c.messages.send_text(1, 2, "hi") == {"msgId": "m"}
    assert responses.calls[2].request.body == "sendId=1&cgId=2&msg=hi"


def test_destructive_guards(c):
    for f in (lambda: c.auth.destroy_user(), lambda: c.terminal.unbind("1"), lambda: c.groups.destroy(1),
              lambda: c.records.clear(1, 0)):
        with pytest.raises(ValueError):
            f()


def test_amr_frames():
    data = bytes([0x34]) + b"\x00" * 26 + bytes([0x44]) + b"\x00" * 5 + bytes([0x7c])
    assert [ft for ft, _ in voice.amr_frames(data)] == [6, 8, 15]
    assert len(voice.rtp_pack(101, 1, 160, 7, b"")) == 12


# ---------------------------------------------------------------- maintainer additions


def test_from_env_names_missing_variables(monkeypatch):
    from poclink import AuthError
    monkeypatch.delenv("POCLINK_USER", raising=False)
    monkeypatch.setenv("POCLINK_PASS", "x")
    with pytest.raises(AuthError) as e:
        Client.from_env()
    assert "POCLINK_USER" in str(e.value) and "POCLINK_PASS" not in str(e.value).split("(s):")[1].split(".")[0]
    assert "e-mail" in str(e.value)


@responses.activate
def test_every_request_has_connect_and_read_timeouts(tmp_path):
    seen = []
    import requests
    orig = requests.Session.send
    def spy(self, req, **kw):
        seen.append(kw.get("timeout"))
        return orig(self, req, **kw)
    requests.Session.send = spy
    try:
        _hosts(); _login()
        c = Client("u@example.com", "secret", token_cache=str(tmp_path / "s.json"), timeout=15, connect_timeout=4)
        c.login()
    finally:
        requests.Session.send = orig
    assert seen and all(t == (4, 15) for t in seen)
