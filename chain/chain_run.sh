#!/bin/bash
# chain_run.sh — pure-protocol home chain: fresh identity -> register -> harvest studio -> import -> completion test
W=${MIMO_CHAIN_DIR:-/opt/mimo-chain}
R=${MIMO_REG_DIR:-$W/reg}
P=${MIMO_PROTO_DIR:-$W/proto}
LOCK=$W/chain.lock
LOGDIR=$W/logs
mkdir -p "$LOGDIR"
LOG=$LOGDIR/chain-$(date +%Y%m%d-%H%M%S).log
exec >>"$LOG" 2>&1
echo "===== chain start $(date '+%F %T') ====="
if ! mkdir "$LOCK" 2>/dev/null; then
    echo "LOCK-HELD, another chain running; exit"
    exit 10
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT
fail() { echo "CHAIN-FAIL step=$1 code=$2"; exit "$2"; }

POOL_N=$(cd /opt/MiMo2API && .venv/bin/python -c "import sys; sys.path.insert(0,'/opt/MiMo2API'); from app.config import config_manager as cm; print(len([a for a in cm.config.mimo_accounts if a.is_valid]))" 2>/dev/null || echo 0)
echo "pool-valid=$POOL_N"
if [ "${POOL_N:-0}" -ge 17 ]; then
    echo "CHAIN-SKIP pool-healthy"
    exit 0
fi

# pure protocol: direct host egress (CN IP yields v2 t=1 Geetest slide); no browser/egress proxy
echo "--- step0 egress"
echo "egress port=0 exit=127.0.0.1"
echo "pure-protocol direct network"

# --- 2. fresh mailbox (sepic.space)
echo "--- step2 mailbox"
cd "$R" || fail cd 23
python3 - <<PY || fail mailbox 24
import json, secrets
addr = "u" + secrets.token_hex(4) + "@sepic.space"
b = {"backend": "sepic", "address": addr, "mailbox": addr, "domain": "sepic.space"}
json.dump(b, open("/opt/mimo-chain/reg/box.json", "w"))
print("BOX", addr)
PY

# --- 3. pure-protocol register (MiVerify event -> captcha solver -> sendEmailRegTicket -> OTP -> verifyEmailRegTicket)
echo "--- step3 register"
rm -f "$R/result.json" "$R/harvest.json"
ADDR=$(python3 -c "import json;print(json.load(open('$R/box.json'))['address'])")
echo "ADDR=$ADDR"
timeout 900 python3 -u "$P/reg_proto.py" --email "$ADDR" --json-out "$R/result.json" --otp-budget 180 --no-follow
echo "reg_proto rc=$?"
python3 - <<'PY' || fail register 31
import json, sys
try:
    r = json.load(open('/opt/mimo-chain/reg/result.json'))
except Exception as e:
    print('NO-RESULT', e); sys.exit(1)
uid = r.get('userId') or r.get('user_id')
print('result stage=%s userId=%s detail=%s' % (r.get('stage'), uid, str(r.get('error') or '')[:90]))
sys.exit(0 if (r.get('stage') == 'done' and r.get('verify', {}).get('code') in (0, '0')) else 1)
PY

# --- 4. pure-protocol studio SSO harvest (authStart email OTP -> studio cookies)
echo "--- step4 harvest"
timeout 900 python3 -u "$P/login_proto.py" --email "$ADDR" --out "$R/harvest.json" --otp-budget 180 || fail harvest 41
python3 - <<'PY' || fail harvest-check 42
import json, sys
h = json.load(open('/opt/mimo-chain/reg/harvest.json'))
ok = bool(h.get('serviceToken') and h.get('xiaomichatbot_ph') and h.get('userId'))
print('harvest ok=%s st=%s ph=%s uid=%s slh=%s wall=%s' % (ok, bool(h.get('serviceToken')), bool(h.get('xiaomichatbot_ph')), bool(h.get('userId')), bool(h.get('slh')), h.get('login_wall')))
if ok:
    print('RESULT ' + json.dumps({'userId': h.get('userId'), 'email': open('/opt/mimo-chain/reg/box.json').read() and json.load(open('/opt/mimo-chain/reg/box.json')).get('address'), 'stage': 'done'}, ensure_ascii=False))
sys.exit(0 if ok else 1)
PY

# --- box snapshot
python3 - <<'PY' || fail boxsnap 72
import json, os, shutil
h = json.load(open('/opt/mimo-chain/reg/harvest.json'))
uid = h['userId']
dst = '/opt/mimo-chain/ident/%s.box.json' % uid
shutil.copy('/opt/mimo-chain/reg/box.json', dst)
os.chmod(dst, 0o600)
print('BOXSNAP-OK uid=%s' % uid)
PY

echo "--- idmap"
python3 "$W/idmap.py" >> "$LOGDIR/idmap.log" 2>&1 || true

echo "--- step5 import"
python3 "$W/import_account.py" || fail import 51

echo "--- step6 completion"
RESP=$(curl -s -m 90 ${MIMO_API_BASE:-http://127.0.0.1:18082}/v1/chat/completions \
    -H "Authorization: Bearer ${MIMO_API_KEY:-sk-mimo}" -H "Content-Type: application/json" \
    -d '{"model":"mimo-v2.6-flash","messages":[{"role":"user","content":"Reply with the single word: pong"}],"max_tokens":16}')
echo "$RESP" | head -c 500; echo
echo "$RESP" | python3 -c "
import json,sys
try:
    d=json.load(sys.stdin)
    c=d['choices'][0]['message']['content'] or ''
    print('CONTENT:', c[:80])
    sys.exit(0 if c.strip() else 1)
except Exception as e:
    print('parse-fail', e); sys.exit(1)
" || fail completion 61
echo "===== CHAIN-OK $(date '+%F %T') ====="