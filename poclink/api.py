"""Every REST endpoint used by com.poclink.radio 4.06.100 (com/broad/httplib/HttpManager.java + UpgradeHelper).

Method names are snake_case; the HttpManager method each one mirrors is noted in the docstring.
"""
import hashlib
import os
import time

from .client import md5_upper, UPGRADE_HOST


def _drop_none(d):
    return {k: v for k, v in d.items() if v is not None}


class _API(object):
    def __init__(self, client):
        self.c = client

    def _x(self, path, body=None, **kw):  # extend JSON
        return self.c.request("extend", path, json=body if body is not None else {}, **kw)


class AuthAPI(_API):
    """Pre-login (agent host) + account endpoints."""

    def query_regions(self, language="en"):
        """queryAgentInfo: POST agent /v1/regoin/queryRegion (sic)."""
        return self.c.request("agent", "/v1/regoin/queryRegion", json={"language": language}, auth=False)

    def query_url_by_account(self, account=None):
        """queryAccountAreaInfo: per-account host list (also stored on the client)."""
        return self.c.discover(account)

    def is_exist_user(self, account=None, type=None, id_token=None, is_jwt=None):
        """checkIsExist: POST agent /v1/terminal/isExistUser -> {isExist}."""
        body = _drop_none({"account": account or (None if id_token else self.c.account), "type": type,
                           "idToken": id_token, "isJwt": is_jwt})
        return self.c.request("agent", "/v1/terminal/isExistUser", json=body, auth=False)

    def send_email_code(self, account=None, type=1, imei=None, app_id=None):
        """queryEmailCode: POST agent /v1/email/sendCode. type 1=login (others: register/reset/bind).
        app_id = BuildConfig.APP_ID (not bundled here; set POCLINK_APP_ID)."""
        body = _drop_none({"account": account or self.c.account, "imei": imei, "type": type,
                           "appId": app_id or os.environ.get("POCLINK_APP_ID")})
        return self.c.request("agent", "/v1/email/sendCode", json=body, auth=False)

    def verify_email_code(self, code, type, account=None, imei=None):
        """verifyEmailCode: POST agent /v1/email/verificationCode."""
        body = _drop_none({"account": account or self.c.account, "imei": imei, "code": code, "type": type})
        return self.c.request("agent", "/v1/email/verificationCode", json=body, auth=False)

    def register(self, account, password, code, region_id):
        """registerEmail: POST agent /v1/terminal/register (password hashed like login)."""
        return self.c.request("agent", "/v1/terminal/register", auth=False,
                              json={"account": account, "regionId": region_id, "password": md5_upper(password), "code": code})

    def reset_password(self, account, password, code):
        """resetEmailPassword: POST agent /v1/terminal/resetPassword."""
        return self.c.request("agent", "/v1/terminal/resetPassword", auth=False,
                              json={"account": account, "password": md5_upper(password), "code": code})

    def key_get_code(self, key, username):
        """authGetCode: POST agent /v1/terminal/getCode {key, username}."""
        return self.c.request("agent", "/v1/terminal/getCode", json={"key": key, "username": username}, auth=False)

    def key_login(self, key, username, code, region_id):
        """authLogin: POST agent /v1/terminal/auth {key, username, code, regionId}; stores the token."""
        data = self.c.request("agent", "/v1/terminal/auth", auth=False,
                              json={"key": key, "username": username, "code": code, "regionId": region_id})
        self.c.account = data.get("account") or self.c.account
        self.c.discover()
        return self.c._store_login(data)

    def third_party_login(self, type, id_token, is_jwt, region_id=None):
        """authThirdLogin: type 3=Google (JWT), 5=Facebook. Stores the token."""
        data = self.c.request("agent", "/v1/terminal/auth", auth=False, json=_drop_none(
            {"authType": 2, "type": type, "idToken": id_token, "isJwt": is_jwt, "regionId": region_id, "isSdk": False}))
        self.c.account = data.get("account") or self.c.account
        self.c.discover()
        return self.c._store_login(data)

    def query_config_info(self, language="en"):
        """queryConfigInfo: POST agent /v1/common/queryConfigInfo."""
        return self.c.request("agent", "/v1/common/queryConfigInfo", json={"language": language}, auth=False)

    def send_sms_code(self, type, phone=None, task_id=None):
        """sendCodeMsg: POST extend /v1/sms/sendCodeSms."""
        return self.c.request("extend", "/v1/sms/sendCodeSms", auth=False,
                              json=_drop_none({"phone": phone, "taskId": task_id, "type": type}))

    def verify_sms_code(self, code, type, phone=None, task_id=None):
        """verifyPhoneCode: POST extend /v1/sms/verificationCode."""
        return self.c.request("extend", "/v1/sms/verificationCode", auth=False,
                              json=_drop_none({"phone": phone, "taskId": task_id, "code": code, "type": type}))

    def user_info(self):
        """getServerAuthInfo: linked login methods."""
        return self._x("/api/terminal/userInfo")

    def upsert_bind(self, type, id_token=None, code=None, email=None, is_jwt=False):
        """modifyUserAuth: link a login method."""
        return self._x("/api/terminal/auth/upsertBind", _drop_none(
            {"type": type, "idToken": id_token, "code": code, "email": email, "isJwt": is_jwt}))

    def update_region(self, region_id):
        """modifyArea."""
        return self._x("/api/terminal/updateRegion", {"regionId": region_id})

    def destroy_user(self, confirm=False):
        """destroyAccount: PERMANENTLY deletes the account. Requires confirm=True."""
        if confirm is not True:
            raise ValueError("destroy_user deletes the account; pass confirm=True")
        return self._x("/api/terminal/destroyUser")

    def server_switch(self, type, state, uids=None):
        """modifyServerState: POST /api/terminal/serverSwitch {type, state 0|1, uIds?}."""
        return self._x("/api/terminal/serverSwitch", _drop_none({"type": type, "state": 1 if state else 0, "uIds": uids}))

    def upload_file(self, path_or_file, filename=None):
        """uploadFile: multipart 'file' -> {filename, path}; public URL = file_url(path)."""
        f = open(path_or_file, "rb") if isinstance(path_or_file, str) else path_or_file
        try:
            return self.c.request("extend", "/api/upload", form={}, files={"file": (filename or getattr(f, "name", "file"), f)})
        finally:
            if isinstance(path_or_file, str):
                f.close()

    def file_url(self, path):
        """ImageCropActivityPresenter: {extend}/upload{path}."""
        return self.c.url("extend", "/upload" + path)

    def query_tts_languages(self):
        """queryUserTTSLanguageList (empty POST)."""
        return self.c.request("extend", "/api/terminal/queryLanguage", form={})

    def query_device_manuals(self):
        """queryProductList."""
        return self._x("/api/terminal/queryDeviceManuals")

    def upload_log(self, path, log_type="app", account=None, ts=None):
        """uploadLog: shareMsg /log/logFileUpload multipart {account, logType, time, file}."""
        with open(path, "rb") as f:
            return self.c.request("shareMsg", "/log/logFileUpload", form={
                "account": account or self.c.account, "logType": log_type, "time": int(ts or time.time() * 1000)},
                files={"file": (os.path.basename(path), f)})


