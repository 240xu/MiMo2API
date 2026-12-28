#!/usr/bin/env python3
'''Pure-HTTP Xiaomi email registration flow (MiVerify V2 token + OTP).'''
import argparse, base64, json, os, random, sys, time, urllib.parse
import requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import miverify_v2 as mv

REG = mv.REG_URL
VERIFY_PAGE = 'https://global.account.xiaomi.com/fe/service/register/email/verify'
HOST = 'https://global.account.xiaomi.com'
UA = mv.UA

def parse_resp(text):
    t = (text or '').strip()
    for p in ('&&&START&&&', '@json:'):
        if t.startswith(p):
            t = t[len(p):]
    try:
        return json.loads(t)
    except Exception:
        return {'code': -1, 'raw': (text or '')[:300]}

def encrypt_aes(fields):
    ALPH = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!@#$%^&*'
    IV = b'0102030405060708'
    PUB = ('MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCYEVrK/4Mahiv0pUJgTybx4J9P5dUT/'
           'Y0PuwMbk+gMU+jrZnBiXGv6/hCH1avIhoBcE535F8nJQQN3UavZdFkYidsoXuEnat3+eVTp3FslyhRw'
           'IBDF09v4vDhRtxFOT+R7uH7h/mzmyA2/+lfIMWGIrffXprYizbV76+YQKhoqFQIDAQAB')
    from cryptography.hazmat.primitives import padding as padmod, serialization
    from cryptography.hazmat.primitives.asymmetric import padding as apad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    key = ''.join(ALPH[os.urandom(1)[0] % len(ALPH)] for _ in range(16))
    out = {}
    for k, v in fields.items():
        p = padmod.PKCS7(128).padder()
        d = p.update(str(v).encode()) + p.finalize()
        c = Cipher(algorithms.AES(key.encode()), modes.CBC(IV)).encryptor()
        out[k] = base64.b64encode(c.update(d) + c.finalize()).decode()
    pk = serialization.load_der_public_key(base64.b64decode(PUB))
    eui0 = base64.b64encode(pk.encrypt(base64.b64encode(key.encode()), apad.PKCS1v15())).decode()
    meta = base64.b64encode(','.join(fields.keys()).encode()).decode()
    return {'EUI': eui0 + '.' + meta, 'encryptedParams': out}

def make_session():
    s = requests.Session()
    s.headers.update({'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.9'})
    return s

def set_cookie(s, name, value, domain='.global.account.xiaomi.com'):
    try:
        s.cookies.set(name, value, domain=domain, path='/')
    except Exception:
        pass

def cookie_value(s, name):
    for c in s.cookies:
        if c.name == name:
            return c.value
    return ''

def send_reg_ticket(s, email, password, vtoken, vaction='register', region='SG', sid='api-platform', enc=None, timeout=25):
    enc = enc or encrypt_aes({'email': email, 'password': password})
    set_cookie(s, 'vToken', vtoken)
    set_cookie(s, 'vAction', vaction)
    set_cookie(s, 'uLocale', 'en_US', '.xiaomi.com')
    set_cookie(s, 'pass_ua', 'web', '.xiaomi.com')
    body = {'email': enc['encryptedParams']['email'], 'password': enc['encryptedParams']['password'], 'region': region, 'sid': sid}
    hdr = {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8', 'EUI': enc['EUI'], 'Origin': HOST, 'Referer': REG, 'Accept': '*/*'}
    r = s.post(HOST + '/pass/sendEmailRegTicket', data=body, headers=hdr, timeout=timeout)
    return parse_resp(r.text), enc, r

def wait_otp(email, budget=180):
    _d = os.path.dirname(os.path.abspath(__file__))
    if _d not in sys.path:
        sys.path.insert(0, _d)
    import mail_sepic
    t0 = time.time()
    while time.time() - t0 < budget:
        try:
            r = mail_sepic.wait_message(email, timeout=15, wait=5)
        except Exception:
            time.sleep(3)
            continue
        code = (r.get('message') or {}).get('code')
        if code and str(code).strip():
            return str(code).strip()
        time.sleep(2)
    return None

def verify_reg_ticket(s, enc, email, ticket, region='SG', sid='api-platform', qs='%3Fsid%3Dpassport', callback='https://account.xiaomi.com', policy_name='globalmiaccount', timeout=25):
    body = {'ticket': ticket.strip(), 'region': region, 'email': enc['encryptedParams']['email'], 'env': 'web', 'qs': qs,
            'isAcceptLicense': 'true', 'sid': sid, 'password': enc['encryptedParams']['password'], 'policyName': policy_name,
            'callback': callback, 'deviceFingerprint': ''.join(random.choice('0123456789abcdef') for _ in range(32))}
    hdr = {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8', 'EUI': enc['EUI'], 'Origin': HOST,
           'Referer': VERIFY_PAGE + '?region=' + region + '&sid=' + sid + '&_locale=en_US', 'Accept': '*/*'}
    r = s.post(HOST + '/pass/verifyEmailRegTicket', data=body, headers=hdr, timeout=timeout)
    return parse_resp(r.text), r

def _qs_to_login_path(qs):
    qs = qs or ''
    if urllib.parse.quote('callback=', safe='') in qs:
        return urllib.parse.unquote(qs)
    return '?' + qs[3:]

def follow_after_verify(s, qs='%3Fsid%3Dpassport', location=None):
    url = location if location else HOST + '/pass/serviceLogin' + _qs_to_login_path(qs)
    try:
        r = s.get(url, allow_redirects=True, timeout=25, headers={'User-Agent': UA, 'Referer': VERIFY_PAGE})
        return {'status': r.status_code, 'final_url': r.url[:200], 'history': [h.status_code for h in r.history], 'cookies': sorted(c.name for c in s.cookies)}
    except Exception as e:
        return {'error': repr(e)[:160]}

def studio_probe(s):
    try:
        r = s.get('https://mimo.mi.com/studio/open-apis/v1/genLoginUrl', allow_redirects=True, timeout=25,
                  headers={'User-Agent': UA, 'Accept': 'application/json, text/plain, */*', 'Referer': 'https://mimo.mi.com/studio/'})
        pu = urllib.parse.urlsplit(r.url)
        h = {'User-Agent': UA, 'Accept': '*/*', 'Origin': 'https://mimo.mi.com', 'Referer': 'https://mimo.mi.com/studio/', 'Accept-Language': 'zh-CN', 'x-timeZone': 'Asia/Shanghai'}
        r4 = s.get('https://mimo.mi.com/studio/open-apis/user/mi/get', headers=h, timeout=20, allow_redirects=False)
        return {'login_final_host': pu.netloc, 'login_final_path': pu.path[:80], 'user_mi_http': r4.status_code,
                'user_mi_code': (r4.json().get('code') if r4.headers.get('content-type','').startswith('application/json') else None),
                'cookies': sorted(c.name for c in s.cookies)}
    except Exception as e:
        return {'error': repr(e)[:160]}

def default_password():
    return os.environ.get('MIMO_PASSWORD')

def load_event(path):
    j = json.load(open(path))
    if 'url' in j and 'e' not in j:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(j['url']).query)
        j.update({kk: (vv[0] if vv else '') for kk, vv in q.items()})
    return j

