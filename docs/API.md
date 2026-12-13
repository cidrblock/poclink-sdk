# POCLINK Android app: REST API reference (static analysis)

> Static analysis only. **None of this has been tested against the live API.** Field names, paths and methods come straight from the decompiled client (jadx). Response schemas are inferred from Gson beans. Check each call with a throwaway/shadow account before relying on it.

## App identity

| | |
|---|---|
| Package | `com.poclink.radio` |
| Developer | Poclink Radio (poclink.com, support@poclink.com) |
| Play listing | https://play.google.com/store/apps/details?id=com.poclink.radio |
| Version analysed | **4.06.100** (versionCode 406100), BuildTime 20260915092021313 |
| Source | Google Play delivery API (anonymous Aurora OSS dispenser token + gplaydl's FDFE client). Base APK sha256 matched the sha256 Play reported |
| Files | `apk/base.apk` + splits `config.arm64_v8a`, `config.en`, `config.xxhdpi` |
| base.apk sha256 | `64f45f085124c0bf4759c0182fe05cb0f78b86954f746deb5dc30ca46f5c2f3a` |
| split_config.arm64_v8a sha256 | `6769acc546361c8a20b51c1feccc7be8fa276e61cf3320bacd0f147e5d468ad4` |
| Signing cert | CN=Android, OU=Android, O=Google Inc. (Play App Signing key), SHA-256 `30:F0:A9:85:55:E3:AE:0D:C6:72:D4:2D:45:89:9D:1A:7B:E5:6A:E4:44:2D:0E:BB:F0:B9:1B:F7:4D:9A:64:F3` (the same on every split) |

## Architecture

* Native **Kotlin/Java** app. It is not Flutter, React Native or Xamarin. App code is under `com.broad.superptt` (UI), `com.broad.httplib` (REST client) and `com.shanlitech.et` (PTT SDK). `BuildConfig.CONTEXT = abroad_poc_link`, `SER_NAME = POC_LINK`. It is a white-label build of the "SuperPTT" app from Broad / Shanli Tech.
* Obfuscation: **light**. App and SDK class and method names are intact. Some third-party libraries are minified. The `Application` class is **`com.pairip.application.Application`** (Google Play's automatic integrity protection, "PairIP"). On a re-signed or sideloaded APK it can run licence and integrity checks. It does **not** affect calling the REST API from outside the app.
* HTTP stack: **OkGo** (`com.lzy.okgo`) over OkHttp 3. The app does not use Retrofit. Every endpoint is hand-built in `com/broad/httplib/HttpManager.java`.
* Real-time PTT (voice, presence, group events) runs **outside REST**: the Shanli "etclient" native library `lib/arm64-v8a/libbroad2c.so` (JNI `com.shanlitech.et.CoreEngine`, about 120 native methods). It speaks a proprietary TCP + UDP/RTP protocol (Opus, AMR and Speex codecs, jitter buffer) to dispatcher servers `disp-us.poclink.com:9099`, `disp.poclink.com:9099`. The app has no FCM messaging service, no WebSocket and no MQTT. Incoming messages and voice arrive over that native link (`com.shanlitech.et.core.CoreService`).

## Hosts

Static config is in `assets/fitter.json`:

| Key | Value | Use |
|---|---|---|
| agentHost | `https://proxy.poclink.com/proxy` | Pre-login: regions, register, email codes, OAuth login, host discovery |
| dns | `disp-us.poclink.com:9099,disp.poclink.com:9099` | Native PTT dispatcher (not HTTP) |
| upgradeHost | `http://upgrade.poclink.com` | App self-update check (cleartext HTTP) |
| htmlHost | `https://proxy.poclink.com/ys` | In-app HTML pages (privacy policy and similar) |

**Per-account hosts are dynamic.** After login the app calls `POST {agentHost}/v1/terminal/queryUrlByAccount` with `{"account": ...}`. The reply is a list of `{regionName, serverType, serverUrl}`, and `serverType` maps to a base URL:

| serverType | Variable in docs | Used for |
|---|---|---|
| `extend` | `EXTEND` | Login, token refresh, devices, groups, GPS, account (`/v1/terminal/login`, `/api/...`) |
| `soundRecord` | `AUDIO` | Voice-message history (`/v1/soundRecord/...`) |
| `shareMsg` | `SHAREMSG` | Text messages, location shares, group notices, log upload (`/msg/...`) |
| `sos` | `SOS` | SOS alarms (`/sos/...`) |
| `fence` | `FENCE` | Geofences (`/fence/...`) |

## Transport conventions

* Nearly everything is **POST**. The body is either a JSON object (`Content-Type: application/json;charset=utf-8`, OkGo `upJson`) or form/multipart parameters (marked **form** below). Only the two soundRecord queries are GET with a query string.
* Auth header: **`token: <token>`**. This is a literal header named `token`, not `Authorization: Bearer`. It is sent on every call once a token exists.
* Common header: `Connection: close`. The app sets no custom User-Agent, API key, app-version header or request signature. The OkHttp default UA is used.
* Response envelope (`LzyResponse`): `{"code": int, "msg": str, "data": <T>, "count": int}`.
  * Success is `code == 0` for most hosts. The **soundRecord** host uses `code == 200`.
  * `code 1000` (sent with HTTP **419**) means the short token expired. Refresh it (see below) and retry.
  * `code 1025` means the long token expired, or the refresh itself was rejected. Log in again.
  * `-10001` on sendCode means a code was requested too recently.
* TLS / pinning: **none**. `res/xml/net_config.xml` permits cleartext and has no `<pin-set>`. The app has no `CertificatePinner` and no custom TrustManager in its own code. In debug builds only, user CAs are trusted. So mitmproxy would need a rooted device or a re-signed APK, and PairIP may object to the re-signed APK.

## Authentication flow

The account identifier `account` is the e-mail address for e-mail accounts. OAuth logins (Google/Facebook/Apple) produce a server-assigned account string that is returned in `data.account`.

### A. E-mail + password (simplest for scripts)

1. `POST {agentHost}/v1/terminal/isExistUser` with `{"account": EMAIL}` returns `data.isExist` (optional check).
2. `POST {agentHost}/v1/terminal/queryUrlByAccount` with `{"account": EMAIL}` returns the list of `{serverType, serverUrl}`. Take `extend` and the others from it.
3. `POST {EXTEND}/v1/terminal/login` with `{"account": EMAIL, "password": UPPER(MD5_HEX(plaintext))}`.
   * The password is **uppercase hex MD5** of the plaintext (`EncryptUtils.encryptMD5ToString(pw).toUpperCase()` in `LoginActivityPresenter`). Nothing else is hashed and nothing is signed.
   * The reply `data` = `{token, account, regionId, effectiveTime}`.
4. Send `token: <data.token>` on every later call.

### B. E-mail one-time code (passwordless)

1. `POST {agentHost}/v1/email/sendCode` with `{"account": EMAIL, "type": 1, "appId": APP_ID}`. `type`: 1 = login, other values = register/reset/bind.
2. Optional: `POST {agentHost}/v1/email/verificationCode` with `{"account", "code", "type"}`.
3. Host discovery as in A.2, then `POST {EXTEND}/v1/terminal/login` with `{"account": EMAIL, "code": CODE}`.

### C. Google / Facebook / Apple

`POST {agentHost}/v1/terminal/auth` with `{"authType": 2, "type": T, "idToken": TOKEN, "isJwt": bool, "regionId"?: long, "isSdk": false}`. `T`: 3 = Google (Google ID-token JWT, isJwt=true), 5 = Facebook (access token, isJwt=false). Apple exists on iOS only, so its type code is not in this APK. The reply `data` = `{token, account, regionId}`. After that, do host discovery with `data.account`. Scripting this needs a Google ID token issued to the app's web client ID, so e-mail login is far easier for scripts.

### D. Token refresh

The same login endpoint takes the current token: `POST {EXTEND}/v1/terminal/login` with `{"account": ACCOUNT, "token": OLD_TOKEN}` returns a new `data.token`. The app does this from an OkHttp interceptor (`com/shanlitech/et/utils/MyLog.java:638`) when it gets HTTP 419/code 1000, or code 1025 on a 200. `effectiveTime` is the server's expiry hint.

### E. PTT session (native, not REST)

After REST login the app calls `Account.login(account, "1")`, which goes to `CoreEngine.login(...)`. That opens the native session to `disp*.poclink.com:9099`. Live voice, presence and incoming text events run over that session. Doing this outside the app would mean reverse-engineering `libbroad2c.so` (dispatcher.c, rtp*stream.c). That is out of scope for this pass.

## Endpoint reference (80 endpoints)

Abbreviations: `uId`/`uid`/`User_ID` = terminal (radio or app user) id; `gId`/`cgId`/`Cg_ID`/`gid` = group id; `imei` = radio IMEI. Field-name casing differs between endpoints exactly as listed. **auth** means the endpoint needs the `token` header.

### agentHost (`https://proxy.poclink.com/proxy`), pre-auth

| Method | Path | Body | Returns (data) |
|---|---|---|---|
| POST | /v1/regoin/queryRegion *(sic)* | `{language}` | `[{id, regionName, regionDesc}]` |
| POST | /v1/terminal/queryUrlByAccount | `{account}` | `[{regionName, serverType, serverUrl}]` |
| POST | /v1/terminal/isExistUser | `{account}` or `{account, type, idToken, isJwt}` | `{isExist}` |
| POST | /v1/email/sendCode | `{account?, imei?, type, appId?}` | string |
| POST | /v1/email/verificationCode | `{account?, imei?, code, type}` | string |
| POST | /v1/terminal/register | `{account, regionId, password, code}` | `[AreaUrlInfo]` |
| POST | /v1/terminal/resetPassword | `{account, password, code}` | string |
| POST | /v1/terminal/getCode | `{key, username}` | string |
| POST | /v1/terminal/auth | `{key, username, code, regionId}` (key auth) or the OAuth body above | `{token, account, regionId}` |
| POST | /v1/common/queryConfigInfo | `{language}` | ConfigInfo |

### EXTEND host: auth / account

| Method | Path | Body | Notes |
|---|---|---|---|
| POST | /v1/terminal/login | `{account, password}` / `{account, code}` / `{account, token}` / `{phone, code|token}` | Login and refresh. Returns `{token, account, regionId, effectiveTime}` |
| POST | /v1/sms/sendCodeSms | `{phone?, taskId?, type}` | |
| POST | /v1/sms/verificationCode | `{phone?, taskId?, code, type}` | |
| POST | /api/terminal/userInfo | `{}` | auth. Linked login methods (UserAuthInfo) |
| POST | /api/terminal/auth/upsertBind | `{type, idToken?, code?, email?, isJwt}` | auth. Link a login method |
| POST | /api/terminal/updateRegion | `{regionId}` | auth |
| POST | /api/terminal/destroyUser | `{}` | auth. **Deletes the account** |
| POST | /api/terminal/serverSwitch | `{type, state:0|1, uIds?}` | auth |
| POST | /api/terminal/updateUserAvatar | `{uId, avatar}` | auth |
| POST | /api/upload | **form** multipart `file` | auth. Returns FileResponse |
| POST | /api/terminal/queryLanguage | (empty) | auth. TTS languages |
| POST | /api/terminal/queryDeviceManuals | `{}` | auth |

### EXTEND host: devices (radios / terminals)

| Method | Path | Body |
|---|---|---|
| POST | /api/terminal/queryBind | (empty). Returns the bound devices `[{User_ID, User_Account, User_Name, device_name, terminal_type, img, location_module, currentVersion, newVersion}]` |
| POST | /api/terminal/isBind | `{imei}` |
| POST | /api/terminal/addBind | `{imei, code?}` |
| POST | /api/terminal/unBind | `{imei}` |
| POST | /api/terminal/details | `{User_ID, Cg_ID?}` |
| POST | /api/terminal/queryTerminal | `{account: imei}` |
| POST | /api/terminal/queryTerminalType | `{}` |
| POST | /api/terminal/updateUserName | `{uId, userName}` |
| POST | /api/terminal/updateLocation | `{uId, locationStatus:0|1, locationPeriod}` |
| POST | /api/terminal/updateUserConfig | `{uId, locationStatus?, locationPeriod?, callDuration?, batterySaverSwitch?, ttsLanguage?, ttsLanguageCode?}` |
| POST | /api/terminal/getGpsDisplay | `{gId, uId}` returns int |
| POST | /api/terminal/locationInfo | `{uids:[...], sosId?}` |
| POST | /api/terminal/queryCallContact | `{uId, type}` |
| POST | /api/terminal/addCallContact | `{uId, type, contacts}` |
| POST | /api/terminal/deleteCallContact | `{uId, type, contacts}` |
| POST | /api/terminal/queryUnCallContact | `{uId, type, gId}` |

### EXTEND host: groups

| Method | Path | Body |
|---|---|---|
| POST | /api/group/addGroup | `{uId, account, groupName, expireTime, accountList?:[...]}` |
| POST | /api/group/joinGroup | `{uId, gId}` (switch to / enter a group) |
| POST | /api/group/userAddGroups | `{uId, gIdArray:[...]}` |
| POST | /api/group/addMember | `{gId?, groupCode?, members:[uid,...]}` (join by 6-digit code) |
| POST | /api/group/removeMember | `{gId, members:[account,...]}` |
| POST | /api/group/quitGroups | `{imei, gId}` |
| POST | /api/group/destroyGroup | `{Cg_ID}` |
| POST | /api/group/updateGroupName | `{gId, groupName}` |
| POST | /api/group/transferGroup | `{Cg_ID, acceptor, transferor}` |
| POST | /api/group/changeGroupLeader | `{gId, uId}` or `{gId, addUids:[], delUids:[]}` |
| POST | /api/group/listenGroup | `{imei, gIds:[...]}` |
| POST | /api/group/unListenGroup | `{imei, Cg_ID}` |
| POST | /api/group/geListenGroups *(sic)* | `{uId}` |
| POST | /api/group/getListenTerminals | `{gId}` |
| POST | /api/group/updateGpsDisplay | `{uId, gId, gpsDisplay:0|1}` |
| POST | /api/group/queryGpsDisplayGroups | `{uId, keyword?}` |
| POST | /api/group/queryUserLoginAccount | `{gid}` |

### EXTEND host: GPS

| Method | Path | Body |
|---|---|---|
| POST | /api/gps/queryLastLocation | `{gId, uId?}` |
| POST | /api/gps/queryTrajectory | `{uid, startTime, endTime}` (epoch seconds) |

### SHAREMSG host: send messages

| Method | Path | Body |
|---|---|---|
| POST | /msg/sendTextMsgToGroup | **form** `sendId, cgId, msg` |
| POST | /msg/sendLocationToGroup | **form multipart** `sendId, cgId, lon, lat, img(file), placeName, addr` |
| POST | /msg/sendGroupNotice | `{sendId, cgId, msg}` |
| POST | /msg/queryGroupNotice | `{uid, cgId}` |
| POST | /msg/deleteGroupNotice | `{uid, cgId}` |
| POST | /log/logFileUpload | **form multipart** `account, logType, time, file` |

### AUDIO host: receive / history

| Method | Path | Params |
|---|---|---|
| GET | /v1/soundRecord/querySoundRecord | `gid, size, type?(0=newer,1=older), id?(cursor), recordType?, uid?` returns `[{id, speechId, speechType, type, gid, uid, userName, terminalType, createAt, milliSecond, path, content, lat, lon, addr, placeName, img}]` |
| GET | /v1/soundRecord/queryOneSoundRecord | `speechId` |
| POST | /v1/soundRecord/clearSoundRecord | `{type, gid}` |

`querySoundRecord` is the closest REST equivalent of "receive". It is the group's message and voice history. `path` points to the recorded audio, and `content` holds text for text messages. Success here is `code 200`.

### SOS host

| Method | Path | Body |
|---|---|---|
| POST | /sos/launch | `{sponsorId, cgId}` |
| POST | /sos/handle | **form** `sosId` |
| POST | /sos/querySosRecord | **form** `uId, page, pageSize, status?` |
| POST | /sos/querySosRecordDetails | **form** `sosId` |

### FENCE host

| Method | Path | Body |
|---|---|---|
| POST | /fence/add | `{name, alarmType, style, startDate, endDate, radius, coorType, uids[], periods[], areas[], repeats[]}` |
| POST | /fence/edit | as add, plus `id` |
| POST | /fence/list | **form** `name?, page, pageSize, creatorId` |
| POST | /fence/details | **form** `id` |
| POST | /fence/crossdetails | `{id}` |
| POST | /fence/remove | **form** `id` |
| POST | /fence/crossrecord | **form** `page, pageSize, alarmType?` |
| POST | /fence/unreadcrossrecord | **form** (empty) |
| POST | /fence/readcrossrecord | `{ids:[...]}` |

### upgradeHost

| POST | `http://upgrade.poclink.com/appCenter/api/update/getSelfUpdateVersion` | form params (app update check) |
|---|---|---|

## Hardcoded values found (redacted)

| What | Location | Notes |
|---|---|---|
| `APP_ID` (32-hex app id, sent as `appId` in /v1/email/sendCode) | `jadx-out/sources/com/broad/superptt/BuildConfig.java` | Needed for the code-login flow. Read it from the decompiled source into `POCLINK_APP_ID`. Not copied here |
| Google Maps API key | same file, `GOOGLE_MAP_KEY` | Not needed. Redacted |
| Google OAuth web client id | `assets/fitter.json` (`google.web_client_id`) | Public client id. Only matters for Google sign-in |
| Tencent Bugly app id | `com/broad/superptt/ui/base/BaseApplication.java` (initBugly) | Crash reporting. Irrelevant |

No user credentials, keystores or private keys were found in the APK.

## Where to look in the decompiled tree

* `com/broad/httplib/HttpManager.java`: every endpoint
* `com/broad/httplib/bean/*`: request and response models
* `com/shanlitech/et/utils/MyLog.java`: the OkHttp interceptor (token refresh, logging)
* `com/broad/superptt/manager/ErrorCodeHelper.java`: token error codes 1000/1025
* `com/broad/superptt/presenter/LoginActivityPresenter.java`, `VerifyActivityPresenter.java`: login UX flow
* `com/broad/superptt/manager/ApiHelper.java`, `com/shanlitech/et/CoreEngine.java`: native PTT bridge


## SDK coverage and live verification (2026-12-13)

`poclink/api.py` implements **all 79 REST paths in `HttpManager`**, plus the 2 `UpgradeHelper` calls and the audio-file URL: 82 in total. Some HttpManager methods share a path (login has 5 variants, updateUserConfig 4, changeGroupLeader 2), and the SDK covers each variant. Each SDK method's docstring names the HttpManager method it mirrors.

Live checks used the shadow account only. These all returned code 0 (or 200 for soundRecord): queryRegion, queryConfigInfo (`{groupCodeExpireTime:72}`), isExistUser, userInfo, queryLanguage, queryDeviceManuals, queryBind, isBind, details, queryTerminal, queryTerminalType, getGpsDisplay, locationInfo, queryCallContact, geListenGroups, getListenTerminals, queryGpsDisplayGroups, queryUserLoginAccount, queryLastLocation, queryGroupNotice, querySoundRecord, queryOneSoundRecord, querySosRecord, fence/list, unreadcrossrecord, crossrecord, addMember (join by code). The only write was one sendTextMsgToGroup ("sdk test"), which returned `{msgId}`.

The `upgrade.poclink.com` getSelfUpdateVersion call closed the connection with no response. It is untested.

### Corrections and additions found live

* **Audio download URL** (`AudioInfoBean.getDownPath`): `GET {soundRecord}/audio/file/{path}`, for example `http://<soundRecord-host>:35003/audio/file/prod/20261213/<gid>/<x>-<uid>.amr`. No token is needed (ExoPlayer fetches it with UA `EXOPLAYER_AUDIO_CACHE`). The body is **AMR-NB storage-format frames with no `#!AMR\n` magic**. Prepend the magic and decode with `libopencore_amrnb`. FFmpeg's native amrnb decoder errors on the SID and NO_DATA frames. Test clip: 358 frames (FT6 10.2k ×198, SID ×28, NO_DATA ×132), 7.16 s.
* **querySoundRecord `recordType`**: 0 or omitted gives voice only, 1 gives text only, 4 or 5 give voice and text. 2 and 3 returned nothing (probably location and image). Text records carry `content`. Voice records carry `path` and `payload` (101 = AMR-NB).
* **Pagination**: `type=1` with `id=<cursor>` returns older records and `type=0` returns newer ones (HttpManager: `toFuture ? 0 : 1`).
* **Uploaded files**: `{extend}/upload{path}` (ImageCropActivityPresenter). Device images are served from `https://proxy.poclink.com/api/upload/file/...`.
* **Upgrade**: form POST `{upgradeHost}/appCenter/api/update/getSelfUpdateVersion` with `packName, curVersion, account, module=Android, manufacturer=BND, brand=POCLINK, productInfo=BIG, solution=BND, timestamp, sign=UPPER(MD5("packName"+pkg+"curVersion"+ver+"account"+acct))`. Success is code 1. The download is `/appCenter/api/update/downLoadFile?fileId&sign=UPPER(MD5("fileId"+id))&timestamp`.
* **Group listing**: REST has no "my groups" call. The app gets its group list over the native link (`CoreEngine.getGroupList`/`queryGroups` → `et.rr.QueryGroup`). Use the `gId` returned by `addMember`/join_by_code, or a record's `gid`. The 6-digit group code is not the gid.
* **Another hardcoded key** (redacted): a Google Geocoding API key in `com/broad/superptt/manager/LocationHelper.java` (~line 296).