class TerminalAPI(_API):
    """Bound radios / terminals (extend host)."""

    def query_bind(self):
        """queryBindDevice: bound devices (empty POST)."""
        return self.c.request("extend", "/api/terminal/queryBind", form={})

    def is_bind(self, imei):
        return self._x("/api/terminal/isBind", {"imei": imei})

    def add_bind(self, imei, code=None):
        """bindDevice."""
        return self._x("/api/terminal/addBind", _drop_none({"imei": imei, "code": code}))

    def unbind(self, imei, confirm=False):
        """deviceUnBind: unbinds a radio. Requires confirm=True."""
        if confirm is not True:
            raise ValueError("unbind removes the radio from the account; pass confirm=True")
        return self._x("/api/terminal/unBind", {"imei": imei})

    def details(self, uid, gid=None):
        """queryDeviceDetail: {User_ID, Cg_ID?}."""
        return self._x("/api/terminal/details", _drop_none({"User_ID": uid, "Cg_ID": gid}))

    def query_terminal(self, account_or_imei):
        """queryDeviceInfo: {account}."""
        return self._x("/api/terminal/queryTerminal", {"account": account_or_imei})

    def query_terminal_types(self):
        return self._x("/api/terminal/queryTerminalType")

    def update_name(self, uid, name):
        """modifyDeviceName."""
        return self._x("/api/terminal/updateUserName", {"uId": uid, "userName": name})

    def update_location(self, uid, enabled, period):
        """modifyDeviceLocation."""
        return self._x("/api/terminal/updateLocation", {"uId": uid, "locationStatus": 1 if enabled else 0, "locationPeriod": period})

    def update_config(self, uid, location_status=None, location_period=None, call_duration=None,
                      battery_saver_switch=None, tts_language=None, tts_language_code=None):
        """updateUserConfig / updateUserTalkTime / updateUserBatterySaverSwitch / updateUserTTSLanguage."""
        return self._x("/api/terminal/updateUserConfig", _drop_none({
            "uId": uid, "locationStatus": location_status, "locationPeriod": location_period, "callDuration": call_duration,
            "batterySaverSwitch": battery_saver_switch, "ttsLanguage": tts_language, "ttsLanguageCode": tts_language_code}))

    def update_avatar(self, uid, avatar):
        return self._x("/api/terminal/updateUserAvatar", {"uId": uid, "avatar": avatar})

    def get_gps_display(self, gid, uid):
        """queryGroupShare: is location sharing on for uid in gid."""
        return self._x("/api/terminal/getGpsDisplay", {"gId": gid, "uId": uid})

    def location_info(self, uids, sos_id=None):
        """queryUserLocation."""
        return self._x("/api/terminal/locationInfo", _drop_none({"uids": list(uids), "sosId": sos_id}))

    def query_call_contact(self, uid, type):
        return self._x("/api/terminal/queryCallContact", {"uId": uid, "type": type})

    def add_call_contact(self, uid, type, contacts):
        return self._x("/api/terminal/addCallContact", {"uId": uid, "type": type, "contacts": contacts})

    def delete_call_contact(self, uid, type, contacts):
        return self._x("/api/terminal/deleteCallContact", {"uId": uid, "type": type, "contacts": contacts})

    def query_uncall_contact(self, uid, type, gid):
        return self._x("/api/terminal/queryUnCallContact", {"uId": uid, "type": type, "gId": gid})