def get_vtoken(args, event):
    if args.vtoken:
        return args.vtoken.strip()
    if args.vtoken_file:
        return open(args.vtoken_file).read().strip()
    try:
        import geetest_v2
        fn = getattr(geetest_v2, 'solve_event', None) or getattr(geetest_v2, 'solve', None)
        if fn:
            res = fn(event)
            if isinstance(res, dict):
                res = res.get('flag') or res.get('token') or res.get('vToken') or ''
            if res:
                return str(res).strip()
            raise RuntimeError('solver returned empty token')
    except Exception as e:
        raise RuntimeError('NO_CAPTCHA_SOLVER: ' + repr(e)[:120])
    raise RuntimeError('NO_CAPTCHA_SOLVER')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--email')
    ap.add_argument('--password')
    ap.add_argument('--region', default='SG')
    ap.add_argument('--sid', default='api-platform')
    ap.add_argument('--vtoken')
    ap.add_argument('--vtoken-file')
    ap.add_argument('--event-file')
    ap.add_argument('--mint-only', action='store_true')
    ap.add_argument('--otp')
    ap.add_argument('--otp-budget', type=int, default=180)
    ap.add_argument('--policy-name', default='globalmiaccount')
    ap.add_argument('--no-follow', action='store_true')
    ap.add_argument('--json-out')
    args = ap.parse_args()
    out = {'stage': 'start'}
    try:
        s = make_session()
        if args.event_file:
            ev = load_event(args.event_file)
        else:
            ev = mv.create_event(session=s)
        out['event'] = mv.event_summary(ev)
        out['event']['result'] = ev.get('result')
        if ev.get('result') and ev.get('token'):
            vtoken = ev['token']
        elif args.mint_only:
            out['stage'] = 'mint_only'
            print(json.dumps(out, ensure_ascii=False))
            return 0
        else:
            if not args.email:
                raise RuntimeError('--email required')
            vtoken = get_vtoken(args, ev)
        if not args.email:
            raise RuntimeError('--email required')
        pw = args.password or default_password()
        if not pw:
            raise RuntimeError('no password (use --password or MIMO_PASSWORD)')
        res, enc, r = send_reg_ticket(s, args.email, pw, vtoken, region=args.region, sid=args.sid)
        out['send'] = {'code': res.get('code'), 'result': res.get('result'), 'reason': res.get('reason'), 'desc': res.get('desc'), 'set_cookie': [c.split('=',1)[0] for c in (r.headers.get('Set-Cookie') or '').split(',')][:6]}
        out['stage'] = 'send_ticket'
        if str(res.get('code')) != '0':
            raise RuntimeError('sendEmailRegTicket failed: %s %s' % (res.get('code'), res.get('desc') or res.get('reason') or res.get('msg')))
        code = args.otp or wait_otp(args.email, args.otp_budget)
        if not code:
            raise RuntimeError('OTP timeout')
        out['otp_received'] = True
        vres, vr = verify_reg_ticket(s, enc, args.email, code, region=args.region, sid=args.sid, policy_name=args.policy_name)
        uid = cookie_value(s, 'userId')
        if uid:
            out['user_id'] = uid
            out['userId'] = uid
        out['email'] = args.email
        out['verify'] = {'code': vres.get('code'), 'result': vres.get('result'), 'desc': vres.get('desc'), 'location': (vres.get('location') or '')[:160], 'set_cookie': [c.split('=',1)[0] for c in (vr.headers.get('Set-Cookie') or '').split(',')][:6]}
        out['stage'] = 'verify_ticket'
        if str(vres.get('code')) != '0':
            raise RuntimeError('verifyEmailRegTicket failed: %s %s' % (vres.get('code'), vres.get('desc') or vres.get('msg')))
        if not args.no_follow:
            out['after_verify'] = follow_after_verify(s, location=vres.get('location') or None)
            out['studio'] = studio_probe(s)
        out['stage'] = 'done'
    except Exception as e:
        out['error'] = str(e)[:300]
    if args.json_out:
        open(args.json_out, 'w').write(json.dumps(out, ensure_ascii=False, indent=2))
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get('stage') == 'done' else 1

if __name__ == '__main__':
    sys.exit(main())