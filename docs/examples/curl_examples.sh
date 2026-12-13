#!/usr/bin/env bash
# POCLINK REST examples with curl + jq (from static analysis; NOT tested live).
# Requires: POCLINK_USER, POCLINK_PASS. Optional: POCLINK_APP_ID, POCLINK_GID, POCLINK_UID, POCLINK_MSG.
set -euo pipefail
AGENT=${POCLINK_AGENT:-https://proxy.poclink.com/proxy}
: "${POCLINK_USER:?}" "${POCLINK_PASS:?}"

# 1) discover per-account hosts
HOSTS=$(curl -s -X POST "$AGENT/v1/terminal/queryUrlByAccount" \
  -H 'Content-Type: application/json' -d "$(jq -nc --arg a "$POCLINK_USER" '{account:$a}')")
echo "$HOSTS" | jq '.data'
EXTEND=$(echo "$HOSTS"   | jq -r '.data[]|select(.serverType=="extend").serverUrl')
AUDIO=$(echo "$HOSTS"    | jq -r '.data[]|select(.serverType=="soundRecord").serverUrl')
SHAREMSG=$(echo "$HOSTS" | jq -r '.data[]|select(.serverType=="shareMsg").serverUrl')

# 2) login: password = uppercase MD5 hex of the plaintext
PWHASH=$(printf %s "$POCLINK_PASS" | md5sum | awk '{print toupper($1)}')
LOGIN=$(curl -s -X POST "$EXTEND/v1/terminal/login" -H 'Content-Type: application/json' \
  -d "$(jq -nc --arg a "$POCLINK_USER" --arg p "$PWHASH" '{account:$a,password:$p}')")
echo "$LOGIN" | jq '{code,msg,account:.data.account,regionId:.data.regionId,effectiveTime:.data.effectiveTime}'
TOKEN=$(echo "$LOGIN" | jq -r '.data.token')

# 3) authenticated calls use a header literally named "token"
curl -s -X POST "$EXTEND/api/terminal/queryBind" -H "token: $TOKEN" | jq .

# 4) refresh token (same endpoint, send old token)
# curl -s -X POST "$EXTEND/v1/terminal/login" -H 'Content-Type: application/json' \
#   -d "$(jq -nc --arg a "$POCLINK_USER" --arg t "$TOKEN" '{account:$a,token:$t}')" | jq '.code'

# 5) group history ("receive"); success code here is 200
if [[ -n "${POCLINK_GID:-}" ]]; then
  curl -s -G "$AUDIO/v1/soundRecord/querySoundRecord" -H "token: $TOKEN" \
    --data-urlencode "gid=$POCLINK_GID" --data-urlencode size=20 --data-urlencode type=1 | jq .
fi

# 6) send a text message to a group (form-encoded)
if [[ -n "${POCLINK_GID:-}" && -n "${POCLINK_UID:-}" && -n "${POCLINK_MSG:-}" ]]; then
  curl -s -X POST "$SHAREMSG/msg/sendTextMsgToGroup" -H "token: $TOKEN" \
    --data-urlencode "sendId=$POCLINK_UID" --data-urlencode "cgId=$POCLINK_GID" --data-urlencode "msg=$POCLINK_MSG" | jq .
fi

# Passwordless alternative: request an e-mail code, then log in with {account, code}
# curl -s -X POST "$AGENT/v1/email/sendCode" -H 'Content-Type: application/json' \
#   -d "$(jq -nc --arg a "$POCLINK_USER" --arg id "${POCLINK_APP_ID:-}" '{account:$a,type:1,appId:$id}')"