class GroupsAPI(_API):
    """Groups (extend host). Note: the app's own group list comes over the native PTT link (CoreEngine.getGroupList);
    REST has no 'list my groups' call."""

    def create(self, uid, account, name, expire_time=0, accounts=None):
        """createGroup: /api/group/addGroup."""
        return self._x("/api/group/addGroup", _drop_none({"uId": uid, "account": account, "groupName": name,
                                                          "expireTime": expire_time, "accountList": accounts}))

    def join_by_code(self, code, member_uids):
        """groupAddUser with groupCode -> {gId, existList, needConfirm}."""
        return self._x("/api/group/addMember", {"groupCode": str(code), "members": [int(u) for u in member_uids]})

    def add_members(self, gid, member_uids):
        """groupAddUser with gId."""
        return self._x("/api/group/addMember", {"gId": int(gid), "members": [int(u) for u in member_uids]})

    def remove_members(self, gid, accounts):
        """groupRemoveUser: members are account strings."""
        return self._x("/api/group/removeMember", {"gId": gid, "members": list(accounts)})

    def enter(self, uid, gid):
        """enterDeviceGroup: switch a terminal's current group (/api/group/joinGroup)."""
        return self._x("/api/group/joinGroup", {"uId": uid, "gId": gid})

    def user_add_groups(self, uid, gids):
        """addDeviceGroup."""
        return self._x("/api/group/userAddGroups", {"uId": uid, "gIdArray": list(gids)})

    def quit(self, imei, gid):
        """deviceQuitGroup."""
        return self._x("/api/group/quitGroups", {"imei": imei, "gId": gid})

    def destroy(self, gid, confirm=False):
        """deviceDissolveGroup. Requires confirm=True."""
        if confirm is not True:
            raise ValueError("destroy dissolves the group; pass confirm=True")
        return self._x("/api/group/destroyGroup", {"Cg_ID": gid})

    def rename(self, gid, name):
        return self._x("/api/group/updateGroupName", {"gId": gid, "groupName": name})

    def transfer(self, gid, transferor, acceptor):
        """modifyGroupCreator."""
        return self._x("/api/group/transferGroup", {"Cg_ID": gid, "acceptor": acceptor, "transferor": transferor})

    def change_leader(self, gid, uid=None, add_uids=None, del_uids=None):
        """modifyGroupLeader (two variants)."""
        if uid is not None:
            return self._x("/api/group/changeGroupLeader", {"gId": gid, "uId": uid})
        return self._x("/api/group/changeGroupLeader", {"gId": gid, "addUids": list(add_uids or []), "delUids": list(del_uids or [])})

    def listen(self, imei, gids):
        """addDeviceListenGroup / listenGroup."""
        return self._x("/api/group/listenGroup", {"imei": imei, "gIds": list(gids)})

    def unlisten(self, imei, gid):
        """removeDeviceListenGroup."""
        return self._x("/api/group/unListenGroup", {"imei": imei, "Cg_ID": gid})

    def listen_groups(self, uid):
        """queryDeviceListenGroup: /api/group/geListenGroups (sic)."""
        return self._x("/api/group/geListenGroups", {"uId": uid})

    def listen_terminals(self, gid):
        """queryGroupListenUser."""
        return self._x("/api/group/getListenTerminals", {"gId": gid})

    def set_gps_display(self, uid, gid, enabled):
        """modifyLocationShare."""
        return self._x("/api/group/updateGpsDisplay", {"uId": uid, "gId": gid, "gpsDisplay": 1 if enabled else 0})

    def gps_display_groups(self, uid, keyword=None):
        """queryGpsDisplayGroups."""
        return self._x("/api/group/queryGpsDisplayGroups", _drop_none({"uId": uid, "keyword": keyword}))

    def member_accounts(self, gid):
        """queryGroupUserAccount: /api/group/queryUserLoginAccount {gid}."""
        return self._x("/api/group/queryUserLoginAccount", {"gid": gid})


class GpsAPI(_API):
    def last_location(self, gid, uid=None):
        """queryGroupLocation."""
        return self._x("/api/gps/queryLastLocation", _drop_none({"gId": gid, "uId": uid}))

    def trajectory(self, uid, start, end):
        """queryTrajectory (epoch seconds)."""
        return self._x("/api/gps/queryTrajectory", {"uid": uid, "startTime": int(start), "endTime": int(end)})


class MessagesAPI(_API):
    """shareMsg host."""

    def send_text(self, send_uid, gid, msg):
        """sendTextMsgToGroup (form)."""
        return self.c.request("shareMsg", "/msg/sendTextMsgToGroup", form={"sendId": send_uid, "cgId": gid, "msg": msg})

    def history(self, gid, size=20, cursor=None, newer=None, record_type=None, uid=None):
        """Alias for records.history (querySoundRecord): group text + voice history. Kept because users look for
        message history under messages; the data lives on the soundRecord host."""
        return self.c.records.history(gid, size=size, cursor=cursor, newer=newer, record_type=record_type, uid=uid)

    def send_location(self, send_uid, gid, lon, lat, image_path, place_name="", addr=""):
        """sendLocationToGroup (multipart; img = map snapshot image)."""
        with open(image_path, "rb") as f:
            return self.c.request("shareMsg", "/msg/sendLocationToGroup", form={
                "sendId": send_uid, "cgId": gid, "lon": lon, "lat": lat, "placeName": place_name, "addr": addr},
                files={"img": (os.path.basename(image_path), f, "image/png")})

    def send_notice(self, send_uid, gid, msg):
        """sendGroupNotice."""
        return self.c.request("shareMsg", "/msg/sendGroupNotice", json={"sendId": send_uid, "cgId": gid, "msg": msg})

    def query_notice(self, uid, gid):
        return self.c.request("shareMsg", "/msg/queryGroupNotice", json={"uid": uid, "cgId": gid})

    def delete_notice(self, uid, gid):
        return self.c.request("shareMsg", "/msg/deleteGroupNotice", json={"uid": uid, "cgId": gid})


# recordType (live-verified 2026-12-13): 0/None = voice only, 1 = text only, 4 or 5 = voice + text; 2/3 returned nothing
# (probably location / image). Voice records: payload 101 = AMR-NB (Account.java writeConfig record.codec=101).
RECORD_VOICE, RECORD_TEXT, RECORD_ALL = 0, 1, 4
class RecordsAPI(_API):
    """soundRecord host: group voice/text/location history (success code 200)."""

    def history(self, gid, size=20, cursor=None, newer=None, record_type=None, uid=None):
        """queryAudioRecord: GET /v1/soundRecord/querySoundRecord.

        newer=True -> type=0 (records after cursor), newer=False -> type=1 (before cursor)."""
        params = _drop_none({"gid": gid, "size": size, "id": cursor, "recordType": record_type, "uid": uid})
        if newer is not None:
            params["type"] = 0 if newer else 1
        return self.c.request("soundRecord", "/v1/soundRecord/querySoundRecord", method="GET", params=params, ok=200) or []

    def one(self, speech_id):
        """queryAudioRecordBySpeech."""
        return self.c.request("soundRecord", "/v1/soundRecord/queryOneSoundRecord", method="GET",
                              params={"speechId": speech_id}, ok=200)

    def clear(self, gid, type, confirm=False):
        """clearSoundRecord. Requires confirm=True."""
        if confirm is not True:
            raise ValueError("clear deletes history; pass confirm=True")
        return self.c.request("soundRecord", "/v1/soundRecord/clearSoundRecord", json={"type": type, "gid": gid}, ok=200)

    def iter_history(self, gid, page_size=50, limit=None, **kw):
        """Newest-to-oldest iterator over all history (pages backwards by record id)."""
        cursor, n, seen = None, 0, set()
        while True:
            page = self.history(gid, size=page_size, cursor=cursor, newer=False if cursor else None, **kw)
            page = [r for r in page if r.get("id") not in seen]
            if not page:
                return
            page.sort(key=lambda r: r.get("createAt", 0), reverse=True)
            for r in page:
                seen.add(r.get("id"))
                yield r
                n += 1
                if limit and n >= limit:
                    return
            cursor = page[-1].get("id")

    def audio_url(self, record_or_path):
        """AudioInfoBean.getDownPath(): {soundRecord}/audio/file/{path}. No token needed (ExoPlayer fetch)."""
        path = record_or_path.get("path") if isinstance(record_or_path, dict) else record_or_path
        if not path:
            raise ValueError("record has no path")
        return self.c.url("soundRecord", "/audio/file/" + path.lstrip("/"))

    def download(self, record_or_path, dest=None):
        """Download a record's audio (AMR-NB storage frames, no '#!AMR' magic; see to_wav). Returns the local path."""
        url = self.audio_url(record_or_path)
        dest = dest or os.path.basename(url)
        r = self.c.http.get(url, timeout=self.c.timeout * 3)
        r.raise_for_status()
        with open(dest, "wb") as f:
            f.write(r.content)
        return dest

    def to_wav(self, amr_path, wav_path=None, ffmpeg="ffmpeg"):
        """Convert a downloaded record to 8 kHz mono WAV.

        Files are AMR-NB storage frames WITHOUT the '#!AMR\n' magic; we add it. FFmpeg's built-in amrnb decoder
        rejects the NO_DATA/SID frames the radio emits, so libopencore_amrnb is used when available."""
        import subprocess
        import tempfile
        with open(amr_path, "rb") as f:
            data = f.read()
        if not data.startswith(b"#!AMR"):
            data = b"#!AMR\n" + data
        wav_path = wav_path or os.path.splitext(amr_path)[0] + ".wav"
        with tempfile.NamedTemporaryFile(suffix=".amr", delete=False) as t:
            t.write(data)
        try:
            for dec in (["-c:a", "libopencore_amrnb"], []):
                r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y"] + dec +
                                   ["-i", t.name, "-ar", "8000", "-ac", "1", wav_path], capture_output=True)
                if r.returncode == 0:
                    return wav_path
            raise RuntimeError("ffmpeg failed: %s" % r.stderr.decode()[-300:])
        finally:
            os.unlink(t.name)

    def poll_new(self, gid, since_id=None, interval=3.0, page_size=50, stop=None, record_type=RECORD_ALL):
        """Generator yielding new records (voice + text by default) as they appear. Starts from 'now' unless since_id given."""
        if since_id is None:
            latest = self.history(gid, size=1, record_type=record_type)
            since_id = latest[0]["id"] if latest else None
        seen = set()
        while not (stop and stop()):
            page = (self.history(gid, size=page_size, cursor=since_id, newer=True, record_type=record_type) if since_id
                    else self.history(gid, size=page_size, record_type=record_type))
            page = sorted((r for r in page if r.get("id") not in seen and r.get("id") != since_id), key=lambda r: r.get("createAt", 0))
            for r in page:
                seen.add(r.get("id"))
                yield r
            if page:
                since_id = page[-1]["id"]
            time.sleep(interval)


class SosAPI(_API):
    def launch(self, sponsor_uid, gid):
        """sendSos: raises an SOS alarm to the group."""
        return self.c.request("sos", "/sos/launch", json={"sponsorId": sponsor_uid, "cgId": gid})

    def handle(self, sos_id):
        return self.c.request("sos", "/sos/handle", form={"sosId": sos_id})

    def records(self, uid, page=1, page_size=20, status=None):
        return self.c.request("sos", "/sos/querySosRecord", form=_drop_none({"uId": uid, "page": page, "pageSize": page_size, "status": status}))

    def details(self, sos_id):
        return self.c.request("sos", "/sos/querySosRecordDetails", form={"sosId": sos_id})


class FenceAPI(_API):
    def add(self, name, alarm_type, style, uids, areas, periods=(), repeats=(), radius=None, coor_type=1,
            start_date=None, end_date=None):
        """addFenceMap. areas: [{lat, lon, ...}] (AreasBean); periods: PeriodsBean dicts."""
        return self.c.request("fence", "/fence/add", json=_drop_none({
            "name": name, "alarmType": alarm_type, "style": style, "startDate": start_date, "endDate": end_date,
            "radius": radius, "coorType": coor_type, "uids": list(uids), "periods": list(periods), "areas": list(areas),
            "repeats": list(repeats)}))

    def edit(self, id, **kw):
        body = {"id": id}
        m = {"name": "name", "alarm_type": "alarmType", "style": "style", "start_date": "startDate", "end_date": "endDate",
             "radius": "radius", "coor_type": "coorType", "uids": "uids", "periods": "periods", "areas": "areas", "repeats": "repeats"}
        body.update({m[k]: v for k, v in kw.items() if v is not None})
        return self.c.request("fence", "/fence/edit", json=body)

    def list(self, creator_id, page=1, page_size=20, name=None):
        return self.c.request("fence", "/fence/list", form=_drop_none({"name": name, "page": page, "pageSize": page_size, "creatorId": creator_id}))

    def details(self, id):
        return self.c.request("fence", "/fence/details", form={"id": id})

    def cross_details(self, id):
        return self.c.request("fence", "/fence/crossdetails", json={"id": id})

    def remove(self, id):
        return self.c.request("fence", "/fence/remove", form={"id": id})

    def cross_records(self, page=1, page_size=20, alarm_type=None):
        return self.c.request("fence", "/fence/crossrecord", form=_drop_none({"page": page, "pageSize": page_size, "alarmType": alarm_type}))

    def unread_cross_records(self):
        return self.c.request("fence", "/fence/unreadcrossrecord", form={})

    def read_cross_records(self, ids):
        return self.c.request("fence", "/fence/readcrossrecord", json={"ids": list(ids)})


class UpgradeAPI(_API):
    """UpgradeHelper (cleartext http://upgrade.poclink.com, success code 1)."""
    PACKAGE = "com.poclink.radio"
    VERSION = "4.06.100"

    @staticmethod
    def sign(s):
        return hashlib.md5(s.encode("utf-8")).hexdigest().upper()

    def check(self, account=None, version=VERSION):
        acct = account or self.c.account
        form = {"packName": self.PACKAGE, "curVersion": version, "account": acct, "module": "Android",
                "manufacturer": "BND", "brand": "POCLINK", "productInfo": "BIG", "solution": "BND",
                "timestamp": str(int(time.time())),
                "sign": self.sign("packName" + self.PACKAGE + "curVersion" + version + "account" + acct)}
        return self.c.request("upgrade", "/appCenter/api/update/getSelfUpdateVersion", form=form, ok=1, auth=False)

    def download_url(self, file_id):
        return "%s/appCenter/api/update/downLoadFile?fileId=%s&sign=%s&timestamp=%d" % (
            UPGRADE_HOST, file_id, self.sign("fileId%s" % file_id), int(time.time() * 1000))
